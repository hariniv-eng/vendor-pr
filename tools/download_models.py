"""Download the accurate (medium) OCR models once, so the app then runs fully offline.

    python tools/download_models.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.ocr import engine  # noqa: E402

engine.warm_up()
print("OCR models ready.")
