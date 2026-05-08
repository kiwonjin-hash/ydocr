"""
Thumbnail generation: resize to THUMB_MAX_PX on longest edge, save as JPEG.
전처리(deskew + CLAHE)를 적용해 OCR 정확도 향상.
Returns (thumb_path, md5_hex) for the original image.
"""
import hashlib
from pathlib import Path
from PIL import Image

from config import THUMB_DIR, THUMB_MAX_PX
from modules.logger import get_logger

log = get_logger(__name__)


def md5_of_file(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def make_thumbnail(image_path: Path) -> tuple[Path, str]:
    """
    1. MD5 계산
    2. 캐시 히트 → 즉시 반환
    3. 리사이즈 (THUMB_MAX_PX)
    4. 전처리 (deskew + CLAHE + 노이즈 제거)
    5. 저장
    """
    md5 = md5_of_file(image_path)
    thumb_path = THUMB_DIR / f"{md5}.jpg"

    if thumb_path.exists():
        return thumb_path, md5

    # 리사이즈 (PIL — LANCZOS 품질)
    tmp_path = THUMB_DIR / f"{md5}_raw.jpg"
    try:
        with Image.open(image_path) as img:
            img = img.convert("RGB")
            w, h = img.size
            scale = THUMB_MAX_PX / max(w, h)
            if scale < 1.0:
                new_w, new_h = int(w * scale), int(h * scale)
                img = img.resize((new_w, new_h), Image.LANCZOS)
            img.save(tmp_path, "JPEG", quality=90, optimize=True)

        # 전처리 적용
        from modules.preprocess import preprocess_for_ocr
        result_path = preprocess_for_ocr(tmp_path, thumb_path)

        # 전처리가 원본을 반환했다면(실패) tmp를 thumb로 이동
        if result_path == tmp_path:
            tmp_path.rename(thumb_path)
        elif result_path == image_path:
            # preprocess가 image_path를 반환한 경우(리사이즈 전 원본)
            import shutil
            shutil.copy2(tmp_path, thumb_path)

    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    log.debug("썸네일 생성", file=image_path.name, md5=md5[:8])
    return thumb_path, md5
