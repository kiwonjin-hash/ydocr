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


# ── OCR text cleaning ──────────────────────────────────────────────────────────

def _clean(text: str) -> str:
    """Fix common OCR artifacts before pattern matching."""
    text = re.sub(r"(?<=\d)'(?=\d)", "", text)   # 20260'129 → 202601029
    text = re.sub(r"(?<=\d)/(?=\d)", "7", text)  # 2026/4094 → 202674094
    text = re.sub(r"=(?=\")", "", text)           # ="2026..." → "2026..."
    return text


# ── Regex patterns (tuned for real 우체국 label OCR output) ────────────────────

# 우체국 운송장: 60975-XXXX-XXXX (하이픈 포함) 또는 13자리 연속숫자
_TRACKING_RE = re.compile(
    r"(?:운\S{0,4}번호[\s:]*)?(\d{5}-\d{4}-\d{4})"   # 60975-2851-3671
    r"|(?:운\S{0,4}번호[\s:]*)(6\d{12})"               # 레이블 뒤 13자리
    r"|(?<!\d)(60\d{11})(?!\d)"                        # 60으로 시작 13자리
)

# 주문번호: 2026으로 시작 15자리 (여의도금거래소 고유 포맷)
_ORDER_RE = re.compile(
    r"(?:주문번호|주문\s*No\.?)[\s\n:]*(\d{12,15})"
    r"|(?<!\d)(202[0-9]{11,12})(?!\d)"
)

# 이름 추출 — 우선순위: 실명 > 마스킹 > 레이블
# (별도 함수 _extract_name 으로 처리, 아래 정의)
# 줄 시작 앵커 사용해 회사명 오탐 방지
_NAME_REPEATED_RE   = re.compile(r"(?<![가-힣])([가-힣]{2,4})\n\1\n")  # 이인숙\n이인숙\n (backreference, 앞에 한글 없어야 함)
_NAME_PRE_TRACK_RE  = re.compile(r"(?:^|\n)([가-힣]{2,4})\n운\S{0,4}번호", re.MULTILINE)  # 이름\n운송장번호
_NAME_CSV_RE        = re.compile(r'[\"]\d{10,15}[\"]\n([가-힣]{2,4})\n')     # CSV "주문번호"\n이름\n
_NAME_AFTER_PHONE_RE = re.compile(                                            # 010-XXXX-XXXX\n010-XXXX-XXXX\n이름\n
    r"\d{3}-\d{3,4}-\d{4}\n\d{3}-\d{3,4}-\d{4}\n([가-힣]{2,4})\n"
)
_NAME_RECV_RE       = re.compile(r"받\s*\n\s*([가-힣]{2,4})\s*\n")           # 받\n이름\n
_NAME_LABEL_RE      = re.compile(r"(?:수령인|수취인|받는\s*분)[\s:]*([가-힣]{2,5})")
_NAME_MASKED_RE     = re.compile(r"([가-힣]{1,2}\*[가-힣]{1,2})")            # 이*숙 (fallback)

# 우편번호: OCR 줄바꿈 허용, 하이픈 뒤 숫자 제외
_ZIP_LABELED_RE = re.compile(r"우[\s\n]*편[\s\n]*번[\s\n]*호[\s:]*(\d{5})")
_ZIP_BARE_RE    = re.compile(r"(?<!\d)(\d{5})(?![\d\-])")

# 주소: 광역시/도 약칭으로 시작하는 한 줄
_SIDO = "서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주"
_ADDR_RE = re.compile(
    rf"((?:{_SIDO})\s*[^\n]{{10,80}})"
)

