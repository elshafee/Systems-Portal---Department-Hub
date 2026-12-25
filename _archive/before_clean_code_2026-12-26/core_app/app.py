import base64
import hashlib
import io
import json
import os
import re
import jwt
import logging
import sys
from datetime import datetime, timedelta
from functools import wraps

import pyotp
import qrcode
from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, flash, send_from_directory, send_file, abort, session, \
    jsonify
from sqlalchemy import true
from werkzeug.utils import secure_filename

# Always import this app's own modules (services/, models.py, ...) first.
# The project root is only a fallback, so a stray copy there can never shadow them.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import db, Document, User, Contact, KeepAlive, Setting
from services.numbering import get_next_serial, build_full_code
from services.word_editor import replace_placeholder
import activity  # noqa: F401  (records the history of every document)
import registers
import sign_in
from security import require_secret, is_safe_redirect, LoginThrottle, init_csrf

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Load environment variables
# Real environment variables (e.g. from start_all.sh) win over .env defaults
load_dotenv(os.path.join(BASE_DIR, ".env"), override=False)
load_dotenv()

# ─── App Configuration ────────────────────────────────────────────────────────
import tempfile
if os.environ.get("VERCEL") == "1":
    DATA_DIR = os.environ.get("DATA_DIR") or tempfile.gettempdir()
else:
    DATA_DIR = os.environ.get("DATA_DIR") or BASE_DIR
DATA_DIR = os.path.abspath(DATA_DIR)
UPLOAD_FOLDER = os.path.join(DATA_DIR, "uploads")
GENERATED_FOLDER = os.path.join(DATA_DIR, "generated")
RESPONSES_FOLDER = os.path.join(DATA_DIR, "uploads", "responses")
PREVIEWS_FOLDER = os.path.join(DATA_DIR, "generated", "previews")
os.makedirs(PREVIEWS_FOLDER, exist_ok=True)
ALLOWED_EXT = {"docx"}
ALLOWED_RESPONSE_EXT = {"pdf", "docx", "doc", "jpg", "jpeg", "png"}

def cleanup_old_previews():
    """
    Deletes preview files from PREVIEWS_FOLDER that were created on previous days
    or are older than 18 hours. Also cleans up on OneDrive.
    """
    now = datetime.now()
    if os.path.exists(PREVIEWS_FOLDER):
        for fname in os.listdir(PREVIEWS_FOLDER):
            fpath = os.path.join(PREVIEWS_FOLDER, fname)
            if os.path.isfile(fpath):
                try:
                    mtime = datetime.fromtimestamp(os.path.getmtime(fpath))
                    if mtime.date() < now.date() or (now - mtime).total_seconds() > 18 * 3600:
                        os.remove(fpath)
                        try:
                            from services.onedrive import delete_file_from_share
                            delete_file_from_share(fname, is_preview=True)
                        except Exception:
                            pass
                except Exception as e:
                    print(f"[Cleanup Previews Error] {e}")

app = Flask(__name__)
logger = logging.getLogger(__name__)
app.config['SESSION_COOKIE_NAME'] = 'essic_session'
app.secret_key = require_secret("SECRET_KEY")
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = os.environ.get('SESSION_COOKIE_SECURE', '1' if os.environ.get('VERCEL') else '0') == '1'
app.config['SESSION_REFRESH_EACH_REQUEST'] = False      # sign_in.py decides how long a sign-in lasts
init_csrf(app, exempt_endpoints={'api_keep_alive'})
totp_throttle = LoginThrottle()
supabase_url = os.environ.get("SUPABASE_DB_URL")
if not supabase_url:
    raise RuntimeError("SUPABASE_DB_URL environment variable is required and not set.")

if supabase_url.startswith("postgres://"):
    supabase_url = supabase_url.replace("postgres://", "postgresql+psycopg://", 1)
elif supabase_url.startswith("postgresql://"):
    supabase_url = supabase_url.replace("postgresql://", "postgresql+psycopg://", 1)
if ".pooler.supabase.com" in supabase_url:
    # Session mode (5432) keeps one of only 15 connections for every open server copy, so a council
    # with many phones used them all up. Transaction mode (6543) shares them between requests; it
    # does not support prepared statements.
    supabase_url = supabase_url.replace(".pooler.supabase.com:5432/", ".pooler.supabase.com:6543/")
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "pool_size": 2, "max_overflow": 6, "pool_timeout": 15, "pool_recycle": 240, "pool_pre_ping": True,
        "connect_args": {"prepare_threshold": None, "connect_timeout": 10},
    }
app.config["SQLALCHEMY_DATABASE_URI"] = supabase_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["GENERATED_FOLDER"] = GENERATED_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # 20 MB limit
# Pictures travel inside the letter's text field; Werkzeug's default of 500 KB per form refuses most photos.
app.request_class.max_form_memory_size = app.config["MAX_CONTENT_LENGTH"]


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
        response.headers["Cache-Control"] = "public, max-age=31536000, s-maxage=31536000, immutable" if known else "public, max-age=3600, s-maxage=86400"
    return response


@app.errorhandler(413)
def request_too_large(_error):
    return ('<meta charset="utf-8"><div dir="rtl" style="font:18px sans-serif;margin:15vh auto;max-width:560px">'
            'حجم الصور أو الملفات أكبر من المسموح. ارجع للخلف وصغّر الصور أو احذف بعضها ثم أعد المحاولة.<br><br>'
            '<a href="javascript:history.back()">رجوع</a></div>'), 413

# Ensure folders exist
RESPONSES_FOLDER = os.path.join(DATA_DIR, "uploads", "responses")
ALLOWED_RESPONSE_EXT = {"pdf", "docx", "doc", "jpg", "jpeg", "png"}
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(GENERATED_FOLDER, exist_ok=True)
os.makedirs(RESPONSES_FOLDER, exist_ok=True)

def parse_table_styles(form):
    """Per-table design settings sent by the table builder (JSON list, same order as tables_data)."""
    import json
    try:
        styles = json.loads(form.get("table_styles") or "[]")
        return styles if isinstance(styles, list) else []
    except (ValueError, TypeError):
        return []


def allowed_response_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_RESPONSE_EXT

_admin_raw = os.environ.get("ADMIN_EMAILS", "mkhassan@horus.edu.eg,aelshafee@horus.edu.eg")
ADMIN_EMAILS = {e.strip().lower() for e in _admin_raw.split(",") if e.strip()}

# Allowed users — comma-separated emails in .env
_allowed_raw = os.environ.get("ALLOWED_EMAILS", "mkhassan@horus.edu.eg,aelshafee@horus.edu.eg")
ALLOWED_EMAILS = {e.strip().lower() for e in _allowed_raw.split(",") if e.strip()}


GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://127.0.0.1:5000")
SSO_SECRET = require_secret("SSO_SECRET")
SYSTEM_TEMPLATE_FILENAME = os.environ.get("SYSTEM_TEMPLATE_FILENAME", "template_essic.docx")
SYSTEM_TEMPLATE_STEM = SYSTEM_TEMPLATE_FILENAME.rsplit(".", 1)[0]

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user' not in session:
            if session.get('renew') and request.method == 'GET' and request.headers.get('Sec-Fetch-Mode', 'navigate') == 'navigate':
                session['next'] = request.full_path.rstrip('?')         # opened again after the code
            return redirect(url_for('login'))
        return f(*args, **kwargs)

    return decorated_function


def user_row(email):
    """The signed-in person's row, read once per request."""
    from flask import g
    rows = g.setdefault("user_rows", {})
    if email not in rows:
        found = User.query.filter_by(email=email).first()
        if found is None:
            return None
        rows[email] = found
    return rows[email]


def is_current_user_super_admin(user_email=None):
    if not user_email:
        user_email = session.get('user', {}).get('email', '')
    if not user_email:
        return False
    if user_email in ADMIN_EMAILS:
        return True
    user = user_row(user_email)
    if not user or user.role != 'admin':
        return False
    raw = (user.allowed_offices or 'ALL').strip().upper()
    return raw == 'ALL'


def is_current_user_admin(user_email=None):
    if not user_email:
        user_email = session.get('user', {}).get('email', '')
    if not user_email:
        return False
    if user_email in ADMIN_EMAILS:
        return True
    user = user_row(user_email)
    return user is not None and user.role == 'admin'


_last_preview_cleanup_date = None

@app.before_request
def check_daily_preview_cleanup():
    global _last_preview_cleanup_date
    today = datetime.now().date()
    if _last_preview_cleanup_date != today:
        _last_preview_cleanup_date = today
        cleanup_old_previews()


def get_user_allowed_offices(user_email=None):
    """Returns list of office codes allowed for the current or specified user."""
    from offices import OFFICE_CONFIGS
    if not user_email:
        user_email = session.get('user', {}).get('email', '')
    if not user_email:
        return list(OFFICE_CONFIGS.keys())
    if user_email in ADMIN_EMAILS:
        return list(OFFICE_CONFIGS.keys())
    user = user_row(user_email)
    if not user:
        return list(OFFICE_CONFIGS.keys())
    return user.get_allowed_offices_list()


def user_can_access_office(office_code, user_email=None):
    """Check if user is authorized to access a given department."""
    if not user_email:
        user_email = session.get('user', {}).get('email', '')
    if user_email in ADMIN_EMAILS:
        return True
    if not office_code:
        return False
    code = office_code.upper()
    if code == 'HUEED':
        code = 'CSED'
    allowed = get_user_allowed_offices(user_email)
    return code in allowed


@app.context_processor
def inject_globals():
    is_admin = is_current_user_admin()
    is_super = is_current_user_super_admin()
    from offices import get_current_office, set_current_office, OFFICE_CONFIGS

    user_email = session.get('user', {}).get('email', '')
    if user_email:
        allowed_offices_list = get_user_allowed_offices(user_email)
    else:
        allowed_offices_list = list(OFFICE_CONFIGS.keys())

    # Enforce active office strictly within user's allowed offices
    curr_office = get_current_office()
    if allowed_offices_list and curr_office['code'] not in allowed_offices_list:
        set_current_office(allowed_offices_list[0])
        curr_office = get_current_office()

    # Filtered office configs mapping for this user
    user_offices_dict = {
        code: conf for code, conf in OFFICE_CONFIGS.items()
        if code in allowed_offices_list
    }

    from services.onedrive import get_word_online_url
    return dict(
        is_admin=is_admin,
        is_super_admin=is_super,
        get_word_online_url=get_word_online_url,
        GATEWAY_URL=GATEWAY_URL,
        SYSTEM_OFFICE_CODE=curr_office['code'],
        SYSTEM_ORG_NAME=curr_office['org_name'],
        SYSTEM_PREVIEW_BG=curr_office['preview_bg'],
        SYSTEM_PREVIEW_FOOTER=curr_office['preview_footer'],
        SYSTEM_PREVIEW_PT=curr_office['preview_pt'],
        SYSTEM_PREVIEW_PB=curr_office.get('preview_pb', '8%'),
        CURRENT_OFFICE=curr_office,
        ALL_OFFICES=OFFICE_CONFIGS,
        USER_ALLOWED_OFFICES=allowed_offices_list,
        USER_OFFICES=user_offices_dict
    )


@app.route('/switch_office/<office_code>')
@login_required
def switch_office(office_code):
    office_code = office_code.upper()
    if office_code == 'HUEED':
        office_code = 'CSED'
    if not user_can_access_office(office_code):
        flash(f"ليس لديك صلاحية للدخول إلى قسم {office_code} (Permission Denied).", "danger")
        return redirect(url_for('portal'))

    from offices import set_current_office
    set_current_office(office_code)
    next_url = request.args.get('next')
    if is_safe_redirect(next_url):
        return redirect(next_url)
    return redirect(same_page_elsewhere(request.referrer))


def same_page_elsewhere(address):
    """The page to show after changing department: the same service, but never one department's own item."""
    from urllib.parse import urlparse
    path = urlparse(address).path if address and is_safe_redirect(address) else ''
    part = path.strip('/').split('/')[0]
    if path == '/':
        return url_for('index', pdf=1) if 'pdf=1' in (urlparse(address).query or '') else path
    same = {'portal': 'portal', 'hub': 'portal', 'documents': 'documents', 'edit': 'documents', 'cover_letter': 'documents', 'tracking': 'tracking',
            'incoming': 'incoming', 'council': 'council_list', 'stamp': 'stamp', 'ai': 'ai_step1', 'templates': 'letter_templates', 'history': 'history',
            'trash': 'trash', 'reminders': 'reminders_page', 'contacts': 'contacts', 'settings': 'settings_page', 'users': 'users', 'devices': 'devices'}
    return url_for(same.get(part, 'portal'))


