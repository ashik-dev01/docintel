"""OCR for scanned pages and photos (Tesseract 5 + OpenCV pre-processing).

Poor-quality input is handled with an adaptive strategy:
  1. grayscale -> upscale small images -> deskew (projection-profile search)
  2. OCR the cleaned grayscale image
  3. if mean word confidence is below the threshold, try heavier variants
     (denoise + adaptive threshold, sharpen + Otsu) and keep the best result.
Every result carries a confidence score so low-quality pages are flagged for review
instead of silently producing bad data.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass

import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageOps

from ..config import get_settings
from .layout import words_to_text

log = logging.getLogger(__name__)

# Protect against decompression bombs (a 1 KB file that expands to gigapixels).
Image.MAX_IMAGE_PIXELS = 180_000_000

TESS_CONFIG = "--oem 1 --psm 6 -c preserve_interword_spaces=1"


@dataclass
class OcrResult:
    text: str
    confidence: float  # mean word confidence 0..100
    variant: str


def _to_gray(img: Image.Image) -> np.ndarray:
    img = ImageOps.exif_transpose(img)  # respect phone-camera orientation
    if img.mode not in ("L", "RGB"):
        img = img.convert("RGB")
    arr = np.array(img)
    if arr.ndim == 3:
        arr = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    return arr


def _upscale(gray: np.ndarray, min_width: int = 1600) -> np.ndarray:
    h, w = gray.shape[:2]
    if w >= min_width:
        return gray
    factor = min(3.0, min_width / max(w, 1))
    return cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)


def estimate_skew(gray: np.ndarray, max_angle: float = 6.0, step: float = 0.25) -> float:
    """Find the rotation (degrees) that makes text rows most horizontal.

    Projection-profile method: when text lines are horizontal the row sums of the
    binarised image have maximum variance. Robust for documents, cheap on a
    down-scaled copy."""
    small = gray
    if gray.shape[1] > 1000:
        scale = 1000 / gray.shape[1]
        small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    _, bw = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h, w = bw.shape
    center = (w / 2, h / 2)
    best_angle, best_score = 0.0, -1.0
    for angle in np.arange(-max_angle, max_angle + step, step):
        m = cv2.getRotationMatrix2D(center, float(angle), 1.0)
        rotated = cv2.warpAffine(bw, m, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        score = float(np.var(rotated.sum(axis=1, dtype=np.float64)))
        if score > best_score:
            best_score, best_angle = score, float(angle)
    return best_angle


def _rotate(gray: np.ndarray, angle: float) -> np.ndarray:
    if abs(angle) < 0.2:
        return gray
    h, w = gray.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=255)


def _fix_orientation(gray: np.ndarray) -> np.ndarray:
    """Correct 90/180/270 degree rotations using Tesseract OSD (best effort)."""
    try:
        osd = pytesseract.image_to_osd(gray, config="--psm 0", output_type=pytesseract.Output.DICT)
        rot = int(osd.get("rotate", 0))
        if osd.get("orientation_conf", 0) < 2.0 or rot == 0:
            return gray
        code = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        return cv2.rotate(gray, code[rot]) if rot in code else gray
    except Exception:  # OSD fails on pages with very little text - that's fine
        return gray


def _run_tesseract(img: np.ndarray, lang: str) -> tuple[str, float]:
    data = pytesseract.image_to_data(img, lang=lang, config=TESS_CONFIG, output_type=pytesseract.Output.DICT)
    words: list[tuple[float, float, float, float, str]] = []
    confs: list[float] = []
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        conf = float(data["conf"][i])
        if not word or conf < 0:
            continue
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        words.append((float(x), float(y), float(x + w), float(y + h), word))
        confs.append(conf)
    text = words_to_text(words)
    mean_conf = float(np.mean(confs)) if confs else 0.0
    return text, mean_conf


def ocr_image(img: Image.Image, lang: str | None = None) -> OcrResult:
    settings = get_settings()
    lang = lang or settings.ocr_languages
    gray = _to_gray(img)
    gray = _upscale(gray)
    gray = _fix_orientation(gray)
    gray = _rotate(gray, estimate_skew(gray))

    text, conf = _run_tesseract(gray, lang)
    best = OcrResult(text, conf, "gray")
    if conf >= settings.low_ocr_confidence + 15:
        return best

    # Fallback variants for noisy / low-contrast / blurred scans.
    denoised = cv2.fastNlMeansDenoising(gray, None, h=12, templateWindowSize=7, searchWindowSize=21)
    adaptive = cv2.adaptiveThreshold(denoised, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)
    blur = cv2.GaussianBlur(gray, (0, 0), 3)
    sharp = cv2.addWeighted(gray, 1.6, blur, -0.6, 0)
    _, otsu = cv2.threshold(sharp, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    for name, variant in (("denoise+adaptive", adaptive), ("sharpen+otsu", otsu)):
        t, c = _run_tesseract(variant, lang)
        if c > best.confidence and len(t) >= 0.5 * len(best.text):
            best = OcrResult(t, c, name)
    return best


def ocr_image_bytes(png_bytes: bytes) -> tuple[str, float]:
    """Top-level helper so it can run inside a ProcessPoolExecutor."""
    with Image.open(io.BytesIO(png_bytes)) as img:
        res = ocr_image(img)
    return res.text, res.confidence


def load_image_frames(data: bytes) -> list[Image.Image]:
    """All frames of an image (multi-page TIFF -> several frames)."""
    from PIL import ImageSequence

    img = Image.open(io.BytesIO(data))
    img.load()
    frames = [frame.copy() for frame in ImageSequence.Iterator(img)]
    return frames or [img]
