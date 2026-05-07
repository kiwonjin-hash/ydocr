"""
Rule-based field extractor + Pandera validation.
Ambiguous / failed records → review_queue.
"""
import json
import re
import shutil
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

import pandas as pd
import pandera.pandas as pa
from pandera.pandas import Column, DataFrameSchema, Check

from config import CACHE_PARSED_DIR, REVIEW_DIR, OCR_CONF_LOW
from modules.logger import get_logger

log = get_logger(__name__)

# ── Regex patterns ─────────────────────────────────────────────────────────────

_TRACKING_RE = re.compile(
    r"(?:운송장|송장|접수번호)[\s:번호]*([0-9]{10,13})"
    r"|(?<!\d)([0-9]{13})(?!\d)"
)
_ORDER_RE = re.compile(
    r"(?:주문번호|주문\s*No\.?|ORDER\s*NO\.?)[\s:]*([A-Z0-9\-]{5,25})"
    r"|(?<!\d)(202[0-9]{9,11})(?!\d)"
)
_NAME_RE = re.compile(
    r"(?:받는\s*분|수령인|수취인|성명|이름)[\s:]+([가-힣]{2,5})"
)
_ZIP_RE = re.compile(r"(?<!\d)(\d{5})(?!\d)")
_ADDR_RE = re.compile(
    r"(?:주소|배송지|받는\s*주소)[\s:]+(.{10,80})"
    r"|([가-힣]+(특별시|광역시|도|특별자치도|특별자치시)\s+[가-힣]+[시군구].{5,60})"
)

_PRODUCT_PATTERNS = [
    r"실버\s*이글\s*[\d.]+\s*(?:oz|OZ)",
    r"아메리칸\s*이글\s*[\d.]+\s*(?:oz|OZ)",
    r"메이플\s*[\d.]+\s*(?:oz|OZ)",
    r"필하모닉\s*[\d.]+\s*(?:oz|OZ)",
    r"크루거\s*랜드\s*[\d.]+\s*(?:oz|OZ)",
    r"소버린\s*[\d.]+\s*(?:oz|OZ)",
    r"판다\s*[\d.]+\s*(?:oz|OZ)",
    r"골드\s*바\s*[\d.]+\s*g",
    r"금\s*[\d.]+\s*g",
    r"은\s*[\d.]+\s*g",
    r"[\d.]+\s*oz\s*(?:금|은|실버|골드|silver|gold)",
    r"[\d.]+\s*g\s*(?:금|은|실버|골드)",
]
_PRODUCT_RE = re.compile("|".join(_PRODUCT_PATTERNS), re.IGNORECASE)

# ── ParsedRecord ───────────────────────────────────────────────────────────────

@dataclass
class ParsedRecord:
    md5: str
    image_path: str
    name: Optional[str] = None
    tracking: Optional[str] = None
    order_number: Optional[str] = None
    product: Optional[str] = None
    address: Optional[str] = None
    zip_code: Optional[str] = None
    ocr_confidence: float = 0.0
    ocr_engine: str = ""
    needs_claude: bool = False
    claude_reason: str = ""
    validation_status: str = "ok"   # "ok" | "review_queue"
    validation_reasons: list = None  # type: ignore

    def __post_init__(self):
        if self.validation_reasons is None:
            self.validation_reasons = []

    def to_dict(self) -> dict:
        d = asdict(self)
        d["validation_reasons"] = json.dumps(self.validation_reasons, ensure_ascii=False)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "ParsedRecord":
        reasons = d.pop("validation_reasons", "[]")
        if isinstance(reasons, str):
            reasons = json.loads(reasons)
        obj = cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
        obj.validation_reasons = reasons
        return obj


# ── Pandera schema ─────────────────────────────────────────────────────────────

_SCHEMA = DataFrameSchema(
    {
        "name": Column(str, nullable=True, checks=[
            Check(lambda s: s.isna() | s.str.match(r"^[가-힣]{2,5}$"),
                  element_wise=False, error="이름 형식 오류"),
        ]),
        "tracking": Column(str, nullable=True, checks=[
            Check(lambda s: s.isna() | s.str.match(r"^\d{10,13}$"),
                  element_wise=False, error="운송장 형식 오류"),
        ]),
        "ocr_confidence": Column(float, checks=[
            Check.greater_than_or_equal_to(0.0),
            Check.less_than_or_equal_to(1.0),
        ]),
    },
    coerce=True,
    strict=False,
)


