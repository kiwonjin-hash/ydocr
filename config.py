"""
Central configuration.
Directory layout:
  /images/우체국         ← input images
  /images/중복의심       ← suspicious copies
  /runtime/*             ← all transient data
  /database/             ← SQLite
  /output/               ← final xlsx
"""
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ── Root ──────────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent

# ── Input / output dirs ────────────────────────────────────────────────────────
INPUT_DIR      = Path(os.getenv("INPUT_DIR",  BASE_DIR / "images" / "우체국"))
SUSPICIOUS_DIR = Path(os.getenv("SUSPICIOUS_DIR", BASE_DIR / "images" / "중복의심"))

# ── Runtime ────────────────────────────────────────────────────────────────────
RUNTIME_DIR      = BASE_DIR / "runtime"
THUMB_DIR        = RUNTIME_DIR / "thumbs"
CACHE_OCR_DIR    = RUNTIME_DIR / "ocr_cache"    # {md5}.json  raw OCR
CACHE_PARSED_DIR = RUNTIME_DIR / "parsed_cache" # {md5}.json  extracted fields
CACHE_HASH_DB    = RUNTIME_DIR / "hash_db.json" # phash → record map for dedup
LOG_DIR          = RUNTIME_DIR / "logs"
FAILED_DIR       = RUNTIME_DIR / "failed"
REVIEW_DIR       = RUNTIME_DIR / "review_queue" # items needing Claude

# ── Database ───────────────────────────────────────────────────────────────────
DB_PATH = BASE_DIR / "database" / "ocr_jobs.sqlite"

# ── Output ─────────────────────────────────────────────────────────────────────
OUTPUT_DIR = BASE_DIR / "output"
XLSX_PATH  = OUTPUT_DIR / "우체국_정확추출.xlsx"

# Ensure all dirs exist
for _p in [
    INPUT_DIR, SUSPICIOUS_DIR,
    THUMB_DIR, CACHE_OCR_DIR, CACHE_PARSED_DIR,
    LOG_DIR, FAILED_DIR, REVIEW_DIR,
    DB_PATH.parent, OUTPUT_DIR,
]:
    _p.mkdir(parents=True, exist_ok=True)

# ── Thumbnail ─────────────────────────────────────────────────────────────────
THUMB_MAX_PX = 1100

# ── OCR ───────────────────────────────────────────────────────────────────────
OCR_USE_GPU   = False       # set True if CUDA available
OCR_LANG      = "korean"    # PaddleOCR language code
OCR_CONF_LOW  = 0.60        # below this → review_queue
RAPIDOCR_LANG = ["korean", "en"]

# ── Duplicate detection ───────────────────────────────────────────────────────
HASH_HAMMING_THRESHOLD  = 8
NAME_FUZZY_THRESHOLD    = 90
ADDRESS_FUZZY_THRESHOLD = 85

# ── Batch / throughput ────────────────────────────────────────────────────────
XLSX_BATCH_SIZE = 10        # write to xlsx every N records

# ── Duplicate rules ───────────────────────────────────────────────────────────
DEDUP_RULES = {
    "same_order_twice":        ("★★", "같은 주문번호 2회"),
    "same_tracking_diff_name": ("★",  "같은 운송장 + 다른 수령인"),
    "same_image_diff_folder":  (None,  "같은 사진 다른 폴더 → 무시"),
    "same_name_diff_product":  (None,  "같은 사람 다른 상품/시점 → 무시"),
}

# ── Job status enum values ────────────────────────────────────────────────────
class Status:
    PENDING         = "pending"
    THUMBNAIL_DONE  = "thumbnail_done"
    OCR_DONE        = "ocr_done"
    PARSED_DONE     = "parsed_done"
    VALIDATED       = "validated"
    XLSX_WRITTEN    = "xlsx_written"
    COPIED          = "copied"
    DONE            = "done"
    FAILED          = "failed"
