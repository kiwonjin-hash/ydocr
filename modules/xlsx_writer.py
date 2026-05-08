"""
Excel writer.
- Sheet 1 "진행보고": 처리 요약 (10건마다 갱신)
- Sheet 2 "배송현황": 상세 레코드 append
- 중복 ★★ = 빨강, ★ = 주황
- Thread-safe
"""
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

import openpyxl
from openpyxl.styles import PatternFill, Font, Alignment
from openpyxl.utils import get_column_letter

from config import XLSX_PATH, XLSX_BATCH_SIZE
from modules.logger import get_logger

log = get_logger(__name__)

_lock = threading.Lock()

# ── Colors ─────────────────────────────────────────────────────────────────────
_RED_FILL    = PatternFill("solid", fgColor="FFCCCC")
_ORANGE_FILL = PatternFill("solid", fgColor="FFE0B2")
_HEADER_FILL = PatternFill("solid", fgColor="2B5CE6")
_BOLD_WHITE  = Font(bold=True, color="FFFFFF")

# ── Headers ────────────────────────────────────────────────────────────────────
_HEADERS = [
    "처리일시", "파일명", "폴더",
    "이름", "운송장번호", "주문번호", "상품명", "수량", "주소", "우편번호",
    "OCR신뢰도", "OCR엔진",
    "검증상태", "검증이유",
    "중복여부", "중복등급", "중복설명",
    "Claude판단", "Claude노트",
    "MD5",
]

# ── Pending buffer for batch writes ───────────────────────────────────────────
_pending: list[dict] = []


def _ensure_workbook() -> openpyxl.Workbook:
    if XLSX_PATH.exists():
        return openpyxl.load_workbook(XLSX_PATH)

    wb = openpyxl.Workbook()

    # Sheet 1: 진행보고
    ws_progress = wb.active
    ws_progress.title = "진행보고"
    _init_progress_sheet(ws_progress)

    # Sheet 2: 배송현황
    ws_data = wb.create_sheet("배송현황")
    ws_data.append(_HEADERS)
    for i, cell in enumerate(ws_data[1], 1):
        cell.fill = _HEADER_FILL
        cell.font = _BOLD_WHITE
        cell.alignment = Alignment(horizontal="center")
        ws_data.column_dimensions[get_column_letter(i)].width = 15

    _atomic_save(wb)
    return wb


def _init_progress_sheet(ws) -> None:
    ws["A1"] = "여의도 금거래소 배송 OCR 처리 현황"
    ws["A1"].font = Font(bold=True, size=14)
    ws.merge_cells("A1:D1")

    labels = [
        ("A3", "총 이미지"),   ("B3", "처리완료"),
        ("A4", "정상"),        ("B4", "review_queue"),
        ("A5", "중복★★"),     ("B5", "중복★"),
        ("A6", "실패"),        ("B6", "마지막 갱신"),
    ]
    for addr, text in labels:
        ws[addr] = text
        ws[addr].font = Font(bold=True)

    # Value cells (updated by update_progress_sheet)
    for addr in ["C3", "D3", "C4", "D4", "C5", "D5", "C6", "D6"]:
        ws[addr] = 0


def update_progress_sheet(wb: openpyxl.Workbook, stats: dict) -> None:
    ws = wb["진행보고"]
    ws["C3"] = stats.get("total", 0)
    ws["D3"] = stats.get("done", 0)
    ws["C4"] = stats.get("ok", 0)
    ws["D4"] = stats.get("review_queue", 0)
    ws["C5"] = stats.get("star2", 0)
    ws["D5"] = stats.get("star1", 0)
    ws["C6"] = stats.get("failed", 0)
    ws["D6"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ── Public API ─────────────────────────────────────────────────────────────────

def buffer_record(row_dict: dict) -> None:
    """Add a record to the pending buffer. Flushes every XLSX_BATCH_SIZE records."""
    with _lock:
        _pending.append(row_dict)
        if len(_pending) >= XLSX_BATCH_SIZE:
            _flush_locked()


def flush_all(stats: Optional[dict] = None) -> None:
    """Force-flush remaining buffered records. Call at end of batch."""
    with _lock:
        if _pending:
            _flush_locked()
        if stats:
            _update_progress_locked(stats)


def _atomic_save(wb: openpyxl.Workbook) -> None:
    """임시 파일에 저장 후 원자적으로 교체 — 중간 실패 시 파일 손상 방지."""
    tmp = Path(tempfile.mktemp(dir=XLSX_PATH.parent, suffix=".tmp.xlsx"))
    try:
        wb.save(tmp)
        os.replace(tmp, XLSX_PATH)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _flush_locked() -> None:
    wb = _ensure_workbook()
    ws = wb["배송현황"]

    for row_dict in _pending:
        row = [
            row_dict.get("ts", ""),
            row_dict.get("filename", ""),
            row_dict.get("folder", ""),
            row_dict.get("name", ""),
            row_dict.get("tracking", ""),
            row_dict.get("order_number", ""),
            row_dict.get("product", ""),
            row_dict.get("quantity", ""),
            row_dict.get("address", ""),
            row_dict.get("zip_code", ""),
            row_dict.get("ocr_confidence", 0.0),
            row_dict.get("ocr_engine", ""),
            row_dict.get("validation_status", ""),
            row_dict.get("validation_reasons", ""),
            "Y" if row_dict.get("is_duplicate") else "N",
            row_dict.get("star", ""),
            row_dict.get("dedup_desc", ""),
            "Y" if row_dict.get("claude_applied") else "N",
            row_dict.get("claude_note", ""),
            row_dict.get("md5", ""),
        ]
        ws.append(row)
        last = ws.max_row
        if row_dict.get("star") == "★★":
            for cell in ws[last]:
                cell.fill = _RED_FILL
        elif row_dict.get("star") == "★":
            for cell in ws[last]:
                cell.fill = _ORANGE_FILL

    _pending.clear()
    _atomic_save(wb)
    log.debug("XLSX flush 완료", rows=ws.max_row - 1)


def _update_progress_locked(stats: dict) -> None:
    wb = _ensure_workbook()
    update_progress_sheet(wb, stats)
    _atomic_save(wb)


def build_row_dict(record, dedup, claude_note="", claude_applied=False) -> dict:
    """Helper to build the row dict from pipeline objects."""
    image_path = Path(record.image_path)
    return {
        "ts":                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "filename":          image_path.name,
        "folder":            image_path.parent.name,
        "name":              record.name or "",
        "tracking":          record.tracking or "",
        "order_number":      record.order_number or "",
        "product":           record.product or "",
        "quantity":          record.quantity if hasattr(record, "quantity") else "",
        "address":           record.address or "",
        "zip_code":          record.zip_code or "",
        "ocr_confidence":    round(record.ocr_confidence, 3),
        "ocr_engine":        record.ocr_engine,
        "validation_status": record.validation_status,
        "validation_reasons": ", ".join(record.validation_reasons),
        "is_duplicate":      dedup.is_duplicate,
        "star":              dedup.star or "",
        "dedup_desc":        dedup.description,
        "claude_applied":    claude_applied,
        "claude_note":       claude_note,
        "md5":               record.md5,
    }
