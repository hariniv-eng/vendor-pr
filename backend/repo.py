"""Supabase access (server-side only, service-role key)."""
from backend import config


class NotConfigured(RuntimeError):
    pass


class SupabaseRepo:
    def __init__(self, url: str, key: str, bucket: str):
        from supabase import create_client
        self.client = create_client(url, key)
        self.bucket = bucket

    def get_settings(self) -> dict:
        rows = self.client.table("settings").select("key,value").execute().data
        return {r["key"]: r["value"] for r in rows}

    def upload(self, path: str, data: bytes, mime: str) -> None:
        self.client.storage.from_(self.bucket).upload(path, data, {"content-type": mime, "upsert": "false"})

    def remove(self, paths: list[str]) -> None:
        if paths:
            self.client.storage.from_(self.bucket).remove(paths)

    def submit(self, payload: dict) -> dict:
        return self.client.rpc("submit_pr", {"p": payload}).execute().data


_repo = None


def get_repo():
    global _repo
    if _repo is None:
        if not config.SUPABASE_URL or not config.SUPABASE_KEY:
            raise NotConfigured("Supabase is not configured. Copy .env.example to .env and fill it in.")
        _repo = SupabaseRepo(config.SUPABASE_URL, config.SUPABASE_KEY, config.SUPABASE_BUCKET)
    return _repo
