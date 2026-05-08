"""
Prefect 기반 처리 파이프라인.
각 단계는 @task로 분리 → 실패 시 해당 단계부터 재시도.
SQLite status로 resume 가능.

Claude 판단: API 직접 호출 없음.
애매한 케이스 → review_queue/{md5}.json 저장 → Claude Code 세션에서 검토.
"""
import json
import shutil
from pathlib import Path
from typing import Optional

from prefect import flow, task

from config import Status, SUSPICIOUS_DIR, XLSX_BATCH_SIZE, FAILED_DIR
import modules.db as db
from modules.logger import get_logger
from modules.thumbnail import make_thumbnail
from modules.ocr_engine import run_ocr
from modules.extractor import extract, save_parsed
from modules.dedup import check_duplicate, _load_db as _load_hash_db
from modules.claude_judge import queue_for_review, load_review_result
from modules.xlsx_writer import buffer_record, flush_all, build_row_dict

log = get_logger(__name__)

SUPPORTED_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif", ".webp"}


# ── Task: thumbnail ────────────────────────────────────────────────────────────

@task(name="thumbnail", retries=2, retry_delay_seconds=3)
def task_thumbnail(image_path: Path) -> tuple[Path, str]:
    thumb, md5 = make_thumbnail(image_path)
    db.update(md5, status=Status.THUMBNAIL_DONE, thumbnail_path=str(thumb))
    return thumb, md5


# ── Task: OCR ──────────────────────────────────────────────────────────────────

@task(name="ocr", retries=3, retry_delay_seconds=5)
def task_ocr(thumb_path: Path, md5: str) -> dict:
    result = run_ocr(thumb_path, md5)
    db.update(
        md5,
        status=Status.OCR_DONE,
        ocr_raw_text=result.full_text,
        ocr_bbox_json=json.dumps([l["bbox"] for l in result.lines]),
        ocr_confidence=result.avg_confidence,
        ocr_engine=result.engine,
    )
    return {
        "full_text": result.full_text,
        "avg_confidence": result.avg_confidence,
        "engine": result.engine,
    }


# ── Task: extract ──────────────────────────────────────────────────────────────

@task(name="extract", retries=2, retry_delay_seconds=2)
def task_extract(md5: str, image_path: str, ocr: dict) -> dict:
    record = extract(
        md5=md5,
        image_path=image_path,
        full_text=ocr["full_text"],
        ocr_confidence=ocr["avg_confidence"],
        ocr_engine=ocr["engine"],
    )
    db.update(
        md5,
        status=Status.PARSED_DONE,
        parsed_name=record.name,
        parsed_tracking=record.tracking,
        parsed_order=record.order_number,
        parsed_product=record.product,
        parsed_address=record.address,
        parsed_zip=record.zip_code,
        validation_status=record.validation_status,
        validation_reasons=json.dumps(record.validation_reasons, ensure_ascii=False),
    )
    return {
        "name": record.name,
        "tracking": record.tracking,
        "order_number": record.order_number,
        "product": record.product,
        "address": record.address,
        "zip_code": record.zip_code,
        "needs_claude": record.needs_claude,
        "claude_reason": record.claude_reason,
        "validation_status": record.validation_status,
        "validation_reasons": record.validation_reasons,
    }


# ── Task: dedup ────────────────────────────────────────────────────────────────

@task(name="dedup", retries=2, retry_delay_seconds=2)
def task_dedup(md5: str, thumb_path: Path, extract_result: dict, image_path: str) -> dict:
    from modules.extractor import ParsedRecord
    record = ParsedRecord(
        md5=md5,
        image_path=image_path,
        name=extract_result.get("name"),
        tracking=extract_result.get("tracking"),
        order_number=extract_result.get("order_number"),
        product=extract_result.get("product"),
        address=extract_result.get("address"),
        zip_code=extract_result.get("zip_code"),
    )
    dedup = check_duplicate(record, thumb_path)
    db.update(
        md5,
        status=Status.VALIDATED,
        duplicate_rule=dedup.rule or "",
        duplicate_star=dedup.star or "",
        duplicate_matched=dedup.matched_md5 or "",
        duplicate_desc=dedup.description,
        image_hash=_get_phash(thumb_path),
    )
    return {
        "is_duplicate": dedup.is_duplicate,
        "rule": dedup.rule,
        "star": dedup.star,
        "description": dedup.description,
        "matched_md5": dedup.matched_md5,
        "needs_claude": dedup.needs_claude,
        "claude_reason": dedup.claude_reason,
    }


