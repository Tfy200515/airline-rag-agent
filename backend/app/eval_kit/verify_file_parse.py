"""PDF / DOCX 解析验收：容器内跑的专项检查，连真库不必要、只需要真文件。

跑法（容器内）：
    docker compose -f docker-compose.dev.yml exec app \\
        python /app/app/eval_kit/verify_file_parse.py

为什么单独写脚本而不只留单测：单测跑的是 `pytest`，而这里要回答的是另一个问题——
**当前这个镜像里解析库到底在不在**。依赖缺失时单测会 skip（importorskip），脚本不会：
库不在就直接 FAIL，把"代码在、库没装、上传零零分块"这种假完成顶出来。

检查项：
  1. pymupdf / python-docx 能否 import，版本号；
  2. 带文字层的 PDF 能取回每一页的文本；
  3. 没有文字层的 PDF（扫描件形状）解析为 None，且 upload() 明确拒绝；
  4. DOCX 的段落和表格单元格都要取回（旧实现只读 paragraphs）。
"""

from __future__ import annotations

import io
import sys
from typing import Any, cast
from uuid import uuid4

FAILED: list[str] = []


def ok(label: str, detail: str) -> None:
    print(f"  PASS  {label:<34} {detail}")


def bad(label: str, detail: str) -> None:
    FAILED.append(label)
    print(f"  FAIL  {label:<34} {detail}")


def check_imports() -> None:
    try:
        import pymupdf

        ok("import pymupdf", getattr(pymupdf, "__version__", "?"))
    except Exception as exc:
        bad("import pymupdf", repr(exc))
    try:
        import docx

        ok("import python-docx", getattr(docx, "__version__", "?"))
    except Exception as exc:
        bad("import python-docx", repr(exc))


def make_pdf(lines: list[str]) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    for line in lines:
        page = doc.new_page()
        if line:
            page.insert_text((72, 72), line, fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def make_docx(paragraphs: list[str], rows: list[list[str]] | None) -> bytes:
    import docx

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


def main() -> int:
    print("== 依赖 ==")
    check_imports()

    from app.core.exceptions import BadRequestError
    from app.services.file_upload import FileUploadService

    svc = FileUploadService(cast(Any, None))

    print("== PDF 文本层 ==")
    pdf = make_pdf(["MU5121 ECONOMY ALLOWANCE 20KG", "OVERWEIGHT 1.5 PERCENT OF FARE"])
    parsed = asyncio_run(svc.parse_content(pdf, "pdf", "application/pdf"))
    if parsed and "MU5121 ECONOMY ALLOWANCE 20KG" in parsed:
        ok("两页文本都取回", f"{len(parsed)} 字符")
    else:
        bad("两页文本都取回", f"取回 {0 if not parsed else len(parsed)} 字符")

    print("== PDF 无文字层（扫描件形状）==")
    blank = make_pdf(["", ""])
    parsed_blank = asyncio_run(svc.parse_content(blank, "pdf", "application/pdf"))
    if parsed_blank is None:
        ok("解析结果为 None", "没有文字层就不编内容")
    else:
        bad("解析结果为 None", f"居然返回了 {len(parsed_blank)} 字符")

    try:
        asyncio_run(
            svc.upload(
                user_id=uuid4(),
                file_data=blank,
                filename="scanned.pdf",
                content_type="application/pdf",
            )
        )
    except BadRequestError as exc:
        ok("upload 明确拒绝", str(exc)[:60])
    except Exception as exc:
        bad("upload 明确拒绝", f"抛了别的异常 {exc!r}")
    else:
        bad("upload 明确拒绝", "居然通过了——会留下零分块的文件")

    print("== DOCX 段落 + 表格 ==")
    docx_bytes = make_docx(
        ["MU5121 行李规则"],
        [["舱位", "免费托运"], ["经济舱", "20 公斤"], ["公务舱", "30 公斤"]],
    )
    parsed_docx = asyncio_run(svc.parse_content(docx_bytes, "docx", ""))
    text = parsed_docx or ""
    if "MU5121 行李规则" in text:
        ok("段落取回", f"{len(text)} 字符")
    else:
        bad("段落取回", "段落丢了")
    if "经济舱 | 20 公斤" in text:
        ok("表格单元格取回", "含 `经济舱 | 20 公斤`")
    else:
        bad("表格单元格取回", "表格丢了（旧实现只读 paragraphs）")

    print()
    if FAILED:
        print(f"结论: FAIL —— {len(FAILED)} 项未通过: {FAILED}")
        return 1
    print("结论: PASS —— PDF 文本层、扫描件拒绝、DOCX 表格三条都成立")
    return 0


def asyncio_run(coro: Any) -> Any:
    import asyncio

    return asyncio.run(coro)


if __name__ == "__main__":
    sys.exit(main())
