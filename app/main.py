import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from .ocr import DocumentError, process, recognize
from .store import Store

MAX_BYTES = 16 * 1024 * 1024
Language = Literal["rus", "eng", "rus+eng"]
PREFIX = "/api/v1/ocr/jobs"


class Job(BaseModel):
    id: UUID
    version_id: str
    language: Language
    status: Literal["processing", "succeeded", "failed"]
    page_count: int
    error_code: str | None
    created_at: str


class CorrectedPage(BaseModel):
    page_no: int = Field(ge=1)
    text: str = Field(max_length=100_000)


class Page(BaseModel):
    page_no: int
    method: Literal["ocr", "text_layer"]
    text: str


class RevisionInput(BaseModel):
    pages: list[CorrectedPage] = Field(min_length=1, max_length=20)


class Revision(BaseModel):
    id: UUID
    job_id: UUID
    pages: list[CorrectedPage]
    created_at: str


def create_app(db_path: Path | None = None, data_path: Path | None = None, engine=recognize):
    store = Store(db_path or Path(os.getenv("OCR_DB_PATH", "var/ocr.sqlite3")))
    model_dir = data_path or Path(os.getenv("TESSDATA_PATH", "tessdata")).resolve()

    @asynccontextmanager
    async def lifespan(app):
        store.initialize()
        yield

    app = FastAPI(title="Модуль распознавания документов", version="1.0.0", lifespan=lifespan)

    def require_job(id: UUID, complete=False):
        job = store.job(str(id))
        if job is None:
            raise HTTPException(404, "JOB_NOT_FOUND")
        if complete and job["status"] != "succeeded":
            raise HTTPException(409, "RESULT_NOT_READY")
        return job

    @app.post(PREFIX, operation_id="create_job", status_code=201, response_model=Job,
              responses={413: {"description": "Превышен лимит"},
                         415: {"description": "Неподдерживаемый формат"},
                         503: {"description": "Движок недоступен"}})
    def create_job(response: Response, file: Annotated[UploadFile, File()],
                   version_id: Annotated[str, Form(min_length=1, max_length=128)],
                   language: Annotated[Language, Form()] = "rus"):
        content = file.file.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            raise HTTPException(413, "FILE_TOO_LARGE")
        if not version_id.strip():
            raise HTTPException(422, "EMPTY_VERSION_ID")
        id = store.start(version_id.strip(), language)
        try:
            pages = process(content, language, model_dir, engine)
        except DocumentError as exc:
            store.fail(id, exc.code)
            raise HTTPException(exc.status, {"code": exc.code, "job_id": id}) from exc
        except RuntimeError as exc:
            store.fail(id, "OCR_ERROR")
            logging.getLogger(__name__).exception("OCR failed for job %s", id)
            raise HTTPException(503, {"code": "OCR_ERROR", "job_id": id}) from exc
        store.finish(id, pages)
        response.headers["Location"] = f"{PREFIX}/{id}"
        return store.job(id)

    @app.get(PREFIX + "/{id}", operation_id="get_job", response_model=Job,
             responses={404: {"description": "Задание отсутствует"}})
    def get_job(id: UUID):
        return require_job(id)

    @app.get(PREFIX + "/{id}/pages", operation_id="get_pages", response_model=list[Page],
             responses={404: {"description": "Задание отсутствует"},
                        409: {"description": "Результат недоступен"}})
    def get_pages(id: UUID):
        require_job(id, complete=True)
        return store.pages(str(id))

    @app.post(PREFIX + "/{id}/revisions", operation_id="create_revision", status_code=201,
              response_model=Revision, responses={404: {"description": "Задание отсутствует"},
                                                  409: {"description": "Результат недоступен"}})
    def create_revision(id: UUID, request: RevisionInput, response: Response):
        job = require_job(id, complete=True)
        pages = sorted(request.pages, key=lambda page: page.page_no)
        if [p.page_no for p in pages] != list(range(1, job["page_count"] + 1)):
            raise HTTPException(422, "PAGE_NUMBERS_MISMATCH")
        result = store.revise(str(id), [p.model_dump() for p in pages])
        response.headers["Location"] = f"{PREFIX}/{id}/revisions/{result['id']}"
        return result

    @app.get(PREFIX + "/{id}/revisions/{revision}", operation_id="get_revision",
             response_model=Revision, responses={404: {"description": "Редакция отсутствует"}})
    def get_revision(id: UUID, revision: UUID):
        result = store.revision(str(id), str(revision))
        if result is None:
            raise HTTPException(404, "REVISION_NOT_FOUND")
        return result

    return app


app = create_app()
