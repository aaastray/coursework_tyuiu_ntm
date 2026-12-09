from io import BytesIO
from functools import lru_cache
from pathlib import Path
import os
import shutil
from threading import Lock
from time import perf_counter
from typing import Callable

import pypdfium2 as pdfium
from PIL import Image, ImageOps, UnidentifiedImageError
from tesserocr import OEM, PSM, PyTessBaseAPI

_PDF_LOCK = Lock()
MAX_PAGES = 20
MAX_PIXELS = 12_000_000


class DocumentError(ValueError):
    def __init__(self, code: str, status: int = 422):
        self.code = code
        self.status = status


def check_size(width: int, height: int) -> None:
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
        raise DocumentError("IMAGE_TOO_LARGE", 413)


def usable_text(text: str) -> bool:
    return sum(c.isalnum() for c in text) >= 12 and "\ufffd" not in text


def detect_language(text: str) -> str:
    """Classify Russian/English text by script; mixed/insufficient evidence stays bilingual."""
    cyrillic = sum("\u0400" <= char <= "\u052f" for char in text)
    latin = sum("a" <= char.lower() <= "z" for char in text)
    total = cyrillic + latin
    if total < 5:
        return "rus+eng"
    if cyrillic / total >= 0.8:
        return "rus"
    if latin / total >= 0.8:
        return "eng"
    return "rus+eng"


@lru_cache(maxsize=8)
def _tesserocr_data_path(configured_path: str) -> Path:
    """Use an ASCII-only mirror for tesserocr builds that mishandle Unicode paths on Windows."""
    source = Path(configured_path).resolve()
    if os.name != "nt" or str(source).isascii():
        return source
    windows_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    mirror = windows_root / "Temp" / "coursework_tyuiu_ntm" / "tessdata"
    mirror.mkdir(parents=True, exist_ok=True)
    for model in source.glob("*.traineddata"):
        target = mirror / model.name
        if not target.exists() or target.stat().st_size != model.stat().st_size or \
                target.stat().st_mtime_ns < model.stat().st_mtime_ns:
            shutil.copy2(model, target)
    return mirror


def recognize(image: Image.Image, language: str, data: Path) -> str:
    gray = ImageOps.autocontrast(ImageOps.grayscale(image))
    data_path = _tesserocr_data_path(str(data))
    with PyTessBaseAPI(path=str(data_path), lang=language, oem=OEM.LSTM_ONLY,
                      psm=PSM.AUTO) as engine:
        engine.SetImage(gray)
        engine.SetSourceResolution(200)
        return engine.GetUTF8Text().strip()


def process(content: bytes, language: str, data: Path,
            engine: Callable = recognize) -> list[dict]:
    if content.startswith(b"%PDF-"):
        with _PDF_LOCK:
            return read_pdf(content, language, data, engine)
    if not content.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8")):
        raise DocumentError("UNSUPPORTED_FORMAT", 415)
    try:
        with Image.open(BytesIO(content)) as image:
            check_size(*image.size)
            raster = ImageOps.exif_transpose(image).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise DocumentError("DECODE_ERROR") from exc
    started = perf_counter()
    ocr_language = "rus+eng" if language == "auto" else language
    text = engine(raster, ocr_language, data)
    return [{"page_no": 1, "method": "ocr", "text": text,
             "language": detect_language(text) if language == "auto" else language,
             "duration_ms": round((perf_counter() - started) * 1000, 2)}]


def read_pdf(content: bytes, language: str, data: Path, engine: Callable) -> list[dict]:
    result = []
    try:
        document = pdfium.PdfDocument(content)
        try:
            if len(document) == 0:
                raise DocumentError("EMPTY_PDF")
            if len(document) > MAX_PAGES:
                raise DocumentError("TOO_MANY_PAGES", 413)
            for i in range(len(document)):
                with_page(document, i, result, language, data, engine)
        finally:
            document.close()
    except pdfium.PdfiumError as exc:
        raise DocumentError("DECODE_ERROR") from exc
    return result


def with_page(document, index, result, language, data, engine):
    started = perf_counter()
    page = document[index]
    try:
        text_page = page.get_textpage()
        try:
            text = text_page.get_text_bounded().strip()
        finally:
            text_page.close()
        method = "text_layer"
        page_language = detect_language(text) if language == "auto" else language
        if not usable_text(text):
            scale = 200 / 72
            width, height = page.get_size()
            check_size(int(width * scale + 1), int(height * scale + 1))
            bitmap = page.render(scale=scale)
            try:
                raster = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
            ocr_language = "rus+eng" if language == "auto" else language
            text = engine(raster, ocr_language, data)
            page_language = detect_language(text) if language == "auto" else language
            method = "ocr"
        result.append({"page_no": index + 1, "method": method, "text": text, "language": page_language,
                       "duration_ms": round((perf_counter() - started) * 1000, 2)})
    finally:
        page.close()
