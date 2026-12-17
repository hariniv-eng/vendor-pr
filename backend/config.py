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

# ---- Email (approval workflow). See README "Email setup".
# "graph" = Microsoft 365 via Microsoft Graph; "log" = don't send, just log (until Graph is set up)
MAIL_PROVIDER = os.getenv("MAIL_PROVIDER", "log").strip().lower()
MAIL_FROM = os.getenv("MAIL_FROM", "").strip()            # the mailbox that sends and receives, e.g. pr-bot@company.com
MS_TENANT_ID = os.getenv("MS_TENANT_ID", "").strip()
MS_CLIENT_ID = os.getenv("MS_CLIENT_ID", "").strip()
MS_CLIENT_SECRET = os.getenv("MS_CLIENT_SECRET", "").strip()
MAIL_POLL_SECONDS = int(os.getenv("MAIL_POLL_SECONDS", "120"))  # how often replies are read


def app_base_url() -> str:
    """Public address of the app, for links in emails."""
    url = os.getenv("APP_BASE_URL", "").strip()
    if not url and os.getenv("REPLIT_DOMAINS"):        # deployed app on Replit
        url = "https://" + os.getenv("REPLIT_DOMAINS").split(",")[0].strip()
    if not url and os.getenv("REPLIT_DEV_DOMAIN"):     # Replit workspace preview
        url = "https://" + os.getenv("REPLIT_DEV_DOMAIN").strip()
    return (url or "http://localhost:8000").rstrip("/")
