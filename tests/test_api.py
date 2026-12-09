from io import BytesIO
import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import PREFIX, create_app
from app.store import Store


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "test.sqlite3", engine=lambda *_: "Текст документа")) as api:
        yield api


def upload(client, data=None, version_id="doc-v17", language=None):
    if data is None:
        buffer = BytesIO()
        Image.new("RGB", (200, 150), "white").save(buffer, "PNG")
        data = buffer.getvalue()
    fields = {"version_id": version_id} if version_id is not None else {}
    if language is not None:
        fields["language"] = language
    return client.post(PREFIX, data=fields,
                       files={"file": ("sample.png", data, "image/png")})


def wait_status(client, job_id, status="succeeded"):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = client.get(f"{PREFIX}/{job_id}").json()
        if result["status"] == status:
            return result
        if result["status"] == "failed":
            return result
        time.sleep(.02)
    raise AssertionError(f"job {job_id} did not reach {status}")


@pytest.fixture
def job(client):
    result = upload(client)
    wait_status(client, result.json()["id"])
    return result.json()["id"]


def test_uc01_create(client):
    r = upload(client)
    assert r.status_code == 202
    assert r.json()["version_id"] == "doc-v17"
    assert r.json()["status"] in {"queued", "processing"}
    assert r.headers["location"] == f"{PREFIX}/{r.json()['id']}"
    assert wait_status(client, r.json()["id"])["page_count"] == 1


def test_uc01_unsupported(client):
    r = upload(client, b"plain text")
    assert r.status_code == 415
    assert r.json()["detail"] == "UNSUPPORTED_FORMAT"


def test_uc02_status(client, job):
    r = client.get(f"{PREFIX}/{job}")
    assert r.status_code == 200 and wait_status(client, job)["status"] == "succeeded"


def test_uc02_missing(client):
    assert client.get(f"{PREFIX}/{uuid4()}").status_code == 404


def test_uc03_pages(client, job):
    r = client.get(f"{PREFIX}/{job}/pages")
    assert r.status_code == 200
    assert r.json() == [{"page_no": 1, "method": "ocr", "text": "Текст документа"}]


def test_uc03_failed(client):
    assert upload(client, b"plain text").status_code == 415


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
        created = upload(client)
        id = created.json()["id"]
        wait_status(client, id)
    with TestClient(create_app(path)) as restarted:
        assert restarted.get(f"{PREFIX}/{id}/pages").json()[0]["text"] == "OCR"


def test_real_ocr(tmp_path):
    model_dir = Path("tessdata").resolve()
    assert (model_dir / "rus.traineddata").exists(), "Запустите scripts/setup_models.py"
    source = Path("examples/memo.png").read_bytes()
    with TestClient(create_app(tmp_path / "real.sqlite3", model_dir)) as client:
        created = upload(client, source)
        assert created.status_code == 202, created.text
        wait_status(client, created.json()["id"])
        pages = client.get(f"{PREFIX}/{created.json()['id']}/pages").json()
        assert "СЛУЖЕБНАЯ ЗАПИСКА" in pages[0]["text"].upper()


def test_real_mixed_pdf_uses_unicode_path_compatibility(tmp_path):
    model_dir = Path("tessdata").resolve()
    assert (model_dir / "rus.traineddata").exists(), "Запустите scripts/setup_models.py"
    source = Path("examples/mixed.pdf").read_bytes()
    with TestClient(create_app(tmp_path / "mixed-real.sqlite3", model_dir)) as client:
        created = client.post(PREFIX, data={"version_id": "mixed-real"},
                              files={"file": ("mixed.pdf", source, "application/pdf")})
        assert created.status_code == 202
        completed = wait_status(client, created.json()["id"])
        assert completed["status"] == "succeeded", completed
        assert completed["language"] == "rus+eng"
        pages = client.get(f"{PREFIX}/{created.json()['id']}/pages").json()
        assert [(page["page_no"], page["method"]) for page in pages] == [(1, "text_layer"), (2, "ocr")]


def test_mixed_pdf(client):
    r = client.post(PREFIX, data={"version_id": "mixed"},
                    files={"file": ("mixed.pdf", Path("examples/mixed.pdf").read_bytes())})
    assert r.status_code == 202, r.text
    wait_status(client, r.json()["id"])
    pages = client.get(r.headers["location"] + "/pages").json()
    assert [(p["page_no"], p["method"]) for p in pages] == [(1, "text_layer"), (2, "ocr")]
    assert "Digital text page" in pages[0]["text"]


def test_auto_version_hash_events_and_search(client):
    image = BytesIO()
    Image.new("RGB", (20, 20), "white").save(image, "PNG")
    data = image.getvalue()
    created = upload(client, data, version_id=None)
    assert created.status_code == 202
    job_id = created.json()["id"]
    assert len(created.json()["version_id"]) == 36
    assert created.json()["file_hash"] == hashlib.sha256(data).hexdigest()
    result = wait_status(client, job_id)
    assert result["language"] == "rus"
    events = client.get(f"{PREFIX}/{job_id}/events").json()
    assert [x["event_type"] for x in events][:3] == ["FILE_UPLOADED", "JOB_QUEUED", "PROCESSING_STARTED"]
    assert any(x["event_type"] == "JOB_SUCCEEDED" for x in events)
    assert client.get("/api/v1/ocr/search", params={"q": "Текст", "scope": "original"}).status_code == 200


