"""
council_invites.py
Inviting the members of a council by e-mail, their answers, reminders and sending the approved minutes.

Each member gets a personal link (/i/<token>). Opening it changes nothing, because mail scanners open
links too: the answer is recorded, and the session entered, only by pressing a button on the page.
"""

import json
import secrets
from datetime import date, datetime, timedelta

import activity
from access import login_required
from config import GENERATED_FOLDER
from flask import abort, jsonify, redirect, render_template, request, session, url_for
from models import CouncilInvitation, CouncilMeeting, CouncilMember, Document, db
from services import council_mail as mail
from services import council_minutes as minutes
from services import reminders, stored_files
from services.council_design import design_of

BATCH = 5  # messages in one request; the page sends the next ones itself
KINDS = ("invite", "update", "remind", "minutes")


def register(app, k):
    """k: the helpers of council.py (staff_meeting, bad, load, clean, numbers, base_address, can_enter, keep_seat)."""

    def settings(m):
        x = k.load(m.options).get("invite")
        x = x if isinstance(x, dict) else {}
        return {
            "place": str(x.get("place") or ""),
            "text": str(x.get("text") or ""),
            "clock": mail.clean_clock(x.get("clock")),
            "minutes": x.get("minutes") if x.get("minutes") in (30, 60, 90, 120, 180, 240) else 120,
            "agenda": x.get("agenda", True) is not False,
            "remind": x.get("remind", True) is not False,
            "attach": x.get("attach") is True,
            "reply_to": mail.clean_email(x.get("reply_to")) or "",
            "base": str(x.get("base") or ""),
        }

    def clock_of(m):
        return settings(m)["clock"] or mail.guess_clock(m.meeting_time)

    def time_text(m):
        return m.meeting_time or clock_of(m)

    def current_key(m):
        return json.dumps(
            [m.meeting_date.isoformat(), clock_of(m), time_text(m), settings(m)["place"]], ensure_ascii=False
        )

    def invitation(p):
        if not p.invitation:
            p.invitation = CouncilInvitation(token=secrets.token_urlsafe(20), email="", reply="")
        return p.invitation

    def title(m):
        return f"اجتماع المجلس رقم ({m.number})"

    def approved_minutes(m):
        doc = db.session.get(Document, m.document_id) if m.document_id else None
        return doc if doc and doc.status == "approved" else None

    def rows(m):
        key, out = current_key(m), []
        found = {
            i.member_id: i
            for i in CouncilInvitation.query.filter(CouncilInvitation.member_id.in_([p.id for p in m.members]))
        }

        def local(t):
            return (t + timedelta(hours=2)).strftime("%d/%m") if t else ""

        for p in m.members:
            i = found.get(p.id)
            out.append(
                {
                    "id": p.id,
                    "name": p.name,
                    "email": i.email if i else "",
                    "sent": local(i and i.sent_at),
                    "reminded": local(i and i.reminded_at),
                    "minutes": local(i and i.minutes_at),
                    "error": (i and i.error) or "",
                    "reply": i.reply if i else "",
                    "note": (i and i.note) or "",
                    "stale": bool(i and i.sent_at and i.sent_for != key),
                }
            )
        return out

    def payload(m, **more):
        return jsonify(
            rows=rows(m),
            settings={**settings(m), "clock": clock_of(m)},
            configured=reminders.configured(),
            sender=reminders.sender_address() or "",
            minutes_ready=bool(approved_minutes(m)),
            **more,
        )

    def compose(kind, m, name, link, reply="", file=None):
        s, number = settings(m), k.numbers(m)
        x = {
            "design": design_of(m.office_code),
            "name": name,
            "title": title(m),
            "council": m.council_name,
            "time": time_text(m),
            "place": s["place"],
            "reply": reply,
            "day": m.meeting_date,
            "day_text": f"{minutes.DAYS[m.meeting_date.weekday()]} {minutes.day_text(m.meeting_date)}",
            "link": link,
            "reply_to": s["reply_to"],
            "text": s["text"] if kind in ("invite", "update") else "",
            "file": file,
            "topics": [],
            "ics": None,
            "calendar": "",
        }
        if s["agenda"] and kind in ("invite", "update"):
            x["topics"] = [(number[t.id], t.section, t.title) for t in m.topics if t.id in number and not t.skipped]
        if kind != "minutes" and clock_of(m):
            x["calendar"] = f"{link}/council.ics"
        if x["calendar"] and s["attach"]:  # a file from an unknown sender is often taken for junk
            x["ics"] = mail.calendar_file(
                {
                    "uid": f"council-{m.id}-{m.created_at:%Y%m%d%H%M%S}@horus-council",
                    "day": m.meeting_date,
                    "clock": clock_of(m),
                    "minutes": s["minutes"],
                    "title": f"{title(m)} - {m.council_name}",
                    "place": s["place"],
                    "link": link,
                }
            )
        return mail.build(kind, x)

    def minutes_file(m):
        doc = approved_minutes(m)
        path = stored_files.local_path(doc.generated_filename, GENERATED_FOLDER, doc.office_code) if doc else None
        if not path:
            return None
        with open(path, "rb") as f:
            return f"محضر المجلس رقم {m.number}.docx", f.read()

    def deliver(m, kind, people, base, file=None):
        """Send one message to each person. Returns (sent, failed). Raises when the mail server cannot be reached."""
        sent = failed = 0
        sender, key = reminders.sender_address(), current_key(m)
        with reminders.connect() as server:
            for p in people:
                i = invitation(p)
                try:
                    mail.post(
                        server,
                        sender,
                        m.council_name,
                        compose(kind, m, p.name, f"{base}/i/{i.token}", i.reply, file),
                        i.email,
                    )
                except Exception as e:
                    app.logger.exception("Council %s: a message was not sent", m.id)
                    i.error, failed = mail.why(e), failed + 1
                    try:
                        server.rset()
                    except Exception:  # the connection is gone: the others are tried next time
                        db.session.commit()
                        break
                else:
                    now, sent, i.error = datetime.utcnow(), sent + 1, None
                    if kind == "minutes":
                        i.minutes_at = now
                    elif kind == "remind":
                        i.reminded_at = now
                    else:
                        if i.sent_at and i.sent_for != key:  # the answer was about another date or place
                            i.reply, i.note, i.replied_at, i.reminded_at = "", None, None, None
                            if p.attendance == "excused":
                                p.attendance = ""
                        i.sent_at, i.sent_for = now, key
                db.session.commit()  # what was sent stays recorded if the next one fails
        return sent, failed

    # ── The invitations tab ──────────────────────────────────────────────────
    @app.route("/api/council/<int:meeting_id>/invitations", methods=["GET", "POST"])
    @login_required
    def council_invitations(meeting_id):
        m = k.staff_meeting(meeting_id)
        if request.method == "GET":
            return payload(m, me=mail.clean_email(session["user"].get("email")) or "")
        d = request.get_json(silent=True) or {}
        action, people = d.get("action"), {p.id: p for p in m.members}
        if action == "save":
            s, reply_to = d.get("settings") if isinstance(d.get("settings"), dict) else {}, None
            reply_to = mail.clean_email(s.get("reply_to"))
            if reply_to is None:
                return k.bad("بريد استقبال الردود غير صحيح.")
            m.options = json.dumps(
                {
                    **k.load(m.options),
                    "invite": {
                        "place": k.clean(s.get("place"), 300),
                        "text": k.clean(s.get("text"), 2000),
                        "clock": mail.clean_clock(s.get("clock")),
                        "minutes": s.get("minutes"),
                        "agenda": bool(s.get("agenda")),
                        "remind": bool(s.get("remind")),
                        "attach": s.get("attach") is True,
                        "reply_to": reply_to,
                        "base": settings(m)["base"],
                    },
                },
                ensure_ascii=False,
            )
            o = k.load(m.options)
            if o["invite"]["clock"] == mail.guess_clock(m.meeting_time):
                o["invite"]["clock"] = ""  # keeps following the written time of the meeting
                m.options = json.dumps(o, ensure_ascii=False)
            wrong = []
            for one in d.get("emails") if isinstance(d.get("emails"), list) else []:
                p = people.get(one.get("id")) if isinstance(one, dict) else None
                address = mail.clean_email(one.get("email")) if p else None
                if p and address is None:
                    wrong.append(p.name)
                elif p and (address or p.invitation) and address != (p.invitation.email if p.invitation else ""):
                    old = p.invitation
                    if old and old.sent_at:  # another person's mailbox may hold the old link
                        db.session.delete(old)
                        p.invitation = None
                        db.session.flush()
                    invitation(p).email = address
            db.session.commit()
            return payload(m, wrong=wrong)
        if action == "send":
            kind = d.get("kind")
            if kind not in KINDS or not isinstance(d.get("members"), list):
                return k.bad("طلب غير معروف.")
            if not reminders.configured():
                return k.bad("لم يُضبط بريد الإرسال على الخادم بعد. أضف إعدادات SMTP في Vercel ثم انشر النسخة من جديد.")
            if kind != "minutes" and m.status == "closed":
                return k.bad("انتهت جلسة هذا الاجتماع.")
            chosen = [people[i] for i in d["members"][:BATCH] if isinstance(i, int) and i in people]
            chosen = [
                p
                for p in chosen
                if p.invitation and p.invitation.email and (kind in ("invite", "minutes") or p.invitation.sent_at)
            ]
            if kind == "invite":  # pressing twice does not send twice
                chosen = [p for p in chosen if not p.invitation.sent_at]
            if not chosen:
                return payload(m, sent=0, failed=0)
            file = minutes_file(m) if kind == "minutes" else None
            if kind == "minutes" and not file:
                return k.bad("أصدر المحضر واعتمده أولاً ثم أرسله.")
            base = k.base_address()
            m.options = json.dumps({**k.load(m.options), "invite": {**settings(m), "base": base}}, ensure_ascii=False)
            db.session.commit()  # the daily reminder uses the same address in its links
            try:
                sent, failed = deliver(m, kind, chosen, base, file)
            except Exception as e:
                app.logger.exception("Council %s: the mail server refused the connection", m.id)
                db.session.rollback()
                return k.bad(mail.why(e), 502)
            if sent:
                activity.note(
                    "council",
                    m,
                    "emailed",
                    f"{ {'invite': 'دعوة', 'update': 'تحديث', 'remind': 'تذكير', 'minutes': 'المحضر'}[kind] }: {sent}",
                )
                db.session.commit()
            return payload(m, sent=sent, failed=failed)
        return k.bad("طلب غير معروف.")

    def sample(m, kind="invite"):
        return compose(kind, m, "د. اسم العضو", f"{k.base_address()}/i/preview")

    @app.route("/council/<int:meeting_id>/invitation.html")
    @login_required
    def council_invitation_preview(meeting_id):
        body = mail.as_page(sample(k.staff_meeting(meeting_id)))
        return (
            body,
            200,
            {
                "Content-Type": "text/html; charset=utf-8",
                "Cache-Control": "no-store",
                "Content-Security-Policy": "sandbox",
            },
        )

    @app.route("/api/council/<int:meeting_id>/invitations/test", methods=["POST"])
    @login_required
    def council_invitation_test(meeting_id):
        """The same message, to the address of the person who is signed in."""
        m, me = k.staff_meeting(meeting_id), mail.clean_email(session["user"].get("email"))
        if not me:
            return k.bad("لا يوجد بريد مسجل لحسابك.")
        if not reminders.configured():
            return k.bad("لم يُضبط بريد الإرسال على الخادم بعد. أضف إعدادات SMTP في Vercel ثم انشر النسخة من جديد.")
        try:
            with reminders.connect() as server:
                mail.post(server, reminders.sender_address(), m.council_name, sample(m), me)
        except Exception as e:
            app.logger.exception("Council %s: the test message was not sent", m.id)
            return k.bad(mail.why(e), 502)
        return jsonify(ok=True, to=me)

    # ── The member's own page ────────────────────────────────────────────────
    def mine_or_404(token):
        i = CouncilInvitation.query.filter_by(token=token[:40]).first()
        p = db.session.get(CouncilMember, i.member_id) if i else None
        m = db.session.get(CouncilMeeting, p.meeting_id) if p else None
        if not m or m.deleted_at:
            abort(404)
        return i, p, m

    @app.route("/i/<token>", methods=["GET", "POST"])
    def council_invitation(token):
        if token == "preview":
            return "<!doctype html><meta charset=utf-8><p dir=rtl>هذه رسالة تجربة. يعمل الرابط في رسائل الأعضاء.</p>"
        i, p, m = mine_or_404(token)
        if request.method == "POST":
            if request.form.get("enter") and k.can_enter(m):
                # The personal link proves who this is, so it also frees the name from an older device
                p.device_key, p.seen_at = secrets.token_urlsafe(16), datetime.utcnow()
                if m.status == "live":
                    p.attendance = "present"
                k.keep_seat(m, [p.id, p.device_key])
                db.session.commit()
                return redirect(url_for("council_room", token=m.token))
            if request.form.get("reply") in ("yes", "no") and m.status != "closed":
                i.reply, i.replied_at = request.form["reply"], datetime.utcnow()
                i.note = k.clean(request.form.get("note"), 500) if i.reply == "no" else None
                if i.reply == "no" and not p.attendance:
                    p.attendance = "excused"  # printed as such in the minutes
                elif i.reply == "yes" and p.attendance == "excused":
                    p.attendance = ""
                db.session.commit()
            return redirect(url_for("council_invitation", token=token))
        s, number = settings(m), k.numbers(m)
        topics = (
            [(number[t.id], t.section, t.title) for t in m.topics if t.id in number and not t.skipped]
            if s["agenda"] and m.status != "closed"
            else []
        )
        page = app.make_response(
            render_template(
                "council_invitation.html",
                i=i,
                p=p,
                m=m,
                title=title(m),
                place=s["place"],
                time=time_text(m),
                topics=topics,
                enter=k.can_enter(m),
                day=f"{minutes.DAYS[m.meeting_date.weekday()]} {minutes.day_text(m.meeting_date)}",
                clock=clock_of(m),
                picked=request.args.get("r"),
            )
        )
        page.headers.update({"X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        return page

    @app.route("/i/<token>/council.ics")
    def council_calendar(token):
        if token == "preview":
            return council_invitation(token)
        i, p, m = mine_or_404(token)
        if not clock_of(m):
            abort(404)
        s = settings(m)
        text = mail.calendar_file(
            {
                "uid": f"council-{m.id}-{m.created_at:%Y%m%d%H%M%S}@horus-council",
                "day": m.meeting_date,
                "clock": clock_of(m),
                "minutes": s["minutes"],
                "title": f"{title(m)} - {m.council_name}",
                "place": s["place"],
                "link": f"{k.base_address()}/i/{i.token}",
            }
        )
        return (
            text,
            200,
            {
                "Content-Type": "text/calendar; charset=utf-8",
                "Content-Disposition": "attachment; filename=council.ics",
                "Cache-Control": "no-store",
            },
        )

    # ── Once a day, from /api/reminders: tomorrow's meetings ─────────────────
    def remind_tomorrow():
        out = {}
        for m in CouncilMeeting.query.filter_by(
            deleted_at=None, status="draft", meeting_date=date.today() + timedelta(days=1)
        ):
            s = settings(m)
            if not s["remind"] or not s["base"]:
                continue
            people = [
                p
                for p in m.members
                if p.invitation
                and p.invitation.sent_at
                and p.invitation.email
                and not p.invitation.reminded_at
                and p.invitation.reply != "no"
            ]
            if people:
                try:
                    out[m.id] = "sent {}, failed {}".format(*deliver(m, "remind", people, s["base"]))
                except Exception:
                    app.logger.exception("Council %s: reminders were not sent", m.id)
                    db.session.rollback()
                    out[m.id] = "error"
        return out

    app.extensions["remind_councils"] = remind_tomorrow
