"""Who may do what: sign-in, administrator and department checks shared by every route."""

from functools import wraps

from config import ADMIN_EMAILS
from flask import flash, redirect, request, session, url_for
from models import User


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user" not in session:
            if (
                session.get("renew")
                and request.method == "GET"
                and request.headers.get("Sec-Fetch-Mode", "navigate") == "navigate"
            ):
                session["next"] = request.full_path.rstrip("?")  # opened again after the code
            return redirect(url_for("login"))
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
        user_email = session.get("user", {}).get("email", "")
    if not user_email:
        return False
    if user_email in ADMIN_EMAILS:
        return True
    user = user_row(user_email)
    if not user or user.role != "admin":
        return False
    raw = (user.allowed_offices or "ALL").strip().upper()
    return raw == "ALL"


def is_current_user_admin(user_email=None):
    if not user_email:
        user_email = session.get("user", {}).get("email", "")
    if not user_email:
        return False
    if user_email in ADMIN_EMAILS:
        return True
    user = user_row(user_email)
    return user is not None and user.role == "admin"


def get_user_allowed_offices(user_email=None):
    """Returns list of office codes allowed for the current or specified user."""
    from offices import OFFICE_CONFIGS

    if not user_email:
        user_email = session.get("user", {}).get("email", "")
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
        user_email = session.get("user", {}).get("email", "")
    if user_email in ADMIN_EMAILS:
        return True
    if not office_code:
        return False
    code = office_code.upper()
    if code == "HUEED":
        code = "CSED"
    allowed = get_user_allowed_offices(user_email)
    return code in allowed


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_current_user_admin():
            flash("You do not have permission to access this page.", "danger")
            return redirect(url_for("documents"))
        return f(*args, **kwargs)

    return decorated_function


def super_admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_current_user_super_admin():
            flash("Super Administrator access required to access this page.", "danger")
            return redirect(url_for("documents"))
        return f(*args, **kwargs)

    return decorated_function
