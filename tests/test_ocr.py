import pytest

from app.ocr import DocumentError, check_size, process, usable_text


def test_usable_text():
    assert usable_text("Достаточно длинный текст")
    assert not usable_text("7")
    assert not usable_text("Некорректный символ \ufffd")


def test_pixel_limit():
    with pytest.raises(DocumentError) as error:
        check_size(4000, 4000)
    assert error.value.status == 413


def test_corrupt_png(tmp_path):
    with pytest.raises(DocumentError) as error:
        process(b"\x89PNG\r\n\x1a\n", "rus", tmp_path)
    assert error.value.code == "DECODE_ERROR"
