# Приложение А. Техническое задание (актуализировано)

## 1. Общие сведения
Наименование — модуль автоматического распознавания текста комплексной информационной системы управления документами. Основание — тема № 7 по дисциплине «Введение в разработку, создание и тестирование ПО». Идентификаторы исходных ФТ-01–ФТ-05 и UC-01–UC-05 сохранены; для расширений используются ФТ-06–ФТ-14.

## 2. Цели и назначение
Создание долговечного задания на распознавание, получение машиночитаемого текста по страницам, проверка, редакции, аудит событий и поиск. Приложение предоставляет REST API; Swagger UI используется для интерактивной проверки API.

## 3. Функциональные требования
- **ФТ-01 / UC-01:** загрузить PDF/PNG/JPEG; проверить сигнатуру и ограничения; сохранить исходник безопасным UUID-именем; вычислить SHA-256; зарегистрировать задание и события `FILE_UPLOADED`, `JOB_QUEUED`; ответить HTTP 202 с UUID и Location. `version_id` может задаваться системой или генерироваться. Язык по умолчанию определяется автоматически; явные rus/eng/rus+eng поддерживаются.
- **ФТ-02 / UC-02:** получить статус задания; поддержать queued, processing, succeeded, failed.
- **ФТ-03 / UC-03:** получить страницы только после успеха, иначе HTTP 409 `RESULT_NOT_READY`; сохранить выбор text_layer/OCR.
- **ФТ-04 / UC-04:** сохранять полную исправленную редакцию отдельно от оригинала, со стабильными номерами страниц.
- **ФТ-05 / UC-05:** читать редакцию по UUID.
- **ФТ-06:** вести журнал событий с FK и хронологической пагинацией.
- **ФТ-07:** обрабатывать долговечную очередь SQLite отдельным worker; не блокировать event loop и не держать транзакцию SQLite во время OCR.
- **ФТ-08:** восстанавливать задания с истёкшим lease/heartbeat, предотвращать конкурентный claim и запись результатом устаревшего worker.
- **ФТ-09:** хранить исходный файл локально безопасным автоматически созданным именем и исключать временные/осиротевшие файлы при старте API.
- **ФТ-10:** индексировать OCR-тексты и последнюю редакцию средствами SQLite FTS5; поддержать поиск по исходному и актуальному тексту.
- **ФТ-11:** web-интерфейс исключён из текущего объёма по решению пользователя; загрузка и проверка функций выполняются через REST API и Swagger UI.
- **ФТ-12:** мигрировать существующую БД без потери заданий/страниц/редакций; вести версию схемы.
- **ФТ-13:** создавать самостоятельные карточки документов и просматривать их доступные версии.
- **ФТ-14:** прикреплять новые файлы к карточке с атомарной возрастающей нумерацией; переключать/получать исходник и OCR-результат выбранной версии; удалять версию без повторного использования номера.

Ограничения: файл до 16 МиБ, PDF до 20 страниц, до 12 млн пикселей для растра, исправленная страница до 100 000 символов. Автоматическое определение поддерживает русскую и английскую письменность; принудительно доступны rus, eng, rus+eng. Максимум попыток по умолчанию 3, lease по умолчанию 90 секунд. OCR допускается повторить для всего документа. Доступ и авторизация не входят в текущий прототип.

## 4. Технологическая среда
Python 3.12, FastAPI, SQLite из стандартной библиотеки с FTS5, Tesseract/tesserocr, pypdfium2, Pillow, pytest. Swagger UI поставляется с FastAPI; отдельный frontend, Node.js и SPA-фреймворк не используются. Отдельные брокеры очередей и серверы приложений не используются.

## 5. Архитектура и технические решения

**Исходный вариант:** HTTP POST создавал задание со статусом processing, синхронно запускал OCR и возвращал готовый результат (201). База содержала jobs/pages/revisions.

**Актуальный вариант:** POST проверяет базовые свойства файла, надёжно сохраняет исходник, транзакционно регистрирует queued-задание и отвечает 202. SQLite служит персистентной очередью. Отдельный worker захватывает задание условным UPDATE, выполняет блокирующий OCR через `asyncio.to_thread`, пишет результат и события. Успех, страницы и FTS-индекс фиксируются одной транзакцией.

SQLite выбрана как лёгкое средство долговременной очереди без отдельного брокера. `worker_token` защищает от сохранения результата после передачи задания другому worker; транзакции не удерживаются на время OCR. SHA-256 служит контрольной суммой, но не заменяет version_id и не включает дедупликацию. Текст редакции хранится отдельно от исходного результата. FTS5 использует tokenizer unicode61, русская морфология не заявляется.

Актуальный стек: Python 3.12, FastAPI, SQLite (FTS5), Tesseract/tesserocr, pypdfium2, Pillow и pytest. Swagger UI поставляется FastAPI. Настройки расположены в корневом `config.json` и не содержат секретов.

