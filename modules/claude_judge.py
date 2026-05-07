"""
Claude 판단 모듈.
API를 직접 호출하지 않음 — Claude Code 세션이 review_queue를 읽고 판단.

pipeline.py에서 needs_claude=True인 케이스를 review_queue/{md5}.json으로 저장.
사용자가 Claude Code 세션에서 `python run.py review`로 목록 확인 후
Claude Code가 직접 판단.
"""
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from config import REVIEW_DIR
from modules.logger import get_logger

log = get_logger(__name__)


@dataclass
class JudgeResult:
    task: str
    fields: Optional[dict] = None
    is_real_duplicate: Optional[bool] = None
    confidence: str = ""
    note: str = ""
    error: Optional[str] = None
    queued: bool = False          # True = review_queue에 저장됨


def queue_for_review(
    md5: str,
    image_path: str,
    task: str,                    # "field_correction" | "duplicate_check"
    ocr_text: str,
    extracted: dict,
    reason: str,
    matched_record: Optional[dict] = None,
) -> JudgeResult:
    """
    애매한 케이스를 review_queue/{md5}.json으로 저장.
    Claude Code 세션에서 `python run.py review`로 확인.
    """
    payload = {
        "md5": md5,
        "image_path": image_path,
        "task": task,
        "reason": reason,
        "ocr_text": ocr_text[:2000],
        "extracted": extracted,
    }
    if matched_record:
        payload["matched_record"] = matched_record

    dest = REVIEW_DIR / f"{md5}.json"
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
    log.info("review_queue 저장", md5=md5[:8], task=task, reason=reason)

    return JudgeResult(task=task, queued=True, note=f"review_queue 저장됨: {dest.name}")


def load_review_result(md5: str) -> Optional[dict]:
    """
    사람(Claude Code)이 판단 후 저장한 결과 파일 읽기.
    파일명: review_queue/{md5}_result.json
    """
    result_path = REVIEW_DIR / f"{md5}_result.json"
    if result_path.exists():
        return json.loads(result_path.read_text("utf-8"))
    return None
