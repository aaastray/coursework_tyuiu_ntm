import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, version_id TEXT NOT NULL, language TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('processing','succeeded','failed')),
    page_count INTEGER NOT NULL DEFAULT 0, error_code TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS pages (
    job_id TEXT NOT NULL REFERENCES jobs(id), page_no INTEGER NOT NULL,
    method TEXT NOT NULL, text TEXT NOT NULL, PRIMARY KEY(job_id,page_no)
);
CREATE TABLE IF NOT EXISTS revisions (
    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
    pages_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        with self.connect() as db:
            db.executescript(SCHEMA)

    def start(self, version_id, language):
        id = str(uuid4())
        with self.connect() as db:
            db.execute("INSERT INTO jobs(id,version_id,language,status) VALUES(?,?,?,'processing')",
                       (id, version_id, language))
        return id

    def finish(self, id, pages):
        with self.connect() as db:
            db.executemany("INSERT INTO pages VALUES(?,?,?,?)",
                           [(id, page["page_no"], page["method"], page["text"]) for page in pages])
            db.execute("UPDATE jobs SET status='succeeded', page_count=? WHERE id=?", (len(pages), id))

    def fail(self, id, code):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='failed', error_code=? WHERE id=?", (code, id))

    def job(self, id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (id,)).fetchone()
            return dict(row) if row else None

    def pages(self, id):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT page_no,method,text FROM pages WHERE job_id=? ORDER BY page_no", (id,))]

    def revise(self, id, pages):
        revision = str(uuid4())
        with self.connect() as db:
            db.execute("INSERT INTO revisions(id,job_id,pages_json) VALUES(?,?,?)",
                       (revision, id, json.dumps(pages, ensure_ascii=False)))
        return self.revision(id, revision)

    def revision(self, id, revision):
        with self.connect() as db:
            row = db.execute("SELECT id,job_id,pages_json,created_at FROM revisions WHERE job_id=? AND id=?",
                             (id, revision)).fetchone()
            if row is None:
                return None
            answer = dict(row)
            answer["pages"] = json.loads(answer.pop("pages_json"))
            return answer