def _get_phash(thumb_path: Path) -> str:
    try:
        import imagehash
        from PIL import Image
        with Image.open(thumb_path) as img:
            return str(imagehash.phash(img))
    except Exception:
        return ""


# ── Task: queue for Claude Code review ────────────────────────────────────────

@task(name="queue_review", retries=1)
def task_queue_review(
    md5: str,
    image_path: str,
    extract_result: dict,
    dedup_result: dict,
    ocr_text: str,
) -> dict:
    """
    애매한 케이스를 review_queue/{md5}.json으로 저장.
    실제 판단은 Claude Code 세션에서 `python run.py review` 후 수행.
    이미 결과 파일({md5}_result.json)이 있으면 적용.
    """
    # 이미 Claude Code가 판단한 결과가 있으면 바로 적용
    existing = load_review_result(md5)
    if existing:
        log.info("review 결과 적용", md5=md5[:8], vision=existing.get("vision_applied", False))
        return {
            "applied": True,
            "note": existing.get("note", ""),
            "corrected_fields": existing.get("fields", {}),
            "quantity": existing.get("quantity", ""),
            "tube_count": existing.get("tube_count", ""),
            "coins_per_tube": existing.get("coins_per_tube", ""),
            "dedup_override": existing.get("is_real_duplicate"),
            "vision_applied": existing.get("vision_applied", False),
        }

    # 없으면 큐에 저장하고 패스
    task_type = "duplicate_check" if dedup_result.get("needs_claude") else "field_correction"
    matched = {}
    if task_type == "duplicate_check":
        hash_db = _load_hash_db()
        matched = hash_db.get(dedup_result.get("matched_md5", ""), {})

    queue_for_review(
        md5=md5,
        image_path=image_path,
        task=task_type,
        ocr_text=ocr_text,
        extracted={k: extract_result.get(k) for k in
                   ("name", "tracking", "order_number", "product", "address", "zip_code")},
        reason=extract_result.get("claude_reason", "") or dedup_result.get("claude_reason", ""),
        matched_record=matched or None,
    )
    db.update(md5, validation_status="review_queue")
    return {"applied": False, "note": "review_queue 대기", "corrected_fields": {}}


# ── Task: write xlsx ───────────────────────────────────────────────────────────

@task(name="xlsx_write", retries=3, retry_delay_seconds=5)
def task_xlsx(md5: str, image_path: str, extract_result: dict,
              dedup_result: dict, review_result: dict, ocr: dict) -> None:
    from modules.extractor import ParsedRecord
    from modules.dedup import DedupResult

    record = ParsedRecord(
        md5=md5,
        image_path=image_path,
        name=extract_result.get("name"),
        tracking=extract_result.get("tracking"),
        order_number=extract_result.get("order_number"),
        product=extract_result.get("product"),
        address=extract_result.get("address"),
        zip_code=extract_result.get("zip_code"),
        ocr_confidence=ocr.get("avg_confidence", 0.0),
        ocr_engine=ocr.get("engine", ""),
        validation_status=extract_result.get("validation_status", "ok"),
        validation_reasons=extract_result.get("validation_reasons", []),
    )
    for k, v in (review_result.get("corrected_fields") or {}).items():
        if v:
            setattr(record, k, v)

    dedup = DedupResult(
        is_duplicate=dedup_result.get("is_duplicate", False),
        rule=dedup_result.get("rule"),
        star=dedup_result.get("star"),
        description=dedup_result.get("description", ""),
        matched_md5=dedup_result.get("matched_md5"),
    )

    # 비전 판단 수량 정보 노트에 포함
    note = review_result.get("note", "")
    if review_result.get("tube_count"):
        note += f" | 튜브{review_result['tube_count']}개×{review_result.get('coins_per_tube','')}={review_result.get('quantity','')}개"

    row = build_row_dict(
        record, dedup,
        claude_note=note,
        claude_applied=review_result.get("applied", False),
    )
    # 수량 직접 추가
    row["quantity"] = review_result.get("quantity", "")
    buffer_record(row)
    db.update(md5, xlsx_written=1, status=Status.XLSX_WRITTEN)


# ── Task: copy suspicious ──────────────────────────────────────────────────────

@task(name="copy_suspicious", retries=2, retry_delay_seconds=3)
def task_copy_suspicious(md5: str, image_path: str, dedup_result: dict) -> Optional[str]:
    star = dedup_result.get("star")
    if not (dedup_result.get("is_duplicate") and star):
        db.set_status(md5, Status.DONE)
        return None

    dest_dir = SUSPICIOUS_DIR / star / Path(image_path).parent.name
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / Path(image_path).name

    if not dest.exists():
        shutil.copy2(image_path, dest)
        log.info("의심건 복사", src=Path(image_path).name, dest=str(dest))

    db.update(md5, status=Status.DONE, copied_path=str(dest))
    return str(dest)


