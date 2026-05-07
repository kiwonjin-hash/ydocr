"""
Duplicate detection engine.
- imagehash (phash) for visual near-duplicates
- rapidfuzz for name/address text matching
- Rule-based star rating

HashDB is a simple JSON file. For 6000 images it stays fast (<1MB).
"""
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import imagehash
from PIL import Image
from rapidfuzz import fuzz

from config import (
    CACHE_HASH_DB,
    HASH_HAMMING_THRESHOLD,
    NAME_FUZZY_THRESHOLD,
    ADDRESS_FUZZY_THRESHOLD,
    DEDUP_RULES,
)
from modules.extractor import ParsedRecord

logger = logging.getLogger(__name__)


# ── Hash DB (JSON file) ────────────────────────────────────────────────────────

def _load_db() -> dict:
    if CACHE_HASH_DB.exists():
        return json.loads(CACHE_HASH_DB.read_text("utf-8"))
    return {}   # {md5: {"phash": str, "tracking": str|None, "order": str|None,
                #         "name": str|None, "folder": str, "path": str}}


def _save_db(db: dict) -> None:
    CACHE_HASH_DB.write_text(json.dumps(db, ensure_ascii=False, indent=2), "utf-8")


# ── DedupResult ────────────────────────────────────────────────────────────────

@dataclass
class DedupResult:
    is_duplicate: bool = False
    rule: Optional[str] = None
    star: Optional[str] = None          # "★★" / "★" / None
    description: str = ""
    matched_md5: Optional[str] = None
    needs_claude: bool = False          # send to Claude for final call?
    claude_reason: str = ""


# ── Public API ─────────────────────────────────────────────────────────────────

def compute_phash(thumb_path: Path) -> str:
    with Image.open(thumb_path) as img:
        return str(imagehash.phash(img))


def check_duplicate(record: ParsedRecord, thumb_path: Path) -> DedupResult:
    """
    Checks the current record against the hash DB.
    Returns a DedupResult and registers the record in the DB.
    """
    db = _load_db()
    phash_str = compute_phash(thumb_path)
    folder = str(Path(record.image_path).parent.name)

    result = _apply_rules(record, phash_str, folder, db)

    # Register in DB (always, even if duplicate — for future comparisons)
    db[record.md5] = {
        "phash": phash_str,
        "tracking": record.tracking,
        "order": record.order_number,
        "name": record.name,
        "address": record.address,
        "folder": folder,
        "path": record.image_path,
    }
    _save_db(db)

    return result


def _hamming(h1: str, h2: str) -> int:
    try:
        return imagehash.hex_to_hash(h1) - imagehash.hex_to_hash(h2)
    except Exception:
        return 999


def _apply_rules(record: ParsedRecord, phash_str: str, folder: str, db: dict) -> DedupResult:
    """
    Rule priority (highest first):
    1. 같은 주문번호 두 번 → ★★
    2. 같은 운송장 + 다른 이름 → ★  (needs Claude confirm)
    3. 같은 이미지 다른 폴더 → 무시
    4. 같은 이름 다른 상품/시점 → 무시
    """
    for md5, entry in db.items():
        if md5 == record.md5:
            continue

        # Rule 1: same order number
        if (record.order_number
                and entry.get("order")
                and record.order_number == entry["order"]):
            return DedupResult(
                is_duplicate=True,
                rule="same_order_twice",
                star=DEDUP_RULES["same_order_twice"][0],
                description=f"주문번호 중복: {record.order_number}",
                matched_md5=md5,
            )

        # Rule 2: same tracking, different name
        if (record.tracking
                and entry.get("tracking")
                and record.tracking == entry["tracking"]):
            rec_name = record.name or ""
            ent_name = entry.get("name") or ""
            name_score = fuzz.ratio(rec_name, ent_name)
            if name_score < NAME_FUZZY_THRESHOLD:
                return DedupResult(
                    is_duplicate=True,
                    rule="same_tracking_diff_name",
                    star=DEDUP_RULES["same_tracking_diff_name"][0],
                    description=f"운송장 중복({record.tracking}), 이름 불일치 {rec_name}↔{ent_name}",
                    matched_md5=md5,
                    needs_claude=True,
                    claude_reason="같은 운송장에 수령인이 다름 — 진짜 중복발송인지 확인 필요",
                )

        # Rule 3: visually identical image in different folder → ignore
        hamming = _hamming(phash_str, entry.get("phash", ""))
        if hamming <= HASH_HAMMING_THRESHOLD:
            if entry.get("folder") != folder:
                return DedupResult(
                    is_duplicate=False,
                    rule="same_image_diff_folder",
                    description="동일 이미지, 다른 폴더 → 무시",
                    matched_md5=md5,
                )

        # Rule 4: same name, different product/time → ignore
        if record.name and entry.get("name"):
            name_score = fuzz.ratio(record.name, entry["name"])
            if name_score >= NAME_FUZZY_THRESHOLD:
                if record.order_number != entry.get("order"):
                    return DedupResult(
                        is_duplicate=False,
                        rule="same_name_diff_product",
                        description=f"동일 수령인({record.name}), 다른 주문 → 무시",
                        matched_md5=md5,
                    )

    return DedupResult(is_duplicate=False)
