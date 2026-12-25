"""Writing and improving letters with an AI provider, and the settings of its keys."""

import re

from access import login_required, user_can_access_office
from flask import flash, jsonify, redirect, render_template, request, session, url_for
from models import Contact, Setting, User, db

from routes.letters import render_new_letter


def register(app):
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
        form = {
            "prompt": "",
            "doc_type": "auto",
            "tone": "formal",
            "length": "medium",
            "language": "ar",
            "provider": "",
            "recipient": "",
            "holder_name": "",
            "position": "",
            "reference": "",
            "private": "",
        }

        if request.method == "POST":
            form = {k: request.form.get(k, "").strip() or default for k, default in form.items()}
            for key, allowed, default in (
                ("doc_type", DOC_TYPES, "auto"),
                ("tone", TONES, "formal"),
                ("length", LENGTHS, "medium"),
                ("language", LANGUAGES, "ar"),
            ):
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
                    return render_new_letter(
                        office["code"],
                        prefill={
                            **{
                                k: draft[k]
                                for k in (
                                    "file_title",
                                    "recipient",
                                    "holder_name",
                                    "position",
                                    "subject",
                                    "body",
                                    "model",
                                )
                            },
                            "sender": strip_office_codes(office.get("manager_title", "")) if letter else "",
                            "remove_header_table": not letter,
                            "remove_signature": not draft["signature"],
                            "ai_prompt": form["prompt"],
                        },
                    )
                flash(f"خطأ في توليد المحتوى: {draft['error']}", "danger")

        contacts = (
            Contact.query.filter(Contact.type == "recipient")
            .filter((Contact.office_code == office["code"]) | (Contact.office_code.is_(None)))
            .all()
        )
        return render_template(
            "ai_write.html",
            form=form,
            types=DOC_TYPES,
            tones=TONES,
            lengths=LENGTHS,
            languages=LANGUAGES,
            providers=providers,
            contacts=[
                {"name": c.name, "holder_name": c.holder_name or "", "position": c.position or ""} for c in contacts
            ],
        )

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
        result = edit_text(
            str(data.get("html") or ""),
            str(data.get("action") or ""),
            str(data.get("instruction") or "").strip(),
            session["user"]["email"],
            private=data.get("private") is True,
        )
        return jsonify(result)

    @app.route("/api/ai/improve", methods=["POST"])
    @login_required
    def ai_improve_text():
        """Some paragraphs of a reformatted report: the improved wording of each, with what must be checked."""
        from services.ai_improve import improve

        data = request.get_json(silent=True) or {}
        return jsonify(
            improve(data.get("items"), data.get("mode"), session["user"]["email"], data.get("private") is True)
        )

    @app.route("/settings/test", methods=["POST"])
    @login_required
    def settings_test_key():
        from services.ai_generator import test_provider

        return jsonify(
            test_provider(str((request.get_json(silent=True) or {}).get("provider") or ""), session["user"]["email"])
        )

    @app.context_processor
    def ai_privacy():
        from services.ai_generator import always_private

        return {"ai_always_private": lambda: always_private((session.get("user") or {}).get("email", ""))}

    @app.route("/settings", methods=["GET", "POST"])
    @login_required
    def settings_page():
        user_email = session["user"]["email"]
        user = User.query.filter_by(email=user_email).first()

        if not user:
            flash("User not found in database.", "danger")
            return redirect(url_for("documents"))

        from services.ai_generator import (
            always_private,
            cloudflare_setting,
            encrypt_api_key,
            get_user_keys,
            model_name,
            private_setting,
        )

        if request.method == "POST":
            account, token = (
                request.form.get("cloudflare_account", "").strip().lower(),
                request.form.get("cloudflare_token", "").strip(),
            )
            if (account or token) and not (re.fullmatch(r"[0-9a-f]{32}", account) and token):
                flash("لم يُحفظ شيء: يحتاج Cloudflare إلى رقم الحساب (32 حرفاً ورقماً) والمفتاح معاً.", "danger")
                return redirect(url_for("settings_page"))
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
            return redirect(url_for("settings_page"))

        user_keys = get_user_keys(user_email)
        account, _, token = user_keys.get("cloudflare", "").partition(":")
        return render_template(
            "settings.html",
            user_keys=user_keys,
            cf_account=account,
            cf_token=token,
            private=always_private(user_email),
            models={n: model_name(n) for n in ("Groq", "Cloudflare", "Gemini", "DeepSeek")},
        )
