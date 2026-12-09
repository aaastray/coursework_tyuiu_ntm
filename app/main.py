import asyncio
import hashlib
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, File, Form, HTTPException, Path as ApiPath, Query, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel, ConfigDict, Field

from .ocr import recognize
from .settings import load_settings
from .store import Store
from .worker import run as run_worker

MAX_BYTES = 16 * 1024 * 1024
Language = Literal["auto", "rus", "eng", "rus+eng"]
PREFIX = "/api/v1/ocr/jobs"
logger = logging.getLogger(__name__)


class Job(BaseModel):
    model_config = ConfigDict(title="Задание OCR", description="Состояние и метаданные задания распознавания документа.")
    id: UUID
    version_id: str
    language: Language = Field(description="При auto после успешной обработки содержит определённый язык документа.")
    status: Literal["queued", "processing", "succeeded", "failed"]
    page_count: int
    error_code: str | None
    created_at: str
    original_filename: str | None = None
    file_hash: str | None = None
    file_size: int | None = None
    attempt_count: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str | None = None


class CorrectedPage(BaseModel):
    model_config = ConfigDict(title="Исправленная страница")
    page_no: int = Field(ge=1)
    text: str = Field(max_length=100_000)


class Page(BaseModel):
    model_config = ConfigDict(title="Распознанная страница")
    page_no: int
    method: Literal["ocr", "text_layer"]
    text: str


class RevisionInput(BaseModel):
    model_config = ConfigDict(title="Данные новой редакции")
    pages: list[CorrectedPage] = Field(min_length=1, max_length=20)


class Revision(BaseModel):
    model_config = ConfigDict(title="Редакция распознанного документа")
    id: UUID
    job_id: UUID
    pages: list[CorrectedPage]
    created_at: str


class DocumentInput(BaseModel):
    model_config = ConfigDict(title="Данные карточки документа")
    name: str = Field(min_length=1, max_length=255, description="Название документа в каталоге.")


class DocumentSummary(BaseModel):
    model_config = ConfigDict(title="Карточка документа")
    id: UUID
    name: str
    next_version_no: int
    created_at: str
    latest_version_no: int | None


class DocumentVersion(BaseModel):
    model_config = ConfigDict(title="Версия документа")
    id: UUID
    document_id: UUID
    version_no: int
    job_id: UUID
    version_id: str
    original_filename: str | None
    language: Language
    status: Literal["queued", "processing", "succeeded", "failed"]
    page_count: int
    error_code: str | None
    file_hash: str | None
    file_size: int | None
    attempt_count: int
    created_at: str
    started_at: str | None
    finished_at: str | None
    updated_at: str | None
    is_latest: bool


class DocumentDetail(DocumentSummary):
    model_config = ConfigDict(title="Документ с историей версий")
    versions: list[DocumentVersion]


