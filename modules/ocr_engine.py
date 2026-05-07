"""
OCR engine: PaddleOCR(primary) → RapidOCR(fallback).
결과는 {md5}.json으로 캐싱. 이미 처리한 파일은 재실행 없음.
tenacity로 I/O 재시도.
"""
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from config import CACHE_OCR_DIR, OCR_USE_GPU, OCR_LANG
from modules.logger import get_logger

log = get_logger(__name__)

# ── Lazy singletons ────────────────────────────────────────────────────────────
_paddle = None
_rapid  = None


def _get_paddle():
    global _paddle
    if _paddle is None:
        log.info("PaddleOCR 초기화 중 (최초 1회)...")
        from paddleocr import PaddleOCR
        # PaddleOCR 3.x API (use_angle_cls→use_textline_orientation, use_gpu removed for CPU)
        init_kwargs = dict(lang=OCR_LANG, use_textline_orientation=True)
        if OCR_USE_GPU:
            init_kwargs["device"] = "gpu"
        _paddle = PaddleOCR(**init_kwargs)
    return _paddle


def _get_rapid():
    global _rapid
    if _rapid is None:
        log.info("RapidOCR 초기화 중 (fallback)...")
        from rapidocr_onnxruntime import RapidOCR
        _rapid = RapidOCR()
    return _rapid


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


# ── PaddleOCR runner ───────────────────────────────────────────────────────────

def _run_paddle(thumb_path: Path) -> OcrResult:
    # PaddleOCR 3.x: result is list[OCRResult], each has rec_texts/rec_scores/rec_polys
    ocr = _get_paddle()
    result = ocr.ocr(str(thumb_path))

    lines = []
    texts = []
    total_conf = 0.0

    if result:
        item = result[0]  # first page
        rec_texts  = item.get("rec_texts", [])
        rec_scores = item.get("rec_scores", [])
        rec_polys  = item.get("rec_polys", [None] * len(rec_texts))

        for text, conf, poly in zip(rec_texts, rec_scores, rec_polys):
            text = str(text).strip()
            if not text:
                continue
            conf = float(conf)
            bbox = poly.tolist() if hasattr(poly, "tolist") else poly
            lines.append({"text": text, "conf": round(conf, 4), "bbox": bbox})
            texts.append(text)
            total_conf += conf

    full_text = "\n".join(texts)
    avg_conf = round(total_conf / len(lines), 4) if lines else 0.0
    return OcrResult(lines=lines, full_text=full_text, avg_confidence=avg_conf, engine="paddle")


# ── RapidOCR runner (fallback) ─────────────────────────────────────────────────

def _run_rapid(thumb_path: Path) -> OcrResult:
    ocr = _get_rapid()
    result, elapse = ocr(str(thumb_path))

    lines = []
    texts = []
    total_conf = 0.0

    if result:
        for item in result:
            # item: [bbox, text, conf]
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
    1. Return cached result if exists.
    2. Try PaddleOCR.
    3. Fall back to RapidOCR if PaddleOCR fails or returns empty.
    4. Cache and return.
    """
    cached = _load_cache(md5)
    if cached:
        log.debug("OCR 캐시 히트", md5=md5[:8])
        return cached

    result: Optional[OcrResult] = None

    # Primary: PaddleOCR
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
