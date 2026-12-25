import base64
import io
import os
from datetime import UTC, datetime, timedelta
from functools import wraps
from urllib.parse import quote

import jwt
import pyotp
import qrcode
from flask import Flask, flash, redirect, render_template, request, session, url_for
from models import User, db
from security import LoginThrottle, init_csrf, is_safe_redirect, require_secret

app = Flask(__name__)
app.secret_key = require_secret("GATEWAY_SECRET_KEY")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
init_csrf(app)
totp_throttle = LoginThrottle()
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///gateway.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

# Shared secret for SSO JWT generation (must match in the child apps)
SSO_SECRET = require_secret("SSO_SECRET")

# URLs of the 3 systems
SYSTEMS = {
    "essic": {
        "name": "Essic",
        "url": "http://127.0.0.1:5001",
        "access_attr": "access_essic",
        "color": "primary",
        "icon": "bi-building-fill-gear",
        "desc": "Electronic Services & Science Innovation Center.",
        "image": "assets/tech_bg.jpg",
    },
    "faculty": {
        "name": "Vice Dean",
        "url": "http://127.0.0.1:5002",
        "access_attr": "access_faculty",
        "color": "success",
        "icon": "bi-bank2",
        "desc": "Document numbering and tracking for the Faculty.",
        "image": "assets/sidebar_bg.jpg",
    },
    "biomedical": {
        "name": "AIE Department",
        "url": "http://127.0.0.1:5003",
        "access_attr": "access_biomedical",
        "color": "info",
        "icon": "bi-cpu-fill",
        "desc": "Specialized system for the Artificial Intelligence Engineering dept.",
        "image": "",
    },
}

db.init_app(app)
with app.app_context():
    db.create_all()


@app.context_processor
def support_address():
    return {"SUPPORT_EMAIL": os.environ.get("SUPPORT_EMAIL", "ESSIC-Support@horus.edu.eg")}


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user" not in session:
            # Save the intended destination if it came from a child app
            next_url = request.args.get("next")
            if next_url:
                session["next_url"] = next_url
            return redirect(url_for("login"))
        return f(*args, **kwargs)

    return decorated_function


@app.route("/login", methods=["GET", "POST"])
def login():
    if "user" in session:
        return redirect(url_for("index"))

    # If redirected from a child app, it passes '?next=...'
    next_url = request.args.get("next")
    if next_url:
        session["next_url"] = next_url

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()

        if not email:
            flash("اكتب بريدك الجامعي.", "warning")
            return redirect(url_for("login"))

        user = User.query.filter_by(email=email).first()

        # For the gateway, we'll allow creation if they don't exist, but with 0 access by default.
        # Alternatively, we can restrict to admins. For now, let's create them with no access.
        if not user:
            name = email.split("@")[0]
            totp_secret = pyotp.random_base32()
            # Give first user all access, others no access (just for testing convenience, or just grant access to all for now)
            is_first = User.query.count() == 0
            user = User(
                email=email,
                name=name,
                totp_secret=totp_secret,
                is_setup=False,
                role="admin" if is_first else "user",
                access_essic=is_first,
                access_faculty=is_first,
                access_biomedical=is_first,
            )
            db.session.add(user)
            db.session.commit()

        session["pending_email"] = email

        if not user.is_setup:
            return redirect(url_for("setup"))
        else:
            return redirect(url_for("verify"))

    return render_template("login.html")