def create_app(db_path: Path | None = None, data_path: Path | None = None, engine=recognize,
               uploads_path: Path | None = None, start_worker: bool | None = None):
    settings = load_settings()
    store = Store(db_path or settings.database_path)
    model_dir = Path(data_path or settings.tessdata_path).resolve()
    upload_root = Path(uploads_path or settings.upload_path).resolve()
    max_attempts = settings.max_attempts
    lease_seconds = settings.lease_seconds
    if start_worker is None:
        start_worker = settings.embedded_worker

    @asynccontextmanager
    async def lifespan(app):
        upload_root.mkdir(parents=True, exist_ok=True)
        store.initialize()
        with store.connect() as db:
            known = {Path(row[0]).resolve() for row in db.execute(
                "SELECT source_path FROM jobs WHERE source_path IS NOT NULL")}
        for candidate in upload_root.iterdir():
            if candidate.name.startswith(".") and candidate.suffix == ".tmp":
                candidate.unlink(missing_ok=True)
            elif candidate.is_file() and candidate.resolve() not in known:
                candidate.unlink(missing_ok=True)
        worker = asyncio.create_task(run_worker(store, model_dir, max_attempts=max_attempts,
                                                 lease_seconds=lease_seconds, engine=engine)) if start_worker else None
        app.state.store = store
        try:
            yield
        finally:
            if worker:
                worker.cancel()
                try:
                    await worker
                except asyncio.CancelledError:
                    pass

    app = FastAPI(
        title="Модуль распознавания документов",
        summary="REST API для асинхронного распознавания PDF и изображений",
        description=("Загрузите документ, получите идентификатор задания и отслеживайте его статус. "
                     "OCR выполняется фоновым worker. Результат, события, редакции и поиск доступны через API."),
        version="2.0.0",
        lifespan=lifespan,
        openapi_tags=[
            {"name": "Задания", "description": "Создание и просмотр заданий распознавания."},
            {"name": "Документы", "description": "Карточки документов и их история версий."},
            {"name": "Версии документов", "description": "Загрузка, получение и удаление версий документа."},
            {"name": "Результаты", "description": "Страницы и исходные файлы обработанных документов."},
            {"name": "Редакции", "description": "Создание и получение исправленных текстов."},
            {"name": "Поиск", "description": "Полнотекстовый поиск SQLite FTS5."},
        ],
    )

    def require_job(job_id: UUID, complete=False):
        job = store.job(str(job_id))
        if job is None:
            raise HTTPException(404, "JOB_NOT_FOUND")
        if complete and job["status"] != "succeeded":
            raise HTTPException(409, "RESULT_NOT_READY")
        return job

    def require_document_version(document_id: UUID, version_no: int):
        version = store.document_version(str(document_id), version_no)
        if version is None:
            raise HTTPException(404, "DOCUMENT_VERSION_NOT_FOUND")
        return version

    async def save_upload(file: UploadFile):
        content = await file.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            raise HTTPException(413, "FILE_TOO_LARGE")
        filename = Path(file.filename or "document").name[:255]
        suffix = Path(filename).suffix.lower()
        if suffix not in {".pdf", ".png", ".jpg", ".jpeg"}:
            raise HTTPException(415, "UNSUPPORTED_FORMAT")
        if not (content.startswith(b"%PDF-") or content.startswith(b"\x89PNG\r\n\x1a\n") or content.startswith(b"\xff\xd8")):
            raise HTTPException(415, "UNSUPPORTED_FORMAT")
        token = uuid4().hex
        target = upload_root / f"{token}{suffix}"
        temporary = upload_root / f".{token}.tmp"
        try:
            with temporary.open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(target)
        except Exception as exc:
            temporary.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            logger.exception("Unable to persist uploaded source file")
            raise HTTPException(503, "FILE_PERSISTENCE_ERROR") from exc
        return target, filename, hashlib.sha256(content).hexdigest(), len(content)

    @app.post("/api/v1/ocr/documents", operation_id="create_document", summary="Создать объект документа",
              description="Создаёт постоянную карточку документа, в которую можно последовательно загружать новые версии.",
              tags=["Документы"], status_code=201, response_model=DocumentSummary)
    def create_document(request: DocumentInput):
        name = request.name.strip()
        if not name:
            raise HTTPException(422,"DOCUMENT_NAME_REQUIRED")
        return store.create_document(name)

    @app.get("/api/v1/ocr/documents", operation_id="list_documents", summary="Получить список документов",
             description="Возвращает карточки документов и номер их последней существующей версии.",
             tags=["Документы"], response_model=list[DocumentSummary])
    def list_documents(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        return store.documents(limit, offset)

    @app.get("/api/v1/ocr/documents/{document_id}", operation_id="get_document", summary="Получить документ и историю версий",
             description="Возвращает карточку документа и доступные версии по возрастанию номера. Удалённые версии не занимают номера повторно.",
             tags=["Документы"], response_model=DocumentDetail)
    def get_document(document_id: UUID):
        document = store.document(str(document_id))
        if document is None:
            raise HTTPException(404, "DOCUMENT_NOT_FOUND")
        return document

    @app.post("/api/v1/ocr/documents/{document_id}/versions", operation_id="create_document_version",
              summary="Загрузить новую версию документа",
              description="Прикрепляет файл к существующему объекту. Номер версии выделяется атомарно и никогда не используется повторно, даже после удаления версии.",
              tags=["Версии документов"], status_code=202, response_model=DocumentVersion,
              responses={404: {"description": "Документ не найден."},
                         413: {"description": "Файл превышает допустимый размер или лимит обработки."},
                         415: {"description": "Формат файла не поддерживается."}})
    async def create_document_version(document_id: UUID, response: Response,
                                      file: Annotated[UploadFile, File(description="Файл новой версии: PDF, PNG или JPEG.")],
                                      language: Annotated[Language, Form(description="auto определяет язык; доступны принудительные rus, eng и rus+eng.")] = "auto"):
        if store.document(str(document_id)) is None:
            raise HTTPException(404, "DOCUMENT_NOT_FOUND")
        target, filename, file_hash, file_size = await save_upload(file)
        try:
            version = store.create_document_version(str(document_id),str(target),filename,file_hash,file_size,language)
            if version is None:
                raise HTTPException(404, "DOCUMENT_NOT_FOUND")
        except HTTPException:
            target.unlink(missing_ok=True)
            raise
        except Exception as exc:
            target.unlink(missing_ok=True)
            logger.exception("Unable to create document version for %s", document_id)
            raise HTTPException(503, "VERSION_PERSISTENCE_ERROR") from exc
        response.headers["Location"] = f"/api/v1/ocr/documents/{document_id}/versions/{version['version_no']}"
        return version

    @app.get("/api/v1/ocr/documents/{document_id}/versions/{version_no}",
             operation_id="get_document_version", summary="Получить версию документа",
             description="Возвращает метаданные версии, связанное OCR-задание и признак последней доступной версии.",
             tags=["Версии документов"], response_model=DocumentVersion)
    def get_document_version(document_id: UUID, version_no: int = ApiPath(..., ge=1)):
        return require_document_version(document_id,version_no)

    @app.get("/api/v1/ocr/documents/{document_id}/versions/{version_no}/pages",
             operation_id="get_document_version_pages", summary="Получить текст версии по страницам",
             description="Возвращает распознанные страницы выбранной версии. До завершения OCR отвечает 409 RESULT_NOT_READY.",
             tags=["Версии документов"], response_model=list[Page])
    def get_document_version_pages(document_id: UUID, version_no: int = ApiPath(..., ge=1)):
        version = require_document_version(document_id,version_no)
        if version['status'] != 'succeeded':
            raise HTTPException(409,"RESULT_NOT_READY")
        return store.pages(version['job_id'])

    @app.get("/api/v1/ocr/documents/{document_id}/versions/{version_no}/source",
             operation_id="get_document_version_source", summary="Скачать исходный файл версии",
             description="Возвращает файл, загруженный в выбранную версию документа.", tags=["Версии документов"])
    def get_document_version_source(document_id: UUID, version_no: int = ApiPath(..., ge=1)):
        version = require_document_version(document_id,version_no)
        path = Path(version['source_path'] or "")
        if not path.is_file():
            raise HTTPException(404,"SOURCE_FILE_NOT_FOUND")
        return FileResponse(path,filename=version['original_filename'] or "document",content_disposition_type="inline")

    @app.delete("/api/v1/ocr/documents/{document_id}/versions/{version_no}",
                operation_id="delete_document_version", summary="Удалить версию документа",
                description="Удаляет файл, OCR-результат и редакции выбранной версии. Карточка документа и счётчик версий сохраняются.",
                tags=["Версии документов"], status_code=204,
                responses={404: {"description": "Документ или версия не найдены."}})
    def delete_document_version(document_id: UUID, version_no: int = ApiPath(..., ge=1)):
        source_path = store.delete_document_version(str(document_id),version_no)
        if source_path is None:
            raise HTTPException(404,"DOCUMENT_VERSION_NOT_FOUND")
        Path(source_path).unlink(missing_ok=True)
        return Response(status_code=204)

    @app.post(PREFIX, operation_id="create_job", summary="Создать задание",
              description="Сохраняет исходный PDF/PNG/JPEG и ставит распознавание в очередь. Возвращает HTTP 202, UUID и заголовок Location; результат будет готов позже.",
              tags=["Задания"], status_code=202, response_model=Job,
              responses={413: {"description": "Файл превышает допустимый размер или лимит обработки."},
                         415: {"description": "Формат файла не поддерживается."},
                         503: {"description": "Не удалось надёжно сохранить файл или задание."}})
    async def create_job(response: Response, file: Annotated[UploadFile, File(description="Файл PDF, PNG или JPEG (до 16 МиБ).")],
                         version_id: Annotated[str | None, Form(max_length=128, description="Идентификатор версии документа. Если не указан или оставлен пустым, создаётся автоматически.")] = None,
                         language: Annotated[Language, Form(description="Язык документа: auto определяется автоматически; при необходимости можно задать rus, eng или rus+eng.")] = "auto"):
        version_id = version_id.strip() if version_id and version_id.strip() else None
        target, filename, file_hash, file_size = await save_upload(file)
        try:
            job_id = store.create(version_id or str(uuid4()), language,
                                  str(target), filename, file_hash, file_size)
        except Exception as exc:
            target.unlink(missing_ok=True)
            logger.exception("Unable to persist uploaded job")
            raise HTTPException(503, "JOB_PERSISTENCE_ERROR") from exc
        response.headers["Location"] = f"{PREFIX}/{job_id}"
        return store.job(job_id)

    @app.get(PREFIX, response_model=list[Job], operation_id="list_jobs", summary="Получить список заданий",
             description="Возвращает задания, отсортированные по времени создания, с limit/offset пагинацией.", tags=["Задания"])
    def list_jobs(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        return store.jobs(limit, offset)

    @app.get(PREFIX + "/{id}", operation_id="get_job", summary="Получить статус задания",
             description="Возвращает актуальный статус: queued, processing, succeeded или failed.",
             tags=["Задания"], response_model=Job)
    def get_job(id: UUID):
        return require_job(id)

    @app.get(PREFIX + "/{id}/pages", operation_id="get_pages", summary="Получить распознанные страницы",
             description="Возвращает текст по страницам и способ его получения. Пока задание не завершилось успешно, возвращает 409 RESULT_NOT_READY.",
             tags=["Результаты"], response_model=list[Page])
    def get_pages(id: UUID):
        require_job(id, complete=True)
        return store.pages(str(id))

    @app.get(PREFIX + "/{id}/source", operation_id="get_source", summary="Скачать исходный документ",
             description="Возвращает сохранённый при создании задания файл.", tags=["Результаты"])
    def get_source(id: UUID):
        job = require_job(id)
        path = Path(job["source_path"] or "")
        if not path.is_file():
            raise HTTPException(404, "SOURCE_FILE_NOT_FOUND")
        return FileResponse(path, filename=job["original_filename"] or "document",
                            content_disposition_type="inline")

    @app.get(PREFIX + "/{id}/events", operation_id="get_events", summary="Получить журнал событий",
             description="Возвращает историю обработки в хронологическом порядке. Поддерживает limit и offset.", tags=["Задания"])
    def get_events(id: UUID, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
        require_job(id)
        return store.events(str(id), limit, offset)

    @app.post(PREFIX + "/{id}/revisions", operation_id="create_revision", summary="Сохранить редакцию текста",
              description="Сохраняет исправленный текст всех страниц отдельно от исходного результата. Номера страниц должны совпадать с исходными.",
              tags=["Редакции"], status_code=201, response_model=Revision)
    def create_revision(id: UUID, request: RevisionInput, response: Response):
        job = require_job(id, complete=True)
        pages = sorted(request.pages, key=lambda page: page.page_no)
        if [p.page_no for p in pages] != list(range(1, job["page_count"] + 1)):
            raise HTTPException(422, "PAGE_NUMBERS_MISMATCH")
        result = store.revise(str(id), [p.model_dump() for p in pages])
        response.headers["Location"] = f"{PREFIX}/{id}/revisions/{result['id']}"
        return result

    @app.get(PREFIX + "/{id}/revisions", operation_id="list_revisions", summary="Получить список редакций",
             description="Возвращает сохранённые редакции задания, начиная с последней.", tags=["Редакции"])
    def list_revisions(id: UUID):
        require_job(id)
        return [{**r, "pages": __import__('json').loads(r.pop('pages_json'))} for r in store.revisions(str(id))]

    @app.get(PREFIX + "/{id}/revisions/{revision}", operation_id="get_revision", summary="Получить редакцию",
             description="Возвращает сохранённую редакцию по UUID задания и UUID редакции.",
             tags=["Редакции"], response_model=Revision)
    def get_revision(id: UUID, revision: UUID):
        result = store.revision(str(id), str(revision))
        if result is None:
            raise HTTPException(404, "REVISION_NOT_FOUND")
        return result

    @app.get("/api/v1/ocr/search", operation_id="search_documents", summary="Найти текст в документах",
             description="Ищет по исходному распознанному тексту (original) либо по последней редакции с исходным текстом в качестве резерва (latest). Использует SQLite FTS5 без русской морфологии.",
             tags=["Поиск"])
    def search(q: str = Query(..., min_length=1, max_length=256, description="Поисковое выражение SQLite FTS5."),
               scope: Literal["original", "latest"] = Query("latest", description="Область поиска: исходный текст или актуальная редакция."),
               limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
        try:
            return store.search(q, scope, limit, offset)
        except Exception as exc:
            if "fts5" in str(exc).lower() or "syntax" in str(exc).lower() or "no such column" in str(exc).lower():
                raise HTTPException(422, "INVALID_SEARCH_QUERY") from exc
            raise

    def localized_openapi():
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(title=app.title, version=app.version, summary=app.summary,
                             description=app.description, routes=app.routes, tags=app.openapi_tags)
        success_descriptions = {
            "200": "Запрос выполнен успешно.",
            "201": "Редакция успешно создана.",
            "202": "Задание принято в очередь на обработку.",
        }
        for path_item in schema["paths"].values():
            for operation in path_item.values():
                if not isinstance(operation, dict) or "responses" not in operation:
                    continue
                for code, response in operation["responses"].items():
                    if response.get("description") == "Successful Response":
                        response["description"] = success_descriptions.get(code, "Запрос выполнен успешно.")
                    elif response.get("description") == "Validation Error":
                        response["description"] = "Ошибка проверки входных данных."
        generated_titles = {
            "Response List Jobs": "Список заданий",
            "Response Get Pages": "Список распознанных страниц",
        }
        for component in schema.get("components", {}).get("schemas", {}).values():
            if component.get("title") in generated_titles:
                component["title"] = generated_titles[component["title"]]
        app.openapi_schema = schema
        return schema

    app.openapi = localized_openapi
    return app


app = create_app()