## 6. База данных

`app/store.py::Store.initialize` поддерживает схему v3 через `schema_version.version`. Миграция исходной таблицы jobs меняет ограничение статуса и сохраняет существующие записи, страницы и редакции. Каждый исторический job без связи с карточкой оборачивается в отдельный документ с версией 1; прежняя схема не позволяет надёжно определить группы версий.

| Таблица | Поля и связи | Назначение |
|---|---|---|
| `schema_version` | `version INTEGER` | Версия применённой схемы. |
| `documents` | `id TEXT PK`, `name TEXT`, `next_version_no INTEGER CHECK >= 1`, `created_at TEXT` | Карточка документа и монотонный счётчик следующего номера версии. |
| `document_versions` | `id TEXT PK`, `document_id TEXT FK → documents.id`, `version_no INTEGER CHECK >= 1`, `job_id TEXT UNIQUE FK → jobs.id`, `created_at TEXT`; `UNIQUE(document_id,version_no)` | Фиксирует соответствие номера версии одному OCR-заданию. Удаление версии не уменьшает счётчик карточки. |
| `jobs` | `id TEXT PK`; version_id, language, status CHECK (queued/processing/succeeded/failed), page_count, error_code, created_at, source_path, original_filename, file_hash, file_size, attempt_count, started_at, finished_at, updated_at, heartbeat_at, worker_token | Состояние задания, метаданные, lease и безопасный путь к исходнику. Индекс `(status,created_at)`. |
| `pages` | `job_id TEXT FK → jobs.id`, `page_no INTEGER`; составной PK `(job_id,page_no)`; method, text | Исходный результат распознавания. Составной ключ не даёт сохранять повторную страницу. |
| `revisions` | `id TEXT PK`, `job_id TEXT FK → jobs.id`, `pages_json TEXT`, created_at | Снимки ручной корректировки с теми же page_no. Индекс `(job_id,created_at)`. |
| `job_events` | `id INTEGER PK`, `job_id TEXT FK → jobs.id`, event_type, old_status, new_status, level, message, details_json, created_at | Аудит обработки; индекс `(job_id,id)`. Не содержит распознанный текст. |
| `page_fts` | Виртуальная FTS5-таблица: job_id/page_no/source/revision_id UNINDEXED, text | Индекс исходного текста и последней редакции. |

Все внешние ключи включаются при открытии соединения. documents → document_versions — связь 1:N, document_versions → jobs — 1:1, jobs → pages/revisions/job_events — 1:N. FTS5 связан с jobs логическим `job_id` без FK в виртуальной таблице. Подробная ER-схема v3 представлена исходником `docs/diagrams/er-diagram.mmd` и изображениями `er-diagram.svg`/`er-diagram.png`. Mermaid-исходники use case/activity/component/state/sequence находятся в той же папке.

## 7. Алгоритмы очереди и восстановления

1. API ограничивает тело размером 16 МиБ, проверяет расширение/сигнатуру; имя исходника создаётся UUID. Файл сначала записывается во временный путь, flush/fsync и rename, затем транзакция добавляет jobs + `FILE_UPLOADED` + `JOB_QUEUED`. Ошибка БД после rename компенсируется удалением файла; сиротские файлы после аварии очищает запуск API.
2. Worker выбирает queued-запись атомарным `UPDATE … WHERE id=(SELECT …) … RETURNING`, увеличивает attempt_count, устанавливает processing и worker_token. `PROCESSING_STARTED` пишется в той же транзакции.
3. Heartbeat обновляется отдельной async-задачей независимо от Tesseract. SQL-транзакция во время распознавания не открыта. Для PDF сохраняется существующий выбор пригодного text layer или OCR по странице. При `language=auto` текстовый слой анализируется по доле кириллических/латинских букв; сканы распознаются двуязычным профилем rus+eng, язык результата определяется эвристикой по письменности.
4. Worker проверяет worker_token. В одной транзакции сохраняет pages, обновляет FTS, записывает `PAGE_PROCESSED` с page_no/method/attempt/duration_ms, переводит задачу в succeeded и пишет `JOB_SUCCEEDED`.
5. Истёкший lease считается потерянным worker. Если файл доступен и attempt_count меньше `max_attempts`, задание снова queued и пишутся `JOB_RECOVERED`/`JOB_RETRY`; иначе failed. Отсутствующий файл также переводит задание в failed. Устаревший token не может сохранить результат. По умолчанию попыток 3, lease 90 секунд; параметры находятся в config.json.
6. При загрузке версии транзакция атомарно увеличивает `documents.next_version_no`, создаёт `jobs` и `document_versions`. Конкурентные загрузки в один объект получают разные номера. Удаление версии каскадно удаляет связанный job, его страницы, редакции, события и FTS-записи, но не меняет счётчик документа.

## 8. Матрица требований и проверок

