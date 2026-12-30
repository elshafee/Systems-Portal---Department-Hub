"""Signing in (e-mail, authenticator code, gateway) and managing the users."""

import base64
import io

import jwt
import pyotp
import qrcode
import sign_in
from access import login_required, super_admin_required
from config import ADMIN_EMAILS, ALLOWED_EMAILS, GATEWAY_URL, SSO_SECRET
from flask import flash, redirect, render_template, request, session, url_for
from models import User, db
from security import LoginThrottle, is_safe_redirect

totp_throttle = LoginThrottle()


def register(app):
    @app.route("/sso_login")
    def sso_login():
        token = request.args.get("token")
        next_url = request.args.get("next")
        if not token:
            return redirect(f"{GATEWAY_URL}/login")
        try:
            data = jwt.decode(token, SSO_SECRET, algorithms=["HS256"])
        except Exception as e:
            print(f"[SSO] token rejected: {e}")
            return "SSO login failed or link expired. Please sign in again.", 400
        sign_in.start({"name": data.get("name", ""), "email": data["email"]}, trusted=False)
        if is_safe_redirect(next_url):
            return redirect(next_url)
        return redirect(url_for("index"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if "user" in session:
            return redirect(url_for("index"))

        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()

            if not email:
                flash("اكتب بريدك الجامعي.", "warning")
                return redirect(url_for("login"))

            # Check if user exists in DB
            user = User.query.filter_by(email=email).first()

            if not user and email not in ALLOWED_EMAILS:
                flash("هذا البريد غير مسجل في النظام. راجع كتابته، أو تواصل مع الدعم الفني لإضافتك.", "danger")
                session["unknown_email"] = email[:200]
                return redirect(url_for("login"))

            if not user:
                # First time logging in: Create user and generate TOTP secret
                name = email.split("@")[0]
                totp_secret = pyotp.random_base32()
                is_admin = email in ADMIN_EMAILS
                user = User(
                    email=email,
                    name=name,
                    totp_secret=totp_secret,
                    is_setup=False,
                    role="admin" if is_admin else "user",
                )
                db.session.add(user)
                db.session.commit()

            session["pending_email"] = email
            session.pop("renew", None)

            if not user.is_setup:
                return redirect(url_for("setup"))
            else:
                return redirect(url_for("verify"))

        if session.get("renew") and not request.args.get("other"):
            known = User.query.filter_by(email=session.get("pending_email")).first()
            if known and known.is_setup:
                return redirect(url_for("verify"))
            session.pop("renew")
        unknown = session.pop("unknown_email", "")
        return render_template("login.html", unknown=unknown)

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

                back = sign_in.start({"name": user.name, "email": user.email}, trusted=request.form.get("trust") == "1")
                return redirect(back if is_safe_redirect(back) else url_for("index"))
            else:
                totp_throttle.record_failure(email)
                flash("الرمز غير صحيح. اكتب الرمز الظاهر الآن في التطبيق.", "danger")

        # Generate QR code URL
        totp_uri = pyotp.totp.TOTP(user.totp_secret).provisioning_uri(name=email, issuer_name="Diwan")

        # Generate QR code image as base64
        qr = qrcode.QRCode(version=1, box_size=10, border=4)
        qr.add_data(totp_uri)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        qr_b64 = base64.b64encode(buf.getvalue()).decode("utf-8")

        return render_template(
            "setup.html", qr_b64=qr_b64, secret=user.totp_secret, email=email, days=sign_in.TRUST_DAYS
        )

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
                back = sign_in.start({"name": user.name, "email": user.email}, trusted=request.form.get("trust") == "1")
                return redirect(back if is_safe_redirect(back) else url_for("index"))
            else:
                totp_throttle.record_failure(email)
                flash("الرمز غير صحيح. اكتب الرمز الظاهر الآن في التطبيق.", "danger")

        return render_template("verify.html", email=email, again=session.get("renew"), days=sign_in.TRUST_DAYS)

    @app.route("/logout")
    def logout():
        sign_in.end(session.get("device"))
        session.clear()
        flash("تم تسجيل الخروج.", "info")
        return redirect(url_for("login"))

    @app.route("/users")
    @login_required
    @super_admin_required
    def users():
        """User Management Page."""
        super_admin = "aelshafee@horus.edu.eg"
        current_user_email = session.get("user", {}).get("email", "")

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
            user.role = "admin" if user.role == "user" else "user"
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
        if "ALL" in allowed_list or not allowed_list:
            allowed_str = "ALL"
        else:
            allowed_str = ",".join(allowed_list)

        if not name or not email:
            flash("Name and email are required.", "warning")
            return redirect(url_for("users"))

        if User.query.filter_by(email=email).first():
            flash("A user with this email already exists.", "warning")
            return redirect(url_for("users"))

        totp_secret = pyotp.random_base32()
        user = User(
            email=email, name=name, totp_secret=totp_secret, is_setup=False, role=role, allowed_offices=allowed_str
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
        if "ALL" in allowed_list or not allowed_list:
            allowed_str = "ALL"
        else:
            allowed_str = ",".join(allowed_list)

        if name:
            user.name = name

        if user.email not in ADMIN_EMAILS:
            user.role = role
        elif role != "admin":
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
