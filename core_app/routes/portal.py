"""The dashboard, changing department, and what every template needs to know."""

from datetime import datetime, timedelta

from access import (
    get_user_allowed_offices,
    is_current_user_admin,
    is_current_user_super_admin,
    login_required,
    user_can_access_office,
)
from config import GATEWAY_URL, SUPPORT_EMAIL
from flask import flash, redirect, render_template, request, session, url_for
from models import Document, db
from security import is_safe_redirect


def same_page_elsewhere(address):
    """The page to show after changing department: the same service, but never one department's own item."""
    from urllib.parse import urlparse

    path = urlparse(address).path if address and is_safe_redirect(address) else ""
    part = path.strip("/").split("/")[0]
    if path == "/":
        return url_for("index", pdf=1) if "pdf=1" in (urlparse(address).query or "") else path
    same = {
        "portal": "portal",
        "hub": "portal",
        "documents": "documents",
        "edit": "documents",
        "cover_letter": "documents",
        "tracking": "tracking",
        "incoming": "incoming",
        "council": "council_list",
        "stamp": "stamp",
        "ai": "ai_step1",
        "templates": "letter_templates",
        "history": "history",
        "trash": "trash",
        "reminders": "reminders_page",
        "contacts": "contacts",
        "settings": "settings_page",
        "users": "users",
        "devices": "devices",
    }
    return url_for(same.get(part, "portal"))


def register(app):
    @app.context_processor
    def inject_globals():
        is_admin = is_current_user_admin()
        is_super = is_current_user_super_admin()
        from offices import OFFICE_CONFIGS, get_current_office, set_current_office

        user_email = session.get("user", {}).get("email", "")
        if user_email:
            allowed_offices_list = get_user_allowed_offices(user_email)
        else:
            allowed_offices_list = list(OFFICE_CONFIGS.keys())

        # Enforce active office strictly within user's allowed offices
        curr_office = get_current_office()
        if allowed_offices_list and curr_office["code"] not in allowed_offices_list:
            set_current_office(allowed_offices_list[0])
            curr_office = get_current_office()

        # Filtered office configs mapping for this user
        user_offices_dict = {code: conf for code, conf in OFFICE_CONFIGS.items() if code in allowed_offices_list}

        from services.onedrive import get_word_online_url

        return dict(
            SUPPORT_EMAIL=SUPPORT_EMAIL,
            is_admin=is_admin,
            is_super_admin=is_super,
            get_word_online_url=get_word_online_url,
            GATEWAY_URL=GATEWAY_URL,
            SYSTEM_OFFICE_CODE=curr_office["code"],
            SYSTEM_ORG_NAME=curr_office["org_name"],
            SYSTEM_PREVIEW_BG=curr_office["preview_bg"],
            SYSTEM_PREVIEW_FOOTER=curr_office["preview_footer"],
            SYSTEM_PREVIEW_PT=curr_office["preview_pt"],
            SYSTEM_PREVIEW_PB=curr_office.get("preview_pb", "8%"),
            CURRENT_OFFICE=curr_office,
            ALL_OFFICES=OFFICE_CONFIGS,
            USER_ALLOWED_OFFICES=allowed_offices_list,
            USER_OFFICES=user_offices_dict,
        )

    @app.route("/switch_office/<office_code>")
    @login_required
    def switch_office(office_code):
        office_code = office_code.upper()
        if office_code == "HUEED":
            office_code = "CSED"
        if not user_can_access_office(office_code):
            flash(f"ليس لديك صلاحية للدخول إلى قسم {office_code} (Permission Denied).", "danger")
            return redirect(url_for("portal"))

        from offices import set_current_office

        set_current_office(office_code)
        next_url = request.args.get("next")
        if is_safe_redirect(next_url):
            return redirect(next_url)
        return redirect(same_page_elsewhere(request.referrer))

    @app.route("/portal")
    @app.route("/hub")
    @login_required
    def portal():
        """Systems Portal / Home Page for selecting and managing departments."""
        from offices import OFFICE_CONFIGS, get_current_office, set_current_office

        allowed = get_user_allowed_offices()
        if allowed and get_current_office()["code"] not in allowed:
            set_current_office(allowed[0])
        curr_office = get_current_office()

        # One question to the database instead of fifteen
        total = db.func.count(Document.id)
        counts = [
            (("CSED" if code == "HUEED" else code), bool(sent), status, n)
            for code, sent, status, n in db.session.query(
                Document.office_code, Document.is_sent, Document.response_status, total
            ).group_by(Document.office_code, Document.is_sent, Document.response_status)
        ]

        def count(code=None, sent=False, status=None):
            return sum(
                n
                for c, s, r, n in counts
                if (code is None or c == code) and (s or not sent) and (status is None or r == status)
            )

        office_stats = {
            code: {
                "total_docs": count(code),
                "total_sent": count(code, sent=True),
                "awaiting": count(code, sent=True, status="awaiting_response"),
                "received": count(code, status="received"),
            }
            for code in OFFICE_CONFIGS
        }
        global_total = count()
        global_awaiting = count(sent=True, status="awaiting_response")
        global_received = count(status="received")

        # What needs attention in this department: open incoming letters, and the running or next meeting
        from models import CouncilMeeting, IncomingLetter

        today = (datetime.utcnow() + timedelta(hours=2)).date()
        waiting = {
            "incoming": IncomingLetter.query.filter(
                IncomingLetter.office_code == curr_office["code"],
                IncomingLetter.deleted_at.is_(None),
                IncomingLetter.status != "done",
            ).count()
        }
        meetings = (
            CouncilMeeting.query.filter(
                CouncilMeeting.office_code == curr_office["code"],
                CouncilMeeting.deleted_at.is_(None),
                db.or_(
                    CouncilMeeting.status == "live",
                    db.and_(CouncilMeeting.status == "draft", CouncilMeeting.meeting_date >= today),
                ),
            )
            .order_by(CouncilMeeting.meeting_date)
            .limit(20)
            .all()
        )
        meeting = next((x for x in meetings if x.status == "live"), meetings[0] if meetings else None)

        return render_template(
            "portal.html",
            waiting=waiting,
            meeting=meeting,
            office_stats=office_stats,
            global_total=global_total,
            global_awaiting=global_awaiting,
            global_received=global_received,
            CURRENT_OFFICE=curr_office,
            ALL_OFFICES=OFFICE_CONFIGS,
        )