def _validate(record: ParsedRecord) -> list[str]:
    """Run Pandera validation. Returns list of error messages."""
    df = pd.DataFrame([{
        "name": record.name,
        "tracking": record.tracking,
        "ocr_confidence": record.ocr_confidence,
    }])
    try:
        _SCHEMA.validate(df)
        return []
    except pa.errors.SchemaError as e:
        return [str(e.failure_cases.to_dict("records"))]


# ── Cache helpers ──────────────────────────────────────────────────────────────

def _cache_path(md5: str) -> Path:
    return CACHE_PARSED_DIR / f"{md5}.json"


def load_parsed(md5: str) -> Optional[ParsedRecord]:
    p = _cache_path(md5)
    if p.exists():
        return ParsedRecord.from_dict(json.loads(p.read_text("utf-8")))
    return None


def save_parsed(record: ParsedRecord) -> None:
    _cache_path(record.md5).write_text(
        json.dumps(record.to_dict(), ensure_ascii=False, indent=2), "utf-8"
    )


# ── Helpers ────────────────────────────────────────────────────────────────────

def _first_group(m) -> Optional[str]:
    if not m:
        return None
    for g in m.groups():
        if g:
            return g.strip()
    return None


def _looks_broken(addr: str) -> bool:
    ko_digit = sum(1 for c in addr if "가" <= c <= "힣" or c.isdigit())
    return ko_digit < len(addr) * 0.4


# ── Main extractor ─────────────────────────────────────────────────────────────

def extract(
    md5: str,
    image_path: str,
    full_text: str,
    ocr_confidence: float,
    ocr_engine: str = "",
) -> ParsedRecord:
    cached = load_parsed(md5)
    if cached:
        return cached

    tracking    = _first_group(_TRACKING_RE.search(full_text))
    order       = _first_group(_ORDER_RE.search(full_text))
    name        = _first_group(_NAME_RE.search(full_text))
    zip_match   = _ZIP_RE.search(full_text)
    zip_code    = zip_match.group(1) if zip_match else None
    addr_match  = _ADDR_RE.search(full_text)
    address     = _first_group(addr_match) if addr_match else None
    if address and len(address) > 80:
        address = address[:80]
    prod_match  = _PRODUCT_RE.search(full_text)
    product     = prod_match.group(0).strip() if prod_match else None

    # ── Review queue triggers ────────────────────────────────────────────────
    reasons: list[str] = []
    if not name:
        reasons.append("이름 미추출")
    if not tracking:
        reasons.append("운송장 미추출")
    if not order:
        reasons.append("주문번호 미추출")
    if not product:
        reasons.append("상품명 미추출")
    if not address:
        reasons.append("주소 미추출")
    if ocr_confidence < OCR_CONF_LOW:
        reasons.append(f"OCR신뢰도낮음({ocr_confidence:.2f})")
    if address and _looks_broken(address):
        reasons.append("주소깨짐의심")

    # Pandera validation
    record_tmp = ParsedRecord(
        md5=md5, image_path=image_path,
        name=name, tracking=tracking, order_number=order,
        product=product, address=address, zip_code=zip_code,
        ocr_confidence=ocr_confidence, ocr_engine=ocr_engine,
    )
    schema_errors = _validate(record_tmp)
    reasons.extend(schema_errors)

    needs_claude = bool(reasons)
    val_status   = "review_queue" if reasons else "ok"

    record = ParsedRecord(
        md5=md5,
        image_path=image_path,
        name=name,
        tracking=tracking,
        order_number=order,
        product=product,
        address=address,
        zip_code=zip_code,
        ocr_confidence=ocr_confidence,
        ocr_engine=ocr_engine,
        needs_claude=needs_claude,
        claude_reason=", ".join(reasons),
        validation_status=val_status,
        validation_reasons=reasons,
    )

    save_parsed(record)

    # ── Copy to review_queue folder ──────────────────────────────────────────
    if needs_claude:
        dest = REVIEW_DIR / Path(image_path).name
        if not dest.exists():
            try:
                shutil.copy2(image_path, dest)
            except Exception:
                pass
        log.info("review_queue 추가", file=Path(image_path).name, reasons=reasons)

    return record
