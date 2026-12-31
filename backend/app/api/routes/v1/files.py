"""File upload and download endpoints for chat attachments."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile, status
from fastapi.responses import FileResponse

from app.api.deps import CurrentUser, FileUploadSvc
from app.api.routes.v1.knowledge_bases import KBSvc
from app.core.exceptions import NotFoundError
from app.schemas.file import FileInfo, FileListItem, FileUploadResponse

router = APIRouter(prefix="/files", tags=["files"])


@router.get("", response_model=list[FileListItem])
async def list_files(
    file_upload_svc: FileUploadSvc,
    current_user: CurrentUser,
) -> Any:
    """List the current user's uploaded files with chunk counts."""
    items = await file_upload_svc.list_user_files(current_user.id)
    return [
        FileListItem(
            id=chat_file.id,
            filename=chat_file.filename,
            mime_type=chat_file.mime_type,
            size=chat_file.size,
            file_type=chat_file.file_type,
            created_at=chat_file.created_at,
            user_id=chat_file.user_id,
            chunk_count=chunk_count,
        )
        for chat_file, chunk_count in items
    ]


@router.post("/upload", response_model=FileUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_file(
    file_upload_svc: FileUploadSvc,
    current_user: CurrentUser,
    kb_svc: KBSvc,
    file: UploadFile = File(...),
    knowledge_base_id: UUID | None = Form(None),
) -> Any:
    """Upload a file, into the chosen knowledge base or the user's default one."""
    data = await file.read()
    chat_file = await file_upload_svc.upload(
        user_id=current_user.id,
        file_data=data,
        filename=file.filename or "unknown",
        content_type=file.content_type,
    )
    # The file row is created first and then re-pointed: ``resolve_target`` both
    # validates an explicit id and lazily creates the default base, so a brand-new
    # user's first upload still lands somewhere the retriever can find it.
    target = await kb_svc.resolve_target(current_user.id, knowledge_base_id)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Knowledge base not found"
        )
    await kb_svc.move_files(current_user.id, target.id, [chat_file.id])

    return FileUploadResponse(
        id=chat_file.id,
        filename=chat_file.filename,
        mime_type=chat_file.mime_type,
        size=chat_file.size,
        file_type=chat_file.file_type,
    )


@router.delete("/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_file(
    file_id: UUID,
    file_upload_svc: FileUploadSvc,
    current_user: CurrentUser,
) -> Response:
    """Delete one of the current user's files, its chunks, and its stored bytes."""
    try:
        await file_upload_svc.delete_user_file(file_id, current_user.id)
    except NotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="File not found"
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{file_id}", response_model=None)
async def download_file(
    file_id: UUID,
    file_upload_svc: FileUploadSvc,
    current_user: CurrentUser,
    disposition: str = "inline",
) -> Any:
    """Serve a file. Only the owner can access their files.

    By default the response is ``Content-Disposition: inline`` so PDFs, images
    and audio/video render directly inside an ``<iframe>`` / media tag (used
    by the chat file-preview panel). Pass ``?disposition=attachment`` to force
    the browser's download dialog (used by the explicit "Download" button).
    """
    try:
        chat_file = await file_upload_svc.get_user_file(file_id, current_user.id)
    except NotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="File not found"
        ) from None

    file_path = file_upload_svc.get_file_path(chat_file.storage_path)
    if not file_path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found on disk")

    mode = "attachment" if disposition == "attachment" else "inline"
    safe_name = chat_file.filename.replace('"', "")
    headers = {
        "Content-Disposition": f'{mode}; filename="{safe_name}"',
        "X-Frame-Options": "SAMEORIGIN",
        "Content-Security-Policy": "frame-ancestors 'self'",
    }
    return FileResponse(path=file_path, media_type=chat_file.mime_type, headers=headers)


@router.get("/{file_id}/info", response_model=FileInfo)
async def get_file_info(
    file_id: UUID,
    file_upload_svc: FileUploadSvc,
    current_user: CurrentUser,
) -> Any:
    """Get file metadata. Only the owner can access."""
    try:
        chat_file = await file_upload_svc.get_user_file(file_id, current_user.id)
    except NotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="File not found"
        ) from None

    return FileInfo(
        id=chat_file.id,
        filename=chat_file.filename,
        mime_type=chat_file.mime_type,
        size=chat_file.size,
        file_type=chat_file.file_type,
        created_at=chat_file.created_at,
        user_id=chat_file.user_id,
    )
