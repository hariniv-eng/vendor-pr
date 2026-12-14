"""Settings = defaults file (backend/settings_defaults.json) overridden by the Supabase
'settings' table. Values are never written in code."""
import json
import logging
from pathlib import Path

from backend.repo import get_repo

log = logging.getLogger("pr-app.settings")
_DEFAULTS_FILE = Path(__file__).with_name("settings_defaults.json")


def defaults() -> dict:
    data = json.loads(_DEFAULTS_FILE.read_text(encoding="utf-8"))
    return {k: str(v) for k, v in data.items() if not k.startswith("_")}


def load() -> tuple[dict, str]:
    """Return (settings, source) where source is 'database' or 'defaults'."""
    merged = defaults()
    try:
        merged.update(get_repo().get_settings())
        return merged, "database"
    except Exception as e:
        log.info("Using default settings (database unavailable: %s)", e)
        return merged, "defaults"
