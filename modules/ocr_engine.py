"""
OCR engine: PaddleOCR(primary) → RapidOCR(fallback).
결과는 {md5}.json으로 캐싱. 이미 처리한 파일은 재실행 없음.
tenacity로 I/O 재시도.

PaddleOCR 메모리 누수 대응:
  서브프로세스 워커(_paddle_worker.py)를 띄워 stdin/stdout으로 통신.
  PADDLE_RESTART_EVERY 건마다 워커를 재시작 → OS가 메모리 회수.
"""
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from config import CACHE_OCR_DIR, OCR_USE_GPU, OCR_LANG
from modules.logger import get_logger

log = get_logger(__name__)

# ── 서브프로세스 설정 ──────────────────────────────────────────────────────────
PADDLE_RESTART_EVERY = 100   # N건마다 워커 재시작 (메모리 해제)
_WORKER_SCRIPT = Path(__file__).parent / "_paddle_worker.py"

_paddle_proc: Optional[subprocess.Popen] = None
_paddle_count: int = 0

# ── RapidOCR 싱글톤 (메모리 누수 없음, 메인 프로세스에 유지) ─────────────────
_rapid = None


def _get_rapid():
    global _rapid
    if _rapid is None:
        log.info("RapidOCR 초기화 중 (fallback)...")
        from rapidocr_onnxruntime import RapidOCR
        _rapid = RapidOCR()
    return _rapid


# ── PaddleOCR 서브프로세스 관리 ───────────────────────────────────────────────

def _start_paddle_worker() -> subprocess.Popen:
    """워커 프로세스 시작 후 READY 신호 대기."""
    proc = subprocess.Popen(
        [sys.executable, str(_WORKER_SCRIPT)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    # READY 신호 대기 (모델 로딩 완료)
    ready = proc.stdout.readline().strip()
    if ready != "READY":
        proc.kill()
        raise RuntimeError(f"PaddleOCR 워커 시작 실패: {ready}")
    log.info("PaddleOCR 워커 시작됨", pid=proc.pid)
    return proc


def _get_paddle_proc() -> subprocess.Popen:
    """서브프로세스를 반환. 없거나 재시작 주기면 새로 시작."""
    global _paddle_proc, _paddle_count

    need_restart = (
        _paddle_proc is None
        or _paddle_proc.poll() is not None          # 죽어있음
        or _paddle_count >= PADDLE_RESTART_EVERY    # 주기 도달
    )

    if need_restart:
        if _paddle_proc is not None and _paddle_proc.poll() is None:
            try:
                _paddle_proc.stdin.write("QUIT\n")
                _paddle_proc.stdin.flush()
                _paddle_proc.wait(timeout=5)
            except Exception:
                _paddle_proc.kill()
            log.info("PaddleOCR 워커 재시작 (메모리 해제)", processed=_paddle_count)
        _paddle_proc = _start_paddle_worker()
        _paddle_count = 0

    return _paddle_proc


# ── Result dataclass ───────────────────────────────────────────────────────────

@dataclass
class OcrResult:
    lines: list[dict]           # [{"text": str, "conf": float, "bbox": list}]
    full_text: str
    avg_confidence: float
    engine: str                 # "paddle" | "rapid" | "none"
    from_cache: bool = False
    error: Optional[str] = None


def _cache_path(md5: str) -> Path:
    return CACHE_OCR_DIR / f"{md5}.json"


# ── PaddleOCR runner (서브프로세스) ───────────────────────────────────────────

def _run_paddle(thumb_path: Path) -> OcrResult:
    global _paddle_count

    proc = _get_paddle_proc()
    proc.stdin.write(str(thumb_path) + "\n")
    proc.stdin.flush()

    raw = proc.stdout.readline().strip()
    if not raw:
        raise RuntimeError("PaddleOCR 워커 응답 없음")

    data = json.loads(raw)
    if not data.get("ok"):
        raise RuntimeError(data.get("error", "PaddleOCR 워커 오류"))

    _paddle_count += 1
    return OcrResult(
        lines=data["lines"],
        full_text=data["full_text"],
        avg_confidence=data["avg_confidence"],
        engine="paddle",
    )


# ── RapidOCR runner (fallback) ────────────────────────────────────────────────

def _run_rapid(thumb_path: Path) -> OcrResult:
    ocr = _get_rapid()
    result, _ = ocr(str(thumb_path))

    lines = []
    texts = []
    total_conf = 0.0

    if result:
        for item in result:
            bbox, text, conf = item[0], item[1], float(item[2])
            lines.append({"text": text.strip(), "conf": round(conf, 4), "bbox": bbox})
            texts.append(text.strip())
            total_conf += conf

    full_text = "\n".join(texts)
    avg_conf = round(total_conf / len(lines), 4) if lines else 0.0
    return OcrResult(lines=lines, full_text=full_text, avg_confidence=avg_conf, engine="rapid")


# ── Cache helpers ──────────────────────────────────────────────────────────────

def _load_cache(md5: str) -> Optional[OcrResult]:
    p = _cache_path(md5)
    if not p.exists():
        return None
    data = json.loads(p.read_text("utf-8"))
    return OcrResult(
        lines=data["lines"],
        full_text=data["full_text"],
        avg_confidence=data["avg_confidence"],
        engine=data.get("engine", "paddle"),
        from_cache=True,
    )


def _save_cache(md5: str, result: OcrResult) -> None:
    _cache_path(md5).write_text(
        json.dumps(
            {
                "lines": result.lines,
                "full_text": result.full_text,
                "avg_confidence": result.avg_confidence,
                "engine": result.engine,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


# ── Public API ─────────────────────────────────────────────────────────────────

@retry(
    retry=retry_if_exception_type(Exception),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    reraise=False,
)
def run_ocr(thumb_path: Path, md5: str) -> OcrResult:
    """
    1. 캐시 히트 → 즉시 반환 (서브프로세스 불필요).
    2. PaddleOCR 서브프로세스로 실행.
    3. 실패 시 RapidOCR 폴백.
    4. 캐시 저장 후 반환.
    """
    cached = _load_cache(md5)
    if cached:
        log.debug("OCR 캐시 히트", md5=md5[:8])
        return cached

    result: Optional[OcrResult] = None

    # Primary: PaddleOCR (서브프로세스)
    try:
        result = _run_paddle(thumb_path)
        if not result.lines:
            raise ValueError("PaddleOCR 결과 없음 — RapidOCR로 재시도")
        log.debug("PaddleOCR 성공", md5=md5[:8], lines=len(result.lines), conf=result.avg_confidence)
    except Exception as e:
        log.warning("PaddleOCR 실패, RapidOCR로 전환", error=str(e), md5=md5[:8])
        result = None

    # Fallback: RapidOCR
    if result is None or not result.lines:
        try:
            result = _run_rapid(thumb_path)
            log.debug("RapidOCR 성공", md5=md5[:8], lines=len(result.lines))
        except Exception as e:
            log.error("RapidOCR도 실패", error=str(e), md5=md5[:8])
            return OcrResult(lines=[], full_text="", avg_confidence=0.0, engine="none", error=str(e))

    _save_cache(md5, result)
    return result