def test_explicit_language_remains_supported(client):
    created = upload(client, language="eng")
    completed = wait_status(client, created.json()["id"])
    assert completed["language"] == "eng"


def test_empty_version_id_is_treated_as_omitted(client):
    created = upload(client, version_id="")
    assert created.status_code == 202
    assert len(created.json()["version_id"]) == 36
    assert wait_status(client, created.json()["id"])["status"] == "succeeded"


def test_failed_ocr_recorded(tmp_path):
    def broken_engine(*_):
        raise RuntimeError("simulated OCR failure")
    with TestClient(create_app(tmp_path / "failed.sqlite3", engine=broken_engine)) as api:
        created = upload(api)
        job_id = created.json()["id"]
        failed = wait_status(api, job_id, "failed")
        assert failed["error_code"] == "OCR_ERROR"
        assert any(e["event_type"] == "JOB_FAILED" for e in api.get(f"{PREFIX}/{job_id}/events").json())


def test_claim_is_exclusive_and_recovery(tmp_path):
    store = Store(tmp_path / "queue.sqlite3")
    store.initialize()
    source = tmp_path / "a.png"
    source.write_bytes(b"data")
    job_id = store.create("v1", "rus", str(source), "a.png", "hash", 4)
    first, second = store.claim("worker-a"), store.claim("worker-b")
    assert first["id"] == job_id and second is None
    with store.connect() as db:
        db.execute("UPDATE jobs SET heartbeat_at=datetime('now','-120 seconds') WHERE id=?", (job_id,))
    store.recover(max_attempts=3, stale_seconds=60)
    assert store.job(job_id)["status"] == "queued"
    assert any(e["event_type"] == "JOB_RECOVERED" for e in store.events(job_id, 100, 0))
    assert not store.finish(job_id, "worker-a", [{"page_no": 1, "method": "ocr", "text": "stale"}])


