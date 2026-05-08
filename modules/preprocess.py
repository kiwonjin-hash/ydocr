"""
이미지 전처리: OCR 정확도 향상을 위한 전처리 파이프라인.

적용 순서:
  1. 기울기 보정 (deskew)  — 텍스트 라인 수평 정렬
  2. CLAHE                 — 조명 불균일 보정, 열전사 라벨 대비 향상
  3. 미디언 블러           — JPEG 압축 노이즈 제거
  4. 해상도 보정           — 300 DPI 이하면 업스케일

배송 라벨 특성:
  - 카메라 촬영 (스캐너 아님) → 기울어짐, 조명 편차 큼
  - 열전사 인쇄 → 저대비, CLAHE 효과 큼
  - JPEG 압축 → 노이즈 존재
"""
import cv2
import numpy as np
from pathlib import Path
from modules.logger import get_logger

log = get_logger(__name__)

# ── 설정 ──────────────────────────────────────────────────────────────────────
MIN_LONG_EDGE_PX = 1400   # 이 픽셀 이하면 업스케일 (≈ 300 DPI @ A6 라벨)
MAX_DESKEW_ANGLE = 15.0   # 이 이상 기울어지면 라벨 뒤집힌 거로 판단, 보정 안 함
CLAHE_CLIP  = 2.0
CLAHE_TILE  = (8, 8)


# ── 기울기 보정 ───────────────────────────────────────────────────────────────

def _deskew(gray: np.ndarray) -> np.ndarray:
    """텍스트 라인 방향을 추정해 수평으로 회전."""
    # 이진화 → 텍스트 픽셀만 남김
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    # 작은 노이즈 제거
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (30, 3))
    dilated = cv2.dilate(binary, kernel)

    coords = np.column_stack(np.where(dilated > 0))
    if len(coords) < 100:
        return gray  # 텍스트 픽셀 부족 → 보정 생략

    angle = cv2.minAreaRect(coords)[-1]

    # minAreaRect 각도 규칙: -90~0 범위
    if angle < -45:
        angle = 90 + angle
    else:
        angle = angle

    if abs(angle) > MAX_DESKEW_ANGLE:
        log.debug("기울기 보정 생략 (각도 과대)", angle=round(angle, 1))
        return gray

    if abs(angle) < 0.3:
        return gray  # 거의 수평 → 불필요한 리샘플링 방지

    h, w = gray.shape
    center = (w // 2, h // 2)
    M = cv2.getRotationMatrix2D(center, angle, 1.0)
    rotated = cv2.warpAffine(
        gray, M, (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )
    log.debug("기울기 보정", angle=round(angle, 2))
    return rotated


# ── CLAHE ─────────────────────────────────────────────────────────────────────

def _apply_clahe(gray: np.ndarray) -> np.ndarray:
    """지역 대비 향상 — 열전사 라벨의 불균일 조명 보정."""
    clahe = cv2.createCLAHE(clipLimit=CLAHE_CLIP, tileGridSize=CLAHE_TILE)
    return clahe.apply(gray)


# ── 해상도 보정 ───────────────────────────────────────────────────────────────

def _ensure_resolution(img: np.ndarray) -> np.ndarray:
    """긴 변이 MIN_LONG_EDGE_PX 이하면 CUBIC 업스케일."""
    h, w = img.shape[:2]
    long_edge = max(h, w)
    if long_edge >= MIN_LONG_EDGE_PX:
        return img
    scale = MIN_LONG_EDGE_PX / long_edge
    new_w, new_h = int(w * scale), int(h * scale)
    log.debug("해상도 업스케일", scale=round(scale, 2), size=f"{new_w}x{new_h}")
    return cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_CUBIC)


# ── Public API ─────────────────────────────────────────────────────────────────

def preprocess_for_ocr(image_path: Path, out_path: Path) -> Path:
    """
    전처리된 이미지를 out_path에 저장하고 반환.
    실패 시 원본 경로를 그대로 반환 (파이프라인 중단 방지).
    """
    try:
        img = cv2.imread(str(image_path))
        if img is None:
            raise ValueError(f"이미지 로드 실패: {image_path}")

        # 1. 해상도 보정 (먼저 — 작은 이미지는 이후 처리가 부정확)
        img = _ensure_resolution(img)

        # 2. 그레이스케일
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

        # 3. 기울기 보정
        gray = _deskew(gray)

        # 4. CLAHE
        gray = _apply_clahe(gray)

        # 5. 미디언 블러 (노이즈 제거, 텍스트 엣지 보존)
        gray = cv2.medianBlur(gray, 3)

        # 저장 (그레이스케일 → BGR 변환 없이 직접)
        cv2.imwrite(str(out_path), gray, [cv2.IMWRITE_JPEG_QUALITY, 92])
        return out_path

    except Exception as e:
        log.warning("전처리 실패, 원본 사용", error=str(e), path=image_path.name)
        return image_path