| ID | Реализация | Проверка |
|---|---|---|
| ФТ-01 / UC-01 | `app/main.py::create_job`, `Store.create`, auto language in `app/ocr.py` | `test_uc01_create`, `test_auto_version_hash_events_and_search`, `test_detect_language_by_script`, `test_real_mixed_pdf_uses_unicode_path_compatibility` |
| ФТ-02 / UC-02 | `get_job` | `test_uc02_status`, `test_uc02_missing` |
| ФТ-03 / UC-03 | `get_pages`, `app/ocr.py` | `test_uc03_pages`, `test_mixed_pdf`, `test_queued_pages_not_ready_and_persistence` |
| ФТ-04 / UC-04 | `create_revision`, `Store.revise` | `test_uc04_revision`, `test_uc04_bad_pages` |
| ФТ-05 / UC-05 | `get_revision` | `test_uc05_read_revision`, `test_uc05_unknown_revision` |
| ФТ-06 | `Store.event`, `/events` | `test_auto_version_hash_events_and_search`, `test_failed_ocr_recorded` |
| ФТ-07 | `Store.claim`, `app/worker.py::run` | async API/worker сценарии TestClient |
| ФТ-08 | `recover`, `heartbeat`, token fencing | `test_claim_is_exclusive_and_recovery`, `test_recovery_missing_source_and_attempt_limit` |
| ФТ-09 | UUID файл, hash, очистка старта API | `test_auto_version_hash_events_and_search` |
| ФТ-10 | `Store.search`/FTS5 | `test_revision_search_updates_to_latest`, `test_migration_preserves_existing_pages_and_search_index` |
| ФТ-11 | web-интерфейс исключён из объёма; используется Swagger UI | OpenAPI и ручная проверка API по `/docs` |
| ФТ-12 | миграция `Store.initialize` | `test_migration_preserves_existing_pages_and_search_index` |
| ФТ-13 | `POST/GET /documents`, detail history | `test_document_versions_are_numbered_and_delete_does_not_reuse_number`, `test_unknown_document_and_empty_name` |
| ФТ-14 | upload/list/get/delete version, monotonic atomic counter | `test_document_versions_are_numbered_and_delete_does_not_reuse_number`, `test_concurrent_version_uploads_get_distinct_numbers` |

## 9. Приёмка и фактические результаты

Проверяются API через `/docs`, `python -m pytest -q`, реальное распознавание `examples/memo.png`, смешанный PDF, миграция и сохранность данных после перезапуска.

Последний полный запуск на Python 3.12.13: **32 passed, 0 failed, 0 skipped**, одно предупреждение DeprecationWarning от Starlette/TestClient (старый alias AnyIO). Интеграционные тесты вызвали реальный Tesseract; mixed PDF автоматически распознал цифровую английскую страницу и OCR-страницу. Тесты проверяют миграцию старых jobs, конкурентную автонумерацию, удаление версии 2 и последующее создание версии 3. Для сборок tesserocr на Windows, которые не открывают tessdata из пути с кириллицей, `app/ocr.py` автоматически создаёт ASCII-копию моделей под `%SystemRoot%\Temp\coursework_tyuiu_ntm\tessdata`. Исходную версию до изменений повторно прогнать не удалось: системный `python` указывал на отсутствующую Python 3.14; полноценный прогон был проведён после создания окружения Python 3.12.13.

Recovery проверен прямым моделированием просроченного heartbeat, отсутствующего файла, исчерпания лимита и fencing token. Принудительный kill OS-процесса worker не проводился; результат не заявляется. Восстановление ждёт lease (90 секунд по умолчанию), хранение ориентировано на один локальный хост. Задание повторно распознаётся целиком.

## 10. Эксплуатация, ограничения и развитие

Установить зависимости и модели командами из корневого README. Для стандартного запуска `config.json` оставляет `embedded_worker: true`; для worker-процесса отключить этот флаг и запустить `python -m app.worker` отдельно. API и worker должны использовать один файл БД и общий каталог upload.

Сервис учебный: нет аутентификации/авторизации, распределённой очереди, retention и удалённого object storage. Полноценное восстановление таблиц PDF, объединённых ячеек и сложной структуры не реализовано и требует отдельного анализа компоновки. FTS5 не выполняет русскую морфологию. Пользовательский frontend не входит в текущий объём; для ручной проверки доступен Swagger UI.

Основные точки реализации: `app/main.py` (API и загрузка), `app/worker.py` (worker и heartbeat), `app/store.py` (миграции, транзакции, документы, версии и FTS5), `app/ocr.py` (PDF/text-layer/Tesseract), `tests/test_api.py` и `tests/test_ocr.py` (проверки). Эксперимент `scripts/ocr_experiment.py`, методика CER/WER и эталонные данные не изменялись; эксперимент после архитектурных изменений не повторялся, алгоритм распознавания не менялся.
