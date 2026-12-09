"""Persistent SQLite-backed OCR worker, runnable independently from the HTTP API."""
import asyncio
import logging
from pathlib import Path
from uuid import uuid4

from .ocr import DocumentError, process, recognize
from .store import Store

logger = logging.getLogger(__name__)


async def run(store: Store, model_dir: Path, engine=recognize, max_attempts=3, lease_seconds=90):
    token = str(uuid4())
    while True:
        store.recover(max_attempts, lease_seconds)
        item = store.claim(token)
        if item is None:
            await asyncio.sleep(.25)
            continue
        job_id = item['id']

        async def heartbeat():
            while True:
                await asyncio.sleep(max(1, lease_seconds // 3))
                if not await asyncio.to_thread(store.heartbeat, job_id, token):
                    return

        heartbeat_task = asyncio.create_task(heartbeat())
        try:
            source = Path(item['source_path'])
            if not source.is_file():
                raise DocumentError("SOURCE_FILE_MISSING")
            content = await asyncio.to_thread(source.read_bytes)
            pages = await asyncio.to_thread(process, content, item['language'], model_dir, engine)
            await asyncio.to_thread(store.finish, job_id, token, pages)
        except DocumentError as exc:
            await asyncio.to_thread(store.fail, job_id, token, exc.code, exc.code)
        except Exception:
            logger.exception("OCR worker failed for job %s", job_id)
            await asyncio.to_thread(store.fail, job_id, token, "OCR_ERROR", "Ошибка фонового распознавания")
        finally:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass


def main():
    from .settings import load_settings
    settings = load_settings()
    store = Store(settings.database_path)
    store.initialize()
    asyncio.run(run(store, settings.tessdata_path, max_attempts=settings.max_attempts,
                    lease_seconds=settings.lease_seconds))


if __name__ == "__main__":
    main()