@app.route('/portal')
@app.route('/hub')
@login_required
def portal():
    """Systems Portal / Home Page for selecting and managing departments."""
    from offices import OFFICE_CONFIGS, get_current_office, set_current_office
    allowed = get_user_allowed_offices()
    if allowed and get_current_office()['code'] not in allowed:
        set_current_office(allowed[0])
    curr_office = get_current_office()

    # One question to the database instead of fifteen
    total = db.func.count(Document.id)
    counts = [(('CSED' if code == 'HUEED' else code), bool(sent), status, n) for code, sent, status, n in
              db.session.query(Document.office_code, Document.is_sent, Document.response_status, total)
              .group_by(Document.office_code, Document.is_sent, Document.response_status)]

    def count(code=None, sent=False, status=None):
        return sum(n for c, s, r, n in counts if (code is None or c == code) and (s or not sent) and (status is None or r == status))

    office_stats = {code: {
        'total_docs': count(code),
        'total_sent': count(code, sent=True),
        'awaiting': count(code, sent=True, status='awaiting_response'),
        'received': count(code, status='received'),
    } for code in OFFICE_CONFIGS}
    global_total = count()
    global_awaiting = count(sent=True, status='awaiting_response')
    global_received = count(status='received')

    # What needs attention in this department: open incoming letters, and the running or next meeting
    from models import CouncilMeeting, IncomingLetter
    today = (datetime.utcnow() + timedelta(hours=2)).date()
    waiting = {'incoming': IncomingLetter.query.filter(IncomingLetter.office_code == curr_office['code'], IncomingLetter.deleted_at.is_(None),
                                                       IncomingLetter.status != 'done').count()}
    meetings = CouncilMeeting.query.filter(
        CouncilMeeting.office_code == curr_office['code'], CouncilMeeting.deleted_at.is_(None),
        db.or_(CouncilMeeting.status == 'live', db.and_(CouncilMeeting.status == 'draft', CouncilMeeting.meeting_date >= today))
    ).order_by(CouncilMeeting.meeting_date).limit(20).all()
    meeting = next((x for x in meetings if x.status == 'live'), meetings[0] if meetings else None)

    return render_template(
        "portal.html",
        waiting=waiting,
        meeting=meeting,
        office_stats=office_stats,
        global_total=global_total,
        global_awaiting=global_awaiting,
        global_received=global_received,
        CURRENT_OFFICE=curr_office,
        ALL_OFFICES=OFFICE_CONFIGS
    )



def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_current_user_admin():
            flash("You do not have permission to access this page.", "danger")
            return redirect(url_for('documents'))
        return f(*args, **kwargs)

    return decorated_function


def super_admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_current_user_super_admin():
            flash("Super Administrator access required to access this page.", "danger")
            return redirect(url_for('documents'))
        return f(*args, **kwargs)

    return decorated_function


db.init_app(app)

def add_missing_columns():
    """create_all() never alters existing tables: add columns introduced after the first release."""
    from sqlalchemy import inspect as sa_inspect, text as sa_text
    existing = {c["name"] for c in sa_inspect(db.engine).get_columns("documents")}
    if "render_options" not in existing:
        guard = "IF NOT EXISTS " if db.engine.dialect.name == "postgresql" else ""
        with db.engine.begin() as conn:
            conn.execute(sa_text(f"ALTER TABLE documents ADD COLUMN {guard}render_options TEXT"))
    if "seen_at" not in {c["name"] for c in sa_inspect(db.engine).get_columns("council_members")}:
        guard = "IF NOT EXISTS " if db.engine.dialect.name == "postgresql" else ""
        with db.engine.begin() as conn:
            conn.execute(sa_text(f"ALTER TABLE council_members ADD COLUMN {guard}seen_at TIMESTAMP"))


with app.app_context():
    db.create_all()
    add_missing_columns()


# ─── Helpers ─────────────────────────────────────────────────────────────────

def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT


# ─── Routes ──────────────────────────────────────────────────────────────────

@app.route('/api/keep-alive', methods=['GET', 'POST'])
def api_keep_alive():
    """
    Automated keep-alive endpoint.
    Performs a write operation into the database to generate active SQL traffic
    and prevent Supabase from pausing the project due to inactivity.
    """
    import hmac
    cron_secret = os.environ.get("CRON_SECRET", "")
    auth = request.headers.get("Authorization", "")
    if not cron_secret or not hmac.compare_digest(auth, f"Bearer {cron_secret}"):
        abort(403)
    results = {}
    try:
        ping = KeepAlive.query.filter_by(id=1).first()
        now = datetime.utcnow()
        if not ping:
            ping = KeepAlive(id=1, pinged_at=now, note=f"Automated keep-alive ping at {now.isoformat()}")
            db.session.add(ping)
        else:
            ping.pinged_at = now
            ping.note = f"Automated keep-alive ping at {now.isoformat()}"
        db.session.commit()
        results["primary_db"] = {"status": "success", "pinged_at": now.isoformat()}
    except Exception as e:
        db.session.rollback()
        print(f"[keep-alive] primary db error: {e}")
        results["primary_db"] = {"status": "error"}

    from sqlalchemy import create_engine, text
    extra_env_keys = ["SUPABASE_DB_URL_ESSIC", "SUPABASE_DB_URL_VICE_DEAN", "SUPABASE_DB_URL_AIE"]
    for key in extra_env_keys:
        val = os.environ.get(key)
        if val and val != os.environ.get("SUPABASE_DB_URL"):
            if val.startswith("postgres://"):
                val = val.replace("postgres://", "postgresql+psycopg://", 1)
            elif val.startswith("postgresql://"):
                val = val.replace("postgresql://", "postgresql+psycopg://", 1)
            try:
                eng = create_engine(val, connect_args={"connect_timeout": 10})
                with eng.connect() as conn:
                    conn.execute(text("CREATE TABLE IF NOT EXISTS keep_alive (id INT PRIMARY KEY, pinged_at TIMESTAMP, note TEXT);"))
                    conn.execute(text("INSERT INTO keep_alive (id, pinged_at, note) VALUES (1, NOW(), 'keep-alive') ON CONFLICT (id) DO UPDATE SET pinged_at = NOW();"))
                    conn.commit()
                results[key] = "success"
            except Exception as ex:
                print(f"[keep-alive] {key} error: {ex}")
                results[key] = "error"

    return jsonify({"status": "completed", "results": results}), 200