# ── Single image flow ──────────────────────────────────────────────────────────

@flow(name="process_image", log_prints=True)
def process_image_flow(image_path: Path) -> dict:
    if image_path.suffix.lower() not in SUPPORTED_EXT:
        return {"status": "skipped"}

    from modules.thumbnail import md5_of_file
    md5 = md5_of_file(image_path)

    if db.get_status(md5) == Status.DONE:
        return {"status": "cached", "md5": md5}

    db.upsert_job(md5, str(image_path))

    try:
        thumb_path, md5 = task_thumbnail(image_path)
        ocr          = task_ocr(thumb_path, md5)
        extract_result = task_extract(md5, str(image_path), ocr)
        dedup_result   = task_dedup(md5, thumb_path, extract_result, str(image_path))

        needs_review = extract_result.get("needs_claude") or dedup_result.get("needs_claude")
        if needs_review:
            review_result = task_queue_review(
                md5, str(image_path), extract_result, dedup_result, ocr["full_text"]
            )
        else:
            review_result = {"applied": False, "note": "", "corrected_fields": {}}

        task_xlsx(md5, str(image_path), extract_result, dedup_result, review_result, ocr)
        task_copy_suspicious(md5, str(image_path), dedup_result)

        return {
            "status": "ok",
            "md5": md5,
            "star": dedup_result.get("star"),
            "review_queued": needs_review and not review_result.get("applied"),
        }

    except Exception as e:
        db.set_status(md5, Status.FAILED, str(e))
        log.error("파이프라인 실패", file=image_path.name, error=str(e))
        _copy_to_failed(image_path)
        raise


def _copy_to_failed(image_path: Path) -> None:
    dest = FAILED_DIR / image_path.name
    if not dest.exists():
        try:
            shutil.copy2(image_path, dest)
        except Exception:
            pass


# ── Batch flow ─────────────────────────────────────────────────────────────────

@flow(name="batch_process", log_prints=True)
def batch_flow(input_dir: Path, limit: int = 0) -> dict:
    db.init_db()
    all_images = sorted(
        p for p in input_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXT
    )

    # Filter out already-done images so --limit N means "process N NEW images"
    done_paths = db.get_done_paths()
    images = [p for p in all_images if str(p) not in done_paths]
    total_all = len(all_images)
    already_done = len(done_paths)

    if limit:
        images = images[:limit]
    log.info(
        f"배치 시작: {len(images)}개 처리 예정"
        f" (전체 {total_all}개 중 {already_done}개 완료, 미처리 {len(all_images) - already_done}개)"
        + (f" → 이번 청크 {limit}개 제한" if limit else "")
    )

    stats = {"total": len(images), "ok": 0, "error": 0, "cached": 0, "review_queued": 0}

    for i, img in enumerate(images, 1):
        try:
            result = process_image_flow(img)
            key = result.get("status", "ok")
            stats[key if key in stats else "ok"] += 1
            if result.get("review_queued"):
                stats["review_queued"] += 1
        except Exception:
            stats["error"] += 1

        if i % XLSX_BATCH_SIZE == 0:
            _flush_progress(len(images))

    _flush_progress(len(images))
    log.info(f"배치 완료: {stats}")
    return stats


def _flush_progress(total: int) -> None:
    db_stats = db.stats()
    flush_all({
        "total": total,
        "done":         db_stats.get(Status.DONE, 0),
        "ok":           db_stats.get(Status.DONE, 0),
        "review_queue": _count_status("review_queue"),
        "star2":        _count_star("★★"),
        "star1":        _count_star("★"),
        "failed":       db_stats.get(Status.FAILED, 0),
    })


def _count_status(val: str) -> int:
    import sqlite3
    from config import DB_PATH
    try:
        with sqlite3.connect(DB_PATH) as con:
            r = con.execute("SELECT COUNT(*) FROM jobs WHERE validation_status=?", (val,)).fetchone()
            return r[0] if r else 0
    except Exception:
        return 0


def _count_star(star: str) -> int:
    import sqlite3
    from config import DB_PATH
    try:
        with sqlite3.connect(DB_PATH) as con:
            r = con.execute("SELECT COUNT(*) FROM jobs WHERE duplicate_star=?", (star,)).fetchone()
            return r[0] if r else 0
    except Exception:
        return 0
