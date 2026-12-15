import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# PostgreSQL connection string. On Replit it is set automatically when a database is added.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SCHEMA_FILE = ROOT / "database" / "schema.sql"
# Where uploaded files go: "replit" (Replit App Storage) or "local" (UPLOAD_DIR folder).
# Default: Replit App Storage when running on Replit, the local folder elsewhere.
FILE_STORAGE = os.getenv("FILE_STORAGE", "replit" if os.getenv("REPL_ID") else "local").strip().lower()
UPLOAD_DIR = ROOT / os.getenv("UPLOAD_DIR", "data/uploads")
IFSC_CSV_PATH = ROOT / os.getenv("IFSC_CSV_PATH", "data/IFSC.csv")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "10")) * 1024 * 1024
FRONTEND_DIR = ROOT / "frontend"