# 상품명: 중량(g) + 은화/금화 (BU/999 같은 줄 불필요)
_PRODUCT_RE = re.compile(
    r"([\d.]+g\s*(?:은화|금화|은바|금바|직사각형\s*은화)[^\n]{0,60})"
    r"|((?:실버\s*이글|메이플\s*리프|쿠카부라|필하모닉|크루거\s*랜드|소버린|판다)[^\n]{0,30})",
    re.IGNORECASE,
)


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
            # 실명(2~5자 한글) 또는 마스킹(이*숙) 모두 허용
            Check(lambda s: s.isna() | s.str.match(r"^[가-힣]{2,5}$|^[가-힣]{1,2}\*[가-힣]{1,2}$"),
                  element_wise=False, error="이름 형식 오류"),
        ]),
        "tracking": Column(str, nullable=True, checks=[
            # 하이픈 포함(60975-2851-3671) 또는 연속숫자 허용
            Check(lambda s: s.isna() | s.str.match(r"^\d{5}-\d{4}-\d{4}$|^\d{10,13}$"),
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


def _extract_name(text: str) -> Optional[str]:
    """
    이름 추출 우선순위:
    1. 실명 반복 (이인숙\n이인숙\n) — 배송정보 섹션에서 수령인 이름
    2. 운송장번호 직전 이름
    3. CSV 포맷 ("주문번호"\n이름\n)
    4. 받/분 컨텍스트 실명
    5. 레이블 (수령인: 이름)
    6. 마스킹 이름 (이*숙) — 최후 fallback
    """
    # 1. 같은 이름 두 번 반복 (backreference \1 로 직접 처리)
    m = _NAME_REPEATED_RE.search(text)
    if m:
        return m.group(1)

    # 2. 운송장번호 직전 줄 (줄 시작 앵커로 회사명 오탐 방지)
    m = _NAME_PRE_TRACK_RE.search(text)
    if m:
        return m.group(1)

    # 3. CSV 포맷
    m = _NAME_CSV_RE.search(text)
    if m:
        return m.group(1)

    # 4. 동일 전화번호 두 번 반복 뒤 이름 (수령인 섹션 패턴)
    m = _NAME_AFTER_PHONE_RE.search(text)
    if m:
        return m.group(1)

    # 5. 받 컨텍스트
    m = _NAME_RECV_RE.search(text)
    if m:
        return m.group(1)

    # 6. 수령인 레이블
    m = _NAME_LABEL_RE.search(text)
    if m:
        return m.group(1)

    # 6. 마스킹 (이*숙) fallback
    m = _NAME_MASKED_RE.search(text)
    if m:
        return m.group(1)

    return None


def _best_address(matches: list) -> Optional[str]:
    """주소 후보 중 가장 긴 것 선택 (배송정보 섹션이 더 완전함)."""
    candidates = [g for m in matches for g in m.groups() if g]
    if not candidates:
        return None
    best = max(candidates, key=len)
    return best[:80] if len(best) > 80 else best


def _looks_broken(addr: str) -> bool:
    ko_digit = sum(1 for c in addr if "가" <= c <= "힣" or c.isdigit())
    return ko_digit < len(addr) * 0.3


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

    text = _clean(full_text)

    # 운송장: 하이픈 포함 형식 우선
    tracking = _first_group(_TRACKING_RE.search(text))

    # 주문번호
    order = _first_group(_ORDER_RE.search(text))

    # 이름: 실명 우선, 마스킹은 fallback
    name = _extract_name(text)

    # 우편번호: 레이블(우편번호: 줄바꿈 포함) 우선, 없으면 독립 5자리
    labeled = _ZIP_LABELED_RE.search(text)
    zip_code = labeled.group(1) if labeled else None
    if not zip_code:
        bare = _ZIP_BARE_RE.search(text)
        zip_code = bare.group(1) if bare else None

    # 주소: 모든 매칭 중 가장 긴 것 (배송정보 섹션의 주소가 더 완전)
    addr_matches = list(_ADDR_RE.finditer(text))
    address = _best_address(addr_matches)

    # 상품명
    prod_match = _PRODUCT_RE.search(text)
    product = prod_match.group(0).strip() if prod_match else None

    # ── Review queue 트리거 (핵심 필드만: 이름 + 운송장) ─────────────────────
    reasons: list[str] = []
    if not name:
        reasons.append("이름 미추출")
    if not tracking:
        reasons.append("운송장 미추출")
    if not address:
        reasons.append("주소 미추출")
    if not order:
        reasons.append("주문번호 미추출")
    if not product:
        reasons.append("상품명 미추출")
    if ocr_confidence < OCR_CONF_LOW:
        reasons.append(f"OCR신뢰도낮음({ocr_confidence:.2f})")
    if address and _looks_broken(address):
        reasons.append("주소깨짐의심")

    # Pandera 검증
    record_tmp = ParsedRecord(
        md5=md5, image_path=image_path,
        name=name, tracking=tracking, order_number=order,
        product=product, address=address, zip_code=zip_code,
        ocr_confidence=ocr_confidence, ocr_engine=ocr_engine,
    )
    schema_errors = _validate(record_tmp)
    reasons.extend(schema_errors)

    # 핵심 필드(이름, 운송장) 중 하나라도 있으면 review_queue 제외
    # 둘 다 없을 때만 → review_queue
    critical_missing = (not name) and (not tracking)
    needs_claude = critical_missing or bool([r for r in reasons if "OCR신뢰도" in r or "깨짐" in r])
    val_status = "review_queue" if needs_claude else "ok"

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

    if needs_claude:
        dest = REVIEW_DIR / Path(image_path).name
        if not dest.exists():
            try:
                shutil.copy2(image_path, dest)
            except Exception:
                pass
        log.info("review_queue 추가", file=Path(image_path).name, reasons=reasons)

    return record
