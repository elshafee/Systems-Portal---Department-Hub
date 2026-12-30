"""Settings from the environment, and the folders where files are kept."""

import os
import tempfile

from dotenv import load_dotenv
from security import require_secret

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Real environment variables (e.g. from start_all.sh) win over the .env file
load_dotenv(os.path.join(BASE_DIR, ".env"), override=False)
load_dotenv()

# Only the temporary folder can be written to on Vercel
_default_data_dir = tempfile.gettempdir() if os.environ.get("VERCEL") == "1" else BASE_DIR
DATA_DIR = os.path.abspath(os.environ.get("DATA_DIR") or _default_data_dir)
UPLOAD_FOLDER = os.path.join(DATA_DIR, "uploads")
RESPONSES_FOLDER = os.path.join(UPLOAD_FOLDER, "responses")
GENERATED_FOLDER = os.path.join(DATA_DIR, "generated")
PREVIEWS_FOLDER = os.path.join(GENERATED_FOLDER, "previews")
for _folder in (RESPONSES_FOLDER, PREVIEWS_FOLDER):
    os.makedirs(_folder, exist_ok=True)

ALLOWED_EXT = {"docx"}
ALLOWED_RESPONSE_EXT = {"pdf", "docx", "doc", "jpg", "jpeg", "png"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def _emails(name):
    raw = os.environ.get(name, "mkhassan@horus.edu.eg,aelshafee@horus.edu.eg")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


ADMIN_EMAILS = _emails("ADMIN_EMAILS")  # administrators whose rights nobody can remove
ALLOWED_EMAILS = _emails("ALLOWED_EMAILS")  # may sign in before an administrator has added them

SUPPORT_EMAIL = os.environ.get("SUPPORT_EMAIL", "ESSIC-Support@horus.edu.eg")  # shown to anyone who needs help

GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://127.0.0.1:5000")
SSO_SECRET = require_secret("SSO_SECRET")
SYSTEM_TEMPLATE_FILENAME = os.environ.get("SYSTEM_TEMPLATE_FILENAME", "template_essic.docx")
SYSTEM_TEMPLATE_STEM = SYSTEM_TEMPLATE_FILENAME.rsplit(".", 1)[0]
