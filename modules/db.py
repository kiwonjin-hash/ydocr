"""
SQLite 상태 머신.
모든 처리 단계를 저장해 중간 실패 시 재개(resume) 가능.

status 흐름:
  pending → thumbnail_done → ocr_done → parsed_done
          → validated → xlsx_written → copied → done
                                               → failed (어느 단계에서도)
"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from config import DB_PATH, Status
from modules.logger import get_logger

log = get_logger(__name__)

_lock = threading.Lock()

# ── Schema ─────────────────────────────────────────────────────────────────────
_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    md5                  TEXT UNIQUE NOT NULL,
    image_path           TEXT NOT NULL,
    folder               TEXT,
    status               TEXT DEFAULT 'pending',

    -- Stage: thumbnail
    thumbnail_path       TEXT,
    image_hash           TEXT,

    -- Stage: ocr
    ocr_raw_text         TEXT,
    ocr_bbox_json        TEXT,
    ocr_confidence       REAL,
    ocr_engine           TEXT,   -- 'paddle' | 'rapid' | 'none'

    -- Stage: parsed
    parsed_name          TEXT,
    parsed_tracking      TEXT,
    parsed_order         TEXT,
    parsed_product       TEXT,
    parsed_address       TEXT,
    parsed_zip           TEXT,

    -- Stage: validated
    validation_status    TEXT,   -- 'ok' | 'review_queue'
    validation_reasons   TEXT,   -- JSON array

    -- Stage: dedup
    duplicate_rule       TEXT,
    duplicate_star       TEXT,
    duplicate_matched    TEXT,
    duplicate_desc       TEXT,

    -- Stage: claude
    claude_applied       INTEGER DEFAULT 0,
    claude_confidence    TEXT,
    claude_note          TEXT,
    claude_fields_json   TEXT,   -- corrected field values

    -- Stage: output
    xlsx_written         INTEGER DEFAULT 0,
    airtable_id          TEXT,
    copied_path          TEXT,

    -- Meta
    error_message        TEXT,
    retry_count          INTEGER DEFAULT 0,
    created_at           TEXT,
    updated_at           TEXT
);

CREATE INDEX IF NOT EXISTS idx_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_md5    ON jobs(md5);
"""


@contextmanager
def _conn():
    with _lock:
        con = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")       # 읽기/쓰기 병렬 허용
        con.execute("PRAGMA synchronous=NORMAL")     # 안전 + 빠름
        con.execute("PRAGMA busy_timeout=5000")      # 락 대기 5초 (즉시 에러 방지)
        con.execute("PRAGMA cache_size=-8000")       # 8MB 캐시
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


def init_db() -> None:
    with _conn() as con:
        con.executescript(_CREATE_SQL)
    log.debug("DB 초기화 완료", path=str(DB_PATH))


# ── CRUD helpers ───────────────────────────────────────────────────────────────

def upsert_job(md5: str, image_path: str) -> bool:
    """Register a new job. Returns True if inserted, False if already exists."""
    now = datetime.now().isoformat(timespec="seconds")
    folder = Path(image_path).parent.name
    with _conn() as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO jobs (md5, image_path, folder, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (md5, image_path, folder, Status.PENDING, now, now),
        )
    return cur.rowcount > 0


def get_job(md5: str) -> Optional[sqlite3.Row]:
    with _conn() as con:
        return con.execute("SELECT * FROM jobs WHERE md5 = ?", (md5,)).fetchone()


def get_status(md5: str) -> Optional[str]:
    row = get_job(md5)
    return row["status"] if row else None


def update(md5: str, **fields) -> None:
    """Update arbitrary columns for a job, always refreshing updated_at."""
    fields["updated_at"] = datetime.now().isoformat(timespec="seconds")
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [md5]
    with _conn() as con:
        con.execute(f"UPDATE jobs SET {cols} WHERE md5 = ?", vals)


def set_status(md5: str, status: str, error: str = "") -> None:
    kw = {"status": status}
    if error:
        kw["error_message"] = error
    update(md5, **kw)


def increment_retry(md5: str) -> int:
    with _conn() as con:
        con.execute("UPDATE jobs SET retry_count = retry_count + 1 WHERE md5 = ?", (md5,))
        row = con.execute("SELECT retry_count FROM jobs WHERE md5 = ?", (md5,)).fetchone()
    return row["retry_count"] if row else 0


# ── Query helpers ──────────────────────────────────────────────────────────────

def get_pending(statuses: list[str] | None = None) -> list[sqlite3.Row]:
    """Return jobs that have not reached 'done' or 'failed'."""
    if statuses is None:
        statuses = [
            Status.PENDING, Status.THUMBNAIL_DONE,
            Status.OCR_DONE, Status.PARSED_DONE,
            Status.VALIDATED, Status.XLSX_WRITTEN,
        ]
    placeholders = ",".join("?" * len(statuses))
    with _conn() as con:
        return con.execute(
            f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY id",
            statuses,
        ).fetchall()


def get_unwritten_xlsx(limit: int = 100) -> list[sqlite3.Row]:
    with _conn() as con:
        return con.execute(
            "SELECT * FROM jobs WHERE xlsx_written = 0 AND status NOT IN ('pending','failed')"
            " AND parsed_name IS NOT NULL ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()


def stats() -> dict:
    with _conn() as con:
        rows = con.execute(
            "SELECT status, COUNT(*) as cnt FROM jobs GROUP BY status"
        ).fetchall()
    return {r["status"]: r["cnt"] for r in rows}


def get_by_tracking(tracking: str) -> list[sqlite3.Row]:
    with _conn() as con:
        return con.execute(
            "SELECT * FROM jobs WHERE parsed_tracking = ?", (tracking,)
        ).fetchall()


def get_done_paths() -> set[str]:
    """Return set of image_paths that are already done — for chunk filtering."""
    with _conn() as con:
        rows = con.execute(
            "SELECT image_path FROM jobs WHERE status = ?", (Status.DONE,)
        ).fetchall()
    return {r["image_path"] for r in rows}


def count_done() -> int:
    with _conn() as con:
        r = con.execute("SELECT COUNT(*) FROM jobs WHERE status = ?", (Status.DONE,)).fetchone()
    return r[0] if r else 0


def get_by_order(order: str) -> list[sqlite3.Row]:
    with _conn() as con:
        return con.execute(
            "SELECT * FROM jobs WHERE parsed_order = ?", (order,)
        ).fetchall()


# ── JSON helpers ───────────────────────────────────────────────────────────────

def encode_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def decode_json(s: str | None):
    return json.loads(s) if s else None
