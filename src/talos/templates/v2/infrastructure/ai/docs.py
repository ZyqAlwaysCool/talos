"""公共文档处理工具：远端 URL 限流下载、保真 Word 与 Excel 解析（均下沉线程池）。"""

from __future__ import annotations

import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse

import httpx
from docx import Document as DocxDocument
from docx.document import Document as DocxDocumentObject
from docx.opc.exceptions import OpcError
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from loguru import logger

from domain.errors import FILE_ERROR_TOO_LARGE, BusinessError, NonRetryableError
from infrastructure.concurrency import run_blocking

_DOWNLOAD_CHUNK_SIZE = 64 * 1024
_HEADING_STYLE_RE = re.compile(r"^Heading\s+(\d+)$", re.IGNORECASE)


def _extract_extension_from_url(url: str) -> str:
    """从 URL 路径或 filename 查询参数中提取小写文件扩展名。"""
    parsed = urlparse(url)
    ext = os.path.splitext(parsed.path)[1].lower()
    if ext:
        return ext
    filename_values = parse_qs(parsed.query).get("filename") or []
    return os.path.splitext(filename_values[0])[1].lower() if filename_values else ""


def validate_file_url(
    url: str,
    allowed_extensions: tuple[str, ...],
    error_code: int,
) -> str:
    """校验远端文件 URL 协议与扩展名，返回合法的小写扩展名。"""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise BusinessError(error_code)
    ext = _extract_extension_from_url(url)
    if ext not in allowed_extensions:
        raise BusinessError(error_code)
    return ext


async def download_file(
    http_client: httpx.AsyncClient,
    url: str,
    dest_path: Path,
    *,
    max_bytes: int,
    timeout_seconds: float = 120.0,
) -> Path:
    """流式限流下载远端文件到目标路径，超出上限立即中止。"""
    started = time.perf_counter()
    chunks: list[bytes] = []
    total = 0
    async with http_client.stream(
        "GET", url, timeout=timeout_seconds, follow_redirects=True
    ) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes(_DOWNLOAD_CHUNK_SIZE):
            total += len(chunk)
            # max_bytes <= 0 表示不限制下载大小
            if max_bytes > 0 and total > max_bytes:
                raise BusinessError(FILE_ERROR_TOO_LARGE)
            chunks.append(chunk)

    data = b"".join(chunks)

    def _write_sync() -> Path:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(data)
        return dest_path

    saved = await run_blocking(_write_sync)
    parsed = urlparse(url)
    logger.info(
        "file_download_completed host={} path={} bytes={} duration_ms={}",
        parsed.netloc,
        parsed.path,
        total,
        int((time.perf_counter() - started) * 1000),
    )
    return saved


def _extract_docx_table_row(row: Any, table: Table) -> list[str]:
    """基于底层 w:tc 节点提取单行单元格，避免横向合并单元格重复输出与纵合重复。"""
    cells: list[str] = []
    for tc in row._tr.findall(qn("w:tc")):
        tc_pr = tc.find(qn("w:tcPr"))
        v_merge = tc_pr.find(qn("w:vMerge")) if tc_pr is not None else None
        if v_merge is not None and v_merge.get(qn("w:val")) != "restart":
            continue
        text = " ".join(_Cell(tc, table).text.splitlines()).strip().replace("|", "｜")
        cells.append(text)
    return cells


def _format_docx_table(table: Table) -> str:
    """将 Word 表格格式化为结构清晰且无重复合并单元格的管道分隔行文本。"""
    rows_text: list[str] = []
    for row in table.rows:
        cells = _extract_docx_table_row(row, table)
        if any(cells):
            rows_text.append(" | ".join(cells))
    return "\n".join(rows_text)


def _format_docx_paragraph(para: Paragraph) -> str:
    """提取段落文本并保留 Word Heading 样式层级为 Markdown 标题前缀。"""
    text = para.text.strip()
    if not text:
        return ""
    style_name = (para.style.name or "") if para.style else ""
    match = _HEADING_STYLE_RE.match(style_name)
    if match:
        level = min(int(match.group(1)), 4)
        return f"{'#' * level} {text}"
    return text


