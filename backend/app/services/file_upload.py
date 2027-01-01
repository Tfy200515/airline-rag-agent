"""File upload service."""

import io
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BadRequestError, NotFoundError
from app.db.models.chat_file import ChatFile
from app.repositories import chat_file as chat_file_repo
from app.repositories import document_chunk as chunk_repo
from app.services import embedding as embedding_service
from app.services.file_storage import (
    ALLOWED_MIME_TYPES,
    MAX_UPLOAD_SIZE,
    classify_file,
    get_file_storage,
)

logger = logging.getLogger(__name__)


class FileUploadService:
    """Service for file upload validation, parsing, and persistence."""

    ALLOWED_MIME_TYPES = ALLOWED_MIME_TYPES
    MAX_UPLOAD_SIZE = MAX_UPLOAD_SIZE

    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def validate_upload(content_type: str | None, size: int) -> tuple[bool, str | None]:
        """Validate file type and size.

        Returns:
            Tuple of (is_valid, error_message).
        """
        if content_type not in ALLOWED_MIME_TYPES:
            return False, f"File type '{content_type}' is not supported."
        if size > MAX_UPLOAD_SIZE:
            return False, f"File too large. Maximum size is {MAX_UPLOAD_SIZE // (1024 * 1024)}MB."
        return True, None

    @staticmethod
    def classify_file(mime_type: str, filename: str) -> str:
        """Classify file type based on MIME type and extension."""
        return classify_file(mime_type, filename)

    async def parse_content(
        self,
        data: bytes,
        file_type: str,
        mime_type: str = "",
    ) -> str | None:
        """Parse file content based on file type.

        Returns extracted text content or None if parsing fails.
        """
        if file_type == "text":
            return self._parse_text_content(data, mime_type)
        elif file_type == "pdf":
            return self._parse_pdf_content(data)
        elif file_type == "docx":
            return self._parse_docx_content(data)
        return None

    @staticmethod
    def _parse_text_content(data: bytes, mime_type: str) -> str | None:
        """Extract text content from text-based files."""
        try:
            return data.decode("utf-8")
        except (UnicodeDecodeError, ValueError):
            return None

    @staticmethod
    def _parse_pdf_content(data: bytes) -> str | None:
        """Extract text from PDF using PyMuPDF."""
        try:
            import pymupdf

            doc: Any = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call,unused-ignore]
            texts = []
            for page in doc:
                blocks = page.get_text("blocks")
                for b in blocks:
                    if b[6] == 0:
                        text = b[4].strip()
                        if text:
                            texts.append(text)
                try:
                    tables = page.find_tables()
                    if tables and tables.tables:
                        for table in tables.tables:
                            rows = table.extract()
                            lines = [
                                " | ".join((cell or "").strip() for cell in row)
                                for row in rows or []
                            ]
                            if any(line.strip(" |") for line in lines):
                                texts.append("\n".join(lines))
                except Exception:
                    pass
            doc.close()
            return "\n\n".join(texts) if texts else None
        except Exception as e:
            logger.warning("PDF parsing failed: %s", e)
            return None

    @staticmethod
    def _parse_docx_content(data: bytes) -> str | None:
        """Extract text from DOCX, keeping paragraphs and tables in body order.

        ``doc.paragraphs`` alone drops every table cell, and airline documents
        keep allowances and fares in tables, so walk the body instead.
        """
        try:
            from docx import Document as DOCXDocument
            from docx.table import Table
            from docx.text.paragraph import Paragraph

            doc: Any = DOCXDocument(io.BytesIO(data))
            parts: list[str] = []
            for child in doc.element.body.iterchildren():
                tag = str(child.tag)
                if tag.endswith("}p"):
                    text = Paragraph(child, doc).text.strip()
                    if text:
                        parts.append(text)
                elif tag.endswith("}tbl"):
                    for row in Table(child, doc).rows:
                        cells = [cell.text.strip() for cell in row.cells]
                        if any(cells):
                            parts.append(" | ".join(cells))
            return "\n".join(parts) if parts else None
        except Exception as e:
            logger.warning("DOCX parsing failed: %s", e)
            return None

    async def upload(
        self,
        *,
        user_id: Any,
        file_data: bytes,
        filename: str,
        content_type: str | None,
    ) -> ChatFile:
        """Validate, parse, persist, and record a chat file upload.

        Raises:
            BadRequestError: If file type or size is invalid.
        """
        is_valid, error = self.validate_upload(content_type, len(file_data))
        if not is_valid:
            raise BadRequestError(message=error or "Invalid file")

        file_type = self.classify_file(content_type or "", filename)
        parsed_content = await self.parse_content(file_data, file_type, content_type or "")
        if file_type in {"pdf", "docx"} and not (parsed_content or "").strip():
            # 解析不出文本还允许上传，等于给用户一个检索永远命中不到的文件：
            # 列表里看得见、问起来一条来源都没有。扫描件要把原因说出来。
            raise BadRequestError(
                message=(
                    "未能从该文件提取到文本，可能是扫描件或图片型 PDF；"
                    "请上传含可复制文本的版本，或把关键页面截图后按图片处理。"
                )
            )

        storage = get_file_storage()
        storage_path = await storage.save(str(user_id), filename, file_data)

        return await self.create_chat_file(
            user_id=user_id,
            filename=filename,
            mime_type=content_type or "application/octet-stream",
            size=len(file_data),
            storage_path=storage_path,
            file_type=file_type,
            parsed_content=parsed_content,
        )

    def get_file_path(self, storage_path: str) -> str | None:
        """Resolve a storage path to an absolute filesystem path."""
        full_path = get_file_storage().get_full_path(storage_path)
        return str(full_path) if full_path is not None else None

    async def get_user_file(self, file_id: Any, user_id: Any) -> ChatFile:
        """Get a file by ID, verifying ownership.

        Raises:
            NotFoundError: If file does not exist or user has no access.
        """
        chat_file = await chat_file_repo.get_by_id(self.db, file_id)
        if not chat_file or str(chat_file.user_id) != str(user_id):
            raise NotFoundError(message="File not found")
        return chat_file

    async def create_chat_file(
        self,
        *,
        user_id: Any,
        filename: str,
        mime_type: str,
        size: int,
        storage_path: str,
        file_type: str,
        parsed_content: str | None = None,
    ) -> ChatFile:
        """Create a new chat file record in the database."""
        chat_file = await chat_file_repo.create(
            self.db,
            user_id=user_id,
            filename=filename,
            mime_type=mime_type,
            size=size,
            storage_path=storage_path,
            file_type=file_type,
            parsed_content=parsed_content,
        )

        # RAG: chunk + embed the parsed text and store vectors.
        if parsed_content and chat_file.id:
            try:
                chunks = embedding_service.chunk_text(parsed_content)
                if chunks:
                    vectors = await embedding_service.embed_texts(chunks)
                    await chunk_repo.create_many(
                        self.db,
                        file_id=chat_file.id,
                        chunks=[
                            {"content": content, "embedding": vector}
                            for content, vector in zip(chunks, vectors)
                        ],
                    )
            except Exception as e:
                logger.warning("Failed to index document chunks for %s: %s", filename, e)

        return chat_file

    async def list_user_files(self, user_id: Any) -> list[tuple[ChatFile, int]]:
        """List a user's files with the number of vectors each contributed."""
        files = await chat_file_repo.list_by_user(self.db, user_id)
        counts = await chunk_repo.count_by_user_files(self.db, user_id)
        return [(chat_file, counts.get(chat_file.id, 0)) for chat_file in files]

    async def delete_user_file(self, file_id: Any, user_id: Any) -> None:
        """Delete a file the user owns, its chunks, and the stored bytes.

        Raises:
            NotFoundError: If the file does not exist or belongs to someone else.
        """
        chat_file = await self.get_user_file(file_id, user_id)
        storage_path = chat_file.storage_path
        await chat_file_repo.delete_file(self.db, chat_file)
        try:
            await get_file_storage().delete(storage_path)
        except Exception as e:
            logger.warning("Failed to delete stored bytes for %s: %s", storage_path, e)