@app.route('/sso_login')
def sso_login():
    token = request.args.get('token')
    next_url = request.args.get('next')
    if not token:
        return redirect(f"{GATEWAY_URL}/login")
    try:
        data = jwt.decode(token, SSO_SECRET, algorithms=["HS256"])
    except Exception as e:
        print(f"[SSO] token rejected: {e}")
        return "SSO login failed or link expired. Please sign in again.", 400
    sign_in.start({'name': data.get('name', ''), 'email': data['email']}, trusted=False)
    if is_safe_redirect(next_url):
        return redirect(next_url)
    return redirect(url_for('index'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user' in session:
        return redirect(url_for('index'))

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()

        if not email:
            flash("Please enter your email.", "warning")
            return redirect(url_for('login'))

        # Check if user exists in DB
        user = User.query.filter_by(email=email).first()

        if not user and email not in ALLOWED_EMAILS:
            flash("This email address is not authorized to access this system. Please ask an admin to add you.",
                  "danger")
            return redirect(url_for('login'))

        if not user:
            # First time logging in: Create user and generate TOTP secret
            name = email.split('@')[0]
            totp_secret = pyotp.random_base32()
            is_admin = email in ADMIN_EMAILS
            user = User(email=email, name=name, totp_secret=totp_secret, is_setup=False,
                        role='admin' if is_admin else 'user')
            db.session.add(user)
            db.session.commit()

        session['pending_email'] = email
        session.pop('renew', None)

        if not user.is_setup:
            return redirect(url_for('setup'))
        else:
            return redirect(url_for('verify'))

    if session.get('renew') and not request.args.get('other'):
        known = User.query.filter_by(email=session.get('pending_email')).first()
        if known and known.is_setup:
            return redirect(url_for('verify'))
        session.pop('renew')
    return render_template('login.html')


@app.route('/setup', methods=['GET', 'POST'])
def setup():
    if 'user' in session:
        return redirect(url_for('index'))

    email = session.get('pending_email')
    if not email:
        return redirect(url_for('login'))

    user = User.query.filter_by(email=email).first()
    if not user or user.is_setup:
        return redirect(url_for('login'))

    if request.method == 'POST':
        code = request.form.get('code', '').strip()
        totp = pyotp.TOTP(user.totp_secret)
        locked = totp_throttle.seconds_locked(email)
        if locked:
            flash(f"Too many failed attempts. Try again in {locked // 60 + 1} minutes.", "danger")
            return redirect(request.path)
        if totp.verify(code):
            totp_throttle.record_success(email)
            user.is_setup = True
            db.session.commit()

            back = sign_in.start({'name': user.name, 'email': user.email}, trusted=request.form.get('trust') == '1')
            return redirect(back if is_safe_redirect(back) else url_for('index'))
        else:
            totp_throttle.record_failure(email)
            flash("Invalid code. Please try again.", "danger")

    # Generate QR code URL
    totp_uri = pyotp.totp.TOTP(user.totp_secret).provisioning_uri(name=email, issuer_name="ESSIC Document System")

    # Generate QR code image as base64
    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(totp_uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    qr_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

    return render_template('setup.html', qr_b64=qr_b64, secret=user.totp_secret, email=email, days=sign_in.TRUST_DAYS)


@app.route('/verify', methods=['GET', 'POST'])
def verify():
    if 'user' in session:
        return redirect(url_for('index'))

    email = session.get('pending_email')
    if not email:
        return redirect(url_for('login'))

    user = User.query.filter_by(email=email).first()
    if not user or not user.is_setup:
        return redirect(url_for('login'))

    if request.method == 'POST':
        code = request.form.get('code', '').strip()
        totp = pyotp.TOTP(user.totp_secret)
        locked = totp_throttle.seconds_locked(email)
        if locked:
            flash(f"Too many failed attempts. Try again in {locked // 60 + 1} minutes.", "danger")
            return redirect(request.path)
        if totp.verify(code):
            totp_throttle.record_success(email)
            back = sign_in.start({'name': user.name, 'email': user.email}, trusted=request.form.get('trust') == '1')
            return redirect(back if is_safe_redirect(back) else url_for('index'))
        else:
            totp_throttle.record_failure(email)
            flash("Invalid authenticator code. Please try again.", "danger")

    return render_template('verify.html', email=email, again=session.get('renew'), days=sign_in.TRUST_DAYS)


@app.route('/logout')
def logout():
    sign_in.end(session.get('device'))
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for('login'))


def compute_dashboard_form_hash(form_data):
    """
    Computes a deterministic MD5 hash of dashboard form fields to determine
    if the user made any changes in the dashboard after previewing in Word Online.
    """
    import hashlib
    action_type = form_data.get("action_type", "")
    recipient = form_data.get("recipient", "").strip()
    subject = form_data.get("subject", "").strip()
    holder_name = form_data.get("holder_name", "").strip()
    position = form_data.get("position", "").strip()
    full_body = form_data.get("full_body", "").strip()
    sender = form_data.get("sender", "").strip()
    is_internal = "1" if form_data.get("is_internal") == "1" else "0"
    manager_is_sender = "1" if form_data.get("manager_is_sender") == "1" else "0"
    raw_tables = form_data.get("tables_data") or form_data.get("table_data") or ""
    tables_clean = raw_tables.replace(" ", "").replace("\r", "").replace("\n", "")
    full_body_clean = full_body.replace("\r", "").replace("\n", "").strip()

    file_title = form_data.get("file_title", "").strip()
    layout = "|".join(form_data.get(k, "") for k in (
        "remove_header_table", "remove_signature", "table_values_align", "signer_name", "table_styles", "keep_office_codes",
        "signers", "add_qr", "qr_token"))
    payload = f"{layout}|{action_type}|{file_title}|{recipient}|{subject}|{holder_name}|{position}|{full_body_clean}|{sender}|{is_internal}|{manager_is_sender}|{tables_clean}"
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def letter_fields_from_form(form):
    return {
        "recipient": form.get("recipient", ""), "subject": form.get("subject", ""),
        "holder_name": form.get("holder_name", ""), "position": form.get("position", ""),
        "sender": form.get("sender", ""), "full_body": form.get("full_body", ""),
        "is_internal": form.get("is_internal") == "1",
        "manager_is_sender": form.get("manager_is_sender") == "1",
    }


def letter_fields_from_doc(doc):
    return {
        "recipient": doc.recipient, "subject": doc.subject, "holder_name": doc.holder_name,
        "position": doc.position, "sender": doc.sender, "full_body": doc.generated_body,
        "is_internal": doc.is_internal, "manager_is_sender": doc.manager_is_sender,
    }


def attach_original(path, cover_for):
    """Put the forwarded letter behind its cover letter, in the same Word file.
    Returns a warning for the user when it could not be attached."""
    if not cover_for or not cover_for.get("attach"):
        return None
    source = db.session.get(Document, cover_for.get("id") or 0)
    try:
        if not source or not source.generated_filename:
            raise FileNotFoundError("original letter not found")
        source_path = os.path.join(GENERATED_FOLDER, source.generated_filename)
        if not os.path.exists(source_path) and os.environ.get("ONEDRIVE_SHARE_URL"):
            from services.onedrive import download_file_from_share
            download_file_from_share(source.generated_filename, source_path, office_code=source.office_code)
        from services.docx_attach import append_document
        append_document(path, source_path)
        return None
    except Exception:
        logger.exception("Could not attach document %s to its cover letter", cover_for.get("id"))
        return f"تعذر إرفاق الخطاب الأصلي ({cover_for.get('code', '')}) داخل الملف. أرفقه يدوياً."


def cover_for_from_form(form):
    """The letter a new cover letter forwards, if the user may open it."""
    source = db.session.get(Document, form.get("cover_for", type=int) or 0)
    if source and user_can_access_office(source.office_code):
        return {"id": source.id, "code": source.full_code, "attach": form.get("attach_original") == "1"}
    return None


def missing_letter_field(form):
    """Message for a required field left empty, or None. A free-form letter prints no subject."""
    if form.get("remove_header_table") != "1" and not form.get("subject", "").strip():
        return "الموضوع حقل إلزامي (Subject is required)."
    if (form.get("is_internal") == "1" and form.get("manager_is_sender") != "1"
            and form.get("remove_signature") != "1" and not form.get("signer_name", "").strip()):
        return "اكتب اسم الموقّع للمراسلة الداخلية (Signer name is required for internal letters)."
    return None


def render_new_letter(office_code, prefill=None):
    """The new-document page. `prefill` loads a draft (fields, body) into the letter editor."""
    # Build preview code for the current moment
    now_preview = datetime.now()
    next_serial = get_next_serial(now_preview.month, now_preview.year, office_code=office_code)
    preview_code = build_full_code(next_serial, now_preview.month, now_preview.year, office_code=office_code)
    
    contacts = Contact.query.filter((Contact.office_code == office_code) | (Contact.office_code == None)).all()
    contacts_data = [
        {
            "name": c.name,
            "type": c.type,
            "holder_name": c.holder_name,
            "position": c.position
        } for c in contacts
    ]
    
    from services.letter_builder import OPENING_SENTENCE
    import secrets
    return render_template("index.html", qr_token=secrets.token_urlsafe(12), preview_code=preview_code, contacts=contacts_data,
                           opening_sentence=OPENING_SENTENCE, prefill=prefill)


@app.route("/", methods=["GET", "POST"])
@login_required
def index():
    """Upload page — user uploads a .docx template and gets a numbered document, or generates directly from default template."""
    from offices import get_current_office, set_current_office
    curr_office = get_current_office()
    office_code = curr_office['code']
    if not user_can_access_office(office_code):
        allowed = get_user_allowed_offices()
        if allowed:
            set_current_office(allowed[0])
            curr_office = get_current_office()
            office_code = curr_office['code']
        else:
            flash(f"You do not have access to department {office_code}.", "danger")
            return redirect(url_for('portal'))
    template_filename = curr_office['template']

    if request.method == "POST":
        action_type = request.form.get("action_type", "upload")

        if action_type == "upload":
            file = request.files.get("docx_file")

            if not file or file.filename == "":
                flash("Please select a Word document (.docx) to upload.", "warning")
                return redirect(url_for("index"))

            if not allowed_file(file.filename):
                flash("Only .docx files are accepted.", "danger")
                return redirect(url_for("index"))

            file_title = request.form.get("file_title", "").strip()

            # Save uploaded file
            original_name = secure_filename(file.filename)
            upload_path = os.path.join(UPLOAD_FOLDER, original_name)
            file.save(upload_path)

        elif action_type == "direct_template":
            problem = missing_letter_field(request.form)
            if problem:
                flash(problem, "warning")
                return redirect(url_for("index"))
            file_title = request.form.get("file_title", "Direct Template Report").strip()
            upload_path = os.path.join(BASE_DIR, template_filename)
            original_name = template_filename
            
            if not os.path.exists(upload_path):
                flash(f"Default template ({template_filename}) not found.", "danger")
                return redirect(url_for("index"))
        elif action_type == "reserve":
            file_title = request.form.get("file_title", "Reserved Serial").strip()
            upload_path = os.path.join(BASE_DIR, template_filename)
            original_name = template_filename
            
            if not os.path.exists(upload_path):
                flash(f"Default template ({template_filename}) not found.", "danger")
                return redirect(url_for("index"))
        else:
            flash("Invalid action.", "danger")
            return redirect(url_for("index"))

        # Generate document number
        now = datetime.now()
        month, year = now.month, now.year
        serial = get_next_serial(month, year, office_code=office_code)
        full_code = build_full_code(serial, month, year, office_code=office_code)

        # Process Word document
        if action_type == "direct_template":
            timestamp = now.strftime("%Y%md_%H%M%S")
            generated_name = f"Direct_{timestamp}_{full_code.replace(' ', '_')}.docx"
        elif action_type == "reserve":
            timestamp = now.strftime("%Y%md_%H%M%S")
            generated_name = f"Reserved_{timestamp}_{full_code.replace(' ', '_')}.docx"
        else:
            generated_name = f"{full_code.replace(' ', '_')}.docx"
            
        generated_path = os.path.join(GENERATED_FOLDER, generated_name)

        used_preview_file = False
        try:
            if action_type == "upload":
                use_preview = request.form.get("use_preview_file") == "1"
                preview_filename = session.get('last_preview_filename')
                if use_preview and preview_filename:
                    from services.onedrive import download_file_from_share
                    downloaded = download_file_from_share(preview_filename, generated_path, is_preview=True)
                    if downloaded and os.path.exists(generated_path) and os.path.getsize(generated_path) > 0:
                        used_preview_file = True
                    else:
                        local_prev = os.path.join(PREVIEWS_FOLDER, preview_filename)
                        if os.path.exists(local_prev) and os.path.getsize(local_prev) > 0:
                            import shutil
                            shutil.copyfile(local_prev, generated_path)
                            used_preview_file = True
                    if used_preview_file:
                        from services.word_editor import update_code_in_docx
                        last_code = session.get('last_preview_code')
                        if last_code and last_code != full_code:
                            update_code_in_docx(generated_path, last_code, full_code)
                        replace_placeholder(generated_path, generated_path, full_code)
                if not used_preview_file:
                    replace_placeholder(upload_path, generated_path, full_code)

            elif action_type == "reserve":
                from services.word_editor import process_reserve_document
                process_reserve_document(upload_path, generated_path, full_code)

            elif action_type == "direct_template":
                use_preview = request.form.get("use_preview_file") == "1"
                preview_filename = session.get('last_preview_filename')
                preview_hash = session.get('last_preview_hash')
                current_hash = compute_dashboard_form_hash(request.form)

                is_hash_matching = bool(preview_hash and (preview_hash == current_hash or request.form.get("preview_hash") == current_hash))
                # Use preview file if requested or if preview exists and no changes made in dashboard after preview
                should_use_preview = bool(preview_filename) and (use_preview or is_hash_matching) and (not preview_hash or is_hash_matching)

                if should_use_preview:
                    from services.onedrive import download_file_from_share
                    downloaded = download_file_from_share(preview_filename, generated_path, is_preview=True)
                    if downloaded and os.path.exists(generated_path) and os.path.getsize(generated_path) > 0:
                        used_preview_file = True
                    else:
                        local_prev = os.path.join(PREVIEWS_FOLDER, preview_filename)
                        if os.path.exists(local_prev) and os.path.getsize(local_prev) > 0:
                            import shutil
                            shutil.copyfile(local_prev, generated_path)
                            used_preview_file = True

                    if used_preview_file:
                        from services.word_editor import update_code_in_docx
                        last_code = session.get('last_preview_code')
                        if last_code and last_code != full_code:
                            update_code_in_docx(generated_path, last_code, full_code)
                        replace_placeholder(generated_path, generated_path, full_code)
                        print(f"[Preview Used] Using edited preview file {preview_filename} as final for {full_code}")

                if not used_preview_file:
                    from services.letter_builder import build_letter, options_from_form

                    # Parse and save uploaded images
                    image_paths = []
                    temp_image_files = []
                    images = request.files.getlist("images")
                    if images:
                        import uuid
                        for img in images:
                            if img and img.filename:
                                ext = img.filename.rsplit('.', 1)[-1].lower() if '.' in img.filename else 'png'
                                temp_path = os.path.join(UPLOAD_FOLDER, f"temp_{uuid.uuid4().hex}.{ext}")
                                img.save(temp_path)
                                temp_image_files.append(temp_path)
                                image_paths.append(temp_path)
                            else:
                                image_paths.append(None)

                    # Parse image_sizes (default 1x1 inch)
                    image_sizes = []
                    raw_sizes = request.form.get("image_sizes")
                    if raw_sizes:
                        try:
                            image_sizes = json.loads(raw_sizes)
                        except Exception:
                            image_sizes = []
                    if not image_sizes:
                        widths = request.form.getlist("image_widths")
                        heights = request.form.getlist("image_heights")
                        for w, h in zip(widths, heights):
                            try:
                                image_sizes.append({"width": float(w or 1.0), "height": float(h or 1.0)})
                            except Exception:
                                image_sizes.append({"width": 1.0, "height": 1.0})

                    build_letter(upload_path, generated_path, full_code, curr_office,
                                 letter_fields_from_form(request.form), options_from_form(request.form),
                                 image_paths=image_paths, image_sizes=image_sizes)
                    warning = attach_original(generated_path, cover_for_from_form(request.form))
                    if warning:
                        flash(warning, "warning")

                    # Cleanup temp image files
                    for p in temp_image_files:
                        if os.path.exists(p):
                            try:
                                os.remove(p)
                            except Exception:
                                pass
                
            # Attempt PDF generation
            from services.pdf_converter import convert_docx_to_pdf
            generated_pdf_name = generated_name.replace(".docx", ".pdf")
            generated_pdf_path = os.path.join(GENERATED_FOLDER, generated_pdf_name)
            pdf_success = convert_docx_to_pdf(generated_path, generated_pdf_path)
            if not pdf_success:
                generated_pdf_name = None
        except Exception as e:
            flash(f"Error processing document: {e}", "danger")
            return redirect(url_for("index"))

        user_data = session.get('user', {})
        user_email = user_data.get('email', '')
        is_admin = is_current_user_admin()

        status = 'approved' if is_admin else 'pending'
        if action_type == "reserve":
            status = 'pending'

        if generated_name:
            # Upload to OneDrive using the onedrive service
            from services.onedrive import upload_file_to_share, LAST_ERROR
            if os.environ.get("ONEDRIVE_SHARE_URL"):
                success = upload_file_to_share(generated_path, generated_name, office_code=office_code)
                if generated_pdf_name:
                    upload_file_to_share(generated_pdf_path, generated_pdf_name, office_code=office_code)
                
                # Cleanup preview
                old_preview = session.pop('last_preview_filename', None)
                if not old_preview and user_email:
                    old_preview = f"Preview_{secure_filename(user_email.split('@')[0])}.docx"
                if old_preview:
                    local_preview = os.path.join(PREVIEWS_FOLDER, old_preview)
                    if os.path.exists(local_preview):
                        try:
                            os.remove(local_preview)
                        except Exception:
                            pass
                    from services.onedrive import delete_file_from_share
                    delete_file_from_share(old_preview, is_preview=True, office_code=office_code)
                
                if success:
                    if status == 'approved':
                        flash("Document generated and successfully uploaded to OneDrive!", "success")
                    else:
                        flash("Document generated and uploaded to OneDrive. Pending admin approval.", "info")
                else:
                    import services.onedrive as od
                    if status == 'approved':
                        flash(f"Document generated locally, but OneDrive upload failed. Error: {od.LAST_ERROR}", "danger")
                    else:
                        flash(f"Document pending, but OneDrive upload failed. Error: {od.LAST_ERROR}", "danger")
            else:
                if status == 'approved':
                    flash("Document generated locally. (OneDrive upload not configured.)", "info")
                else:
                    flash("Document uploaded successfully. It is pending admin approval.", "info")

        # Save record to database
        doc = Document(
            serial_number=serial,
            full_code=full_code,
            month=month,
            year=year,
            filename=original_name,
            file_title=file_title,
            generated_filename=generated_name,
            generated_pdf_filename=generated_pdf_name,
            username=user_data.get('name', 'Unknown'),
            email=user_email,
            status=status,
            office_code=office_code
        )
            
        if action_type == "direct_template":
            doc.doc_type = "direct"
            doc.sender = request.form.get("sender", "")
            doc.recipient = request.form.get("recipient", "")
            doc.subject = request.form.get("subject", "")
            doc.holder_name = request.form.get("holder_name", "")
            doc.position = request.form.get("position", "")
            doc.is_internal = request.form.get("is_internal") == "1"
            doc.manager_is_sender = request.form.get("manager_is_sender") == "1"
            doc.generated_body = request.form.get("full_body", "")
            from services.letter_builder import options_from_form
            options = options_from_form(request.form)
            cover_for = cover_for_from_form(request.form)
            if cover_for:
                options["cover_for"] = cover_for
            doc.render_options = json.dumps(options, ensure_ascii=False)
            if request.form.get("ai_model"):
                doc.ai_model = request.form["ai_model"][:100]
                doc.raw_draft = request.form.get("ai_prompt", "")

            # Auto-save contact info
            if doc.recipient:
                existing_rec = Contact.query.filter_by(name=doc.recipient, type="recipient", office_code=office_code).first()
                if existing_rec:
                    if doc.holder_name:
                        existing_rec.holder_name = doc.holder_name
                    if doc.position:
                        existing_rec.position = doc.position
                else:
                    new_rec = Contact(name=doc.recipient, type="recipient", holder_name=doc.holder_name, position=doc.position, office_code=office_code)
                    db.session.add(new_rec)
            
            if doc.sender:
                existing_sender = Contact.query.filter_by(name=doc.sender, type="sender", office_code=office_code).first()
                if not existing_sender:
                    new_sender = Contact(name=doc.sender, type="sender", office_code=office_code)
                    db.session.add(new_sender)
        elif action_type == "reserve":
            doc.doc_type = "reserved"

        # Store the direct SharePoint Word Online URL
        if generated_name:
            try:
                from services.onedrive import get_word_online_url
                doc.sharepoint_url = get_word_online_url(generated_name)
            except Exception:
                pass

        db.session.add(doc)
        db.session.flush()
        registers.remember_qr(doc)
        registers.link_reply(request.form, doc)
        db.session.commit()

        if status == 'approved':
            flash(f"Document number <strong>{full_code}</strong> generated successfully!", "success")
            return redirect(url_for("documents", auto_download=doc.id))
        return redirect(url_for("documents"))

    return render_new_letter(office_code)


def without_text():
    """For lists: the text of a letter may hold pictures of several MB and is not shown there."""
    from sqlalchemy.orm import defer
    return defer(Document.generated_body), defer(Document.raw_draft)


@app.route("/documents")
@login_required
def documents():
    """Documents history page — list all processed documents for permitted departments."""
    from offices import get_current_office
    curr_office = get_current_office()
    is_admin = is_current_user_admin()
    is_super = is_current_user_super_admin()
    allowed_offices = get_user_allowed_offices()

    selected_office = request.args.get('office', curr_office['code'])

    # Enforce department access permissions
    if not is_super:
        if selected_office and selected_office.upper() != 'ALL':
            if selected_office.upper() not in allowed_offices:
                selected_office = allowed_offices[0]
        else:
            if len(allowed_offices) == 1:
                selected_office = allowed_offices[0]

    query = Document.query
    if selected_office and selected_office.upper() != 'ALL':
        sel = selected_office.upper()
        search_codes = ['CSED', 'HUEED'] if sel in ('CSED', 'HUEED') else [sel]
        query = query.filter(Document.office_code.in_(search_codes))
    elif not is_super:
        effective_allowed = list(allowed_offices)
        if 'CSED' in effective_allowed and 'HUEED' not in effective_allowed:
            effective_allowed.append('HUEED')
        query = query.filter(Document.office_code.in_(effective_allowed))

    all_docs = query.options(*without_text()).order_by(Document.created_at.desc()).all()
    from services.letter_builder import load_options
    cover_for = {d.id: o["cover_for"] for d in all_docs if d.render_options
                 for o in [load_options(d) or {}] if o.get("cover_for")}
    with_text = {i for (i,) in query.with_entities(Document.id).filter(db.func.coalesce(Document.generated_body, "") != "")}
    return render_template(
        "documents.html",
        with_text=with_text,
        documents=all_docs,
        cover_for=cover_for,
        now=datetime.now(),
        is_admin=is_admin,
        is_super_admin=is_super,
        selected_office=selected_office,
        allowed_offices=allowed_offices
    )


@app.route("/tracking")
@login_required
def tracking():
    """Document tracking & response follow-up page for internal correspondence."""
    from offices import get_current_office
    curr_office = get_current_office()
    is_admin = is_current_user_admin()
    is_super = is_current_user_super_admin()
    allowed_offices = get_user_allowed_offices()

    selected_office = request.args.get('office', curr_office['code'])

    # Enforce department access permissions
    if not is_super:
        if selected_office and selected_office.upper() != 'ALL':
            if selected_office.upper() not in allowed_offices:
                selected_office = allowed_offices[0]
        else:
            if len(allowed_offices) == 1:
                selected_office = allowed_offices[0]

    query = Document.query
    if selected_office and selected_office.upper() != 'ALL':
        sel = selected_office.upper()
        search_codes = ['CSED', 'HUEED'] if sel in ('CSED', 'HUEED') else [sel]
        query = query.filter(Document.office_code.in_(search_codes))
    elif not is_super:
        effective_allowed = list(allowed_offices)
        if 'CSED' in effective_allowed and 'HUEED' not in effective_allowed:
            effective_allowed.append('HUEED')
        query = query.filter(Document.office_code.in_(effective_allowed))

    all_docs = query.options(*without_text()).order_by(Document.created_at.desc()).all()

    total_sent = 0
    awaiting_response = 0
    received_count = 0
    overdue_count = 0
    no_response_count = 0
    not_sent_count = 0

    for d in all_docs:
        if d.is_sent:
            total_sent += 1
            if d.response_status == 'received':
                received_count += 1
            elif d.is_overdue:
                overdue_count += 1
            elif d.response_status == 'awaiting_response':
                awaiting_response += 1
            elif d.response_status == 'no_response_needed' or not d.requires_response:
                no_response_count += 1
        else:
            not_sent_count += 1

    stats = {
        "total_sent": total_sent,
        "awaiting_response": awaiting_response,
        "received": received_count,
        "overdue": overdue_count,
        "no_response_needed": no_response_count,
        "not_sent": not_sent_count,
        "total": len(all_docs),
    }

    return render_template("tracking.html", documents=all_docs, stats=stats, now=datetime.now(), is_admin=is_admin, selected_office=selected_office)


@app.route("/documents/<int:doc_id>/track", methods=["POST"])
@login_required
def update_document_tracking(doc_id):
    """Update tracking and response info for an internal document."""
    doc = Document.query.get_or_404(doc_id)
    user_email = session.get('user', {}).get('email', '')
    if not user_can_access_office(doc.office_code, user_email):
        flash("You do not have permission to edit this document's tracking info.", "danger")
        return redirect(request.referrer or url_for('tracking'))

    is_sent = request.form.get("is_sent") in ("1", "true", "on")
    response_status = request.form.get("response_status", "").strip()

    # If the user selected 'received' or 'awaiting_response' or specified sent_date, infer that it is sent
    sent_date_val = request.form.get("sent_date", "").strip()
    if response_status in ("received", "awaiting_response") or (sent_date_val and is_sent is not False):
        is_sent = True

    doc.is_sent = is_sent

    if sent_date_val:
        try:
            doc.sent_date = datetime.strptime(sent_date_val, "%Y-%m-%d")
        except ValueError:
            try:
                doc.sent_date = datetime.strptime(sent_date_val, "%Y-%m-%dT%H:%M")
            except ValueError:
                doc.sent_date = datetime.utcnow()
    elif is_sent and not doc.sent_date:
        doc.sent_date = datetime.utcnow()
    elif not is_sent:
        doc.sent_date = None

    doc.sent_method = request.form.get("sent_method", "").strip() or None
    doc.sent_by = request.form.get("sent_by", "").strip() or session.get('user', {}).get('name', '')
    doc.received_by = request.form.get("received_by", "").strip() or None
    doc.sent_notes = request.form.get("sent_notes", "").strip() or None

    requires_response = request.form.get("requires_response") in ("1", "true", "on")
    if response_status in ("awaiting_response", "received"):
        requires_response = True
    doc.requires_response = requires_response

    deadline_val = request.form.get("response_deadline", "").strip()
    if deadline_val and requires_response:
        try:
            doc.response_deadline = datetime.strptime(deadline_val, "%Y-%m-%d").date()
        except ValueError:
            pass
    elif not requires_response:
        doc.response_deadline = None

    if not is_sent and not response_status:
        response_status = "not_sent"
    elif not response_status:
        response_status = "awaiting_response" if requires_response else "no_response_needed"
    doc.response_status = response_status

    resp_date_val = request.form.get("response_date", "").strip()
    if resp_date_val and response_status == "received":
        try:
            doc.response_date = datetime.strptime(resp_date_val, "%Y-%m-%d")
        except ValueError:
            try:
                doc.response_date = datetime.strptime(resp_date_val, "%Y-%m-%dT%H:%M")
            except ValueError:
                doc.response_date = datetime.utcnow()
    elif response_status == "received" and not doc.response_date:
        doc.response_date = datetime.utcnow()
    elif response_status != "received":
        doc.response_date = None

    doc.response_ref = request.form.get("response_ref", "").strip() or None
    doc.response_summary = request.form.get("response_summary", "").strip() or None
    doc.followup_notes = request.form.get("followup_notes", "").strip() or None

    # Handle response file attachment
    if "response_file" in request.files:
        resp_file = request.files["response_file"]
        if resp_file and resp_file.filename and allowed_response_file(resp_file.filename):
            import uuid
            ext = resp_file.filename.rsplit('.', 1)[1].lower()
            safe_name = secure_filename(resp_file.filename.rsplit('.', 1)[0])
            gen_resp_filename = f"resp_{doc.id}_{uuid.uuid4().hex[:6]}_{safe_name}.{ext}"
            resp_path = os.path.join(RESPONSES_FOLDER, gen_resp_filename)
            resp_file.save(resp_path)
            doc.response_file = gen_resp_filename
            doc.response_received_by = session.get('user', {}).get('name', '')

    db.session.commit()
    flash(f"Tracking details for Code No <strong>{doc.full_code}</strong> have been updated.", "success")
    return redirect(request.referrer or url_for('tracking'))


@app.route("/download_response/<int:doc_id>")
@login_required
def download_response(doc_id):
    """Download attached response file for a document."""
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("Permission denied.", "danger")
        return redirect(url_for('tracking'))
    if not doc.response_file:
        flash("No response file attached to this document.", "warning")
        return redirect(request.referrer or url_for('tracking'))

    file_path = os.path.join(RESPONSES_FOLDER, doc.response_file)
    if not os.path.exists(file_path):
        alt_path = os.path.join(BASE_DIR, "uploads", "responses", doc.response_file)
        if os.path.exists(alt_path):
            file_path = alt_path
        else:
            flash("Response file not found on disk.", "danger")
            return redirect(request.referrer or url_for('tracking'))
    return send_file(file_path, as_attachment=True, download_name=doc.response_file)


@app.route("/view_response/<int:doc_id>")
@login_required
def view_response(doc_id):
    """View attached response file inline in browser (for PDF and images)."""
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("Permission denied.", "danger")
        return redirect(url_for('tracking'))
    if not doc.response_file:
        flash("No response file attached to this document.", "warning")
        return redirect(request.referrer or url_for('tracking'))

    file_path = os.path.join(RESPONSES_FOLDER, doc.response_file)
    if not os.path.exists(file_path):
        alt_path = os.path.join(BASE_DIR, "uploads", "responses", doc.response_file)
        if os.path.exists(alt_path):
            file_path = alt_path
        else:
            flash("Response file not found on disk.", "danger")
            return redirect(request.referrer or url_for('tracking'))
    return send_file(file_path, as_attachment=False)


@app.route("/documents/<int:doc_id>/delete_response_file", methods=["POST"])
@login_required
def delete_response_file(doc_id):
    """Delete attached response file."""
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("Permission denied.", "danger")
        return redirect(url_for('tracking'))
    if doc.response_file:
        file_path = os.path.join(RESPONSES_FOLDER, doc.response_file)
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except OSError:
                pass
        doc.response_file = None
        db.session.commit()
        flash(f"Attached response file removed for Code No {doc.full_code}.", "info")
    return redirect(request.referrer or url_for('tracking'))


@app.route("/download/<int:doc_id>")
@login_required
def download(doc_id):
    """Download the generated (numbered) document."""
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("ليس لديك صلاحية للوصول إلى هذا المستند / Permission denied.", "danger")
        return redirect(url_for('documents'))

    if not doc.generated_filename:
        abort(404)
        
    local_path = os.path.join(GENERATED_FOLDER, doc.generated_filename)
    if os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import download_file_from_share
        temp_dl = local_path + ".tmp"
        if download_file_from_share(doc.generated_filename, temp_dl):
            if os.path.exists(temp_dl) and os.path.getsize(temp_dl) > 0:
                import shutil
                shutil.move(temp_dl, local_path)
            elif os.path.exists(temp_dl):
                try: os.remove(temp_dl)
                except OSError: pass
            
    if not os.path.exists(local_path):
        abort(404)
        
    return send_from_directory(GENERATED_FOLDER, doc.generated_filename, as_attachment=True,
        download_name=doc.generated_filename)

@app.route("/download_pdf/<int:doc_id>")
@login_required
def download_pdf(doc_id):
    """Download the generated PDF document."""
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("ليس لديك صلاحية للوصول إلى هذا المستند / Permission denied.", "danger")
        return redirect(url_for('documents'))

    if not doc.generated_pdf_filename:
        flash("No PDF file available for this document.", "warning")
        return redirect(url_for("documents"))
        
    local_path = os.path.join(GENERATED_FOLDER, doc.generated_pdf_filename)
    if os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import download_file_from_share
        temp_pdf = local_path + ".tmp"
        if download_file_from_share(doc.generated_pdf_filename, temp_pdf):
            if os.path.exists(temp_pdf) and os.path.getsize(temp_pdf) > 0:
                import shutil
                shutil.move(temp_pdf, local_path)
            elif os.path.exists(temp_pdf):
                try: os.remove(temp_pdf)
                except OSError: pass
            
    if not os.path.exists(local_path):
        flash("File could not be found locally or on OneDrive.", "danger")
        return redirect(url_for("documents"))
        
    return send_from_directory(GENERATED_FOLDER, doc.generated_pdf_filename, as_attachment=True,
        download_name=doc.generated_pdf_filename)


@app.route("/view_pdf/<int:doc_id>")
@login_required
def view_pdf(doc_id):
    """View the generated PDF document inline."""
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("ليس لديك صلاحية للوصول إلى هذا المستند / Permission denied.", "danger")
        return redirect(url_for('documents'))

    if not doc.generated_pdf_filename:
        flash("No PDF file available for this document.", "warning")
        return redirect(url_for("documents"))
        
    local_path = os.path.join(GENERATED_FOLDER, doc.generated_pdf_filename)
    if not os.path.exists(local_path):
        from services.onedrive import download_file_from_share
        if os.environ.get("ONEDRIVE_SHARE_URL"):
            download_file_from_share(doc.generated_pdf_filename, local_path)
            
    if not os.path.exists(local_path):
        flash("File could not be found locally or on OneDrive.", "danger")
        return redirect(url_for("documents"))
        
    return send_from_directory(GENERATED_FOLDER, doc.generated_pdf_filename, as_attachment=False)


@app.route("/view_word/<int:doc_id>")
@login_required
def view_word_online(doc_id):
    """Redirect to Word Online to view the document."""
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("ليس لديك صلاحية للوصول إلى هذا المستند / Permission denied.", "danger")
        return redirect(url_for('documents'))
    if doc.sharepoint_url:
        return redirect(doc.sharepoint_url)
    if not doc.generated_filename:
        flash("No Word file available.", "warning")
        return redirect(url_for("documents"))
        
    from services.onedrive import get_word_online_url
    return redirect(get_word_online_url(doc.generated_filename))


@app.route("/preview_document", methods=["POST"])
@login_required
def preview_document():
    action_type = request.form.get("action_type")
    
    import tempfile
    from services.word_editor import replace_placeholder
    from services.onedrive import upload_file_to_share, get_word_online_url
    from flask import jsonify
    from offices import get_current_office
    
    curr_office = get_current_office()
    office_code = curr_office['code']
    template_filename = curr_office['template']
    
    # render_mode=inline: build the real .docx and return it to the browser for the
    # live on-page preview (no OneDrive upload, no session changes).
    inline_mode = request.form.get("render_mode") == "inline"

    # Run cleanup of any stale preview files from prior days
    if not inline_mode:
        cleanup_old_previews()

    now = datetime.now()
    serial = get_next_serial(now.month, now.year, office_code=office_code)
    full_code = build_full_code(serial, now.month, now.year, office_code=office_code)
    
    user_email = session.get('user', {}).get('email', 'user')
    username = secure_filename(user_email.split('@')[0]) or 'user'
    gen_name = f"Preview_{username}.docx"
    if inline_mode:
        import uuid as _uuid
        temp_docx_path = os.path.join(PREVIEWS_FOLDER, f"Live_{username}_{_uuid.uuid4().hex[:8]}.docx")
    else:
        temp_docx_path = os.path.join(PREVIEWS_FOLDER, gen_name)
    
    try:
        if action_type == "upload":
            file = request.files.get("document") or request.files.get("docx_file")
            if not file or file.filename == "":
                return jsonify({"success": False, "error": "No file uploaded"}), 400
            
            upload_path = os.path.join(PREVIEWS_FOLDER, f"upload_{gen_name}")
            file.save(upload_path)
            replace_placeholder(upload_path, temp_docx_path, full_code)
            try:
                os.remove(upload_path)
            except Exception:
                pass
            
        elif action_type == "direct_template":
            upload_path = os.path.join(BASE_DIR, template_filename)
            if not os.path.exists(upload_path):
                return jsonify({"success": False, "error": "Template not found"}), 404
                
            from services.letter_builder import build_letter, options_from_form

            # Parse and save uploaded images for preview
            image_paths = []
            temp_image_files = []
            images = request.files.getlist("images")
            if images:
                import uuid
                for img in images:
                    if img and img.filename:
                        ext = img.filename.rsplit('.', 1)[-1].lower() if '.' in img.filename else 'png'
                        temp_path = os.path.join(PREVIEWS_FOLDER, f"prev_img_{uuid.uuid4().hex}.{ext}")
                        img.save(temp_path)
                        temp_image_files.append(temp_path)
                        image_paths.append(temp_path)
                    else:
                        image_paths.append(None)

            # Parse image_sizes for preview (default 1x1 inch)
            image_sizes = []
            raw_sizes = request.form.get("image_sizes")
            if raw_sizes:
                try:
                    image_sizes = json.loads(raw_sizes)
                except Exception:
                    image_sizes = []
            if not image_sizes:
                widths = request.form.getlist("image_widths")
                heights = request.form.getlist("image_heights")
                for w, h in zip(widths, heights):
                    try:
                        image_sizes.append({"width": float(w or 1.0), "height": float(h or 1.0)})
                    except Exception:
                        image_sizes.append({"width": 1.0, "height": 1.0})

            build_letter(upload_path, temp_docx_path, full_code, curr_office,
                         letter_fields_from_form(request.form), options_from_form(request.form),
                         image_paths=image_paths, image_sizes=image_sizes)
            attach_original(temp_docx_path, cover_for_from_form(request.form))

            # Cleanup temp image files used for preview
            for p in temp_image_files:
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
        else:
            return jsonify({"success": False, "error": "Invalid action type"}), 400

        if inline_mode:
            with open(temp_docx_path, "rb") as fh:
                data = io.BytesIO(fh.read())
            try:
                os.remove(temp_docx_path)
            except Exception:
                pass
            resp = send_file(data, mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                             as_attachment=False, download_name="live_preview.docx")
            resp.headers["Cache-Control"] = "no-store"
            return resp
            
        # Upload the temporary preview doc to OneDrive previews folder
        if os.environ.get("ONEDRIVE_PREVIEW_SHARE_URL") or os.environ.get("ONEDRIVE_SHARE_URL"):
            success = upload_file_to_share(temp_docx_path, gen_name, is_preview=True, office_code=office_code)
            if success:
                from services.onedrive import delete_file_from_share
                form_hash = compute_dashboard_form_hash(request.form)
                session['last_preview_filename'] = gen_name
                session['last_preview_hash'] = form_hash
                session['last_preview_code'] = full_code
                session.modified = True
                
                url = get_word_online_url(gen_name, is_preview=True, office_code=office_code)
                return jsonify({
                    "success": True, 
                    "word_online_url": url,
                    "preview_filename": gen_name,
                    "form_hash": form_hash
                })
            else:
                import services.onedrive as od
                return jsonify({"success": False, "error": f"Failed to upload preview to OneDrive. {od.LAST_ERROR}"})
        else:
            return jsonify({"success": False, "error": "OneDrive is not configured. Cannot preview in Word Online."})
        
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/extract_text", methods=["POST"])
@login_required
def extract_text():
    file = request.files.get("docx_file")
    if not file or not allowed_file(file.filename):
        return jsonify({"success": False, "error": "Invalid file"}), 400
        
    try:
        from services.word_editor import extract_document_details
        from offices import get_current_office
        curr_office = get_current_office()
        default_sender = curr_office.get('manager_title', '')
        user_email = session.get('user', {}).get('email', '')

        fields, tables_data = extract_document_details(file, user_email=user_email, default_sender=default_sender)
        body_content = fields.get("full_body_html") or fields.get("full_body") or ""

        return jsonify({
            "success": True,
            "text": body_content,
            "fields": fields,
            "tables_data": tables_data
        })
    except Exception as e:
        logger.exception("Error extracting text from docx")
        return jsonify({"success": False, "error": str(e)}), 500

@app.route("/upload_reserved/<int:doc_id>", methods=["POST"])
@login_required
def upload_reserved(doc_id):
    """Upload finalized document for a reserved serial."""
    doc = Document.query.get_or_404(doc_id)
    
    if doc.doc_type != "reserved":
        flash("This document is not eligible for this action.", "danger")
        return redirect(url_for("documents"))
        
    file = request.files.get("docx_file")
    if not file or file.filename == "":
        flash("Please select a Word document to upload.", "warning")
        return redirect(url_for("documents"))
        
    if not allowed_file(file.filename):
        flash("Only .docx files are accepted.", "danger")
        return redirect(url_for("documents"))
        
    try:
        now = datetime.now()
        timestamp = now.strftime("%Y%md_%H%M%S")
        original_name = secure_filename(file.filename)
        generated_name = f"Final_{timestamp}_{doc.full_code.replace(' ', '_')}.docx"
        
        generated_path = os.path.join(GENERATED_FOLDER, generated_name)
        file.save(generated_path)
        
        from services.pdf_converter import convert_docx_to_pdf
        generated_pdf_name = generated_name.replace(".docx", ".pdf")
        generated_pdf_path = os.path.join(GENERATED_FOLDER, generated_pdf_name)
        pdf_success = convert_docx_to_pdf(generated_path, generated_pdf_path)
        if not pdf_success:
            generated_pdf_name = None
            
        doc.filename = original_name
        doc.generated_filename = generated_name
        doc.generated_pdf_filename = generated_pdf_name
        
        is_admin = is_current_user_admin()
        status = 'approved' if is_admin else 'pending'
        
        if status == 'approved':
            from services.onedrive import upload_file_to_share
            if os.environ.get("ONEDRIVE_SHARE_URL"):
                upload_file_to_share(generated_path, generated_name, office_code=doc.office_code)
                if generated_pdf_name:
                    upload_file_to_share(generated_pdf_path, generated_pdf_name, office_code=doc.office_code)
                    
        doc.status = status
        db.session.commit()
        
        if status == 'approved':
            flash("Final document uploaded and approved!", "success")
        else:
            flash("Final document uploaded successfully. It is pending admin approval.", "info")
            
    except Exception as e:
        flash(f"Error processing finalized document: {e}", "danger")
        
    return redirect(url_for("documents"))

@app.route("/edit/<int:doc_id>", methods=["GET", "POST"])
@login_required
def edit(doc_id):
    """Edit a document's details, content, serial number, and regenerate it."""
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("You do not have permission to modify this document.", "danger")
        return redirect(url_for("documents"))

    if doc.doc_type == "scanned":   # a scan has no Word file to rebuild: it has its own page
        return redirect(url_for("stamp", doc_id=doc.id))
    if doc.doc_type == "council":   # minutes are rebuilt from their meeting
        return redirect(url_for("council_of_document", doc_id=doc.id))

    doc_office = getattr(doc, 'office_code', None) or 'ESSIC'
    from offices import get_office_by_code
    office_cfg = get_office_by_code(doc_office)

    from services.letter_builder import build_letter, load_options, options_from_form, with_opening
    is_letter = doc.doc_type in ("direct", "letter", "request")
    saved_options = load_options(doc)

    if request.method == "POST":
        problem = missing_letter_field(request.form) if is_letter else None
        if problem:
            flash(problem, "warning")
            return redirect(url_for("edit", doc_id=doc_id))
        try:
            new_serial = int(request.form["serial_number"])
            if new_serial < 1:
                raise ValueError
        except (ValueError, KeyError):
            flash("Serial number must be a positive integer.", "danger")
            return redirect(url_for("edit", doc_id=doc_id))

        # Check serial uniqueness if changed
        if new_serial != doc.serial_number:
            from services.numbering import serial_taken
            if serial_taken(new_serial, doc.month, doc.year, doc_office, exclude_id=doc.id):
                flash(f"Serial number {new_serial} is already used for this month in {doc_office} (or belongs to a letter in the recycle bin). Please choose another.", "danger")
                return redirect(url_for("edit", doc_id=doc_id))

        # Regenerate full code with new serial
        # A dated number ("No. 8 ENG.CSED 31-10-2026") keeps its own day, whatever day it is edited on
        dated = re.search(r"\b(\d{2})-\d{2}-\d{4}$", doc.full_code or "")
        new_full_code = build_full_code(new_serial, doc.month, doc.year, office_code=doc_office,
                                        day=int(dated.group(1)) if dated else None)

        # Update metadata fields
        if "file_title" in request.form:
            new_title = request.form.get("file_title", "").strip()
            if new_title:
                doc.file_title = new_title

        doc.recipient = request.form.get("recipient", doc.recipient or "").strip()
        doc.subject = request.form.get("subject", doc.subject or "").strip()
        doc.holder_name = request.form.get("holder_name", doc.holder_name or "").strip()
        doc.position = request.form.get("position", doc.position or "").strip()
        doc.sender = request.form.get("sender", doc.sender or "").strip()
        doc.is_internal = request.form.get("is_internal") == "1"
        doc.manager_is_sender = request.form.get("manager_is_sender") == "1"
        
        full_body = request.form.get("full_body")
        if full_body is not None:
            doc.generated_body = full_body

        # Check if user uploaded a replacement .docx file
        replacement_file = request.files.get("docx_file")
        if replacement_file and replacement_file.filename and allowed_file(replacement_file.filename):
            new_orig_name = secure_filename(replacement_file.filename)
            new_orig_path = os.path.join(UPLOAD_FOLDER, new_orig_name)
            replacement_file.save(new_orig_path)
            doc.filename = new_orig_name

        # Locate base uploaded file or template
        upload_path = os.path.join(UPLOAD_FOLDER, doc.filename)
        fallback_template = office_cfg.get('template', SYSTEM_TEMPLATE_FILENAME)
        
        if not os.path.exists(upload_path):
            base_path = os.path.join(BASE_DIR, doc.filename)
            if os.path.exists(base_path):
                upload_path = base_path
            else:
                upload_path = os.path.join(BASE_DIR, fallback_template)

        if not os.path.exists(upload_path):
            flash("Original template or uploaded file not found. Cannot regenerate document.", "danger")
            return redirect(url_for("documents"))

        old_generated_filename = doc.generated_filename
        old_generated_pdf_filename = doc.generated_pdf_filename

        stem = doc.filename.rsplit(".", 1)[0]
        new_generated_name = f"{stem}__{new_full_code.replace(' ', '_')}.docx"
        new_generated_path = os.path.join(GENERATED_FOLDER, new_generated_name)

        try:
            # Check if this document uses template replacement (direct, letter, request, or has body)
            is_template_based = doc.doc_type in ["direct", "letter", "request"] or bool(doc.generated_body)
            
            if is_template_based:
                options = options_from_form(request.form, stored=saved_options)
                doc.render_options = json.dumps(options, ensure_ascii=False)

                if doc.doc_type in ["direct", "letter", "request"]:
                    tmpl_path = os.path.join(BASE_DIR, fallback_template)
                    if not os.path.exists(tmpl_path):
                        tmpl_path = upload_path
                else:
                    tmpl_path = upload_path

                build_letter(tmpl_path, new_generated_path, new_full_code, office_cfg,
                             letter_fields_from_doc(doc), options)
                warning = attach_original(new_generated_path, options.get("cover_for"))
                if warning:
                    flash(warning, "warning")
            else:
                from services.word_editor import replace_placeholder, update_code_in_docx
                replace_placeholder(upload_path, new_generated_path, new_full_code)
                if doc.full_code and doc.full_code != new_full_code:
                    update_code_in_docx(new_generated_path, doc.full_code, new_full_code)

            # Sync changes back to the original file in UPLOAD_FOLDER so it reflects the edits
            if os.path.exists(upload_path) and upload_path.startswith(UPLOAD_FOLDER):
                import shutil
                shutil.copyfile(new_generated_path, upload_path)

            # Convert to PDF
            from services.pdf_converter import convert_docx_to_pdf
            new_generated_pdf_name = new_generated_name.replace(".docx", ".pdf")
            new_generated_pdf_path = os.path.join(GENERATED_FOLDER, new_generated_pdf_name)
            pdf_success = convert_docx_to_pdf(new_generated_path, new_generated_pdf_path)
            new_pdf_file = new_generated_pdf_name if pdf_success else None

        except Exception as e:
            logger.exception("Error regenerating document in edit")
            flash(f"Error regenerating document: {e}", "danger")
            return redirect(url_for("documents"))

        # Clean up old local generated files if name changed
        if old_generated_filename and old_generated_filename != new_generated_name:
            old_path = os.path.join(GENERATED_FOLDER, old_generated_filename)
            if os.path.exists(old_path):
                try: os.remove(old_path)
                except OSError: pass

        if old_generated_pdf_filename and old_generated_pdf_filename != new_pdf_file:
            old_pdf_path = os.path.join(GENERATED_FOLDER, old_generated_pdf_filename)
            if os.path.exists(old_pdf_path):
                try: os.remove(old_pdf_path)
                except OSError: pass

        registers.remember_qr(doc)
        doc.serial_number = new_serial
        doc.full_code = new_full_code
        doc.generated_filename = new_generated_name
        doc.generated_pdf_filename = new_pdf_file

        from services.onedrive import get_word_online_url, upload_file_to_share, delete_file_from_share
        try:
            doc.sharepoint_url = get_word_online_url(new_generated_name, office_code=doc.office_code)
        except Exception:
            pass

        db.session.commit()

        # Sync to OneDrive
        if os.environ.get("ONEDRIVE_SHARE_URL"):
            if old_generated_filename and old_generated_filename != new_generated_name:
                try: delete_file_from_share(old_generated_filename, office_code=doc.office_code)
                except Exception: pass
            if old_generated_pdf_filename and old_generated_pdf_filename != new_pdf_file:
                try: delete_file_from_share(old_generated_pdf_filename, office_code=doc.office_code)
                except Exception: pass

            up_ok = upload_file_to_share(new_generated_path, new_generated_name, office_code=doc.office_code)
            if not up_ok:
                from services.onedrive import LAST_ERROR
                if LAST_ERROR:
                    flash(f"تنبيه المزامنة مع OneDrive: {LAST_ERROR}", "warning")
            if new_pdf_file and os.path.exists(new_generated_pdf_path):
                upload_file_to_share(new_generated_pdf_path, new_pdf_file, office_code=doc.office_code)

        flash(f"تم تحديث المستند بنجاح: <strong>{new_full_code}</strong>", "success")
        return redirect(url_for("documents"))

    # GET request: prefill details if empty and uploaded docx exists
    if not doc.generated_body:
        upload_path = os.path.join(UPLOAD_FOLDER, doc.filename)
        if os.path.exists(upload_path):
            try:
                from services.word_editor import extract_document_details
                fields, _ = extract_document_details(upload_path, default_sender=office_cfg.get('manager_title', ''))
                if fields:
                    if not doc.recipient and fields.get("recipient"):
                        doc.recipient = fields.get("recipient")
                    if not doc.subject and fields.get("subject"):
                        doc.subject = fields.get("subject")
                    if not doc.holder_name and fields.get("holder_name"):
                        doc.holder_name = fields.get("holder_name")
                    if not doc.position and fields.get("position"):
                        doc.position = fields.get("position")
                    if not doc.sender and fields.get("sender"):
                        doc.sender = fields.get("sender")
                    extracted_body = fields.get("full_body_html") or fields.get("full_body")
                    if extracted_body:
                        doc.generated_body = extracted_body
            except Exception as e:
                logger.warning(f"Could not extract details for edit: {e}")

    body = doc.generated_body or ""
    if is_letter and saved_options is None and doc_office == "CSED":
        # Older Vice Dean letters took the opening sentence from the template; it now lives in the text
        body = with_opening(body)
    import secrets
    return render_template("edit.html", doc=doc, is_letter=is_letter, letter_body=body, options=saved_options or {},
                           qr_token=(saved_options or {}).get("qr_token") or secrets.token_urlsafe(12))


@app.route("/delete/<int:doc_id>", methods=["POST"])
@login_required
def delete(doc_id):
    """Move a document to the recycle bin; its files and its number are kept."""
    doc = Document.query.get(doc_id)
    if not doc:
        flash("المستند تم حذفه بالفعل أو غير موجود.", "info")
        return redirect(url_for("documents"))

    if not user_can_access_office(doc.office_code):
        flash("You do not have permission to delete this document.", "danger")
        return redirect(url_for("documents"))

    full_code = doc.full_code
    registers.move_to_trash(doc)
    db.session.commit()

    flash(f"نُقل المستند {full_code} إلى سلة المحذوفات، ويمكن استعادته منها.", "info")
    return redirect(url_for("documents"))


@app.route("/approve/<int:doc_id>", methods=["POST"])
@login_required
@admin_required
def approve(doc_id):
    """Approve a pending document and upload to OneDrive."""

    doc = Document.query.get_or_404(doc_id)
    user_email = session.get('user', {}).get('email', '')
    if not user_can_access_office(doc.office_code, user_email):
        flash(f"You do not have permission to approve documents for department {doc.office_code}.", "danger")
        return redirect(url_for("documents"))

    if doc.status == 'approved':
        flash("Document is already approved.", "info")
        return redirect(url_for("documents"))

    doc.status = 'approved'

    # If the document is missing a PDF, try to generate one now
    if doc.generated_filename and not doc.generated_pdf_filename:
        generated_path = os.path.join(GENERATED_FOLDER, doc.generated_filename)
        if os.path.exists(generated_path):
            from services.pdf_converter import convert_docx_to_pdf
            pdf_name = doc.generated_filename.replace(".docx", ".pdf")
            pdf_path = os.path.join(GENERATED_FOLDER, pdf_name)
            if convert_docx_to_pdf(generated_path, pdf_path):
                doc.generated_pdf_filename = pdf_name

    # Trigger OneDrive upload
    if doc.generated_filename:
        generated_path = os.path.join(GENERATED_FOLDER, doc.generated_filename)
        from services.onedrive import upload_file_to_share, LAST_ERROR
        if os.environ.get("ONEDRIVE_SHARE_URL") and os.path.exists(generated_path):
            success = upload_file_to_share(generated_path, doc.generated_filename, office_code=doc.office_code)
            # Also upload the PDF if available
            if doc.generated_pdf_filename:
                pdf_path = os.path.join(GENERATED_FOLDER, doc.generated_pdf_filename)
                if os.path.exists(pdf_path):
                    upload_file_to_share(pdf_path, doc.generated_pdf_filename, office_code=doc.office_code)
            if success:
                flash(f"Document {doc.full_code} approved and uploaded to OneDrive!", "success")
            else:
                import services.onedrive as od
                flash(f"Document {doc.full_code} approved, but OneDrive upload failed. Error: {od.LAST_ERROR}", "warning")
        else:
            flash(f"Document {doc.full_code} approved (OneDrive not configured or file missing).", "success")
    else:
        flash(f"Document {doc.full_code} approved.", "success")

    db.session.commit()
    return redirect(url_for("documents"))


def suggest_addressee(office_code, wanted, excluded):
    """Most recent saved recipient whose position matches, e.g. the dean: (holder_name, position)."""
    for c in Contact.query.filter(Contact.type == "recipient", Contact.holder_name.isnot(None)).filter(
            (Contact.office_code == office_code) | (Contact.office_code == None)).order_by(Contact.id.desc()):
        position = c.position or ""
        if c.holder_name.strip() and wanted in position and not any(x in position for x in excluded):
            return c.holder_name, position
    return "", ""


@app.route("/cover_letter/<int:doc_id>", methods=["GET", "POST"])
@login_required
def cover_letter(doc_id):
    """Draft, with AI, the manager's cover letter that forwards an existing letter to a higher authority."""
    from offices import OFFICE_CONFIGS, get_office_by_code, set_current_office
    from services.letter_builder import strip_office_codes
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("You do not have permission to open this document.", "danger")
        return redirect(url_for("documents"))
    if doc.doc_type == "reserved":
        flash("هذا رقم محجوز ولا يحتوي على خطاب.", "warning")
        return redirect(url_for("documents"))
    if doc.doc_type == "scanned":
        flash("هذا مستند ممسوح ضوئياً ولا يحتوي على نص يمكن تلخيصه.", "warning")
        return redirect(url_for("documents"))
    if doc.status != "approved" and not is_current_user_admin():
        flash("يمكن إنشاء خطاب التغطية بعد اعتماد المدير للخطاب الأصلي.", "warning")
        return redirect(url_for("documents"))

    own_office = get_office_by_code(doc.office_code)["code"]
    offices = [c for c in OFFICE_CONFIGS.values() if user_can_access_office(c["code"])]
    form = {
        "office": own_office, "recipient": "", "holder_name": "", "position": "", "notes": "",
        "subject": doc.subject or doc.file_title or "",
    }

    if request.method == "POST":
        form = {k: request.form.get(k, "").strip() for k in form}
        if form["office"] not in {c["code"] for c in offices}:
            flash("اختر الصفة التي يُرسل بها الخطاب.", "warning")
        elif not all(form[k] for k in ("recipient", "holder_name", "position", "subject")):
            flash("يرجى ملء جميع الحقول المطلوبة.", "warning")
        else:
            from services.cover_letter import draft_cover_letter, source_text
            from services.onedrive import download_file_from_share
            office_cfg = get_office_by_code(form["office"])
            signer = strip_office_codes(office_cfg.get("manager_title", ""))
            fetch = (lambda name, path: download_file_from_share(name, path, office_code=doc.office_code)) \
                if os.environ.get("ONEDRIVE_SHARE_URL") else None
            try:
                text = source_text(doc, {"generated": GENERATED_FOLDER}, fetch)
            except Exception:
                logger.exception("Could not read document %s for a cover letter", doc.id)
                text = ""
            if not text:
                flash("تعذر قراءة نص الخطاب الأصلي، لذلك لا يمكن تلخيصه.", "danger")
            else:
                result = draft_cover_letter(doc, text, form["recipient"], form["position"], form["subject"],
                                            signer, form["notes"], session["user"]["email"],
                                            private=request.form.get("private") == "1")
                if result["success"]:
                    set_current_office(form["office"])
                    return render_new_letter(form["office"], prefill={
                        "file_title": f"خطاب تغطية - {form['subject']}",
                        "recipient": form["recipient"], "holder_name": form["holder_name"],
                        "position": form["position"], "subject": form["subject"], "sender": signer,
                        "body": result["html"], "cover_for": doc.id, "source_code": doc.full_code,
                        "model": result["model"],
                    })
                flash(f"خطأ في توليد خطاب التغطية: {result['error']}", "danger")

    dean = suggest_addressee(own_office, "عميد", ("وكيل", "نائب"))
    president = suggest_addressee(own_office, "رئيس", ("نائب", "قسم", "مجلس"))
    presets = [
        {"label": "عميد الكلية", "recipient": "مكتب السيد الأستاذ الدكتور/ عميد كلية الهندسة",
         "holder_name": dean[0], "position": dean[1] or "عميد كلية الهندسة"},
        {"label": "رئيس الجامعة", "recipient": "مكتب السيد الأستاذ الدكتور/ رئيس الجامعة",
         "holder_name": president[0], "position": president[1] or "رئيس جامعة حورس"},
        {"label": "جهة أخرى", "recipient": "", "holder_name": "", "position": ""},
    ]
    return render_template("cover_letter.html", doc=doc, form=form, offices=offices, presets=presets)


# ─── Scanned paper documents: print the number on the PDF ─────────────────────
def scan_options(doc):
    """Saved stamp settings of a scanned document ({} for any other)."""
    from services.letter_builder import load_options
    return (load_options(doc) or {}).get("scan") or {}


def scan_source_path(doc):
    """Local path of the untouched scan, fetched from OneDrive when needed. None if it is gone."""
    name = scan_options(doc).get("source")
    if not name:
        return None
    path = os.path.join(UPLOAD_FOLDER, name)
    if not os.path.exists(path) and os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import download_file_from_share
        download_file_from_share(name, path, office_code=doc.office_code)
    return path if os.path.exists(path) and os.path.getsize(path) else None


def number_for_scan(args, office_code, doc=None):
    """(serial, full_code, date, taken) for the date and the optional manual number sent by the stamp page."""
    try:
        date = datetime.strptime((args.get("date") or "").strip(), "%Y-%m-%d")
    except ValueError:
        raise ValueError("اختر تاريخاً صحيحاً.")
    if not 1990 <= date.year <= datetime.now().year + 1:
        raise ValueError("سنة التاريخ غير صحيحة.")
    typed = (args.get("serial") or "").strip()
    if typed:
        if not typed.isdecimal() or not 1 <= int(typed) <= 999999:
            raise ValueError("الرقم المسلسل يجب أن يكون رقماً صحيحاً أكبر من صفر.")
        serial = int(typed)
    elif doc and (doc.month, doc.year) == (date.month, date.year):
        serial = doc.serial_number
    else:
        serial = get_next_serial(date.month, date.year, office_code=office_code)
    from services.numbering import serial_taken
    taken = serial_taken(serial, date.month, date.year, office_code, doc.id if doc else None)
    return serial, build_full_code(serial, date.month, date.year, office_code=office_code, day=date.day), date, taken


def scan_doc_or_none(doc_id):
    """(doc, problem): the scanned document being changed, if this user may change it."""
    if not doc_id:
        return None, None
    doc = db.session.get(Document, doc_id)
    if not doc or doc.doc_type != "scanned":
        return None, "المستند غير موجود."
    if not user_can_access_office(doc.office_code):
        return None, "ليس لديك صلاحية للوصول إلى هذا المستند."
    return doc, None


@app.route("/stamp")
@app.route("/stamp/<int:doc_id>")
@login_required
def stamp(doc_id=None):
    """Upload scanned PDFs and choose where the number is printed; with an id, change one already saved."""
    from offices import get_current_office
    doc, problem = scan_doc_or_none(doc_id)
    office_code = doc.office_code if doc else get_current_office()["code"]
    if not problem and not user_can_access_office(office_code):
        problem = "ليس لديك صلاحية على هذا القسم."
    if problem:
        flash(problem, "danger")
        return redirect(url_for("documents") if doc_id else url_for("portal"))
    saved = None
    if doc:
        if not scan_source_path(doc):
            flash("ملف المسح الأصلي غير متاح، لذلك لا يمكن تعديل مكان الرقم.", "warning")
            return redirect(url_for("documents"))
        opts = scan_options(doc)
        saved = {"id": doc.id, "code": doc.full_code, "serial": doc.serial_number, "title": doc.file_title or "",
                 "subject": doc.subject or "", "sender": doc.sender or "", "recipient": doc.recipient or "",
                 "date": opts.get("date") or f"{doc.year}-{doc.month:02d}-01", "stamp": opts.get("stamp") or {},
                 "source": url_for("stamp_source", doc_id=doc.id)}
    # Vercel refuses requests over 4.5 MB: the page shrinks bigger scans to fit
    limit = 4_200_000 if os.environ.get("VERCEL") == "1" else 19_000_000
    return render_template("stamp.html", saved=saved, office_code=office_code, max_bytes=limit,
                           today=datetime.now().strftime("%Y-%m-%d"))


@app.route("/stamp/<int:doc_id>/source")
@login_required
def stamp_source(doc_id):
    """The scan as it was uploaded, without the number."""
    doc, problem = scan_doc_or_none(doc_id)
    path = None if problem else scan_source_path(doc)
    if not path:
        abort(404)
    return send_file(path, mimetype="application/pdf")


@app.route("/api/stamp/number")
@login_required
def stamp_number():
    """The number a scan would get, for the preview."""
    from offices import get_office_by_code
    from services.pdf_stamp import label_text
    doc, problem = scan_doc_or_none(request.args.get("doc_id", type=int))
    office_code = doc.office_code if doc else get_office_by_code(request.args.get("office"))["code"]
    if problem or not user_can_access_office(office_code):
        return jsonify(error=problem or "ليس لديك صلاحية على هذا القسم."), 403
    try:
        serial, code, _date, taken = number_for_scan(request.args, office_code, doc)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    return jsonify(serial=serial, code=code, taken=taken,
                   labels={s: label_text(code, office_code, s) for s in ("full", "code")})


@app.route("/api/stamp", methods=["POST"])
@login_required
def stamp_save():
    """Reserve the number, print it on the scan and save the result; also used to change a saved scan."""
    from offices import get_office_by_code
    from services.pdf_stamp import StampError, clean_options, label_text, stamp_pdf
    form = request.form
    doc, problem = scan_doc_or_none(form.get("doc_id", type=int))
    office_code = doc.office_code if doc else get_office_by_code(form.get("office"))["code"]
    if problem or not user_can_access_office(office_code):
        return jsonify(error=problem or "ليس لديك صلاحية على هذا القسم."), 403

    if doc:
        source = scan_source_path(doc)
        if not source:
            return jsonify(error="ملف المسح الأصلي غير متاح."), 404
    else:
        upload = request.files.get("pdf")
        source = upload.read() if upload else b""
        if b"%PDF-" not in source[:1024]:
            return jsonify(error="ارفع ملف PDF."), 400

    try:
        serial, code, date, taken = number_for_scan(form, office_code, doc)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    if taken:
        return jsonify(error=f"الرقم {serial} مستخدم بالفعل في شهر {date.month:02d}-{date.year}. اختر رقماً آخر."), 409

    opts = clean_options(form)
    tail = f"{datetime.now():%Y%m%d_%H%M%S}_{code.replace(' ', '_')}.pdf"
    pdf_name = f"Scan_{tail}"
    pdf_path = os.path.join(GENERATED_FOLDER, pdf_name)
    try:
        stamp_pdf(source, pdf_path, label_text(code, office_code, opts["label"]), opts)
    except StampError as e:
        return jsonify(error=str(e)), 400

    new_files = [(pdf_path, pdf_name)]
    if doc:
        source_name = scan_options(doc)["source"]
    else:
        source_name = f"ScanOriginal_{tail}"
        source_path = os.path.join(UPLOAD_FOLDER, source_name)
        with open(source_path, "wb") as f:
            f.write(source)
        new_files.append((source_path, source_name))

    warning = None
    if os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import upload_file_to_share
        if not all([upload_file_to_share(path, name, office_code=office_code) for path, name in new_files]):
            if os.environ.get("VERCEL") == "1":   # the server keeps no files: without OneDrive the scan would be lost
                return jsonify(error="تعذر الحفظ على OneDrive، ولم يُحجز أي رقم. حاول مرة أخرى."), 502
            warning = "حُفظ الملف على هذا الجهاز، لكن تعذر رفعه إلى OneDrive."

    old_pdf = doc.generated_pdf_filename if doc else None
    if not doc:
        user = session.get("user", {})
        # only shown in the list, never used as a path, so an Arabic name is kept as it is
        shown_name = re.split(r"[\\/]", form.get("original_name") or "")[-1].strip()[-200:]
        doc = Document(filename=shown_name or "scan.pdf",
                       office_code=office_code, doc_type="scanned",
                       status="approved" if is_current_user_admin() else "pending",
                       username=user.get("name", "Unknown"), email=user.get("email", ""))
        db.session.add(doc)
    doc.serial_number, doc.full_code, doc.month, doc.year = serial, code, date.month, date.year
    doc.generated_pdf_filename = pdf_name
    doc.file_title = (form.get("title") or "").strip()[:255] or doc.filename.rsplit(".", 1)[0]
    for field in ("subject", "sender", "recipient"):
        setattr(doc, field, (form.get(field) or "").strip())
    doc.render_options = json.dumps(
        {"scan": {"source": source_name, "date": date.strftime("%Y-%m-%d"), "stamp": opts}}, ensure_ascii=False)
    db.session.commit()

    if old_pdf and old_pdf != pdf_name:
        try:
            os.remove(os.path.join(GENERATED_FOLDER, old_pdf))
        except OSError:
            pass
        if os.environ.get("ONEDRIVE_SHARE_URL"):
            from services.onedrive import delete_file_from_share
            delete_file_from_share(old_pdf, office_code=office_code)
    return jsonify(id=doc.id, code=code, approved=doc.status == "approved", warning=warning,
                   view=url_for("view_pdf", doc_id=doc.id), download=url_for("download_pdf", doc_id=doc.id))


@app.route("/make_external/<int:doc_id>", methods=["POST"])
@login_required
def make_external(doc_id):
    """Turn an approved internal letter into an external one: same code and text, manager's signature."""
    doc = Document.query.get_or_404(doc_id)
    if not user_can_access_office(doc.office_code):
        flash("You do not have permission to modify this document.", "danger")
        return redirect(url_for("documents"))
    if not doc.is_internal or doc.doc_type != "direct":
        flash("هذا المستند ليس مراسلة داخلية.", "warning")
        return redirect(url_for("documents"))
    if doc.status != "approved":
        flash("لا يمكن التحويل إلى خطاب خارجي قبل اعتماد المدير.", "warning")
        return redirect(url_for("documents"))

    from offices import get_office_by_code
    from services.letter_builder import build_letter, load_options, with_opening
    office_cfg = get_office_by_code(doc.office_code)
    options = load_options(doc)
    body = doc.generated_body or ""
    if options is None:
        options = {}
        if re.search(r"\{\{(TABLE|IMAGE)_\d+\}\}", body):
            flash("هذا الخطاب قديم ويحتوي على جدول أو صورة غير محفوظة في النظام. افتحه من «تعديل» وأضفها إلى النص، ثم احفظ وحوّله.", "warning")
            return redirect(url_for("documents"))
        if doc.office_code == "CSED":
            body = with_opening(body)

    fields = letter_fields_from_doc(doc)
    fields.update(full_body=body, sender="", is_internal=False, manager_is_sender=False)
    options = {**options, "remove_signature": False, "internal_sender": doc.sender or ""}

    name = doc.generated_filename or f"{doc.full_code.replace(' ', '_')}.docx"
    path = os.path.join(GENERATED_FOLDER, name)
    new_path = os.path.join(GENERATED_FOLDER, f"external_{doc.id}_{name}")
    try:
        build_letter(os.path.join(BASE_DIR, office_cfg["template"]), new_path, doc.full_code, office_cfg, fields, options)
        os.replace(new_path, path)          # the old file stays untouched unless the new one is complete
    except Exception:
        logger.exception("Could not convert document %s to external", doc.id)
        flash("تعذر تحويل الخطاب إلى خارجي، ولم يتغير شيء.", "danger")
        return redirect(url_for("documents"))

    from services.pdf_converter import convert_docx_to_pdf
    pdf_name = name.rsplit(".", 1)[0] + ".pdf"
    pdf_path = os.path.join(GENERATED_FOLDER, pdf_name)
    doc.generated_filename = name
    doc.generated_pdf_filename = pdf_name if convert_docx_to_pdf(path, pdf_path) else None
    doc.is_internal = False
    doc.manager_is_sender = False
    doc.sender = office_cfg.get("manager_title", "")
    doc.generated_body = body
    doc.render_options = json.dumps(options, ensure_ascii=False)
    db.session.commit()

    if os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import upload_file_to_share
        import services.onedrive as od
        if not upload_file_to_share(path, name, office_code=doc.office_code):
            flash(f"تنبيه المزامنة مع OneDrive: {od.LAST_ERROR}", "warning")
        elif doc.generated_pdf_filename:
            upload_file_to_share(pdf_path, pdf_name, office_code=doc.office_code)
    flash(f"تم تحويل الخطاب <strong>{doc.full_code}</strong> إلى مراسلة خارجية بتوقيع المدير.", "success")
    return redirect(url_for("documents"))


@app.route("/reject/<int:doc_id>", methods=["POST"])
@login_required
@admin_required
def reject(doc_id):
    """Reject a pending document."""
    doc = Document.query.get_or_404(doc_id)
    user_email = session.get('user', {}).get('email', '')
    if not user_can_access_office(doc.office_code, user_email):
        flash(f"You do not have permission to reject documents for department {doc.office_code}.", "danger")
        return redirect(url_for("documents"))

    if doc.status != 'pending':
        flash("Only pending documents can be rejected.", "warning")
        return redirect(url_for("documents"))

    doc.status = 'rejected'
    db.session.commit()
    flash(f"Document {doc.full_code} has been rejected.", "info")
    return redirect(url_for("documents"))


@app.route("/users")
@login_required
@super_admin_required
def users():
    """User Management Page."""
    super_admin = "aelshafee@horus.edu.eg"
    current_user_email = session.get('user', {}).get('email', '')
    
    query = User.query
    if current_user_email != super_admin:
        query = query.filter(User.email != super_admin)
        
    all_users = query.order_by(User.created_at.desc()).all()
    from offices import OFFICE_CONFIGS
    return render_template("users.html", users=all_users, ALL_OFFICES=OFFICE_CONFIGS)


@app.route("/users/role/<email>", methods=["POST"])
@login_required
@super_admin_required
def toggle_user_role(email):
    user = User.query.filter_by(email=email).first_or_404()
    if user.email in ADMIN_EMAILS:
        flash("Cannot change role of a root admin.", "warning")
    else:
        user.role = 'admin' if user.role == 'user' else 'user'
        db.session.commit()
        flash(f"User {email} is now {user.role}.", "success")
    return redirect(url_for("users"))


@app.route("/users/delete/<email>", methods=["POST"])
@login_required
@super_admin_required
def delete_user(email):
    user = User.query.filter_by(email=email).first_or_404()
    if user.email in ADMIN_EMAILS:
        flash("Cannot delete a root admin.", "warning")
    else:
        db.session.delete(user)
        db.session.commit()
        sign_in.end_all(email)
        flash(f"User {email} has been deleted.", "info")
    return redirect(url_for("users"))


@app.route("/users/add", methods=["POST"])
@login_required
@super_admin_required
def add_user():
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    role = request.form.get("role", "user").strip()

    allowed_list = request.form.getlist("allowed_offices")
    if 'ALL' in allowed_list or not allowed_list:
        allowed_str = 'ALL'
    else:
        allowed_str = ','.join(allowed_list)

    if not name or not email:
        flash("Name and email are required.", "warning")
        return redirect(url_for("users"))

    if User.query.filter_by(email=email).first():
        flash("A user with this email already exists.", "warning")
        return redirect(url_for("users"))

    totp_secret = pyotp.random_base32()
    user = User(
        email=email,
        name=name,
        totp_secret=totp_secret,
        is_setup=False,
        role=role,
        allowed_offices=allowed_str
    )
    db.session.add(user)
    db.session.commit()
    flash(f"User {name} added successfully as {role} with access to {allowed_str}.", "success")
    return redirect(url_for("users"))


@app.route("/users/edit/<email>", methods=["POST"])
@login_required
@super_admin_required
def edit_user(email):
    user = User.query.filter_by(email=email).first_or_404()

    name = request.form.get("name", "").strip()
    role = request.form.get("role", user.role).strip()
    reset_otp = request.form.get("reset_otp") == "on"

    allowed_list = request.form.getlist("allowed_offices")
    if 'ALL' in allowed_list or not allowed_list:
        allowed_str = 'ALL'
    else:
        allowed_str = ','.join(allowed_list)

    if name:
        user.name = name

    if user.email not in ADMIN_EMAILS:
        user.role = role
    elif role != 'admin':
        flash("Cannot remove admin role from a root admin.", "warning")

    user.allowed_offices = allowed_str

    if reset_otp:
        user.totp_secret = pyotp.random_base32()
        user.is_setup = False
        flash(f"Authenticator reset for {user.name}.", "info")

    db.session.commit()
    if reset_otp:
        sign_in.end_all(user.email)
    flash(f"User {user.email} updated successfully.", "success")
    return redirect(url_for("users"))


# ── AI Content Generator Routes ─────────────────────────────────────────────
# The AI only prepares a draft: it opens in the normal letter editor, and the number is
# reserved when the user saves it there (same path as a hand-written letter).

@app.route("/ai/new", methods=["GET", "POST"])
@login_required
def ai_step1():
    from offices import get_current_office
    from services.ai_generator import get_user_keys
    from services.ai_writer import DOC_TYPES, LANGUAGES, LENGTHS, TONES, reference_text, write_document
    from services.letter_builder import strip_office_codes

    office = get_current_office()
    user_email = session["user"]["email"]
    names = {"gemini": "Gemini", "groq": "Groq", "cloudflare": "Cloudflare", "deepseek": "DeepSeek"}
    providers = [names[k] for k, v in get_user_keys(user_email).items() if v]
    form = {"prompt": "", "doc_type": "auto", "tone": "formal", "length": "medium", "language": "ar",
            "provider": "", "recipient": "", "holder_name": "", "position": "", "reference": "", "private": ""}

    if request.method == "POST":
        form = {k: request.form.get(k, "").strip() or default for k, default in form.items()}
        for key, allowed, default in (("doc_type", DOC_TYPES, "auto"), ("tone", TONES, "formal"),
                                      ("length", LENGTHS, "medium"), ("language", LANGUAGES, "ar")):
            if form[key] not in allowed:
                form[key] = default
        problem, reference = None, form["reference"]
        upload = request.files.get("reference_file")
        if upload and upload.filename:
            try:
                reference = f"{reference}\n\n{reference_text(upload)}".strip()
            except ValueError as e:
                problem = str(e)
        if not form["prompt"]:
            problem = "اكتب ما تريد إنشاءه."
        if not user_can_access_office(office["code"]):
            problem = "ليس لديك صلاحية الكتابة باسم هذه الجهة."
        if problem:
            flash(problem, "warning")
        else:
            draft = write_document(form, reference, user_email)
            if draft["success"]:
                if not draft["complete"]:
                    flash("توقف الذكاء الاصطناعي قبل إكمال النص. راجع نهايته، أو اطلب طولاً أقل.", "warning")
                letter = draft["layout"] == "letter"
                return render_new_letter(office["code"], prefill={
                    **{k: draft[k] for k in ("file_title", "recipient", "holder_name", "position", "subject", "body", "model")},
                    "sender": strip_office_codes(office.get("manager_title", "")) if letter else "",
                    "remove_header_table": not letter,
                    "remove_signature": not draft["signature"],
                    "ai_prompt": form["prompt"],
                })
            flash(f"خطأ في توليد المحتوى: {draft['error']}", "danger")

    contacts = Contact.query.filter(Contact.type == "recipient").filter(
        (Contact.office_code == office["code"]) | (Contact.office_code == None)).all()
    return render_template("ai_write.html", form=form, types=DOC_TYPES, tones=TONES, lengths=LENGTHS,
                           languages=LANGUAGES, providers=providers,
                           contacts=[{"name": c.name, "holder_name": c.holder_name or "", "position": c.position or ""}
                                     for c in contacts])


@app.route("/ai/compose/<doc_type>")
@login_required
def ai_compose(doc_type):
    """Old address of the second step."""
    return redirect(url_for("ai_step1"))


@app.route("/api/ai/edit", methods=["POST"])
@login_required
def ai_edit_text():
    """The assistant inside the letter editor."""
    from services.ai_writer import edit_text
    data = request.get_json(silent=True) or {}
    result = edit_text(str(data.get("html") or ""), str(data.get("action") or ""),
                       str(data.get("instruction") or "").strip(), session["user"]["email"],
                       private=data.get("private") is True)
    return jsonify(result)


@app.route("/api/ai/improve", methods=["POST"])
@login_required
def ai_improve_text():
    """Some paragraphs of a reformatted report: the improved wording of each, with what must be checked."""
    from services.ai_improve import improve
    data = request.get_json(silent=True) or {}
    return jsonify(improve(data.get("items"), data.get("mode"), session["user"]["email"], data.get("private") is True))


@app.route("/settings/test", methods=["POST"])
@login_required
def settings_test_key():
    from services.ai_generator import test_provider
    return jsonify(test_provider(str((request.get_json(silent=True) or {}).get("provider") or ""), session["user"]["email"]))


@app.context_processor
def ai_privacy():
    from services.ai_generator import always_private
    return {"ai_always_private": lambda: always_private((session.get("user") or {}).get("email", ""))}


@app.route("/api/cleanup_previews", methods=["POST", "GET"])
@login_required
@admin_required
def api_cleanup_previews():
    cleanup_old_previews()
    return jsonify({"success": True, "message": "Preview files cleaned up successfully."})


# ─── Entry Point ─────────────────────────────────────────────────────────────

@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings_page():
    user_email = session['user']['email']
    user = User.query.filter_by(email=user_email).first()
    
    if not user:
        flash("User not found in database.", "danger")
        return redirect(url_for('documents'))

    from services.ai_generator import always_private, cloudflare_setting, encrypt_api_key, get_user_keys, model_name, private_setting

    if request.method == "POST":
        account, token = request.form.get("cloudflare_account", "").strip().lower(), request.form.get("cloudflare_token", "").strip()
        if (account or token) and not (re.fullmatch(r"[0-9a-f]{32}", account) and token):
            flash("لم يُحفظ شيء: يحتاج Cloudflare إلى رقم الحساب (32 حرفاً ورقماً) والمفتاح معاً.", "danger")
            return redirect(url_for('settings_page'))
        Setting.write(cloudflare_setting(user_email), encrypt_api_key(f"{account}:{token}") if token else "")
        Setting.write(private_setting(user_email), "1" if request.form.get("always_private") == "1" else "0")
        gemini = request.form.get("gemini_key", "").strip()
        groq = request.form.get("groq_key", "").strip()
        deepseek = request.form.get("deepseek_key", "").strip()
        
        user.gemini_api_key = encrypt_api_key(gemini) if gemini else ""
        user.groq_api_key = encrypt_api_key(groq) if groq else ""
        user.deepseek_api_key = encrypt_api_key(deepseek) if deepseek else ""
        
        db.session.commit()
        flash("API Keys saved securely.", "success")
        return redirect(url_for('settings_page'))

    user_keys = get_user_keys(user_email)
    account, _, token = user_keys.get("cloudflare", "").partition(":")
    return render_template("settings.html", user_keys=user_keys, cf_account=account, cf_token=token, private=always_private(user_email),
                           models={n: model_name(n) for n in ("Groq", "Cloudflare", "Gemini", "DeepSeek")})


# ─── Contacts Management ─────────────────────────────────────────────────────

@app.route("/contacts")
@login_required
def contacts():
    all_contacts = Contact.query.order_by(Contact.name).all()
    return render_template("contacts.html", contacts=all_contacts)


@app.route("/contacts/add", methods=["POST"])
@login_required
@admin_required
def add_contact():
    name = request.form.get("name", "").strip()
    c_type = request.form.get("type", "").strip()
    holder_name = request.form.get("holder_name", "").strip()
    position = request.form.get("position", "").strip()
    
    if name:
        contact = Contact(
            name=name,
            type=c_type if c_type else None,
            holder_name=holder_name,
            position=position
        )
        db.session.add(contact)
        db.session.commit()
        flash("Contact added successfully.", "success")
    else:
        flash("Name is required.", "danger")
        
    return redirect(url_for('contacts'))


@app.route("/contacts/edit/<int:contact_id>", methods=["POST"])
@login_required
@admin_required
def edit_contact(contact_id):
    contact = Contact.query.get_or_404(contact_id)
    contact.name = request.form.get("name", "").strip()
    c_type = request.form.get("type", "").strip()
    contact.type = c_type if c_type else None
    contact.holder_name = request.form.get("holder_name", "").strip()
    contact.position = request.form.get("position", "").strip()
    
    db.session.commit()
    flash("Contact updated successfully.", "success")
    return redirect(url_for('contacts'))


@app.route("/contacts/delete/<int:contact_id>", methods=["POST"])
@login_required
@admin_required
def delete_contact(contact_id):
    contact = Contact.query.get_or_404(contact_id)
    db.session.delete(contact)
    db.session.commit()
    flash("Contact deleted successfully.", "success")
    return redirect(url_for('contacts'))


@app.route("/uploads/<path:filename>")
@login_required
def serve_upload(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)


def delete_file(name, folder, office_code):
    """Remove one stored file from this machine and from OneDrive."""
    if not name:
        return
    try:
        os.remove(os.path.join(folder, os.path.basename(name)))
    except OSError:
        pass
    if os.environ.get("ONEDRIVE_SHARE_URL"):
        from services.onedrive import delete_file_from_share
        delete_file_from_share(name, office_code=office_code)


def delete_document_files(doc):
    """Files of a document that is being deleted for good."""
    delete_file(doc.generated_filename, GENERATED_FOLDER, doc.office_code)
    delete_file(doc.generated_pdf_filename, GENERATED_FOLDER, doc.office_code)
    delete_file(scan_options(doc).get("source"), UPLOAD_FOLDER, doc.office_code)


from types import SimpleNamespace
import council

_helpers = SimpleNamespace(
    login_required=login_required, admin_required=admin_required, is_admin=is_current_user_admin,
    can_access=user_can_access_office, allowed_offices=get_user_allowed_offices, render_new_letter=render_new_letter,
    delete_file=delete_file, delete_document_files=delete_document_files, scan_options=scan_options,
    upload_folder=UPLOAD_FOLDER, generated_folder=GENERATED_FOLDER, base_dir=BASE_DIR)
registers.register(app, _helpers)
sign_in.register(app, login_required, super_admin_required)
council.register(app, _helpers)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", os.environ.get("FLASK_RUN_PORT", 5001)))
    app.run(debug=True, host="0.0.0.0", port=port)