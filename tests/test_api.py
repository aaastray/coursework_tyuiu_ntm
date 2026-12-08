from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import PREFIX, create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "test.sqlite3", engine=lambda *_: "Текст документа")) as api:
        yield api


def upload(client, data=None):
    if data is None:
        buffer = BytesIO()
        Image.new("RGB", (200, 150), "white").save(buffer, "PNG")
        data = buffer.getvalue()
    return client.post(PREFIX, data={"version_id": "doc-v17"},
                       files={"file": ("sample.png", data, "image/png")})


@pytest.fixture
def job(client):
    return upload(client).json()["id"]


def test_uc01_create(client):
    r = upload(client)
    assert r.status_code == 201
    assert r.json()["version_id"] == "doc-v17"
    assert r.json()["status"] == "succeeded"
    assert r.json()["page_count"] == 1
    assert r.headers["location"] == f"{PREFIX}/{r.json()['id']}"


def test_uc01_unsupported(client):
    r = upload(client, b"plain text")
    assert r.status_code == 415
    assert r.json()["detail"]["code"] == "UNSUPPORTED_FORMAT"
    assert client.get(f"{PREFIX}/{r.json()['detail']['job_id']}").json()["status"] == "failed"


def test_uc02_status(client, job):
    r = client.get(f"{PREFIX}/{job}")
    assert r.status_code == 200 and r.json()["status"] == "succeeded"


def test_uc02_missing(client):
    assert client.get(f"{PREFIX}/{uuid4()}").status_code == 404


def test_uc03_pages(client, job):
    r = client.get(f"{PREFIX}/{job}/pages")
    assert r.status_code == 200
    assert r.json() == [{"page_no": 1, "method": "ocr", "text": "Текст документа"}]


def test_uc03_failed(client):
    id = upload(client, b"plain text").json()["detail"]["job_id"]
    assert client.get(f"{PREFIX}/{id}/pages").status_code == 409


def test_uc04_revision(client, job):
    r = client.post(f"{PREFIX}/{job}/revisions",
                    json={"pages": [{"page_no": 1, "text": "Исправлено"}]})
    assert r.status_code == 201
    assert r.json()["pages"][0]["text"] == "Исправлено"
    assert client.get(f"{PREFIX}/{job}/pages").json()[0]["text"] == "Текст документа"


def test_uc04_bad_pages(client, job):
    r = client.post(f"{PREFIX}/{job}/revisions",
                    json={"pages": [{"page_no": 2, "text": "Ошибка"}]})
    assert r.status_code == 422 and r.json()["detail"] == "PAGE_NUMBERS_MISMATCH"


def test_uc05_read_revision(client, job):
    created = client.post(f"{PREFIX}/{job}/revisions",
                          json={"pages": [{"page_no": 1, "text": "Исправлено"}]})
    r = client.get(created.headers["location"])
    assert r.status_code == 200 and r.json() == created.json()


def test_uc05_unknown_revision(client, job):
    assert client.get(f"{PREFIX}/{job}/revisions/{uuid4()}").status_code == 404


def test_persistence(tmp_path):
    path = tmp_path / "persistent.sqlite3"
    with TestClient(create_app(path, engine=lambda *_: "OCR")) as client:
        id = upload(client).json()["id"]
    with TestClient(create_app(path)) as restarted:
        assert restarted.get(f"{PREFIX}/{id}/pages").json()[0]["text"] == "OCR"


def test_real_ocr(tmp_path):
    model_dir = Path("tessdata").resolve()
    assert (model_dir / "rus.traineddata").exists(), "Запустите scripts/setup_models.py"
    source = Path("examples/memo.png").read_bytes()
    with TestClient(create_app(tmp_path / "real.sqlite3", model_dir)) as client:
        created = upload(client, source)
        assert created.status_code == 201, created.text
        pages = client.get(f"{PREFIX}/{created.json()['id']}/pages").json()
        assert "СЛУЖЕБНАЯ ЗАПИСКА" in pages[0]["text"].upper()


def test_mixed_pdf(client):
    r = client.post(PREFIX, data={"version_id": "mixed"},
                    files={"file": ("mixed.pdf", Path("examples/mixed.pdf").read_bytes())})
    assert r.status_code == 201, r.text
    pages = client.get(r.headers["location"] + "/pages").json()
    assert [(p["page_no"], p["method"]) for p in pages] == [(1, "text_layer"), (2, "ocr")]
    assert "Digital text page" in pages[0]["text"]
