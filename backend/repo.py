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

    # ---- approval workflow (backend/workflow.py)
    PR_UPDATABLE = {"ref", "approval_token", "status", "status_note", "budget_line_no", "budget_reply",
                    "budget_requested_at", "budget_received_at", "approval_requested_at",
                    "decided_at", "decided_by", "decision_note"}

    def get_pr(self, id=None, ref=None, token=None) -> dict | None:
        col, val = ("id", id) if id else ("ref", ref) if ref else ("approval_token", token)
        if not val:
            return None
        with self._connect() as conn:
            row = conn.execute(f"select to_jsonb(p) - 'field_meta' from purchase_requisitions p where {col} = %s",
                               (str(val),)).fetchone()
        return row[0] if row else None

    def update_pr(self, pr_id: str, fields: dict) -> None:
        bad = set(fields) - self.PR_UPDATABLE
        if bad:
            raise ValueError(f"not updatable: {bad}")
        if fields:
            sets = ", ".join(f"{k} = %s" for k in fields)
            with self._connect() as conn:
                conn.execute(f"update purchase_requisitions set {sets} where id = %s", (*fields.values(), str(pr_id)))

    def add_event(self, pr_id: str, kind: str, detail: str | None) -> None:
        with self._connect() as conn:
            conn.execute("insert into pr_events (pr_id, kind, detail) values (%s, %s, %s)", (str(pr_id), kind, detail))

    def list_prs(self, limit: int = 200) -> list[dict]:
        with self._connect() as conn:
            prs = [r[0] for r in conn.execute(
                "select to_jsonb(p) - 'field_meta' - 'approval_token' from purchase_requisitions p "
                "where ref is not null order by created_at desc limit %s", (limit,)).fetchall()]
            ids = [p["id"] for p in prs]
            events = conn.execute("select pr_id::text, at, kind, detail from pr_events where pr_id::text = any(%s) "
                                  "order by at, id", (ids,)).fetchall() if ids else []
        by_pr = {}
        for pr_id, at, kind, detail in events:
            by_pr.setdefault(pr_id, []).append({"at": at.isoformat(), "kind": kind, "detail": detail})
        for p in prs:
            p["events"] = by_pr.get(p["id"], [])
        return prs

    def get_state(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("select value from app_state where key = %s", (key,)).fetchone()
        return row[0] if row else None

    def set_state(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute("insert into app_state (key, value) values (%s, %s) "
                         "on conflict (key) do update set value = excluded.value", (key, value))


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
