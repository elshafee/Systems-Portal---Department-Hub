"""The application: its settings, its database and its routes (one module per job in routes/)."""

import hashlib
import os
import sys

from flask import Flask, request

# This app's own modules come first; the project root is only a fallback.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import activity  # noqa: F401  (records the history of every document)
import sign_in
from models import db
from routes import accounts, ai, contacts, council, letters, maintenance, portal, registers, scans, tracking
from security import init_csrf, require_secret
from services.database import add_missing_columns, connection_settings

app = Flask(__name__)
app.secret_key = require_secret("SECRET_KEY")
app.config.update(
    SESSION_COOKIE_NAME="essic_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "1" if os.environ.get("VERCEL") else "0") == "1",
    SESSION_REFRESH_EACH_REQUEST=False,  # sign_in.py decides how long a sign-in lasts
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    UPLOAD_FOLDER=config.UPLOAD_FOLDER,
    GENERATED_FOLDER=config.GENERATED_FOLDER,
    MAX_CONTENT_LENGTH=config.MAX_UPLOAD_BYTES,
)
# Pictures travel inside the letter's text field; Werkzeug's default of 500 KB per form refuses most photos.
app.request_class.max_form_memory_size = config.MAX_UPLOAD_BYTES

database_url, engine_options = connection_settings(os.environ.get("SUPABASE_DB_URL"))
app.config["SQLALCHEMY_DATABASE_URI"] = database_url
if engine_options:
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = engine_options

init_csrf(app, exempt_endpoints={"api_keep_alive"})


# ─── Static files ─────────────────────────────────────────────────────────────
# Every link carries a mark of the file's content, so browsers and Vercel's network can keep the file
# for a year, and a changed file is fetched at once because its link changes.
_file_marks = {}


def file_mark(filename):
    if filename not in _file_marks or app.debug:
        try:
            with open(os.path.join(app.static_folder, filename), "rb") as f:
                _file_marks[filename] = hashlib.sha1(f.read()).hexdigest()[:10]
        except OSError:
            return None
    return _file_marks[filename]


@app.url_defaults
def mark_static_links(endpoint, values):
    if endpoint == "static" and values.get("filename") and "v" not in values:
        mark = file_mark(values["filename"])
        if mark:
            values["v"] = mark


@app.after_request
def keep_static_files(response):
    if request.endpoint == "static" and response.status_code in (200, 304):
        known = request.args.get("v") and request.args["v"] == file_mark((request.view_args or {}).get("filename", ""))
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, s-maxage=31536000, immutable"
            if known
            else "public, max-age=3600, s-maxage=86400"
        )
    return response


@app.errorhandler(413)
def request_too_large(_error):
    return (
        '<meta charset="utf-8"><div dir="rtl" style="font:18px sans-serif;margin:15vh auto;max-width:560px">'
        "حجم الصور أو الملفات أكبر من المسموح. ارجع للخلف وصغّر الصور أو احذف بعضها ثم أعد المحاولة.<br><br>"
        '<a href="javascript:history.back()">رجوع</a></div>'
    ), 413


db.init_app(app)
with app.app_context():
    db.create_all()
    add_missing_columns(db.engine)

for module in (maintenance, portal, accounts, letters, tracking, scans, contacts, ai, registers, sign_in, council):
    module.register(app)


if __name__ == "__main__":
    app.run(
        debug=os.environ.get("FLASK_DEBUG", "1") == "1",
        host="127.0.0.1",
        port=int(os.environ.get("PORT", os.environ.get("FLASK_RUN_PORT", 5001))),
    )