def test_migration_preserves_existing_pages_and_search_index(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with __import__('sqlite3').connect(path) as db:
        db.executescript("""
        CREATE TABLE jobs(id TEXT PRIMARY KEY,version_id TEXT NOT NULL,language TEXT NOT NULL,
          status TEXT NOT NULL CHECK(status IN ('processing','succeeded','failed')),
          page_count INTEGER NOT NULL DEFAULT 0,error_code TEXT,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE pages(job_id TEXT NOT NULL REFERENCES jobs(id),page_no INTEGER NOT NULL,
          method TEXT NOT NULL,text TEXT NOT NULL,PRIMARY KEY(job_id,page_no));
        CREATE TABLE revisions(id TEXT PRIMARY KEY,job_id TEXT NOT NULL REFERENCES jobs(id),
          pages_json TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO jobs(id,version_id,language,status,page_count) VALUES('old','v-old','rus','succeeded',1);
        INSERT INTO pages VALUES('old',1,'text_layer','legacy searchable content');
        """)
    store = Store(path)
    store.initialize()
    assert store.job("old")["status"] == "succeeded"
    assert store.pages("old")[0]["text"] == "legacy searchable content"
    assert store.search("searchable", "original", 10, 0)[0]["job_id"] == "old"
    legacy_document = store.document_version(store.documents()[0]["id"],1)
    assert legacy_document["job_id"] == "old" and legacy_document["version_no"] == 1


def test_revision_search_updates_to_latest(client, job):
    client.post(f"{PREFIX}/{job}/revisions", json={"pages":[{"page_no":1,"text":"cobalt revised phrase"}]})
    hits = client.get("/api/v1/ocr/search", params={"q":"cobalt", "scope":"latest"}).json()
    assert hits and hits[0]["job_id"] == job and hits[0]["source"] == "revision"


def test_queued_pages_not_ready_and_persistence(tmp_path):
    db = tmp_path / "queue.sqlite3"
    uploads = tmp_path / "uploads"
    with TestClient(create_app(db, engine=lambda *_: "Ready", uploads_path=uploads, start_worker=False)) as api:
        created = upload(api)
        job_id = created.json()["id"]
        assert api.get(f"{PREFIX}/{job_id}").json()["status"] == "queued"
        assert api.get(f"{PREFIX}/{job_id}/pages").status_code == 409
    with TestClient(create_app(db, engine=lambda *_: "Ready", uploads_path=uploads)) as restarted:
        wait_status(restarted, job_id)
        assert restarted.get(f"{PREFIX}/{job_id}/pages").json()[0]["text"] == "Ready"


def test_invalid_document_fails_in_job_status(tmp_path):
    with TestClient(create_app(tmp_path / "invalid.sqlite3", engine=lambda *_: "unused")) as api:
        created = upload(api, b"\x89PNG\r\n\x1a\n")
        job_id = created.json()["id"]
        failed = wait_status(api, job_id, "failed")
        assert failed["error_code"] == "DECODE_ERROR"
        assert api.get(f"{PREFIX}/{job_id}/pages").status_code == 409


def test_recovery_missing_source_and_attempt_limit(tmp_path):
    store = Store(tmp_path / "recovery.sqlite3")
    store.initialize()
    missing_id = store.create("v1", "rus", str(tmp_path / "gone.png"), "gone.png", "x", 1)
    store.claim("worker-1")
    with store.connect() as db:
        db.execute("UPDATE jobs SET heartbeat_at=datetime('now','-120 seconds') WHERE id=?", (missing_id,))
    store.recover(max_attempts=3, stale_seconds=60)
    assert store.job(missing_id)["status"] == "failed"
    source = tmp_path / "existing.png"
    source.write_bytes(b"data")
    retried_id = store.create("v2", "rus", str(source), "existing.png", "y", 4)
    store.claim("worker-2")
    with store.connect() as db:
        db.execute("UPDATE jobs SET heartbeat_at=datetime('now','-120 seconds'),attempt_count=3 WHERE id=?", (retried_id,))
    store.recover(max_attempts=3, stale_seconds=60)
    assert store.job(retried_id)["status"] == "failed"


def test_document_versions_are_numbered_and_delete_does_not_reuse_number(client):
    created_document = client.post("/api/v1/ocr/documents", json={"name":"Регламент"})
    assert created_document.status_code == 201
    document_id = created_document.json()["id"]

    first = upload_document_version(client, document_id)
    assert first["version_no"] == 1 and first["is_latest"] is True
    wait_status(client, first["job_id"])
    correction = client.post(f"{PREFIX}/{first['job_id']}/revisions",
                             json={"pages":[{"page_no":1,"text":"исправление версии один"}]})
    assert correction.status_code == 201

    second = upload_document_version(client, document_id)
    assert second["version_no"] == 2
    wait_status(client, second["job_id"])
    assert client.get(f"/api/v1/ocr/documents/{document_id}/versions/2/source").status_code == 200
    assert client.delete(f"/api/v1/ocr/documents/{document_id}/versions/2").status_code == 204
    assert client.get(f"{PREFIX}/{second['job_id']}").status_code == 404

    third = upload_document_version(client, document_id)
    assert third["version_no"] == 3
    detail = client.get(f"/api/v1/ocr/documents/{document_id}").json()
    assert [version["version_no"] for version in detail["versions"]] == [1,3]
    assert detail["next_version_no"] == 4 and detail["latest_version_no"] == 3
    assert detail["versions"][0]["is_latest"] is False
    revision = client.get(f"{PREFIX}/{first['job_id']}/revisions/{correction.json()['id']}")
    assert revision.status_code == 200
    assert client.get(f"/api/v1/ocr/documents/{document_id}/versions/1/pages").status_code == 200


def upload_document_version(client, document_id):
    image = BytesIO()
    Image.new("RGB", (40,30), "white").save(image,"PNG")
    response = client.post(f"/api/v1/ocr/documents/{document_id}/versions",
                           files={"file":("scan.png",image.getvalue(),"image/png")})
    assert response.status_code == 202, response.text
    return response.json()


def test_unknown_document_and_empty_name(client):
    assert client.get(f"/api/v1/ocr/documents/{uuid4()}").status_code == 404
    assert client.post("/api/v1/ocr/documents",json={"name":"   "}).status_code == 422


def test_concurrent_version_uploads_get_distinct_numbers(tmp_path):
    store = Store(tmp_path / "versions.sqlite3")
    store.initialize()
    document_id = store.create_document("Concurrent document")["id"]

    def create(number):
        return store.create_document_version(document_id, str(tmp_path / f"{number}.png"),
                                             f"{number}.png", str(number), 10, "auto")["version_no"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        numbers = list(pool.map(create, (1,2)))
    assert sorted(numbers) == [1,2]
    assert store.document(document_id)["next_version_no"] == 3


def test_swagger_uses_russian_operation_descriptions(client):
    schema = client.get("/openapi.json").json()
    operations = [operation for path in schema["paths"].values()
                  for operation in path.values() if isinstance(operation, dict) and "summary" in operation]
    assert operations
    assert all(any("А-Яа-я"[0] <= char <= "А-Яа-я"[-1] for char in op["summary"]) for op in operations)
    descriptions = [response["description"] for op in operations
                    for response in op["responses"].values()]
    assert "Successful Response" not in descriptions
    assert "Validation Error" not in descriptions
    assert not any(model.get("title", "").startswith("Response ")
                   for model in schema["components"]["schemas"].values())
    assert client.get("/").status_code == 404
    assert client.get("/static/app.js").status_code == 404
    assert "/api/v1/ocr/documents/{document_id}/versions/{version_no}" in schema["paths"]
