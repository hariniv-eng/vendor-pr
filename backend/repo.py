"""Database + file storage (server-side only).

Database: PostgreSQL from DATABASE_URL (Replit's built-in database). The schema in
database/schema.sql is applied automatically the first time the app connects.
Files: Replit App Storage when running on Replit, otherwise the local folder data/uploads/.
"""
import json
import threading
from pathlib import Path

from backend import config


class NotConfigured(RuntimeError):
    pass


# --------------------------------------------------------------------------- file storage
class LocalStorage:
    """Files in a folder on this computer (for running the app on a PC)."""

    def __init__(self, root: Path):
        self.root = root

    def upload(self, path: str, data: bytes, mime: str) -> None:
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            raise FileExistsError(path)
        dest.write_bytes(data)

    def remove(self, paths: list[str]) -> None:
        for p in paths:
            (self.root / p).unlink(missing_ok=True)


class ReplitStorage:
    """Replit App Storage (Object Storage). Needs a bucket: Tools → App Storage → Create bucket."""

    def __init__(self):
        from replit.object_storage import Client
        self.client = Client()

    def upload(self, path: str, data: bytes, mime: str) -> None:
        self.client.upload_from_bytes(path, data)

    def remove(self, paths: list[str]) -> None:
        for p in paths:
            self.client.delete(p, ignore_not_found=True)


def make_storage():
    if config.FILE_STORAGE == "replit":
        try:
            return ReplitStorage()
        except Exception as e:
            raise NotConfigured(f"Replit App Storage is not set up ({e}). "
                                "Open Tools → App Storage in Replit and create a bucket.")
    return LocalStorage(config.UPLOAD_DIR)


# --------------------------------------------------------------------------- database
class PostgresRepo:
    def __init__(self, url: str, storage):
        import psycopg  # noqa: F401  (fail early if the driver is missing)
        self.url = url
        self.storage = storage
        with self._connect() as conn:  # create / update the tables (safe to re-run)
            conn.execute(config.SCHEMA_FILE.read_text(encoding="utf-8"))

    def _connect(self):
        import psycopg
        return psycopg.connect(self.url, connect_timeout=5)

    def get_settings(self) -> dict:
        with self._connect() as conn:
            return dict(conn.execute("select key, value from settings").fetchall())

    def upload(self, path: str, data: bytes, mime: str) -> None:
        self.storage.upload(path, data, mime)

    def remove(self, paths: list[str]) -> None:
        if paths:
            self.storage.remove(paths)

    def submit(self, payload: dict) -> dict:
        with self._connect() as conn:  # one transaction: commits on success, rolls back on error
            row = conn.execute("select submit_pr(%s::jsonb)", (json.dumps(payload),)).fetchone()
        return row[0]


_repo = None
_lock = threading.Lock()


def get_repo():
    global _repo
    with _lock:
        if _repo is None:
            if not config.DATABASE_URL:
                raise NotConfigured("Database is not configured: DATABASE_URL is missing. On Replit, add a "
                                    "PostgreSQL database (Tools → Database). On a PC, put DATABASE_URL in .env.")
            _repo = PostgresRepo(config.DATABASE_URL, make_storage())
        return _repo
