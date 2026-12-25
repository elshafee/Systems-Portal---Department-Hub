"""
sign_in.py
How long a sign-in lasts. Every sign-in is a row in `sign_ins`, and the browser's signed cookie carries
only its random key, so a device can be signed out from here at any time.

A trusted device opens without a code for TRUST_DAYS, unless it is left unused for IDLE_DAYS. Trust always
ends at NIGHT o'clock in Cairo, so the code is asked for at the start of a day and never in the middle of work.
A device that isn't trusted is signed out when its browser closes, and after SHARED_HOURS at most.
"""

import hashlib
import secrets
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from access import login_required, super_admin_required
from flask import flash, redirect, render_template, request, session, url_for
from models import SignIn, User, db

TRUST_DAYS, IDLE_DAYS, SHARED_HOURS, NIGHT = 14, 7, 12, 4
CAIRO = ZoneInfo("Africa/Cairo")
_checked = {}  # key -> when this server copy last found it valid; asked again after a minute


def hashed(key):
    return hashlib.sha256(key.encode()).hexdigest()


def trust_end(now):
    day = now.replace(tzinfo=UTC).astimezone(CAIRO).date() + timedelta(days=TRUST_DAYS)
    return datetime(day.year, day.month, day.day, NIGHT, tzinfo=CAIRO).astimezone(UTC).replace(tzinfo=None)


def device_name(agent):
    a = agent or ""
    browser = next(
        (
            n
            for mark, n in (
                ("Edg", "Edge"),
                ("OPR/", "Opera"),
                ("SamsungBrowser", "Samsung Internet"),
                ("Firefox", "Firefox"),
                ("FxiOS", "Firefox"),
                ("Chrome", "Chrome"),
                ("CriOS", "Chrome"),
                ("Safari", "Safari"),
            )
            if mark in a
        ),
        "متصفح",
    )
    system = next(
        (
            n
            for mark, n in (
                ("iPhone", "iPhone"),
                ("iPad", "iPad"),
                ("Android", "Android"),
                ("Windows", "Windows"),
                ("Mac OS", "Mac"),
                ("Linux", "Linux"),
            )
            if mark in a
        ),
        "",
    )
    return f"{browser} - {system}" if system else browser


def start(user, trusted):
    """Signs the person in on this browser. The caller has already checked who they are."""
    now, office, back = datetime.utcnow(), session.get("active_office"), session.get("next")
    same = session.get("pending_email") == user["email"] and session.get("renew")
    end(session.get("device"))
    SignIn.query.filter(SignIn.expires_at < now).delete()
    key = secrets.token_urlsafe(32)
    db.session.add(
        SignIn(
            key=hashed(key),
            email=user["email"],
            device=device_name(request.user_agent.string),
            trusted=trusted,
            created_at=now,
            last_used=now,
            expires_at=trust_end(now) if trusted else now + timedelta(hours=SHARED_HOURS),
        )
    )
    db.session.commit()
    session.clear()
    session["user"], session["device"], session.permanent = user, key, trusted
    if same and office:
        session["active_office"] = office
    return back if same else None


def end(key):
    if key:
        _checked.pop(hashed(key), None)
        SignIn.query.filter_by(key=hashed(key)).delete()
        db.session.commit()


def end_all(email, but=None):
    gone = SignIn.query.filter(SignIn.email == email, SignIn.key != (but or "")).all()
    for row in gone:
        _checked.pop(row.key, None)
        db.session.delete(row)
    db.session.commit()
    return len(gone)


def valid(key):
    if not key:
        return False
    key, now = hashed(key), datetime.utcnow()
    if time.time() - _checked.get(key, 0) < 60:
        return True
    row = db.session.get(SignIn, key)
    if not row or row.expires_at <= now or row.trusted and row.last_used < now - timedelta(days=IDLE_DAYS):
        return False
    if now - row.last_used > timedelta(hours=1):
        row.last_used = now
        db.session.commit()
    if len(_checked) > 500:
        _checked.clear()
    _checked[key] = time.time()
    return True


def register(app):
    @app.before_request
    def check_sign_in():
        if request.endpoint == "static" or "user" not in session or valid(session.get("device")):
            return
        # Over: only the code is asked for again, not the e-mail
        email = session.pop("user").get("email", "")
        session.pop("device", None)
        session["pending_email"], session["renew"] = email, True

    @app.route("/devices")
    @login_required
    def devices():
        now = datetime.utcnow()
        rows = (
            SignIn.query.filter(SignIn.email == session["user"]["email"], SignIn.expires_at > now)
            .order_by(SignIn.last_used.desc())
            .all()
        )
        rows = [r for r in rows if not r.trusted or r.last_used > now - timedelta(days=IDLE_DAYS)]

        def local(t):
            return t.replace(tzinfo=UTC).astimezone(CAIRO)

        return render_template(
            "devices.html", rows=rows, here=hashed(session["device"]), local=local, days=TRUST_DAYS, idle=IDLE_DAYS
        )

    @app.route("/devices/end", methods=["POST"])
    @login_required
    def devices_end():
        mail, here, key = session["user"]["email"], hashed(session["device"]), request.form.get("key", "")
        if key == "others":
            flash(f"تم إنهاء الدخول من الأجهزة الأخرى ({end_all(mail, here)}).", "success")
        elif key != here:
            SignIn.query.filter_by(key=key, email=mail).delete()
            db.session.commit()
            _checked.pop(key, None)
            flash("تم إنهاء الدخول من الجهاز. سيُطلب منه الرمز خلال دقيقة.", "success")
        return redirect(url_for("devices"))

    @app.route("/users/sign_out/<email>", methods=["POST"])
    @login_required
    @super_admin_required
    def sign_out_user(email):
        user = User.query.filter_by(email=email).first_or_404()
        here = hashed(session["device"]) if email == session["user"]["email"] else None
        flash(
            f"{user.name} has been signed out of {end_all(email, here)} device(s) and will need a code to sign in again.",
            "success",
        )
        return redirect(url_for("users"))
