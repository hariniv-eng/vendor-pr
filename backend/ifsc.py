"""Offline IFSC → bank address lookup (no API).

Drop a CSV at data/IFSC.csv with at least IFSC, BANK, BRANCH, ADDRESS columns
(e.g. the open IFSC dataset's IFSC.csv). Without the file, the user types the address."""
import csv
import threading

from backend.config import IFSC_CSV_PATH

_index: dict | None = None
_lock = threading.Lock()


def _load() -> dict:
    global _index
    with _lock:
        if _index is None:
            _index = {}
            if IFSC_CSV_PATH.exists():
                with open(IFSC_CSV_PATH, newline="", encoding="utf-8-sig") as f:
                    for row in csv.DictReader(f):
                        row = {k.strip().upper(): (v or "").strip() for k, v in row.items() if k}
                        code = row.get("IFSC", "").upper()
                        if code:
                            parts = [row.get("BANK"), row.get("BRANCH"), row.get("ADDRESS")]
                            _index[code] = ", ".join(p for p in parts if p)
    return _index


def available() -> bool:
    return IFSC_CSV_PATH.exists()


def lookup(code: str) -> str | None:
    return _load().get((code or "").upper())
