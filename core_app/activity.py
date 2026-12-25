"""
activity.py
Writes the history of every numbered document by watching the database session, so no route can
forget to record what it did. Incoming letters and councils call note() themselves.
"""

from datetime import datetime

from flask import has_request_context, session
from models import Activity, Document, db
from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect

FIELDS = {
    "full_code": "الرقم",
    "file_title": "عنوان الملف",
    "subject": "الموضوع",
    "recipient": "المرسل إليه",
    "sender": "الراسل",
    "holder_name": "عناية",
    "position": "الصفة",
    "generated_body": "نص الخطاب",
    "render_options": "إعدادات الخطاب",
    "is_internal": "داخلي/خارجي",
    "response_deadline": "موعد الرد",
    "received_by": "المستلم",
    "response_file": "ملف الرد",
    "response_ref": "رقم الرد",
}
_SHORT = {
    "full_code",
    "file_title",
    "subject",
    "recipient",
    "sender",
    "holder_name",
    "position",
    "response_deadline",
    "received_by",
    "response_ref",
}
_TRACKING = {
    "is_sent",
    "sent_date",
    "sent_method",
    "response_status",
    "response_deadline",
    "received_by",
    "response_file",
    "response_ref",
}
_REPLY = {
    "received": "تم استلام الرد",
    "awaiting_response": "بانتظار الرد",
    "no_response_needed": "لا يحتاج رداً",
    "not_sent": "لم يُرسل",
}


def _who():
    user = session.get("user", {}) if has_request_context() else {}
    return {"user_name": user.get("name") or "النظام", "user_email": user.get("email") or ""}


def note(kind, item, action, detail=""):
    """Add a line to the history; saved with the caller's commit."""
    db.session.add(
        Activity(
            at=datetime.utcnow(),
            kind=kind,
            item_id=item.id,
            office_code=item.office_code,
            item_code=getattr(item, "full_code", None) or getattr(item, "council_name", "")[:100],
            action=action,
            detail=detail,
            **_who(),
        )
    )


def _changes(doc):
    state = sa_inspect(doc)
    out = {}
    for attr in state.mapper.column_attrs:
        old, _same, new = state.attrs[attr.key].history
        if old and new and (old[0] or None) != (new[0] or None):
            out[attr.key] = (old[0], new[0])
    return out


def _describe(changes):
    if "status" in changes:
        new = changes["status"][1]
        return {"approved": "approved", "rejected": "rejected"}.get(new, "edited"), ""
    parts = []
    for key, (old, new) in changes.items():
        if key not in FIELDS:
            continue
        parts.append(
            f"{FIELDS[key]}: «{str(old or '—')[:120]}» ← «{str(new or '—')[:120]}»" if key in _SHORT else FIELDS[key]
        )
    if "response_status" in changes:
        parts.insert(0, _REPLY.get(changes["response_status"][1], ""))
    if not parts and not set(changes) & (_TRACKING | {"generated_filename"}):
        return None, ""
    only_tracking = set(changes) <= _TRACKING | {
        "sent_by",
        "sent_notes",
        "requires_response",
        "response_date",
        "response_summary",
        "response_received_by",
        "followup_notes",
    }
    return "tracked" if only_tracking else "edited", "، ".join(p for p in parts if p)


@event.listens_for(db.session, "after_flush")
def _watch(sess, _context):
    rows = []
    for doc in sess.new:
        if isinstance(doc, Document) and not sess.info.get("restoring"):
            rows.append((doc, "created", doc.subject or doc.file_title or ""))
    for doc in sess.dirty:
        if isinstance(doc, Document):
            action, detail = _describe(_changes(doc))
            if action:
                rows.append((doc, action, detail))
    for doc in sess.deleted:
        if isinstance(doc, Document):
            rows.append((doc, "deleted", doc.subject or doc.file_title or ""))
    if rows:
        who = _who()
        sess.connection().execute(
            Activity.__table__.insert(),
            [
                dict(
                    at=datetime.utcnow(),
                    kind="document",
                    item_id=d.id,
                    item_code=d.full_code,
                    office_code=d.office_code,
                    action=a,
                    detail=t,
                    **who,
                )
                for d, a, t in rows
            ],
        )