@app.route("/setup", methods=["GET", "POST"])
def setup():
    if "user" in session:
        return redirect(url_for("index"))

    email = session.get("pending_email")
    if not email:
        return redirect(url_for("login"))

    user = User.query.filter_by(email=email).first()
    if not user or user.is_setup:
        return redirect(url_for("login"))

    if request.method == "POST":
        code = request.form.get("code", "").strip()
        totp = pyotp.TOTP(user.totp_secret)
        locked = totp_throttle.seconds_locked(email)
        if locked:
            flash(f"محاولات كثيرة غير صحيحة. حاول مرة أخرى بعد {locked // 60 + 1} دقيقة.", "danger")
            return redirect(request.path)
        if totp.verify(code):
            totp_throttle.record_success(email)
            user.is_setup = True
            db.session.commit()

            next_url = session.get("next_url")
            session.clear()
            if next_url:
                session["next_url"] = next_url
            session["user"] = {"name": user.name, "email": user.email}
            return redirect(url_for("index"))
        else:
            totp_throttle.record_failure(email)
            flash("الرمز غير صحيح. اكتب الرمز الظاهر الآن في التطبيق.", "danger")

    totp_uri = pyotp.totp.TOTP(user.totp_secret).provisioning_uri(name=email, issuer_name="Gateway SSO")

    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(totp_uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    qr_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

    return render_template("setup.html", qr_b64=qr_b64, secret=user.totp_secret, email=email)


@app.route("/verify", methods=["GET", "POST"])
def verify():
    if "user" in session:
        return redirect(url_for("index"))

    email = session.get("pending_email")
    if not email:
        return redirect(url_for("login"))

    user = User.query.filter_by(email=email).first()
    if not user or not user.is_setup:
        return redirect(url_for("login"))

    if request.method == "POST":
        code = request.form.get("code", "").strip()
        totp = pyotp.TOTP(user.totp_secret)
        locked = totp_throttle.seconds_locked(email)
        if locked:
            flash(f"محاولات كثيرة غير صحيحة. حاول مرة أخرى بعد {locked // 60 + 1} دقيقة.", "danger")
            return redirect(request.path)
        if totp.verify(code):
            totp_throttle.record_success(email)
            next_url = session.get("next_url")
            session.clear()
            if next_url:
                session["next_url"] = next_url
            session["user"] = {"name": user.name, "email": user.email}
            return redirect(url_for("index"))
        else:
            totp_throttle.record_failure(email)
            flash("الرمز غير صحيح. اكتب الرمز الظاهر الآن في التطبيق.", "danger")

    return render_template("verify.html", email=email)


@app.route("/logout")
def logout():
    session.pop("user", None)
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    user_email = session["user"]["email"]
    user = User.query.filter_by(email=user_email).first()

    if not user:
        return redirect(url_for("logout"))

    # Check which systems they have access to
    accessible_systems = []
    for sys_id, sys_info in SYSTEMS.items():
        if getattr(user, sys_info["access_attr"], False):
            accessible_systems.append((sys_id, sys_info))

    if len(accessible_systems) == 0:
        return render_template("no_access.html")
    elif len(accessible_systems) == 1:
        # Redirect directly to the single accessible system
        return redirect(url_for("goto_system", sys_id=accessible_systems[0][0]))
    else:
        # Check if we were trying to access a specific system (next_url)
        next_url = session.pop("next_url", None)
        if next_url:
            for sys_id, sys_info in accessible_systems:
                if sys_info["url"] in next_url:
                    return redirect(url_for("goto_system", sys_id=sys_id, next=next_url))

        # Show choice screen
        return render_template("choose.html", systems=accessible_systems)


@app.route("/goto/<sys_id>")
@login_required
def goto_system(sys_id):
    if sys_id not in SYSTEMS:
        return "System not found", 404

    user_email = session["user"]["email"]
    user = User.query.filter_by(email=user_email).first()

    sys_info = SYSTEMS[sys_id]
    if not getattr(user, sys_info["access_attr"], False):
        return "Access denied to this system.", 403

    # Generate JWT

    payload = {"email": user.email, "name": user.name, "exp": datetime.now(UTC) + timedelta(minutes=5)}
    token = jwt.encode(payload, SSO_SECRET, algorithm="HS256")

    # Destination
    next_url = request.args.get("next")
    dest = (
        next_url
        if is_safe_redirect(next_url, allowed_prefixes=(sys_info["url"],)) and next_url.startswith(sys_info["url"])
        else sys_info["url"]
    )

    sso_url = f"{sys_info['url']}/sso_login?token={quote(token)}&next={quote(dest, safe='')}"
    return redirect(sso_url)


if __name__ == "__main__":
    app.run(port=5000, debug=os.environ.get("FLASK_DEBUG") == "1")
