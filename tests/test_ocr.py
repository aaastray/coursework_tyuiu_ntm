import pytest

from app.ocr import DocumentError, check_size, detect_language, process, usable_text


def test_usable_text():
    assert usable_text("Достаточно длинный текст")
    assert not usable_text("7")
    assert not usable_text("Некорректный символ \ufffd")


def test_detect_language_by_script():
    assert detect_language("Это русский документ с длинным текстом") == "rus"
    assert detect_language("This is an English document with enough words") == "eng"
    assert detect_language("Русский текст and English words together") == "rus+eng"
    assert detect_language("12345 !?") == "rus+eng"


def test_pixel_limit():
    with pytest.raises(DocumentError) as error:
        check_size(4000, 4000)
    assert error.value.status == 413


def test_corrupt_png(tmp_path):
    with pytest.raises(DocumentError) as error:
        process(b"\x89PNG\r\n\x1a\n", "rus", tmp_path)
    assert error.value.code == "DECODE_ERROR"
