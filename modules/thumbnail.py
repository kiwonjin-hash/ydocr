"""
Thumbnail generation: resize to THUMB_MAX_PX on longest edge, save as JPEG.
Returns (thumb_path, md5_hex) for the original image.
"""
import hashlib
from pathlib import Path
from PIL import Image

from config import THUMB_DIR, THUMB_MAX_PX


def md5_of_file(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def make_thumbnail(image_path: Path) -> tuple[Path, str]:
    """
    Returns (thumb_path, md5_hex).
    Skips generation if thumb already exists (cached by md5).
    """
    md5 = md5_of_file(image_path)
    thumb_path = THUMB_DIR / f"{md5}.jpg"

    if thumb_path.exists():
        return thumb_path, md5

    with Image.open(image_path) as img:
        img = img.convert("RGB")
        w, h = img.size
        scale = THUMB_MAX_PX / max(w, h)
        if scale < 1.0:
            new_w, new_h = int(w * scale), int(h * scale)
            img = img.resize((new_w, new_h), Image.LANCZOS)
        img.save(thumb_path, "JPEG", quality=85, optimize=True)

    return thumb_path, md5
