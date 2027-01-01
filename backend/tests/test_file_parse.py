"""PDF / DOCX 解析：真文件、真解析器，不 mock。

这组用例存在的原因很具体：解析代码早就写好，但 `pymupdf` / `python-docx` 只是
`try/except` 里的可选 import、从未写进依赖，镜像又是 `uv sync --frozen --no-dev`，
所以容器里 import 失败、每份 PDF/DOCX 都解析成 `None`，接口照样 200、文件一个分块
都没有。单测若把解析函数 mock 掉，永远发现不了这件事——所以这里生成真实文件喂进去。

PDF 夹具可以用 ASCII 标记：PyMuPDF 自带字体没有 CJK 字形，往合成 PDF 里写中文会
取回乱码，那是字体问题不是解析问题，不该混进来。
"""

from __future__ import annotations

import io
from typing import Any, cast
from uuid import uuid4

import pytest

from app.core.exceptions import BadRequestError
from app.services.file_upload import FileUploadService

pytestmark = pytest.mark.anyio


def make_pdf(lines: list[str]) -> bytes:
    """一页一行 ASCII 文本；lines 为空时生成没有文字层的空白 PDF。"""
    pymupdf = pytest.importorskip("pymupdf")
    doc = pymupdf.open()
    for line in lines:
        page = doc.new_page()
        if line:
            page.insert_text((72, 72), line, fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def make_docx(paragraphs: list[str], rows: list[list[str]] | None = None) -> bytes:
    docx = pytest.importorskip("docx")
    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    if rows:
        table = document.add_table(rows=len(rows), cols=len(rows[0]))
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                table.cell(r, c).text = cell
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def service() -> FileUploadService:
    """解析用例不碰数据库，db 位置留空。"""
    return FileUploadService(cast(Any, None))


async def test_pdf_text_extracted_from_every_page() -> None:
    data = make_pdf(["MU5121 ECONOMY ALLOWANCE 20KG", "OVERWEIGHT 1.5 PERCENT OF FARE"])
    parsed = await service().parse_content(data, "pdf", "application/pdf")

    assert parsed is not None, "PDF 文本层没有被提取出来"
    assert "MU5121 ECONOMY ALLOWANCE 20KG" in parsed
    assert "OVERWEIGHT 1.5 PERCENT OF FARE" in parsed


async def test_pdf_without_text_layer_returns_none() -> None:
    """扫描件的形状：有页面、没有文字层。"""
    data = make_pdf(["", ""])
    assert await service().parse_content(data, "pdf", "application/pdf") is None


async def test_docx_keeps_paragraphs_and_table_cells() -> None:
    data = make_docx(
        ["MU5121 行李规则"],
        [["舱位", "免费托运"], ["经济舱", "20 公斤"], ["公务舱", "30 公斤"]],
    )
    parsed = await service().parse_content(data, "docx", "")

    assert parsed is not None, "DOCX 文本没有被提取出来"
    assert "MU5121 行李规则" in parsed, "段落丢了"
    assert "经济舱 | 20 公斤" in parsed, "表格单元格丢了（旧实现只读 paragraphs）"
    assert "公务舱 | 30 公斤" in parsed


async def test_upload_rejects_pdf_that_yields_no_text() -> None:
    """解析为空必须报错，不能"上传成功、零分块"。"""
    with pytest.raises(BadRequestError):
        await service().upload(
            user_id=uuid4(),
            file_data=make_pdf([""]),
            filename="scanned.pdf",
            content_type="application/pdf",
        )


async def test_upload_rejects_docx_that_yields_no_text() -> None:
    with pytest.raises(BadRequestError):
        await service().upload(
            user_id=uuid4(),
            file_data=make_docx([]),
            filename="empty.docx",
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
