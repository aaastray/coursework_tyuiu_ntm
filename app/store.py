import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


class Store:
    """SQLite persistence. Every state transition and its event share a transaction."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=15000")
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self):
        # The initial release constrained jobs.status to processing/succeeded/failed.
        # Rebuild that table transactionally before adding queued to its CHECK constraint.
        legacy = sqlite3.connect(self.path)
        try:
            existing = legacy.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()
            if existing and "'queued'" not in (existing[0] or ""):
                legacy.execute("PRAGMA foreign_keys=OFF")
                legacy.execute("PRAGMA legacy_alter_table=ON")
                legacy.execute("BEGIN IMMEDIATE")
                legacy.execute("ALTER TABLE jobs RENAME TO jobs_legacy")
                legacy.execute("""CREATE TABLE jobs (
                    id TEXT PRIMARY KEY, version_id TEXT NOT NULL, language TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued','processing','succeeded','failed')),
                    page_count INTEGER NOT NULL DEFAULT 0, error_code TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, source_path TEXT,
                    original_filename TEXT, file_hash TEXT, file_size INTEGER,
                    attempt_count INTEGER NOT NULL DEFAULT 0, started_at TEXT, finished_at TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, heartbeat_at TEXT, worker_token TEXT)""")
                legacy.execute("INSERT INTO jobs(id,version_id,language,status,page_count,error_code,created_at) "
                               "SELECT id,version_id,language,status,page_count,error_code,created_at FROM jobs_legacy")
                legacy.execute("DROP TABLE jobs_legacy")
                legacy.commit()
                legacy.execute("PRAGMA legacy_alter_table=OFF")
                legacy.execute("PRAGMA foreign_keys=ON")
        finally:
            legacy.close()
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL)")
            if not db.execute("SELECT 1 FROM schema_version").fetchone():
                db.execute("INSERT INTO schema_version VALUES(1)")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, version_id TEXT NOT NULL, language TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('queued','processing','succeeded','failed')),
                page_count INTEGER NOT NULL DEFAULT 0, error_code TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                source_path TEXT, original_filename TEXT, file_hash TEXT, file_size INTEGER,
                attempt_count INTEGER NOT NULL DEFAULT 0, started_at TEXT, finished_at TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, heartbeat_at TEXT,
                worker_token TEXT)""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
            additions = {
                "source_path": "TEXT", "original_filename": "TEXT", "file_hash": "TEXT",
                "file_size": "INTEGER", "attempt_count": "INTEGER NOT NULL DEFAULT 0",
                "started_at": "TEXT", "finished_at": "TEXT", "updated_at": "TEXT",
                "heartbeat_at": "TEXT", "worker_token": "TEXT",
            }
            for name, definition in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
            db.execute("""CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY, name TEXT NOT NULL,
                next_version_no INTEGER NOT NULL DEFAULT 1 CHECK(next_version_no >= 1),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("""CREATE TABLE IF NOT EXISTS document_versions (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                version_no INTEGER NOT NULL CHECK(version_no >= 1),
                job_id TEXT NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(document_id,version_no))""")
            db.execute("CREATE INDEX IF NOT EXISTS ix_document_versions_document ON document_versions(document_id,version_no)")
            # Preserve legacy jobs by wrapping each existing job in its own document at version 1.
            legacy_jobs = db.execute("""SELECT j.* FROM jobs j LEFT JOIN document_versions v ON v.job_id=j.id
                                       WHERE v.id IS NULL ORDER BY j.created_at,j.id""").fetchall()
            for job in legacy_jobs:
                document_id, version_id = str(uuid4()), str(uuid4())
                name = job['original_filename'] or job['version_id'] or "Документ"
                db.execute("INSERT INTO documents(id,name,next_version_no) VALUES(?,?,2)", (document_id,name))
                db.execute("INSERT INTO document_versions(id,document_id,version_no,job_id) VALUES(?,?,1,?)",
                           (version_id,document_id,job['id']))
            db.execute("""CREATE TABLE IF NOT EXISTS pages (
                job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                page_no INTEGER NOT NULL, method TEXT NOT NULL, text TEXT NOT NULL,
                PRIMARY KEY(job_id,page_no))""")
            db.execute("""CREATE TABLE IF NOT EXISTS revisions (
                id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                pages_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("""CREATE TABLE IF NOT EXISTS job_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                event_type TEXT NOT NULL, old_status TEXT, new_status TEXT, level TEXT NOT NULL,
                message TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("CREATE INDEX IF NOT EXISTS ix_jobs_status_created ON jobs(status,created_at)")
            db.execute("CREATE INDEX IF NOT EXISTS ix_events_job_id ON job_events(job_id,id)")
            db.execute("CREATE INDEX IF NOT EXISTS ix_revisions_job_created ON revisions(job_id,created_at)")
            db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS page_fts USING fts5(
                job_id UNINDEXED, page_no UNINDEXED, source UNINDEXED, revision_id UNINDEXED,
                text, tokenize='unicode61')""")
            db.execute("UPDATE schema_version SET version=3")
            # Existing databases are populated into the search index on first upgrade.
            if not db.execute("SELECT 1 FROM page_fts LIMIT 1").fetchone():
                db.execute("INSERT INTO page_fts(job_id,page_no,source,revision_id,text) "
                           "SELECT job_id,page_no,'original','',text FROM pages")

    @staticmethod
    def event(db, job_id, event_type, old=None, new=None, message='', details=None, level='INFO'):
        db.execute("INSERT INTO job_events(job_id,event_type,old_status,new_status,level,message,details_json) "
                   "VALUES(?,?,?,?,?,?,?)",
                   (job_id, event_type, old, new, level, message,
                    json.dumps(details or {}, ensure_ascii=False)))

    def create(self, version_id, language, source_path, filename, file_hash, file_size):
        job_id = str(uuid4())
        with self.connect() as db:
            db.execute("INSERT INTO jobs(id,version_id,language,status,source_path,original_filename,file_hash,file_size) "
                       "VALUES(?,?,?,'queued',?,?,?,?)",
                       (job_id, version_id, language, source_path, filename, file_hash, file_size))
            self.event(db, job_id, "FILE_UPLOADED", message="Исходный файл сохранён", details={"file_size": file_size})
            self.event(db, job_id, "JOB_QUEUED", None, "queued", "Задание поставлено в очередь")
        return job_id

    def create_document(self, name):
        document_id = str(uuid4())
        with self.connect() as db:
            db.execute("INSERT INTO documents(id,name) VALUES(?,?)", (document_id,name))
        return self.document(document_id)

    def create_document_version(self, document_id, source_path, filename, file_hash, file_size, language):
        job_id, version_id = str(uuid4()), str(uuid4())
        with self.connect() as db:
            allocated = db.execute("UPDATE documents SET next_version_no=next_version_no+1 "
                                   "WHERE id=? RETURNING next_version_no-1", (document_id,)).fetchone()
            if allocated is None:
                return None
            version_no = allocated[0]
            db.execute("INSERT INTO jobs(id,version_id,language,status,source_path,original_filename,file_hash,file_size) "
                       "VALUES(?,?,?,'queued',?,?,?,?)",
                       (job_id,version_id,language,source_path,filename,file_hash,file_size))
            db.execute("INSERT INTO document_versions(id,document_id,version_no,job_id) VALUES(?,?,?,?)",
                       (version_id,document_id,version_no,job_id))
            self.event(db,job_id,"FILE_UPLOADED",message="Исходный файл сохранён",details={"file_size":file_size})
            self.event(db,job_id,"JOB_QUEUED",None,"queued","Задание поставлено в очередь",
                       {"document_id":document_id,"version_no":version_no})
        return self.document_version(document_id,version_no)

    def documents(self, limit=50, offset=0):
        with self.connect() as db:
            return [dict(row) for row in db.execute("""SELECT d.id,d.name,d.next_version_no,d.created_at,
                (SELECT MAX(v.version_no) FROM document_versions v WHERE v.document_id=d.id) latest_version_no
                FROM documents d ORDER BY d.created_at DESC,d.id LIMIT ? OFFSET ?""",(limit,offset))]

    def document(self, document_id):
        with self.connect() as db:
            row = db.execute("""SELECT d.id,d.name,d.next_version_no,d.created_at,
                (SELECT MAX(v.version_no) FROM document_versions v WHERE v.document_id=d.id) latest_version_no
                FROM documents d WHERE d.id=?""",(document_id,)).fetchone()
            if row is None:
                return None
            result = dict(row)
            result['versions'] = [dict(version) for version in db.execute("""SELECT v.id,v.document_id,v.version_no,
                v.job_id,v.created_at,j.version_id,j.original_filename,j.language,j.status,j.page_count,j.error_code,
                j.file_hash,j.file_size,j.attempt_count,j.started_at,j.finished_at,j.updated_at,
                (v.version_no=(SELECT MAX(v2.version_no) FROM document_versions v2 WHERE v2.document_id=v.document_id)) is_latest
                FROM document_versions v JOIN jobs j ON j.id=v.job_id
                WHERE v.document_id=? ORDER BY v.version_no""",(document_id,))]
            return result

    def document_version(self, document_id, version_no):
        with self.connect() as db:
            row = db.execute("""SELECT v.id,v.document_id,v.version_no,v.job_id,v.created_at,j.version_id,
                j.original_filename,j.language,j.status,j.page_count,j.error_code,j.file_hash,j.file_size,
                j.attempt_count,j.started_at,j.finished_at,j.updated_at,j.source_path,
                (v.version_no=(SELECT MAX(v2.version_no) FROM document_versions v2 WHERE v2.document_id=v.document_id)) is_latest
                FROM document_versions v JOIN jobs j ON j.id=v.job_id
                WHERE v.document_id=? AND v.version_no=?""",(document_id,version_no)).fetchone()
            return dict(row) if row else None

    def delete_document_version(self, document_id, version_no):
        with self.connect() as db:
            row = db.execute("SELECT v.job_id,j.source_path FROM document_versions v JOIN jobs j ON j.id=v.job_id "
                             "WHERE v.document_id=? AND v.version_no=?",(document_id,version_no)).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM page_fts WHERE job_id=?",(row['job_id'],))
            db.execute("DELETE FROM jobs WHERE id=?",(row['job_id'],))
            return row['source_path']

    def claim(self, token):
        with self.connect() as db:
            row = db.execute("UPDATE jobs SET status='processing',worker_token=?,attempt_count=attempt_count+1,"
                             "started_at=CURRENT_TIMESTAMP,heartbeat_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP "
                             "WHERE id=(SELECT id FROM jobs WHERE status='queued' ORDER BY created_at,id LIMIT 1) "
                             "AND status='queued' RETURNING *", (token,)).fetchone()
            if row is None:
                return None
            self.event(db, row['id'], "PROCESSING_STARTED", "queued", "processing", "Начата обработка",
                       {"attempt": row['attempt_count']})
            return dict(row)

    def heartbeat(self, job_id, token):
        with self.connect() as db:
            return db.execute("UPDATE jobs SET heartbeat_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP "
                              "WHERE id=? AND status='processing' AND worker_token=?", (job_id, token)).rowcount == 1

    def finish(self, job_id, token, pages):
        with self.connect() as db:
            row = db.execute("SELECT status,worker_token,language FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row['status'] != 'processing' or row['worker_token'] != token:
                return False
            page_languages = {page.get('language') for page in pages if page.get('language')}
            if row['language'] == 'auto' and page_languages:
                if 'rus+eng' in page_languages or {'rus', 'eng'}.issubset(page_languages):
                    final_language = 'rus+eng'
                else:
                    final_language = next(iter(page_languages))
            else:
                final_language = row['language']
            db.execute("DELETE FROM pages WHERE job_id=?", (job_id,))
            db.execute("DELETE FROM page_fts WHERE job_id=? AND source='original'", (job_id,))
            for page in pages:
                db.execute("INSERT INTO pages VALUES(?,?,?,?)", (job_id,page['page_no'],page['method'],page['text']))
                db.execute("INSERT INTO page_fts(job_id,page_no,source,revision_id,text) VALUES(?,?,'original','',?)",
                           (job_id,page['page_no'],page['text']))
                attempt = db.execute("SELECT attempt_count FROM jobs WHERE id=?", (job_id,)).fetchone()[0]
                self.event(db, job_id, "PAGE_PROCESSED", message="Страница обработана",
                           details={"page_no": page['page_no'], "method": page['method'], "attempt": attempt,
                                    "language": page.get('language'),
                                    "duration_ms": page.get('duration_ms')})
            db.execute("UPDATE jobs SET status='succeeded',language=?,page_count=?,error_code=NULL,finished_at=CURRENT_TIMESTAMP,"
                       "updated_at=CURRENT_TIMESTAMP,heartbeat_at=NULL,worker_token=NULL WHERE id=?",
                       (final_language,len(pages),job_id))
            self.event(db, job_id, "JOB_SUCCEEDED", "processing", "succeeded", "Обработка завершена",
                       {"page_count": len(pages), "language": final_language})
            return True

    def fail(self, job_id, token, code, message=None):
        with self.connect() as db:
            row = db.execute("SELECT status,worker_token FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row['status'] != 'processing' or row['worker_token'] != token:
                return False
            db.execute("UPDATE jobs SET status='failed',error_code=?,finished_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP,"
                       "heartbeat_at=NULL,worker_token=NULL WHERE id=?", (code,job_id))
            self.event(db, job_id, "JOB_FAILED", "processing", "failed", message or code,
                       {"error_code":code}, "ERROR")
            return True

    def recover(self, max_attempts=3, stale_seconds=60):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM jobs WHERE status='processing' AND "
                               "heartbeat_at < datetime('now',?)", (f'-{stale_seconds} seconds',)).fetchall()
            for row in rows:
                old = 'processing'
                if not row['source_path'] or not Path(row['source_path']).is_file():
                    status, code = 'failed', 'SOURCE_FILE_MISSING'
                elif row['attempt_count'] >= max_attempts:
                    status, code = 'failed', 'MAX_ATTEMPTS_EXCEEDED'
                else:
                    status, code = 'queued', None
                db.execute("UPDATE jobs SET status=?,error_code=?,worker_token=NULL,heartbeat_at=NULL,updated_at=CURRENT_TIMESTAMP, "
                           "finished_at=CASE WHEN ?='failed' THEN CURRENT_TIMESTAMP ELSE finished_at END "
                           "WHERE id=? AND worker_token=?", (status,code,status,row['id'],row['worker_token']))
                self.event(db,row['id'],"JOB_RECOVERED",old,status,"Восстановление после потери worker",
                           {"attempt":row['attempt_count'],"error_code":code})
                if status == 'queued':
                    self.event(db,row['id'],"JOB_RETRY",old,status,"Задание возвращено в очередь",
                               {"attempt":row['attempt_count']})

    def job(self, job_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row) if row else None

    def jobs(self, limit=50, offset=0):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?",(limit,offset))]

    def pages(self, job_id):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT page_no,method,text FROM pages WHERE job_id=? ORDER BY page_no",(job_id,))]

    def events(self, job_id, limit, offset):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM job_events WHERE job_id=? ORDER BY id LIMIT ? OFFSET ?",(job_id,limit,offset))]

    def revise(self, job_id, pages):
        revision = str(uuid4())
        with self.connect() as db:
            db.execute("INSERT INTO revisions(id,job_id,pages_json) VALUES(?,?,?)",(revision,job_id,json.dumps(pages,ensure_ascii=False)))
            db.execute("DELETE FROM page_fts WHERE job_id=? AND source='revision'",(job_id,))
            for page in pages:
                db.execute("INSERT INTO page_fts(job_id,page_no,source,revision_id,text) VALUES(?,?,'revision',?,?)",
                           (job_id,page['page_no'],revision,page['text']))
            self.event(db,job_id,"REVISION_CREATED",message="Создана редакция",details={"revision_id":revision})
        return self.revision(job_id,revision)

    def revision(self, job_id, revision):
        with self.connect() as db:
            row = db.execute("SELECT id,job_id,pages_json,created_at FROM revisions WHERE job_id=? AND id=?",(job_id,revision)).fetchone()
            if not row: return None
            answer=dict(row); answer['pages']=json.loads(answer.pop('pages_json')); return answer

    def revisions(self, job_id):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT id,job_id,pages_json,created_at FROM revisions WHERE job_id=? ORDER BY created_at DESC,id DESC",(job_id,))]

    def search(self, query, scope, limit, offset):
        with self.connect() as db:
            selected = "original" if scope == "original" else "revision"
            sql = """SELECT j.id job_id,j.version_id,j.original_filename,f.page_no,f.source,f.revision_id,
                     snippet(page_fts,4,'<b>','</b>','…',12) snippet FROM page_fts f JOIN jobs j ON j.id=f.job_id
                     WHERE page_fts MATCH ? AND f.source=? ORDER BY j.created_at DESC LIMIT ? OFFSET ?"""
            if selected == 'revision':
                sql = """SELECT j.id job_id,j.version_id,j.original_filename,f.page_no,f.source,f.revision_id,
                         snippet(page_fts,4,'<b>','</b>','…',12) snippet FROM page_fts f JOIN jobs j ON j.id=f.job_id
                         WHERE page_fts MATCH ? AND (f.source='revision' OR (f.source='original' AND NOT EXISTS
                         (SELECT 1 FROM page_fts r WHERE r.job_id=f.job_id AND r.source='revision')))
                         ORDER BY j.created_at DESC LIMIT ? OFFSET ?"""
            return [dict(r) for r in db.execute(sql,(query,selected,limit,offset) if selected=='original' else (query,limit,offset))]