def open_docx_document(file_path: str | Path) -> DocxDocumentObject:
    """打开并校验 .docx 文档，将确定性格式错误或非标准文件转为不可重试异常。"""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"docx file not found: {path}")
    try:
        return DocxDocument(str(path))
    except (OpcError, zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise NonRetryableError(
            "文件不是有效的 .docx 文档（可能为旧版 .doc 改名、加密文档、Strict OOXML 或文件损坏），"
            f"请使用 Word 重新另存为标准 .docx 后重试：{exc}"
        ) from exc


def _extract_docx_sync(file_path: Path) -> str:
    """按文档原始顺序同步提取保留标题层级与清洗后表格的保真文本。"""
    doc = open_docx_document(file_path)
    parts: list[str] = []
    for child in doc.element.body:
        if isinstance(child, CT_P):
            text = _format_docx_paragraph(Paragraph(child, doc))
            if text:
                parts.append(text)
        elif isinstance(child, CT_Tbl):
            table_text = _format_docx_table(Table(child, doc))
            if table_text:
                parts.append(table_text)
    return "\n".join(parts)


async def extract_docx_text(file_path: str | Path) -> str:
    """异步提取 .docx 文档顺序保真文本（阻塞解析下沉线程池）。"""
    return await run_blocking(_extract_docx_sync, Path(file_path))


def _trim_trailing_empty(cells: list[str]) -> list[str]:
    """裁掉单行末尾多余空单元格，压缩宽表噪声。"""
    end = len(cells)
    while end > 0 and not cells[end - 1]:
        end -= 1
    return cells[:end]


def _format_xlsx_cell(cell: Any) -> str:
    """格式化 openpyxl 单元格值，避免整数带多余 .0 并保持日期可读。"""
    if cell is None:
        return ""
    if isinstance(cell, float) and cell.is_integer():
        return str(int(cell))
    return str(cell).strip()


def _read_xlsx_sync(file_path: Path) -> dict[str, list[list[str]]]:
    """使用 openpyxl 只读模式解析 .xlsx 全部工作表并清洗空行列。"""
    import openpyxl

    workbook = openpyxl.load_workbook(str(file_path), read_only=True, data_only=True)
    try:
        sheets: dict[str, list[list[str]]] = {}
        for name in workbook.sheetnames:
            sheet = workbook[name]
            rows: list[list[str]] = []
            for row in sheet.iter_rows(values_only=True):
                cells = _trim_trailing_empty([_format_xlsx_cell(cell) for cell in row])
                if any(cells):
                    rows.append(cells)
            sheets[name] = rows
        return sheets
    finally:
        workbook.close()


def _format_xls_cell(sheet: Any, row_idx: int, col_idx: int, datemode: Literal[0, 1]) -> str:
    """格式化 xlrd 单元格：还原日期序列与整数数值，防止出现 2026.0 或 46055.0。"""
    import xlrd

    ctype = sheet.cell_type(row_idx, col_idx)
    if ctype == xlrd.XL_CELL_EMPTY:
        return ""
    val = sheet.cell_value(row_idx, col_idx)
    if ctype == xlrd.XL_CELL_DATE:
        dt = xlrd.xldate_as_datetime(val, datemode)
        return dt.strftime("%Y-%m-%d")
    if ctype == xlrd.XL_CELL_NUMBER and isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _read_xls_sync(file_path: Path) -> dict[str, list[list[str]]]:
    """使用 xlrd 解析旧格式 .xls 全部工作表并规范化日期/整数与空行列。"""
    import xlrd

    workbook = xlrd.open_workbook(str(file_path))
    datemode: Literal[0, 1] = 1 if workbook.datemode == 1 else 0
    sheets: dict[str, list[list[str]]] = {}
    for sheet in workbook.sheets():
        rows: list[list[str]] = []
        for row_idx in range(sheet.nrows):
            cells = _trim_trailing_empty(
                [
                    _format_xls_cell(sheet, row_idx, col_idx, datemode)
                    for col_idx in range(sheet.ncols)
                ]
            )
            if any(cells):
                rows.append(cells)
        sheets[sheet.name] = rows
    return sheets


async def read_excel_sheets(file_path: str | Path) -> dict[str, list[list[str]]]:
    """异步解析 .xlsx / .xls 工作簿为 {sheet_name: [[cell, ...], ...]}。"""
    path = Path(file_path)
    ext = path.suffix.lower()
    if ext == ".xlsx":
        return await run_blocking(_read_xlsx_sync, path)
    if ext == ".xls":
        return await run_blocking(_read_xls_sync, path)
    raise ValueError(f"Unsupported excel extension: {ext}")


def format_excel_sheets_text(
    sheets: dict[str, list[list[str]]], *, max_chars: int = 24_000
) -> str:
    """将工作表二维数组格式化为可读文本，超出字符预算时按行截断并标注说明。"""
    blocks: list[str] = []
    for name, rows in sheets.items():
        if not rows:
            continue
        lines = [f"## Sheet: {name}"]
        lines.extend(" | ".join(row) for row in rows)
        blocks.append("\n".join(lines))
    merged = "\n\n".join(blocks)
    if max_chars > 0 and len(merged) > max_chars:
        return f"{merged[:max_chars].rstrip()}\n\n[表格内容过长，已按上限截断]"
    return merged
