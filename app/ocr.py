from io import BytesIO
from pathlib import Path
from threading import Lock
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


def recognize(image: Image.Image, language: str, data: Path) -> str:
    gray = ImageOps.autocontrast(ImageOps.grayscale(image))
    with PyTessBaseAPI(path=str(data), lang=language, oem=OEM.LSTM_ONLY,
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
    return [{"page_no": 1, "method": "ocr", "text": engine(raster, language, data)}]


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
    page = document[index]
    try:
        text_page = page.get_textpage()
        try:
            text = text_page.get_text_bounded().strip()
        finally:
            text_page.close()
        method = "text_layer"
        if not usable_text(text):
            scale = 200 / 72
            width, height = page.get_size()
            check_size(int(width * scale + 1), int(height * scale + 1))
            bitmap = page.render(scale=scale)
            try:
                raster = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
            text = engine(raster, language, data)
            method = "ocr"
        result.append({"page_no": index + 1, "method": method, "text": text})
    finally:
        page.close()
