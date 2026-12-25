"""
registers.py
Pages around the numbered letters: received letters, recycle bin, history, saved templates,
Excel register, late-reply reminders, search inside letters and the public verification page.
"""
import hmac
import json
import os
from datetime import date, datetime, timedelta

from flask import abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for

import activity
from models import Activity, Document, IncomingLetter, LetterTemplate, Setting, TrashItem, VerifyToken, db
from offices import get_current_office, get_office_by_code
from services import arabic_text, reminders, stored_files
from services.stored_files import FileError

INCOMING_STATUS = {"new": "جديد", "working": "قيد التنفيذ", "done": "منتهٍ"}
ACTIONS = {"created": ("إنشاء", "#1a5fa8"), "edited": ("تعديل", "#9a6c00"), "approved": ("اعتماد", "#1a7a4a"),
           "rejected": ("رفض", "#c0392b"), "tracked": ("متابعة", "#475569"), "deleted": ("حذف", "#c0392b"),
           "restored": ("استعادة", "#1a7a4a"), "purged": ("حذف نهائي", "#7f1d1d"), "replied": ("رد", "#1a7a4a"),
           "started": ("بدء الجلسة", "#1a7a4a"), "ended": ("إنهاء الجلسة", "#475569"), "issued": ("إصدار المحضر", "#1a5fa8"), "emailed": ("إرسال بريد", "#1a5fa8")}


def cairo_time(t):
    from zoneinfo import ZoneInfo
    return t.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo("Africa/Cairo"))


def office_codes(code):
    return ["CSED", "HUEED"] if code in ("CSED", "HUEED") else [code]


def parse_day(text, required=False):
    text = (text or "").strip()
    if not text:
        if required:
            raise ValueError("اختر التاريخ.")
        return None
    try:
        day = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("التاريخ غير صحيح.")
    if not 1990 <= day.year <= date.today().year + 5:
        raise ValueError("سنة التاريخ غير صحيحة.")
    return day


def snapshot(doc):
    """Every column of a document as JSON text."""
    out = {}
    for c in Document.__table__.columns:
        v = getattr(doc, c.name)
        out[c.name] = v.isoformat() if isinstance(v, (date, datetime)) else v
    return json.dumps(out, ensure_ascii=False)


def from_snapshot(text):
    data, values = json.loads(text), {}
    for c in Document.__table__.columns:
        v = data.get(c.name)
        if v is not None and isinstance(c.type, db.DateTime):
            v = datetime.fromisoformat(v)
        elif v is not None and isinstance(c.type, db.Date):
            v = date.fromisoformat(v)
        values[c.name] = v
    return Document(**values)


def move_to_trash(doc):
    """Take the document out of the lists; its files and its number stay reserved. Caller commits."""
    db.session.add(TrashItem(doc_id=doc.id, office_code=doc.office_code, serial_number=doc.serial_number, month=doc.month,
                             year=doc.year, full_code=doc.full_code, title=doc.subject or doc.file_title or doc.filename,
                             data=snapshot(doc), deleted_by=session.get("user", {}).get("name", "")))
    db.session.delete(doc)


def remember_qr(doc):
    """Make the address behind a letter's QR code lead to it. Caller commits."""
    try:
        token = json.loads(doc.render_options or "{}").get("qr_token")
    except (ValueError, AttributeError):
        token = None
    if token and not db.session.get(VerifyToken, token):
        db.session.add(VerifyToken(token=token, doc_id=doc.id))


def link_reply(form, doc):
    """A letter written with «رد» closes the received letter it answers. Caller commits."""
    letter = db.session.get(IncomingLetter, form.get("incoming_id", type=int) or 0)
    if letter and not letter.deleted_at and letter.office_code == doc.office_code:
        letter.reply_doc_id, letter.status = doc.id, "done"
        activity.note("incoming", letter, "replied", f"الرد برقم {doc.full_code}")


