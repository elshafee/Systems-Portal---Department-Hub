"""Run with: python -m unittest discover -s tests -t ."""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_folder = tempfile.mkdtemp(prefix="diwan-tests-")

# A throwaway database and folder. Set before the app is imported: these win over any .env file.
os.environ.update(
    SECRET_KEY="test-only-secret-key-0123456789abcdef",
    SSO_SECRET="test-only-sso-secret-0123456789abcdef",
    CRON_SECRET="test-only-cron",
    SUPABASE_DB_URL=f"sqlite:///{_folder}/test.db",
    DATA_DIR=_folder,
    ADMIN_EMAILS="admin@example.edu",
    ALLOWED_EMAILS="admin@example.edu",
    ONEDRIVE_SHARE_URL="",
    ONEDRIVE_PREVIEW_SHARE_URL="",
    SMTP_HOST="",
    SMTP_USER="",
    SMTP_PASSWORD="",
)
sys.path.insert(0, str(ROOT / "core_app"))
