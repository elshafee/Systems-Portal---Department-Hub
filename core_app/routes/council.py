"""
council.py
Council meetings: preparing the agenda, presenting it to the room, voting, and issuing the minutes.

Who can do what
  - staff signed in to the office: prepare, present, record decisions, issue the minutes;
  - members in the room: open the meeting's own address (or QR code), see what is being presented and
    its attachment, and vote after choosing their name. No account is needed, and the address shows
    nothing before the session starts or after it ends.

A member's name belongs to one device at a time. The device remembers it for a month, so closing the page
changes nothing. When that device has gone quiet the name can be chosen again from any other one, and the
member's own e-mail address takes it over at once. Nobody has to release it by hand.
"""

import calendar
import json
import os
import re
import secrets
import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import activity
from access import is_current_user_admin, login_required, user_can_access_office
from config import BASE_DIR, GENERATED_FOLDER, UPLOAD_FOLDER
from flask import (
    abort,
    after_this_request,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from itsdangerous import BadSignature, URLSafeSerializer
from models import (
    CouncilFile,
    CouncilInvitation,
    CouncilMeeting,
    CouncilMember,
    CouncilTopic,
    CouncilVote,
    Document,
    TrashItem,
    db,
)
from offices import OFFICE_CONFIGS, get_current_office, get_office_by_code, set_current_office
from services import council_minutes as minutes
from services import records, stored_files
from services.council_design import design_of
from services.document_files import delete_file
from services.signatures import clean_box, clean_place, clean_signers, clean_size, qr_png
from sqlalchemy.exc import IntegrityError

from routes import council_archive, council_invites
from routes.registers import cairo_time

MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")
CHOICES = ("yes", "no", "abstain")
OUTCOMES = ("", "accepted", "rejected", "deferred")
AWAY = timedelta(seconds=90)  # a hidden page still asks about once a minute
ATTENDANCE = ("", "present", "absent", "excused")
NAMES = {"CSED": "مجلس لجنة قطاع شئون خدمة المجتمع وتنمية البيئة"}


def load(text):
    try:
        data = json.loads(text or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def clean(value, limit=20000):
    return str(value or "").replace("\r", "").strip()[:limit]


def academic_year(day):
    start = day.year if day.month >= 9 else day.year - 1
    return f"{start}-{start + 1}"


def own_files(m):
    """The files a meeting keeps besides its attachments: the scanned original and an edited Word version."""
    o = load(m.options)
    kept = [o.get("own_file"), o["archive"].get("file") if isinstance(o.get("archive"), dict) else None]
    return [name for name in kept if isinstance(name, str) and name]


def is_archive(m):
    return isinstance(load(m.options).get("archive"), dict)


def is_over(m, now=None):
    """The meeting's day has passed or, on the day itself, the end of its planned time."""
    now = now or cairo_time(datetime.utcnow()).replace(tzinfo=None)
    if m.meeting_date != now.date():
        return m.meeting_date < now.date()
    invite = load(m.options).get("invite")
    invite = invite if isinstance(invite, dict) else {}
    clock = council_invites.mail.clean_clock(invite.get("clock")) or council_invites.mail.guess_clock(m.meeting_time)
    if not clock:
        return False
    length = invite.get("minutes") if isinstance(invite.get("minutes"), int) else 120
    start = datetime.combine(m.meeting_date, datetime.strptime(clock, "%H:%M").time())
    return now > start + timedelta(minutes=length)


def can_present(m):
    """A running session can always be opened; a prepared one until its time has passed; a finished one never."""
    return m.status == "live" or (m.status == "draft" and not is_over(m))


def can_resume(m):
    """Ended by mistake: only on the day of the meeting."""
    return m.status == "closed" and not is_archive(m) and m.meeting_date == cairo_time(datetime.utcnow()).date()


def register(app):
    vercel = os.environ.get("VERCEL") == "1"
    max_file = 4_000_000 if vercel else 19_000_000  # Vercel refuses bigger requests and answers

    def staff_meeting(meeting_id):
        m = db.session.get(CouncilMeeting, meeting_id)
        if not m or m.deleted_at:
            abort(404)
        if not user_can_access_office(m.office_code):
            abort(403)
        return m

    def topic_of(m, topic_id):
        t = db.session.get(CouncilTopic, topic_id or 0)
        if not t or t.meeting_id != m.id:
            abort(404)
        return t

    def bad(text, status=400):
        return jsonify(error=text), status

    def options_of(m):
        o = load(m.options)
        return {
            "signers": clean_signers(o.get("signers")),
            "with_skipped": o.get("with_skipped", True) is not False,
            "show_votes": bool(o.get("show_votes")),
            "show_members": o.get("show_members", True) is not False,
            "show_files": o.get("show_files", True) is not False,
            "blocks": minutes.clean_blocks(o.get("blocks")),
            "qr": clean_qr(o.get("qr")),
        }

    def clean_qr(raw):
        raw = raw if isinstance(raw, dict) else {}
        token = raw.get("token") if re.fullmatch(r"[\w-]{10,40}", str(raw.get("token") or "")) else ""
        return {
            "on": bool(raw.get("on") and token),
            "token": token,
            "box": clean_box(raw.get("box")),
            "size": clean_size(raw.get("size")),
            "place": clean_place(raw.get("place")),
        }

    def tally(t):
        counts = {c: 0 for c in CHOICES}
        for v in t.votes:
            counts[v.choice] = counts.get(v.choice, 0) + 1
        return counts

    def numbers(m):
        """{topic id: number shown to the room and printed}."""
        rows = [{"id": t.id, "skipped": t.skipped} for t in m.topics]
        return {t["id"]: n for n, t in minutes.numbered(rows, options_of(m)["with_skipped"])}

    def file_info(f):
        name = f.file_name
        if f.doc_id:
            doc = db.session.get(Document, f.doc_id)
            name = (
                (doc.generated_pdf_filename if doc.doc_type == "scanned" else doc.generated_filename) if doc else None
            )
        return {"id": f.id, "label": f.label, "ext": stored_files.extension(name)}

    def topic_json(t, number=None):
        return {
            "id": t.id,
            "n": number,
            "section": t.section,
            "title": t.title,
            "decision": t.decision,
            "skipped": t.skipped,
            "voting": t.voting,
            "outcome": t.outcome,
            "files": [file_info(f) for f in t.files],
            "votes": tally(t),
        }

    def minutes_data(m):
        from services.letter_builder import verify_address

        o = options_of(m)
        qr = {**o["qr"], "address": verify_address(o["qr"]["token"]) if o["qr"]["on"] else None}
        return {
            **o,
            "qr": qr,
            "design": design_of(m.office_code),
            "number": m.number,
            "year": m.academic_year,
            "council_name": m.council_name,
            "date": m.meeting_date,
            "time": m.meeting_time or "",
            "opening": m.opening or "",
            "dean": m.dean or "",
            "chair": m.chair or "",
            "members": [{"name": p.name, "role": p.role, "attendance": p.attendance} for p in m.members]
            if o["show_members"]
            else [],
            "topics": [
                {
                    "id": t.id,
                    "section": t.section,
                    "title": t.title,
                    "decision": t.decision,
                    "skipped": t.skipped,
                    "files": [f.label for f in t.files] if o["show_files"] else [],
                    "votes": tally(t) if t.votes else None,
                }
                for t in m.topics
            ],
        }

    def office_codes(m):
        """The meeting's own department (the Vice Dean's older documents carry the code HUEED)."""
        return ("CSED", "HUEED") if m.office_code in ("CSED", "HUEED") else (m.office_code,)

    def document_day(d):
        """The day of a document: from its number when it has one, otherwise the day it was issued in Cairo.
        A document filed under another month than it was typed in has no known day: the last day of its month."""
        written = re.search(r"(?<!\d)(\d{1,2})-(\d{1,2})-(\d{4})(?!\d)", d.full_code or "")
        try:
            if written:
                return date(int(written[3]), int(written[2]), int(written[1]))
            day = cairo_time(d.created_at).date() if d.created_at else None
            if day and (day.year, day.month) == (d.year, d.month):
                return day
            return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])
        except (ValueError, TypeError):
            return None

    def periods(m):
        """The choices of the attachment list: {key: (label, first day, last day)}."""
        day = m.meeting_date
        first = day.replace(day=1)
        before = first - timedelta(days=1)  # last day of the month before
        previous = (
            db.session.query(db.func.max(CouncilMeeting.meeting_date))
            .filter(
                CouncilMeeting.office_code.in_(office_codes(m)),
                CouncilMeeting.deleted_at.is_(None),
                CouncilMeeting.id != m.id,
                CouncilMeeting.council_name == m.council_name,
                CouncilMeeting.meeting_date < day,
            )
            .scalar()
        )
        out = {
            "month": (
                f"شهر الاجتماع: {MONTHS[day.month - 1]} {day.year}",
                first,
                day.replace(day=calendar.monthrange(day.year, day.month)[1]),
            )
        }
        if (
            not previous or previous < before
        ):  # nothing is left of last month when the council met on its last day or later
            since = previous if previous and previous >= before.replace(day=1) else None
            start = (
                since + timedelta(days=1)
                if since
                else before.replace(day=1)
                if previous
                else before.replace(day=min(day.day, before.day))
            )
            label = f"بعد اجتماع {since.day}/{since.month}" if since else f"من {start.day}/{start.month}"
            out["last"] = (f"الشهر السابق: {MONTHS[before.month - 1]} {before.year} ({label})", start, before)
        out["all"] = ("كل مستندات الجهة", None, None)
        return out

    def defaults(office):
        """The council's name, its chair and the signatures of a department."""
        return (
            NAMES.get(office["code"], f"مجلس {office['name']}"),
            f"السيد الأستاذ (م) الدكتور/ {office['manager_name']}، {office['manager_title']}",
            [
                {"title": office["manager_title"], "name": f"الأستاذ (م) الدكتور/ {office['manager_name']}"},
                {"title": "أمين المجلس", "name": ""},
            ],
        )

    def movable(m):
        return m.status == "draft" and not m.document_id and not any(t.files for t in m.topics)

    def renumber(m):
        for i, t in enumerate(sorted(m.topics, key=lambda t: (t.position, t.id or 0))):
            t.position = i

    def copied_options(source):
        """The signatures, and of the invitation what stays the same from one meeting to the next."""
        o = {
            key: v
            for key, v in load(source.options).items()
            if key in ("signers", "with_skipped", "show_votes", "show_members", "show_files", "invite")
        }
        if isinstance(o.get("invite"), dict):
            o["invite"] = {key: v for key, v in o["invite"].items() if key not in ("text", "clock", "base")}
        return json.dumps(o, ensure_ascii=False)

    # ── Meetings ─────────────────────────────────────────────────────────────
    @app.route("/council")
    @login_required
    def council_list():
        office = get_current_office()
        if not user_can_access_office(office["code"]):
            abort(403)
        meetings = (
            CouncilMeeting.query.filter_by(office_code=office["code"], deleted_at=None)
            .order_by(CouncilMeeting.meeting_date.desc(), CouncilMeeting.id.desc())
            .all()
        )
        docs = {
            d.id: d for d in Document.query.filter(Document.id.in_([m.document_id for m in meetings if m.document_id]))
        }
        year = academic_year(date.today())
        number = max([m.number for m in meetings if m.academic_year == year], default=0) + 1
        return render_template(
            "council_list.html",
            meetings=meetings,
            docs=docs,
            number=number,
            year=year,
            today=date.today().isoformat(),
            days=minutes.DAYS,
            can_present=can_present,
            is_over=is_over,
            is_archive=is_archive,
            name=meetings[0].council_name if meetings else NAMES.get(office["code"], f"مجلس {office['name']}"),
        )

    @app.route("/council/new", methods=["POST"])
    @login_required
    def council_new():
        office, form = get_current_office(), request.form
        if not user_can_access_office(office["code"]):
            abort(403)
        try:
            day = datetime.strptime(form.get("date") or "", "%Y-%m-%d").date()
        except ValueError:
            flash("اختر تاريخ الاجتماع.", "warning")
            return redirect(url_for("council_list"))
        source = db.session.get(CouncilMeeting, form.get("copy_from", type=int) or 0)
        if source and (source.office_code != office["code"] or source.deleted_at):
            source = None
        _name, manager, signers = defaults(office)
        m = CouncilMeeting(
            office_code=office["code"],
            number=max(1, min(form.get("number", 1, type=int), 9999)),
            council_name=clean(form.get("name"), 300) or _name,
            academic_year=clean(form.get("year"), 20) or academic_year(day),
            meeting_date=day,
            meeting_time=clean(form.get("time"), 100),
            dean=source.dean if source else "",
            chair=source.chair if source else manager,
            options=copied_options(source) if source else json.dumps({"signers": signers}, ensure_ascii=False),
            token=secrets.token_urlsafe(16),
            created_by=session["user"].get("name", ""),
        )
        if source:
            m.members = [
                CouncilMember(
                    position=p.position,
                    name=p.name,
                    role=p.role,
                    can_vote=p.can_vote,
                    invitation=CouncilInvitation(email=p.invitation.email, token=secrets.token_urlsafe(20), reply="")
                    if p.invitation and p.invitation.email
                    else None,
                )
                for p in source.members
            ]
        db.session.add(m)
        db.session.flush()
        activity.note("council", m, "created", f"المجلس رقم {m.number}")
        db.session.commit()
        return redirect(url_for("council_edit", meeting_id=m.id))

    @app.route("/council/<int:meeting_id>")
    @login_required
    def council_edit(meeting_id):
        m = staff_meeting(meeting_id)
        set_current_office(m.office_code)  # the menu shows the meeting's department, not the one opened before
        doc = db.session.get(Document, m.document_id) if m.document_id else None
        move_to = (
            [
                o
                for o in OFFICE_CONFIGS.values()
                if o["code"] not in office_codes(m) and user_can_access_office(o["code"])
            ]
            if movable(m)
            else []
        )
        return render_template(
            "council_edit.html",
            m=m,
            doc=doc,
            move_to=move_to,
            data=meeting_json(m),
            archive=load(m.options)["archive"] if is_archive(m) else None,
            own_file=bool(load(m.options).get("own_file")),
            can_resume=can_resume(m),
            max_file=max_file,
            auto_opening=minutes.opening_text({**minutes_data(m), "opening": ""}),
        )

    def meeting_json(m):
        number = numbers(m)
        return {
            "id": m.id,
            "number": m.number,
            "council_name": m.council_name,
            "academic_year": m.academic_year or "",
            "date": m.meeting_date.isoformat(),
            "time": m.meeting_time or "",
            "opening": m.opening or "",
            "dean": m.dean or "",
            "chair": m.chair or "",
            "status": m.status,
            "can_present": can_present(m),
            "postponed": len(postponed(m)),
            **options_of(m),
            "members": [
                {"id": p.id, "name": p.name, "role": p.role or "", "can_vote": p.can_vote, "attendance": p.attendance}
                for p in m.members
            ],
            "topics": [topic_json(t, number.get(t.id)) for t in m.topics],
        }

    def postponed(m):
        """Topics the council put off last time and which are not on this agenda yet."""
        if m.status != "draft":
            return []
        last = (
            CouncilMeeting.query.filter(
                CouncilMeeting.office_code.in_(office_codes(m)),
                CouncilMeeting.deleted_at.is_(None),
                CouncilMeeting.id != m.id,
                CouncilMeeting.council_name == m.council_name,
                CouncilMeeting.meeting_date <= m.meeting_date,
                CouncilMeeting.status == "closed",
            )
            .order_by(CouncilMeeting.meeting_date.desc(), CouncilMeeting.id.desc())
            .first()
        )
        here = {t.title.strip() for t in m.topics}
        return [
            t
            for t in (last.topics if last else [])
            if (t.skipped or t.outcome == "deferred") and t.title.strip() not in here
        ]

    @app.route("/council/of/<int:doc_id>")
    @login_required
    def council_of_document(doc_id):
        m = CouncilMeeting.query.filter_by(document_id=doc_id, deleted_at=None).first()
        if not m:
            flash("اجتماع هذا المحضر غير موجود. قد يكون في سلة المحذوفات.", "warning")
            return redirect(url_for("documents"))
        return redirect(url_for("council_edit", meeting_id=m.id))

    @app.context_processor
    def council_look():
        return {"council_design": design_of}

    @app.route("/council/<int:meeting_id>/office", methods=["POST"])
    @login_required
    def council_move(meeting_id):
        """A meeting prepared under the wrong department moves to the right one, with its topics and members."""
        m, code = staff_meeting(meeting_id), request.form.get("office") or ""
        back = redirect(url_for("council_edit", meeting_id=m.id))
        if code not in OFFICE_CONFIGS or not user_can_access_office(code):
            abort(403)
        if code in office_codes(m):
            return back
        if not movable(m):
            flash("لا يمكن نقل الاجتماع بعد إضافة مرفقات أو بدء الجلسة أو إصدار المحضر.", "warning")
            return back
        old, new, o = defaults(get_office_by_code(m.office_code)), defaults(OFFICE_CONFIGS[code]), load(m.options)
        if m.council_name == old[0]:  # what was written by hand stays
            m.council_name = new[0]
        if m.chair == old[1]:
            m.chair = new[1]
        o["signers"] = [new[2][0] if s == clean_signers(old[2])[0] else s for s in clean_signers(o.get("signers"))]
        m.options, m.office_code = json.dumps(o, ensure_ascii=False), code
        activity.note("council", m, "edited", f"نُقل إلى {OFFICE_CONFIGS[code]['name']}")
        db.session.commit()
        flash("نُقل الاجتماع. راجع اسم المجلس والرئيس والتوقيعات.", "success")
        return back

    @app.route("/council/<int:meeting_id>/delete", methods=["POST"])
    @login_required
    def council_delete(meeting_id):
        m = staff_meeting(meeting_id)
        if m.status == "live":
            flash("أنهِ الجلسة أولاً ثم احذف الاجتماع.", "warning")
            return redirect(url_for("council_list"))
        m.deleted_at = datetime.utcnow()
        activity.note("council", m, "deleted", f"المجلس رقم {m.number}")
        db.session.commit()
        flash("نُقل الاجتماع إلى سلة المحذوفات.", "info")
        return redirect(url_for("council_list"))

    # ── Preparing: every change is saved as it is made ───────────────────────
    @app.route("/api/council/<int:meeting_id>/details", methods=["POST"])
    @login_required
    def council_details(meeting_id):
        m, d = staff_meeting(meeting_id), request.get_json(silent=True) or {}
        try:
            day = datetime.strptime(str(d.get("date")), "%Y-%m-%d").date()
            number = int(d.get("number"))
        except (ValueError, TypeError):
            return bad("راجع رقم المجلس وتاريخه.")
        if not 1 <= number <= 9999 or not 1990 <= day.year <= date.today().year + 5:
            return bad("راجع رقم المجلس وتاريخه.")
        if not clean(d.get("council_name")):
            return bad("اكتب اسم المجلس.")
        m.number, m.meeting_date, m.council_name = number, day, clean(d.get("council_name"), 300)
        m.academic_year, m.meeting_time = clean(d.get("academic_year"), 20), clean(d.get("time"), 100)
        m.opening, m.dean, m.chair = (
            clean(d.get("opening"), 3000),
            clean(d.get("dean"), 300),
            clean(d.get("chair"), 300),
        )
        m.options = json.dumps(
            {
                **load(m.options),
                "signers": clean_signers(d.get("signers")),
                "with_skipped": bool(d.get("with_skipped")),
                "show_votes": bool(d.get("show_votes")),
                # A page opened before these existed does not send them: what is saved stays
                **{key: d[key] is not False for key in ("show_members", "show_files") if key in d},
                **({"blocks": minutes.clean_blocks(d["blocks"])} if "blocks" in d else {}),
                **({"qr": qr_from(m, d["qr"])} if "qr" in d else {}),
            },
            ensure_ascii=False,
        )
        db.session.commit()
        return jsonify(
            ok=True,
            can_present=can_present(m),
            auto_opening=minutes.opening_text({**minutes_data(m), "opening": ""}),
            topics=meeting_json(m)["topics"],
        )

    def qr_from(m, raw):
        """The page chooses the place and size; the address is made here and stays the same."""
        raw = raw if isinstance(raw, dict) else {}
        token = options_of(m)["qr"]["token"] or secrets.token_urlsafe(12)
        return clean_qr({**raw, "token": token})

    @app.route("/api/council/<int:meeting_id>/members", methods=["POST"])
    @login_required
    def council_members(meeting_id):
        m, rows = staff_meeting(meeting_id), (request.get_json(silent=True) or {}).get("members")
        if not isinstance(rows, list) or len(rows) > 200:
            return bad("قائمة الأعضاء غير صحيحة.")
        known, keep = {p.id: p for p in m.members}, []
        for row in rows:
            row = row if isinstance(row, dict) else {}
            name = " ".join(clean(row.get("name"), 200).split())
            if not name:
                continue
            p = known.pop(row.get("id"), None) or CouncilMember()
            p.position, p.name, p.role = len(keep), name, clean(row.get("role"), 100)
            p.can_vote = row.get("can_vote", True) is not False
            if p.id is None:  # a page opened earlier must not undo an apology or a check-in
                p.attendance = ""
            keep.append(p)
        if known:
            CouncilVote.query.filter(CouncilVote.member_id.in_(list(known))).delete(synchronize_session=False)
        m.members = keep
        db.session.commit()
        return jsonify(members=meeting_json(m)["members"])

    @app.route("/api/council/<int:meeting_id>/topics", methods=["POST"])
    @login_required
    def council_topics(meeting_id):
        """One change to the agenda: add, edit, delete, order, skip or import."""
        m, d = staff_meeting(meeting_id), request.get_json(silent=True) or {}
        action, new_id = d.get("action"), None
        if action == "add":
            title = clean(d.get("title"))
            if not title:
                return bad("اكتب الموضوع.")
            section = clean(d.get("section"), 300)
            same = [t.position for t in m.topics if t.section == section]
            at = max(same) if same else max([t.position for t in m.topics], default=-1)
            for t in m.topics:  # joins the end of its committee
                if t.position > at:
                    t.position += 1
            t = CouncilTopic(position=at + 1, section=section, title=title, decision=clean(d.get("decision")))
            m.topics.append(t)
            db.session.flush()
            new_id = t.id
        elif action == "edit":
            t = topic_of(m, d.get("id"))
            title = clean(d.get("title"))
            if not title:
                return bad("لا يمكن ترك الموضوع فارغاً.")
            t.title, t.decision, t.section = title, clean(d.get("decision")), clean(d.get("section"), 300)
        elif action == "section":
            old, new = clean(d.get("old"), 300), clean(d.get("new"), 300)
            for t in m.topics:
                if t.section == old:
                    t.section = new
        elif action == "delete":
            t = topic_of(m, d.get("id"))
            files = [f.file_name for f in t.files if f.file_name]
            state = load(m.state)
            if state.get("topic") == t.id:
                m.state = json.dumps({**state, "topic": None, "file": None})
            m.topics.remove(t)
            db.session.commit()
            for name in files:
                delete_file(name, UPLOAD_FOLDER, m.office_code)
        elif action == "skip":
            topic_of(m, d.get("id")).skipped = bool(d.get("skipped"))
        elif action == "order":
            rows = d.get("order") if isinstance(d.get("order"), list) else []
            known = {t.id: t for t in m.topics}
            if {r.get("id") for r in rows if isinstance(r, dict)} != set(known):
                return bad("تغيرت قائمة الموضوعات من جهاز آخر. حدّث الصفحة.", 409)
            for i, r in enumerate(rows):
                known[r["id"]].position, known[r["id"]].section = i, clean(r.get("section"), 300)
        elif action == "carry":
            at = len(m.topics)
            for i, old in enumerate(postponed(m)):
                t = CouncilTopic(position=at + i, section=old.section, title=old.title, decision="")
                # Uploaded files belong to the old topic alone; the system's own documents can be shared
                t.files = [CouncilFile(doc_id=f.doc_id, label=f.label) for f in old.files if f.doc_id]
                m.topics.append(t)
        elif action == "lines":
            found = minutes.read_lines(clean(d.get("text"), 200000))
            if not found:
                return bad("اكتب موضوعاً واحداً على الأقل.")
            append_topics(m, found)
        else:
            return bad("طلب غير معروف.")
        db.session.flush()
        db.session.refresh(m, ["topics"])
        renumber(m)
        db.session.commit()
        db.session.refresh(m, ["topics"])
        return jsonify(topics=meeting_json(m)["topics"], id=new_id)

    def append_topics(m, found):
        last = m.topics[-1].section if m.topics else ""
        at = len(m.topics)
        for i, t in enumerate(found[:500]):
            section = last if t["section"] is None else t["section"]
            m.topics.append(
                CouncilTopic(
                    position=at + i, section=clean(section, 300), title=clean(t["title"]), decision=clean(t["decision"])
                )
            )

    @app.route("/api/council/<int:meeting_id>/import", methods=["POST"])
    @login_required
    def council_import(meeting_id):
        m, upload = staff_meeting(meeting_id), request.files.get("file")
        if not upload or stored_files.extension(upload.filename) != "docx":
            return bad("اختر ملف Word بصيغة .docx.")
        try:
            found = minutes.read_docx(upload.read())
        except Exception:
            app.logger.exception("Could not read minutes for council %s", m.id)
            return bad("تعذر قراءة الملف. تأكد أنه ملف Word سليم.")
        if not found["topics"]:
            return bad("لم أجد في الملف جدول «الموضوع / القرار».")
        append_topics(m, found["topics"])
        added = 0
        if not m.members:
            m.members = [
                CouncilMember(position=i, name=clean(p["name"], 200), role=clean(p["role"], 100))
                for i, p in enumerate(found["members"][:200])
            ]
            added = len(m.members)
        db.session.commit()
        return jsonify(
            **{k: meeting_json(m)[k] for k in ("topics", "members")}, added=len(found["topics"]), people=added
        )

    # ── Attachments ──────────────────────────────────────────────────────────
    @app.route("/api/council/<int:meeting_id>/documents")
    @login_required
    def council_documents(meeting_id):
        """Documents that can be attached to a topic."""
        from services.arabic_text import normalize

        m = staff_meeting(meeting_id)
        words, found, choices = normalize(request.args.get("q")).split(), [], periods(m)
        period = request.args.get("period") if request.args.get("period") in choices else "month"
        _label, first, last = choices[period]
        columns = [
            getattr(Document, c)
            for c in (
                "id",
                "full_code",
                "subject",
                "file_title",
                "recipient",
                "filename",
                "doc_type",
                "month",
                "year",
                "created_at",
                "generated_filename",
                "generated_pdf_filename",
            )
        ]
        for d in Document.query.filter(
            Document.office_code.in_(office_codes(m)),
            db.func.coalesce(Document.doc_type, "") != "reserved",
            Document.id != (m.document_id or 0),
        ).with_entities(*columns):
            name = d.generated_pdf_filename if d.doc_type == "scanned" else d.generated_filename
            text = normalize(f"{d.full_code} {d.subject or ''} {d.file_title or ''} {d.recipient or ''}")
            day = document_day(d)
            if name and all(w in text for w in words) and (not first or (day and first <= day <= last)):
                found.append(
                    (
                        day or date.min,
                        d.id,
                        {
                            "id": d.id,
                            "code": d.full_code,
                            "title": d.subject or d.file_title or d.filename,
                            "day": f"{day.day}/{day.month}/{day.year}" if day else "",
                        },
                    )
                )
        found.sort(key=lambda row: row[:2], reverse=request.args.get("sort") != "old")
        return jsonify(
            documents=[row[2] for row in found[:150]],
            total=len(found),
            period=period,
            periods=[{"key": key, "label": c[0]} for key, c in choices.items()],
        )

    @app.route("/api/council/<int:meeting_id>/files", methods=["POST"])
    @login_required
    def council_add_file(meeting_id):
        m = staff_meeting(meeting_id)
        t = topic_of(m, request.form.get("topic", type=int))
        if len(t.files) >= 10:
            return bad("الحد الأقصى 10 مرفقات للموضوع.")
        warning = None
        if request.form.get("document"):
            doc = db.session.get(Document, request.form.get("document", type=int) or 0)
            if not doc or doc.office_code not in office_codes(m):
                return bad("هذا المستند ليس من مستندات هذه الجهة.", 404)
            t.files.append(CouncilFile(doc_id=doc.id, label=(doc.subject or doc.file_title or doc.full_code)[:250]))
        else:
            upload = request.files.get("file")
            if not upload or not upload.filename:
                return bad("اختر ملفاً.")
            try:
                name, label, warning = stored_files.save_upload(
                    upload, UPLOAD_FOLDER, f"Council_{m.id}", m.office_code, f"{m.meeting_date:%m-%Y}"
                )
            except ValueError as e:
                return bad(str(e))
            t.files.append(CouncilFile(file_name=name, label=label.rsplit(".", 1)[0][:250] or "مرفق"))
        db.session.commit()
        return jsonify(topic=topic_json(t, numbers(m).get(t.id)), warning=warning)

    @app.route("/api/council/<int:meeting_id>/files/<int:file_id>", methods=["POST"])
    @login_required
    def council_change_file(meeting_id, file_id):
        m, d = staff_meeting(meeting_id), request.get_json(silent=True) or {}
        f = db.session.get(CouncilFile, file_id)
        if not f:
            abort(404)
        t = topic_of(m, f.topic_id)
        if d.get("action") == "delete":
            name = f.file_name
            t.files.remove(f)
            db.session.commit()
            if name:
                delete_file(name, UPLOAD_FOLDER, m.office_code)
        else:
            f.label = " ".join(clean(d.get("label"), 250).split()) or f.label
            db.session.commit()
        return jsonify(topic=topic_json(t, numbers(m).get(t.id)))

    def send_attachment(m, f):
        if f.doc_id:
            doc = db.session.get(Document, f.doc_id)
            if not doc:
                abort(404)
            name, folder, code = (
                (doc.generated_pdf_filename if doc.doc_type == "scanned" else doc.generated_filename),
                GENERATED_FOLDER,
                doc.office_code,
            )
        else:
            name, folder, code = f.file_name, UPLOAD_FOLDER, m.office_code
        return send_stored(name, folder, code, f.label[:80])

    def send_stored(name, folder, code, label):
        db.session.close()  # give the connection back: fetching from OneDrive can take seconds
        path = stored_files.local_path(name, folder, code)
        if not path:
            abort(404)
        ext = stored_files.extension(path)
        r = send_file(
            path, mimetype=stored_files.MIME.get(ext, "application/octet-stream"), download_name=f"{label}.{ext}"
        )
        r.headers["Cache-Control"] = "private, max-age=600"
        r.headers["X-Content-Type-Options"] = "nosniff"
        return r

    @app.route("/council/<int:meeting_id>/file/<int:file_id>")
    @login_required
    def council_file(meeting_id, file_id):
        m, f = staff_meeting(meeting_id), db.session.get(CouncilFile, file_id)
        if not f:
            abort(404)
        topic_of(m, f.topic_id)
        return send_attachment(m, f)

    # ── Minutes ──────────────────────────────────────────────────────────────
    def write_minutes(m, path, code, mark=False):
        own = load(m.options).get("own_file")
        if own:  # edited in Word by hand: this file is the minutes
            kept = stored_files.local_path(own, UPLOAD_FOLDER, m.office_code)
            if not kept:
                raise FileNotFoundError(own)
            with open(kept, "rb") as f:
                data = f.read()
            if hasattr(path, "write"):
                path.write(data)
            else:
                with open(path, "wb") as f:
                    f.write(data)
            return
        office = get_office_by_code(m.office_code)
        minutes.build(os.path.join(BASE_DIR, office["template"]), path, code, {**minutes_data(m), "mark": mark})

    def next_code(m, serial=None):
        from services.numbering import build_full_code, get_next_serial

        d = m.meeting_date
        serial = serial or get_next_serial(d.month, d.year, office_code=m.office_code)
        return serial, build_full_code(serial, d.month, d.year, office_code=m.office_code, day=d.day)

    @app.route("/council/<int:meeting_id>/minutes.docx")
    @login_required
    def council_preview(meeting_id):
        import io

        m = staff_meeting(meeting_id)
        doc = db.session.get(Document, m.document_id) if m.document_id else None
        out = io.BytesIO()
        write_minutes(m, out, doc.full_code if doc else next_code(m)[1], mark=request.args.get("mark") == "1")
        out.seek(0)
        r = send_file(
            out,
            mimetype=stored_files.MIME["docx"],
            as_attachment=request.args.get("download") == "1",
            download_name=f"Minutes_{m.number}_{m.meeting_date}.docx",
        )
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.route("/council/<int:meeting_id>/issue", methods=["POST"])
    @login_required
    def council_issue(meeting_id):
        """Give the minutes a number in the office register, or rebuild them under the same number."""
        from services.numbering import serial_taken

        m = staff_meeting(meeting_id)
        back = redirect(url_for("council_edit", meeting_id=m.id) + "#minutes")
        if not m.topics:
            flash("أضف الموضوعات أولاً.", "warning")
            return back
        doc = db.session.get(Document, m.document_id) if m.document_id else None
        if m.document_id and not doc and TrashItem.query.filter_by(doc_id=m.document_id).first():
            flash("محضر هذا الاجتماع في سلة المحذوفات. استعده أولاً ليحتفظ برقمه.", "warning")
            return back
        if doc:
            serial, code = doc.serial_number, doc.full_code
            if (doc.month, doc.year) != (m.meeting_date.month, m.meeting_date.year):
                flash(
                    f"تغيّر شهر الاجتماع بعد الإصدار، والمحضر يحمل الرقم {code}. أعد التاريخ أو احذف المحضر ثم أصدره من جديد.",
                    "warning",
                )
                return back
            code = next_code(m, serial)[1]  # the day may have changed
            if load(m.options).get("own_file") and code != doc.full_code:
                flash(
                    f"ملف Word المعدّل يحمل الرقم {doc.full_code}. أعد التاريخ كما كان، أو ارجع إلى نسخة النظام أولاً.",
                    "warning",
                )
                return back
        else:
            typed = (request.form.get("serial") or "").strip()
            if typed and (not typed.isdecimal() or not 1 <= int(typed) <= 999999):
                flash("رقم المحضر غير صحيح.", "danger")
                return back
            serial, code = next_code(m, int(typed) if typed else None)
            if serial_taken(serial, m.meeting_date.month, m.meeting_date.year, m.office_code):
                flash(f"الرقم {serial} مستخدم بالفعل في هذا الشهر.", "danger")
                return back
        name = f"Council_{code.replace(' ', '_')}.docx"
        path = os.path.join(GENERATED_FOLDER, name)
        fresh = f"{path}.{uuid.uuid4().hex[:6]}.docx"
        try:
            write_minutes(m, fresh, code)
            os.replace(fresh, path)  # the old file stays until the new one is complete
        except Exception:
            app.logger.exception("Could not write the minutes of council %s", m.id)
            flash("تعذر إنشاء المحضر، ولم يتغير شيء.", "danger")
            return back
        warning = None
        if os.environ.get("ONEDRIVE_SHARE_URL"):
            from services.onedrive import upload_file_to_share

            if not upload_file_to_share(path, name, office_code=m.office_code):
                if vercel:
                    flash("تعذر الحفظ على OneDrive، ولم يصدر المحضر. حاول مرة أخرى.", "danger")
                    return back
                warning = "حُفظ المحضر على هذا الجهاز، لكن تعذر رفعه إلى OneDrive."
        user, old, new = session["user"], doc.generated_filename if doc else None, doc is None
        if new:
            doc = Document(
                office_code=m.office_code,
                doc_type="council",
                filename=name,
                username=user.get("name", ""),
                email=user.get("email", ""),
            )
            db.session.add(doc)
        doc.serial_number, doc.full_code, doc.month, doc.year = serial, code, m.meeting_date.month, m.meeting_date.year
        doc.generated_filename, doc.filename = name, name
        doc.subject = f"محضر اجتماع المجلس رقم ({m.number}) للعام الأكاديمي {m.academic_year or ''}".strip()
        doc.file_title, doc.sender = f"{doc.subject} - {m.council_name}"[:250], m.chair
        doc.status = "approved" if is_current_user_admin() else "pending"
        from services.onedrive import get_word_online_url

        doc.sharepoint_url = get_word_online_url(name, office_code=m.office_code)
        qr = options_of(m)["qr"]
        doc.render_options = json.dumps({"qr_token": qr["token"]}) if qr["on"] else None
        db.session.flush()
        records.remember_qr(doc)
        m.document_id = doc.id
        activity.note("council", m, "issued", code)
        db.session.commit()
        if old and old != name:
            delete_file(old, GENERATED_FOLDER, m.office_code)
        if warning:
            flash(warning, "warning")
        flash(
            f"{'صدر' if new else 'تم تحديث'} المحضر برقم {code}."
            + ("" if doc.status == "approved" else " وهو بانتظار اعتماد المدير."),
            "success",
        )
        return back

    @app.route("/council/<int:meeting_id>/own-minutes", methods=["POST"])
    @login_required
    def council_own_minutes(meeting_id):
        """Minutes finished by hand in Word replace the ones written by the system, under the same number."""
        m = staff_meeting(meeting_id)
        back = redirect(url_for("council_edit", meeting_id=m.id) + "#minutes")
        doc = db.session.get(Document, m.document_id) if m.document_id else None
        if not doc:
            flash("أصدر المحضر برقم أولاً، ثم نزّل ملف Word وعدّله وارفعه.", "warning")
            return back
        o, old = load(m.options), load(m.options).get("own_file")
        if request.form.get("remove") == "1":
            o.pop("own_file", None)
        else:
            upload = request.files.get("file")
            if not upload or stored_files.extension(upload.filename) != "docx":
                flash("اختر ملف Word بصيغة .docx.", "warning")
                return back
            try:
                o["own_file"], _label, _warning = stored_files.save_upload(
                    upload, UPLOAD_FOLDER, f"Council_{m.id}_edited", m.office_code, f"{m.meeting_date:%m-%Y}"
                )
            except ValueError as e:
                flash(str(e), "danger")
                return back
        m.options = json.dumps(o, ensure_ascii=False)
        activity.note("council", m, "edited", "نسخة النظام من المحضر" if "own_file" not in o else "ملف Word معدّل")
        db.session.commit()
        if old and old != o.get("own_file"):
            delete_file(old, UPLOAD_FOLDER, m.office_code)
        return council_issue(meeting_id)

    # ── Presenting ───────────────────────────────────────────────────────────
    signed = URLSafeSerializer(app.secret_key, salt="council-seat")

    def seats():
        """{meeting: [member, key]} kept by this device in its own cookie, which outlives the browser window."""
        if "seats" not in g:
            try:
                kept = signed.loads(request.cookies.get("council_seat", ""))
            except BadSignature:
                kept = session.get("council")  # taken before this cookie existed
            g.seats = dict(kept) if isinstance(kept, dict) else {}
        return g.seats

    def keep_seat(m, seat):
        kept = seats()
        kept.pop(str(m.id), None)
        if seat:
            kept[str(m.id)] = seat
        session.pop("council", None)
        g.seats = dict(list(kept.items())[-10:])

        @after_this_request
        def write(response):
            response.set_cookie(
                "council_seat",
                signed.dumps(g.seats),
                max_age=30 * 86400,
                httponly=True,
                samesite="Lax",
                secure=vercel or request.is_secure,
            )
            return response

    def is_here(p):
        """The device that holds this name is still following the session."""
        return bool(p.device_key and p.seen_at and datetime.utcnow() - p.seen_at < AWAY)

    def can_enter(m):
        return m.status == "live" or (
            m.status == "draft" and m.meeting_date == (datetime.utcnow() + timedelta(hours=2)).date()
        )

    def member_of(m):
        """The member this device answers for, or None."""
        mine = seats().get(str(m.id))
        if not mine:
            return None
        p = db.session.get(CouncilMember, mine[0])
        return p if p and p.meeting_id == m.id and p.device_key and p.device_key == mine[1] else None

    def room_json(m):
        """What everyone in the room sees."""
        state = load(m.state)
        out = {
            "status": m.status,
            "name": m.council_name,
            "number": m.number,
            "year": m.academic_year or "",
            "day": f"{minutes.DAYS[m.meeting_date.weekday()]} {minutes.day_text(m.meeting_date)}",
            "topic": None,
            "end": False,
        }
        if m.status != "live":
            return out
        number = numbers(m)
        out.update(total=len(number), end=state.get("topic") == "end")
        t = next((t for t in m.topics if t.id == state.get("topic")), None)
        if t:
            shown = topic_json(t, number.get(t.id))
            if t.voting != "closed":
                shown["votes"] = None  # no running totals: they would influence the vote
            shown["voted"] = len(t.votes)
            out["topic"] = shown
            out["voters"] = sum(p.can_vote for p in m.members)
            if any(f.id == state.get("file") for f in t.files):
                out["file"], out["page"] = state["file"], state.get("page", 1)
        return out

    def console_json(m):
        voted = {}
        current = load(m.state).get("topic")
        for t in m.topics:
            if t.id == current:
                voted = {v.member_id for v in t.votes}
        number = numbers(m)
        return {
            "room": room_json(m),
            "topics": [topic_json(t, number.get(t.id)) for t in m.topics],
            "members": [
                {
                    "id": p.id,
                    "name": p.name,
                    "can_vote": p.can_vote,
                    "attendance": p.attendance,
                    "online": bool(p.device_key),
                    "here": is_here(p),
                    "voted": p.id in voted,
                }
                for p in m.members
            ],
        }

    def base_address():
        base = (os.environ.get("PUBLIC_BASE_URL") or request.host_url).rstrip("/")
        return base.replace("http://", "https://", 1) if vercel else base

    def room_address(m):
        return f"{base_address()}/c/{m.token}"

    @app.route("/council/<int:meeting_id>/present")
    @login_required
    def council_present(meeting_id):
        m = staff_meeting(meeting_id)
        if not can_present(m):
            flash(
                "انتهت جلسة هذا المجلس."
                if m.status == "closed"
                else "مضى موعد هذا الاجتماع. لعرضه، غيّر تاريخه أو ساعته أولاً.",
                "warning",
            )
            return redirect(url_for("council_edit", meeting_id=m.id))
        set_current_office(m.office_code)
        return render_template("council_present.html", m=m, data=console_json(m), address=room_address(m))

    @app.route("/council/<int:meeting_id>/resume", methods=["POST"])
    @login_required
    def council_resume(meeting_id):
        m = staff_meeting(meeting_id)
        if not can_resume(m):
            flash("لا يمكن استئناف جلسة بعد يوم انعقادها.", "warning")
            return redirect(url_for("council_edit", meeting_id=m.id))
        m.status = "live"
        activity.note("council", m, "started")
        db.session.commit()
        return redirect(url_for("council_present", meeting_id=m.id))

    @app.route("/council/<int:meeting_id>/screen")
    @login_required
    def council_screen(meeting_id):
        m = staff_meeting(meeting_id)
        return render_template("council_room.html", m=m, screen=True, address=room_address(m))

    @app.route("/council/<int:meeting_id>/qr.png")
    @login_required
    def council_qr(meeting_id):
        r = send_file(qr_png(room_address(staff_meeting(meeting_id))), mimetype="image/png")
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.route("/api/council/<int:meeting_id>/live", methods=["GET", "POST"])
    @login_required
    def council_live(meeting_id):
        m = staff_meeting(meeting_id)
        if request.method == "GET":
            return jsonify(console_json(m))
        d = request.get_json(silent=True) or {}
        action, state = d.get("action"), load(m.state)
        if action == "start":
            if not m.topics:
                return bad("أضف الموضوعات أولاً.")
            if not can_present(m) and not can_resume(m):
                return bad("مضى موعد هذا الاجتماع أو انتهت جلسته.", 409)
            m.status = "live"
            state = {"topic": None, "file": None}
            for p in m.members:  # came in through the personal link before the start
                if p.device_key and not p.attendance:
                    p.attendance = "present"
            activity.note("council", m, "started")
        elif action == "finish":
            m.status = "closed"
            for t in m.topics:
                if t.voting == "open":
                    t.voting = "closed"
            activity.note("council", m, "ended")
        elif action == "new_link":
            m.token = secrets.token_urlsafe(16)
            for p in m.members:
                p.device_key = None
        elif action == "release":
            p = next((p for p in m.members if p.id == d.get("member")), None)
            if p:
                p.device_key = None
        elif action == "attendance":
            p = next((p for p in m.members if p.id == d.get("member")), None)
            if p and d.get("value") in ATTENDANCE:
                p.attendance = d["value"]
        elif m.status != "live":
            return bad("ابدأ الجلسة أولاً.", 409)
        elif action == "show":
            target = d.get("topic")
            if target not in (None, "end"):
                t = topic_of(m, target)
                t.skipped = False  # presenting a skipped topic brings it back
            for t in m.topics:  # leaving a topic closes its vote
                if t.voting == "open" and t.id != target:
                    t.voting = "closed"
            state = {"topic": target, "file": None}
        elif action == "file":
            t = topic_of(m, state.get("topic") if isinstance(state.get("topic"), int) else 0)
            state["file"] = d.get("file") if any(f.id == d.get("file") for f in t.files) else None
            state["page"] = 1
        elif action == "page":
            state["page"] = max(1, min(int(d.get("page") or 1), 2000))
        elif action in ("vote_open", "vote_close", "vote_reset", "decide", "skip"):
            t = topic_of(m, d.get("topic"))
            if action == "vote_open":
                if t.id != state.get("topic"):
                    return bad("اعرض الموضوع أولاً ثم افتح التصويت.", 409)
                if not any(p.can_vote for p in m.members):
                    return bad("أضف الأعضاء الذين لهم حق التصويت أولاً.")
                t.voting, t.outcome = "open", ""
            elif action == "vote_close":
                t.voting = "closed"
            elif action == "vote_reset":
                t.votes, t.voting, t.outcome = [], "", ""
            elif action == "decide":
                if d.get("outcome") not in OUTCOMES:
                    return bad("قرار غير معروف.")
                t.outcome, t.decision = d["outcome"], clean(d.get("decision"))
                if t.voting == "open":
                    t.voting = "closed"
            else:
                t.skipped = bool(d.get("skipped"))
                if t.voting == "open":
                    t.voting = "closed"
        else:
            return bad("طلب غير معروف.")
        m.state = json.dumps(state)
        db.session.commit()
        db.session.refresh(m)
        return jsonify(**console_json(m), address=room_address(m))

    # ── The members' page ────────────────────────────────────────────────────
    def room_or_404(token):
        m = CouncilMeeting.query.filter_by(token=token[:40]).first()
        if not m or m.deleted_at:
            abort(404)
        return m

    @app.route("/c/<token>")
    def council_room(token):
        m = room_or_404(token)
        page = app.make_response(render_template("council_room.html", m=m, screen=False, address=None))
        page.headers.update({"X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        return page

    @app.route("/c/<token>/state")
    def council_state(token):
        m = room_or_404(token)
        out, me = room_json(m), member_of(m)
        if me:
            vote = (
                CouncilVote.query.filter_by(topic_id=out["topic"]["id"], member_id=me.id).first()
                if out["topic"]
                else None
            )
            out["me"] = {"name": me.name, "can_vote": me.can_vote, "choice": vote.choice if vote else None}
        elif can_enter(m):
            out["names"] = [{"id": p.id, "name": p.name, "taken": is_here(p)} for p in m.members]
            before = seats().get(str(m.id))  # this device had a name, now used elsewhere or released
            out["was"] = next((p.id for p in m.members if before and p.id == before[0]), None)
            out["emails"] = (
                db.session.query(CouncilInvitation.id)
                .join(CouncilMember, CouncilMember.id == CouncilInvitation.member_id)
                .filter(CouncilMember.meeting_id == m.id, CouncilInvitation.email != "")
                .first()
                is not None
            )
        r = jsonify(out)
        if me and (not me.seen_at or datetime.utcnow() - me.seen_at > timedelta(seconds=20)):
            CouncilMember.query.filter_by(id=me.id, device_key=me.device_key).update(
                {"seen_at": datetime.utcnow()}, synchronize_session=False
            )
            db.session.commit()
        r.headers["Cache-Control"] = "no-store"
        return r

    @app.route("/c/<token>/join", methods=["POST"])
    def council_join(token):
        m, d = room_or_404(token), request.get_json(silent=True) or {}
        me = member_of(m)
        if d.get("away"):  # the page was closed: the name can be used from another device
            if me:
                me.seen_at = None
                db.session.commit()
            return jsonify(ok=True)
        if d.get("leave"):
            if me:
                me.device_key = None
                db.session.commit()
            keep_seat(m, None)
            return jsonify(ok=True)
        if not can_enter(m):
            return bad("انتهت الجلسة." if m.status == "closed" else "الجلسة لم تبدأ بعد.", 409)
        if me:
            return bad("هذا الجهاز مسجل باسم عضو بالفعل.", 409)
        by_email = d.get("email") is not None
        if by_email:
            address = council_invites.mail.clean_email(d["email"])
            found = (
                CouncilMember.query.join(CouncilInvitation, CouncilInvitation.member_id == CouncilMember.id)
                .filter(CouncilMember.meeting_id == m.id, CouncilInvitation.email == address)
                .limit(2)
                .all()
                if address
                else []
            )
            if len(found) != 1:
                return bad(
                    "هذا البريد غير مسجل لأحد الأعضاء. اختر اسمك من القائمة." if address else "البريد غير صحيح.", 404
                )
            p = found[0]
        else:
            p = next((p for p in m.members if p.id == d.get("member")), None)
            if not p:
                return bad("اختر اسمك من القائمة.")
        before = seats().get(str(m.id))
        if is_here(p) and not by_email and not (before and before[0] == p.id):
            return bad(
                "هذا الاسم مفتوح الآن على جهاز آخر. أغلق الصفحة هناك، أو اكتب بريدك الإلكتروني لتنتقل إلى هذا الجهاز.",
                409,
            )
        key, held = secrets.token_urlsafe(16), p.device_key
        # Taken in one statement, so two phones can never hold the same name
        taken = CouncilMember.query.filter_by(id=p.id, meeting_id=m.id, device_key=held).update(
            {"device_key": key, "seen_at": datetime.utcnow()}, synchronize_session=False
        )
        if not taken:
            db.session.rollback()
            return bad("اختار جهاز آخر هذا الاسم الآن. حاول مرة أخرى.", 409)
        seat = [p.id, key]
        if m.status == "live":
            CouncilMember.query.filter_by(id=p.id, attendance="").update(
                {"attendance": "present"}, synchronize_session=False
            )
        db.session.commit()
        keep_seat(m, seat)
        return jsonify(ok=True)

    @app.route("/c/<token>/vote", methods=["POST"])
    def council_vote(token):
        m, d = room_or_404(token), request.get_json(silent=True) or {}
        me = member_of(m)
        if not me or not me.can_vote:
            return bad("اختر اسمك أولاً." if not me else "ليس لك حق التصويت في هذا الاجتماع.", 403)
        t = topic_of(m, load(m.state).get("topic") if isinstance(load(m.state).get("topic"), int) else 0)
        if m.status != "live" or t.voting != "open" or d.get("topic") != t.id:
            return bad("التصويت على هذا الموضوع مغلق.", 409)
        if d.get("choice") not in CHOICES:
            return bad("اختيار غير معروف.")
        for _attempt in range(2):  # two quick taps may both try to add the first vote
            vote = CouncilVote.query.filter_by(topic_id=t.id, member_id=me.id).first()
            if vote:
                vote.choice = d["choice"]
            else:
                db.session.add(CouncilVote(topic_id=t.id, member_id=me.id, choice=d["choice"]))
            try:
                db.session.commit()
                return jsonify(ok=True, choice=d["choice"])
            except IntegrityError:
                db.session.rollback()
        return bad("لم يُسجل صوتك. حاول مرة أخرى.", 409)

    @app.route("/c/<token>/file/<int:file_id>")
    def council_room_file(token, file_id):
        """Members can open the attachments of the topic being presented, nothing else."""
        m, f = room_or_404(token), db.session.get(CouncilFile, file_id)
        if m.status != "live" or not f or f.topic_id != load(m.state).get("topic"):
            abort(404)
        return send_attachment(m, f)

    council_archive.register(
        app,
        SimpleNamespace(
            staff_meeting=staff_meeting,
            bad=bad,
            load=load,
            clean=clean,
            max_file=max_file,
            send_stored=send_stored,
            academic_year=academic_year,
            usual_name=lambda office: defaults(office)[0],
        ),
    )
    council_invites.register(
        app,
        SimpleNamespace(
            staff_meeting=staff_meeting,
            bad=bad,
            load=load,
            clean=clean,
            numbers=numbers,
            base_address=base_address,
            can_enter=can_enter,
            keep_seat=keep_seat,
        ),
    )
