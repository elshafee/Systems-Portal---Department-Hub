"""Older councils: adding them from a scan or a Word file, the original paper, and the register of decisions."""

import json
import secrets
from datetime import date

import activity
from access import login_required, user_can_access_office
from config import UPLOAD_FOLDER
from flask import abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for
from models import CouncilMeeting, CouncilMember, CouncilTopic, db
from offices import get_current_office
from services import council_archive as reader
from services import council_minutes as minutes
from services import stored_files

STATES = {"accepted": "موافقة", "rejected": "رفض", "deferred": "تأجيل", "skipped": "مؤجل", "": ""}


def state_of(topic):
    return "skipped" if topic.skipped else topic.outcome or ""


def register(app, k):
    """k: the helpers of council.py (staff_meeting, bad, load, clean, max_file, send_stored, academic_year, usual_name)."""

    def my_office():
        office = get_current_office()
        if not user_can_access_office(office["code"]):
            abort(403)
        return office

    @app.route("/council/archive")
    @login_required
    def council_archive():
        office = my_office()
        last = (
            CouncilMeeting.query.filter_by(office_code=office["code"], deleted_at=None)
            .order_by(CouncilMeeting.meeting_date.desc())
            .first()
        )
        return render_template(
            "council_archive.html",
            max_file=k.max_file,
            name=last.council_name if last else k.usual_name(office),
            today=date.today().isoformat(),
        )

    @app.route("/api/council/archive/page", methods=["POST"])
    @login_required
    def council_archive_page():
        """Read one scanned page. The browser sends the pages one after the other and may ask again."""
        my_office()
        upload = request.files.get("page")
        picture = upload.read(4_000_001) if upload else b""
        if not picture.startswith(b"\xff\xd8\xff") or len(picture) > 4_000_000:
            return k.bad("صورة الصفحة غير صحيحة.")
        found = reader.read_page(picture, session["user"].get("email", ""), request.form.get("private") != "0")
        return jsonify(found), 200 if "page" in found else 503

    @app.route("/api/council/archive/merge", methods=["POST"])
    @login_required
    def council_archive_merge():
        pages = (request.get_json(silent=True) or {}).get("pages")
        if not isinstance(pages, list) or len(pages) > 200:
            return k.bad("طلب غير معروف.")
        return jsonify(reader.merge(pages))

    @app.route("/api/council/archive/word", methods=["POST"])
    @login_required
    def council_archive_word():
        """The same answer for minutes kept as a Word file: read directly, without any AI."""
        my_office()
        upload = request.files.get("file")
        if not upload or stored_files.extension(upload.filename) != "docx":
            return k.bad("اختر ملف Word بصيغة .docx.")
        try:
            data = upload.read()
            found, text = minutes.read_docx(data), minutes.first_words(data)
        except Exception:
            app.logger.exception("Could not read older minutes")
            return k.bad("تعذر قراءة الملف. تأكد أنه ملف Word سليم.")
        return jsonify({**reader.heading_of(text), **found})

    @app.route("/api/council/archive", methods=["POST"])
    @login_required
    def council_archive_save():
        office, form = my_office(), request.form
        day, number = reader.as_day(form.get("date")), form.get("number", type=int)
        if not day or day > date.today():
            return k.bad("اختر تاريخ انعقاد المجلس. يجب أن يكون تاريخاً سابقاً.")
        if not number or not 1 <= number <= 9999:
            return k.bad("اكتب رقم المجلس.")
        year = k.clean(form.get("academic_year"), 20) or k.academic_year(day)
        same = CouncilMeeting.query.filter_by(
            office_code=office["code"], number=number, meeting_date=day, deleted_at=None
        ).first()
        if same and form.get("again") != "1":
            return jsonify(
                error=f"المجلس رقم {number} بتاريخ {day.day}/{day.month}/{day.year} موجود بالفعل.",
                exists=url_for("council_edit", meeting_id=same.id),
            ), 409
        found = reader.merge([{**k.load(form.get("found")), "items": k.load(form.get("found")).get("topics")}])
        upload = request.files.get("file")
        if not upload or not upload.filename:
            return k.bad("اختر ملف المحضر.")
        try:
            name, label, warning = stored_files.save_upload(
                upload, UPLOAD_FOLDER, "Council_Archive", office["code"], f"{day:%m-%Y}"
            )
        except ValueError as e:
            return k.bad(str(e))
        m = CouncilMeeting(
            office_code=office["code"],
            number=number,
            council_name=k.clean(form.get("council_name"), 300) or k.usual_name(office),
            academic_year=year,
            meeting_date=day,
            meeting_time=k.clean(form.get("time"), 100),
            dean=found["dean"],
            chair=found["chair"],
            status="closed",
            options=json.dumps(
                {"archive": {"file": name, "label": label, "code": found["code"]}, "signers": []}, ensure_ascii=False
            ),
            token=secrets.token_urlsafe(16),
            created_by=session["user"].get("name", ""),
        )
        m.members = [
            CouncilMember(position=i, name=p["name"], role=p["role"]) for i, p in enumerate(found["members"])
        ]
        m.topics = [
            CouncilTopic(position=i, section=t["section"], title=t["title"], decision=t["decision"])
            for i, t in enumerate(found["topics"])
        ]
        db.session.add(m)
        db.session.flush()
        activity.note("council", m, "created", f"المجلس رقم {number}، من الأرشيف")
        db.session.commit()
        if warning:
            flash(warning, "warning")
        return jsonify(url=url_for("council_edit", meeting_id=m.id))

    @app.route("/council/<int:meeting_id>/original")
    @login_required
    def council_original(meeting_id):
        m = k.staff_meeting(meeting_id)
        kept = k.load(m.options).get("archive")
        if not isinstance(kept, dict) or not kept.get("file"):
            abort(404)
        return k.send_stored(kept["file"], UPLOAD_FOLDER, m.office_code, f"المجلس رقم {m.number} - الأصل")

    # ── The register of decisions ────────────────────────────────────────────
    @app.route("/council/decisions")
    @login_required
    def council_decisions():
        from services.arabic_text import normalize

        office = my_office()
        words, year, state = (
            normalize(request.args.get("q")).split(),
            request.args.get("year") or "",
            request.args.get("state") or "",
        )
        rows = (
            db.session.query(CouncilTopic, CouncilMeeting)
            .join(CouncilMeeting, CouncilMeeting.id == CouncilTopic.meeting_id)
            .filter(
                CouncilMeeting.office_code == office["code"],
                CouncilMeeting.deleted_at.is_(None),
                db.or_(CouncilMeeting.status == "closed", CouncilTopic.decision != "", CouncilTopic.skipped),
            )
            .order_by(CouncilMeeting.meeting_date.desc(), CouncilMeeting.id.desc(), CouncilTopic.position)
            .all()
        )
        years = sorted({m.academic_year for _t, m in rows if m.academic_year}, reverse=True)
        found = [
            (t, m)
            for t, m in rows
            if (not year or m.academic_year == year)
            and (not state or state_of(t) == state or (state == "deferred" and t.skipped))
            and all(w in normalize(f"{t.title} {t.decision} {t.section} {m.number}") for w in words)
        ]
        if request.args.get("excel"):
            from services.excel_register import build_decisions

            book = build_decisions(
                [
                    (
                        m.number,
                        m.academic_year or "",
                        m.meeting_date,
                        t.section,
                        t.title,
                        t.decision,
                        STATES.get(state_of(t), ""),
                    )
                    for t, m in found
                ]
            )
            return send_file(book, as_attachment=True, download_name=f"Decisions_{office['code']}.xlsx")
        return render_template(
            "council_decisions.html",
            rows=found[:300],
            total=len(found),
            years=years,
            year=year,
            state=state,
            state_of=state_of,
            states=STATES,
            q=request.args.get("q") or "",
        )