def register(app, h):
    login_required, admin_required = h.login_required, h.admin_required

    def my_office():
        """The active office, if the user may work in it."""
        office = get_current_office()
        if not h.can_access(office["code"]):
            abort(403)
        return office

    def user_name():
        return session.get("user", {}).get("name", "")

    # ── Received letters ─────────────────────────────────────────────────────
    def incoming_or_404(letter_id):
        letter = db.session.get(IncomingLetter, letter_id)
        if not letter or letter.deleted_at:
            abort(404)
        if not h.can_access(letter.office_code):
            abort(403)
        return letter

    @app.route("/incoming")
    @login_required
    def incoming():
        office = my_office()
        letters = IncomingLetter.query.filter_by(office_code=office["code"], deleted_at=None).order_by(
            IncomingLetter.received_date.desc(), IncomingLetter.id.desc()).all()
        replies = {d.id: d for d in Document.query.filter(Document.id.in_([x.reply_doc_id for x in letters if x.reply_doc_id]))}
        return render_template("incoming.html", letters=letters, replies=replies, status_names=INCOMING_STATUS,
                               today=date.today().isoformat(), open_id=request.args.get("open", type=int))

    @app.route("/incoming/save", methods=["POST"])
    @login_required
    def incoming_save():
        office, form = my_office(), request.form
        letter = incoming_or_404(form.get("id", type=int)) if form.get("id") else None
        try:
            sender, subject = (form.get("sender") or "").strip(), (form.get("subject") or "").strip()
            if not sender or not subject:
                raise ValueError("اكتب الجهة المرسلة والموضوع.")
            received = parse_day(form.get("received_date"), required=True)
            letter_date, due = parse_day(form.get("letter_date")), parse_day(form.get("due_date"))
            code = letter.office_code if letter else office["code"]
            upload, stored = request.files.get("file"), None
            if upload and upload.filename:
                stored = stored_files.save_upload(upload, h.upload_folder, "Incoming", code, f"{received:%m-%Y}")
        except ValueError as e:
            flash(str(e), "danger")
            return redirect(url_for("incoming"))
        new = letter is None
        if new:
            last = db.session.query(db.func.max(IncomingLetter.serial_number)).filter_by(
                office_code=code, month=received.month, year=received.year).scalar() or 0
            letter = IncomingLetter(office_code=code, serial_number=last + 1, month=received.month, year=received.year,
                                    full_code=f"IN-{last + 1:04d} {'ENG.CSED' if code == 'CSED' else code} {received:%m-%Y}",
                                    created_by=user_name())
            db.session.add(letter)
        letter.received_date, letter.letter_date, letter.due_date = received, letter_date, due
        letter.sender, letter.subject = sender, subject
        letter.sender_ref = (form.get("sender_ref") or "").strip()[:150]
        letter.assigned_to = (form.get("assigned_to") or "").strip()[:200]
        letter.notes = (form.get("notes") or "").strip()
        letter.status = form.get("status") if form.get("status") in INCOMING_STATUS else "new"
        if stored:
            letter.file_name, letter.file_label = stored[0], stored[1]
            if stored[2]:
                flash(stored[2], "warning")
        db.session.flush()
        activity.note("incoming", letter, "created" if new else "edited", subject)
        db.session.commit()
        flash(f"تم تسجيل الوارد برقم {letter.full_code}." if new else f"تم حفظ الوارد {letter.full_code}.", "success")
        return redirect(url_for("incoming"))

    @app.route("/incoming/<int:letter_id>/file")
    @login_required
    def incoming_file(letter_id):
        letter = incoming_or_404(letter_id)
        path = stored_files.local_path(letter.file_name, h.upload_folder, letter.office_code)
        if not path:
            flash("ملف الخطاب غير متاح.", "warning")
            return redirect(url_for("incoming"))
        ext = stored_files.extension(path)
        return send_file(path, mimetype=stored_files.MIME.get(ext), as_attachment=ext == "docx",
                         download_name=letter.file_label or letter.file_name)

    @app.route("/incoming/<int:letter_id>/reply")
    @login_required
    def incoming_reply(letter_id):
        letter = incoming_or_404(letter_id)
        if get_current_office()["code"] != letter.office_code:
            flash("انتقل أولاً إلى القسم الذي استلم الخطاب.", "warning")
            return redirect(url_for("incoming"))
        from services.letter_builder import OPENING_HTML
        about = f"بالإشارة إلى خطاب سيادتكم{' رقم ' + letter.sender_ref if letter.sender_ref else ''}"
        about += f"{' بتاريخ ' + letter.letter_date.strftime('%d/%m/%Y') if letter.letter_date else ''} بشأن «{letter.subject}»، نود إفادة سيادتكم بأنه "
        from markupsafe import escape
        return h.render_new_letter(letter.office_code, prefill={
            "kind": "reply", "note": f"رد على الوارد {letter.full_code} من {letter.sender}. عند إصدار الخطاب يُغلق الوارد ويُربط به.",
            "incoming_id": letter.id, "file_title": f"رد على {letter.full_code}", "recipient": letter.sender,
            "holder_name": "", "position": "", "subject": f"رد بشأن: {letter.subject}",
            "sender": get_office_by_code(letter.office_code).get("manager_title", ""),
            "body": OPENING_HTML + f'<p dir="rtl" style="text-align: right;">{escape(about)}</p>'})

    @app.route("/incoming/<int:letter_id>/delete", methods=["POST"])
    @login_required
    def incoming_delete(letter_id):
        letter = incoming_or_404(letter_id)
        letter.deleted_at = datetime.utcnow()
        activity.note("incoming", letter, "deleted", letter.subject)
        db.session.commit()
        flash(f"نُقل الوارد {letter.full_code} إلى سلة المحذوفات.", "info")
        return redirect(url_for("incoming"))

    # ── Recycle bin ──────────────────────────────────────────────────────────
    @app.route("/trash")
    @login_required
    def trash():
        from models import CouncilMeeting
        office = my_office()
        return render_template(
            "trash.html",
            items=TrashItem.query.filter(TrashItem.office_code.in_(office_codes(office["code"]))).order_by(TrashItem.deleted_at.desc()).all(),
            letters=IncomingLetter.query.filter(IncomingLetter.office_code == office["code"], IncomingLetter.deleted_at.isnot(None)).order_by(IncomingLetter.deleted_at.desc()).all(),
            meetings=CouncilMeeting.query.filter(CouncilMeeting.office_code == office["code"], CouncilMeeting.deleted_at.isnot(None)).order_by(CouncilMeeting.deleted_at.desc()).all())

    def trashed(kind, item_id):
        from models import CouncilMeeting
        model = {"document": TrashItem, "incoming": IncomingLetter, "council": CouncilMeeting}.get(kind)
        item = db.session.get(model, item_id) if model else None
        if not item or (kind != "document" and not item.deleted_at):
            abort(404)
        if not h.can_access(item.office_code):
            abort(403)
        return item

    @app.route("/trash/<kind>/<int:item_id>/restore", methods=["POST"])
    @login_required
    def trash_restore(kind, item_id):
        item = trashed(kind, item_id)
        if kind == "document":
            doc = from_snapshot(item.data)
            if db.session.get(Document, doc.id) or Document.query.filter(
                    Document.office_code.in_(office_codes(doc.office_code)), Document.month == doc.month,
                    Document.year == doc.year, Document.serial_number == doc.serial_number).first():
                flash(f"لا يمكن الاستعادة: الرقم {doc.full_code} مستخدم الآن في مستند آخر.", "danger")
                return redirect(url_for("trash"))
            db.session.info["restoring"] = True
            try:
                db.session.add(doc)
                db.session.delete(item)
                db.session.flush()
            finally:
                db.session.info.pop("restoring", None)
            activity.note("document", doc, "restored", doc.subject or "")
            name = doc.full_code
        else:
            item.deleted_at = None
            name = getattr(item, "full_code", None) or item.council_name
            activity.note(kind, item, "restored")
        db.session.commit()
        flash(f"تمت استعادة {name}.", "success")
        return redirect(url_for("trash"))

    @app.route("/trash/<kind>/<int:item_id>/purge", methods=["POST"])
    @login_required
    @admin_required
    def trash_purge(kind, item_id):
        item = trashed(kind, item_id)
        name = getattr(item, "full_code", None) or getattr(item, "council_name", "")
        if kind == "document":
            doc = from_snapshot(item.data)
            activity.note("document", doc, "purged", item.title or "")
            VerifyToken.query.filter_by(doc_id=doc.id).delete()
            db.session.delete(item)
            db.session.commit()
            h.delete_document_files(doc)
        else:
            files = [item.file_name] if kind == "incoming" else [f.file_name for t in item.topics for f in t.files]
            activity.note(kind, item, "purged")
            office_code = item.office_code
            db.session.delete(item)
            db.session.commit()
            for f in filter(None, files):
                h.delete_file(f, h.upload_folder, office_code)
        flash(f"حُذف {name} نهائياً.", "info")
        return redirect(url_for("trash"))

    # ── History ──────────────────────────────────────────────────────────────
    @app.route("/history")
    @login_required
    def history():
        office = my_office()
        query = Activity.query.filter(Activity.office_code.in_(office_codes(office["code"])))
        kind, item_id = request.args.get("kind", "document"), request.args.get("id", type=int)
        if item_id:
            query = query.filter(Activity.item_id == item_id, Activity.kind == kind)
        page = max(1, request.args.get("page", 1, type=int))
        rows = query.order_by(Activity.id.desc()).offset((page - 1) * 100).limit(101).all()
        return render_template("history.html", rows=rows[:100], more=len(rows) > 100, page=page, actions=ACTIONS,
                               item_id=item_id, kind=kind, local=cairo_time)

    # ── Saved templates and copies ───────────────────────────────────────────
    TEMPLATE_FIELDS = ("recipient", "holder_name", "position", "subject", "sender", "body")

    def letter_prefill(doc):
        from services.letter_builder import load_options
        options = load_options(doc) or {}
        data = {"recipient": doc.recipient, "holder_name": doc.holder_name, "position": doc.position, "subject": doc.subject,
                "sender": doc.sender, "body": doc.generated_body}
        data = {k: v or "" for k, v in data.items()}
        for i, rows in enumerate(options.get("tables_data") or [], 1):       # built outside the text: bring it in
            from markupsafe import escape
            html = "<table dir=\"rtl\"><tbody>" + "".join(
                "<tr>" + "".join(f"<td>{escape(str(c or ''))}</td>" for c in r) + "</tr>" for r in rows) + "</tbody></table>"
            data["body"] = data["body"].replace("{{TABLE_%d}}" % i, html)
        return {**data, "is_internal": bool(doc.is_internal), "manager_is_sender": bool(doc.manager_is_sender),
                "signer_name": options.get("signer_name", ""), "signers": options.get("signers", []),
                "remove_header_table": bool(options.get("remove_header_table")),
                "remove_signature": bool(options.get("remove_signature")),
                "keep_office_codes": bool(options.get("keep_office_codes"))}

    def letter_or_none(doc_id):
        doc = db.session.get(Document, doc_id)
        if not doc:
            abort(404)
        if not h.can_access(doc.office_code):
            abort(403)
        return doc if doc.generated_body and doc.doc_type in ("direct", "letter", "request") else None

    @app.route("/templates")
    @login_required
    def letter_templates():
        from services.letter_templates import BUILT_IN
        office = my_office()
        saved = LetterTemplate.query.filter_by(office_code=office["code"]).order_by(LetterTemplate.name).all()
        return render_template("letter_templates.html", built_in=BUILT_IN,
                               saved=[(t, json.loads(t.fields)) for t in saved])

    @app.route("/templates/<key>/use")
    @login_required
    def use_template(key):
        from services.letter_templates import BUILT_IN
        office = my_office()
        if key in BUILT_IN:
            name = BUILT_IN[key]["name"]
            data = {**{k: "" for k in TEMPLATE_FIELDS}, "sender": office.get("manager_title", ""),
                    "subject": BUILT_IN[key]["subject"], "body": BUILT_IN[key]["body"]}
        else:
            t = db.session.get(LetterTemplate, int(key)) if key.isdecimal() else None
            if not t:
                abort(404)
            if t.office_code != office["code"]:
                abort(403)
            name, data = t.name, json.loads(t.fields)
        return h.render_new_letter(office["code"], prefill={**data, "kind": "template", "file_title": name,
                                   "note": f"نموذج «{name}». أكمل البيانات وراجع النص قبل الإصدار؛ لم يُحجز رقم بعد."})

    @app.route("/templates/save/<int:doc_id>", methods=["POST"])
    @login_required
    def save_template(doc_id):
        doc = letter_or_none(doc_id)
        name = " ".join((request.form.get("name") or "").split())[:200]
        if not doc or not name:
            flash("اكتب اسماً للنموذج." if doc else "هذا المستند ليس له نص محفوظ يصلح كنموذج.", "warning")
            return redirect(url_for("documents"))
        db.session.add(LetterTemplate(office_code=get_office_by_code(doc.office_code)["code"], name=name,
                                      fields=json.dumps(letter_prefill(doc), ensure_ascii=False), created_by=user_name()))
        db.session.commit()
        flash(f"حُفظ النموذج «{name}». ستجده في صفحة النماذج.", "success")
        return redirect(url_for("letter_templates"))

    @app.route("/templates/<int:template_id>/<action>", methods=["POST"])
    @login_required
    def change_template(template_id, action):
        t = db.session.get(LetterTemplate, template_id)
        if not t or action not in ("rename", "delete"):
            abort(404)
        if not h.can_access(t.office_code):
            abort(403)
        if action == "delete":
            db.session.delete(t)
        else:
            t.name = " ".join((request.form.get("name") or "").split())[:200] or t.name
        db.session.commit()
        return redirect(url_for("letter_templates"))

    @app.route("/documents/<int:doc_id>/copy")
    @login_required
    def copy_document(doc_id):
        doc = letter_or_none(doc_id)
        if not doc:
            flash("هذا المستند ليس له نص محفوظ يمكن نسخه.", "warning")
            return redirect(url_for("documents"))
        code = get_office_by_code(doc.office_code)["code"]
        if get_current_office()["code"] != code:
            from offices import set_current_office
            set_current_office(code)
        return h.render_new_letter(code, prefill={**letter_prefill(doc), "kind": "copy", "file_title": doc.file_title or "",
                                   "note": f"نسخة من الخطاب {doc.full_code}. ستأخذ رقماً جديداً عند الإصدار، والأصل لا يتغير."})

    # ── Search inside letters, Excel ─────────────────────────────────────────
    def visible_offices(selected):
        allowed = h.allowed_offices()
        selected = (selected or "ALL").upper()
        chosen = allowed if selected == "ALL" else [get_office_by_code(selected)["code"]]
        return [c for code in chosen if code in allowed for c in office_codes(code)]

    @app.route("/api/documents/search")
    @login_required
    def search_documents():
        query = arabic_text.normalize(request.args.get("q"))
        if len(query) < 2:
            return jsonify(results={})
        out = {}
        for doc_id, body in db.session.query(Document.id, Document.generated_body).filter(
                Document.office_code.in_(visible_offices(request.args.get("office"))), Document.generated_body.isnot(None)):
            found = arabic_text.snippet(arabic_text.plain(body), query)
            if found:
                out[doc_id] = found
        return jsonify(results=out)

    @app.route("/documents/export")
    @login_required
    def export_documents():
        from services.excel_register import build
        try:
            start, end = parse_day(request.args.get("from")), parse_day(request.args.get("to"))
        except ValueError as e:
            flash(str(e), "danger")
            return redirect(url_for("documents"))
        codes = visible_offices(request.args.get("office"))
        docs = Document.query.filter(Document.office_code.in_(codes))
        letters = IncomingLetter.query.filter(IncomingLetter.office_code.in_(codes), IncomingLetter.deleted_at.is_(None))
        if start:
            docs = docs.filter(Document.created_at >= datetime.combine(start, datetime.min.time()))
            letters = letters.filter(IncomingLetter.received_date >= start)
        if end:
            docs = docs.filter(Document.created_at < datetime.combine(end + timedelta(days=1), datetime.min.time()))
            letters = letters.filter(IncomingLetter.received_date <= end)
        book = build(docs.order_by(Document.year, Document.month, Document.office_code, Document.serial_number).all(),
                     letters.order_by(IncomingLetter.received_date, IncomingLetter.id).all())
        return send_file(book, as_attachment=True, download_name=f"Register_{date.today():%Y-%m-%d}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    # ── Late-reply reminders ─────────────────────────────────────────────────
    def base_address():
        return (os.environ.get("PUBLIC_BASE_URL") or request.host_url).rstrip("/")

    def send_reminder(code):
        """(sent, text for the user). Raises when the mail server refuses."""
        items = reminders.due_items(code)
        to = reminders.parse_addresses(Setting.read(f"reminder_to:{code}"))
        if not items:
            return False, "لا توجد مراسلات متأخرة أو قريبة الموعد."
        if not to:
            return False, "أضف بريداً واحداً على الأقل."
        reminders.send(reminders.message(get_office_by_code(code)["name"], items, f"{base_address()}/reminders"), to)
        return True, f"أُرسل التذكير إلى {len(to)} بريد."

    @app.route("/reminders", methods=["GET", "POST"])
    @login_required
    def reminders_page():
        office = my_office()
        code = office["code"]
        if request.method == "POST":
            if not h.is_admin():
                abort(403)
            to = reminders.parse_addresses(request.form.get("to"))
            Setting.write(f"reminder_to:{code}", ", ".join(to))
            Setting.write(f"reminder_on:{code}", "1" if request.form.get("on") == "1" and to else "0")
            db.session.commit()
            if request.form.get("send") == "1":
                if not reminders.configured():
                    flash("حُفظت الإعدادات، لكن لم يُضبط بريد الإرسال على الخادم بعد.", "warning")
                else:
                    try:
                        sent, text = send_reminder(code)
                        flash(text, "success" if sent else "info")
                    except Exception as e:
                        app.logger.exception("Reminder for %s was not sent", code)
                        flash(f"تعذر الإرسال: {type(e).__name__}. راجع إعدادات البريد على الخادم.", "danger")
            else:
                flash("تم حفظ إعدادات التذكير.", "success")
            return redirect(url_for("reminders_page"))
        return render_template("reminders.html", items=reminders.due_items(code), when=reminders.when,
                               to=Setting.read(f"reminder_to:{code}"), on=Setting.read(f"reminder_on:{code}") == "1",
                               last=Setting.read(f"reminder_last:{code}"), configured=reminders.configured())

    @app.route("/api/reminders")
    def api_reminders():
        """Called once a day by the scheduler (vercel.json)."""
        secret = os.environ.get("CRON_SECRET", "")
        if not secret or not hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {secret}"):
            abort(403)
        if not reminders.configured():
            return jsonify(status="e-mail not configured")
        from offices import OFFICE_CONFIGS
        results, today = {}, date.today().isoformat()
        for code in OFFICE_CONFIGS:
            if Setting.read(f"reminder_on:{code}") != "1" or Setting.read(f"reminder_last:{code}") == today:
                continue
            try:
                sent, _text = send_reminder(code)
                results[code] = "sent" if sent else "nothing due"
                if sent:
                    Setting.write(f"reminder_last:{code}", today)
                    db.session.commit()
            except Exception:
                app.logger.exception("Reminder for %s was not sent", code)
                results[code] = "error"
        try:
            councils = h.remind_councils()
        except Exception:
            app.logger.exception("The council reminders failed")
            councils = "error"
        return jsonify(status="done", results=results, councils=councils)

    # ── Public page behind the QR code ───────────────────────────────────────
    @app.route("/v/<token>")
    def verify_letter(token):
        row = db.session.get(VerifyToken, token[:40])
        doc = db.session.get(Document, row.doc_id) if row else None
        state = "unknown" if not row else "cancelled" if not doc else doc.status or "pending"
        office = get_office_by_code(doc.office_code) if doc else None
        # Anyone who holds the paper can open this page: the subject is for signed-in staff only
        staff = bool(doc and session.get("user") and h.can_access(doc.office_code))
        page = render_template("verify_letter.html", state=state, doc=doc, office=office, staff=staff)
        return page, 404 if state == "unknown" else 200, {"X-Robots-Tag": "noindex", "Cache-Control": "no-store"}
