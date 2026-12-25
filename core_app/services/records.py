"""What happens around a saved letter: the recycle bin, its QR address and the letter it answers. Callers commit."""

import json
from datetime import date, datetime

import activity
from flask import session
from models import Document, IncomingLetter, TrashItem, VerifyToken, db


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
    db.session.add(
        TrashItem(
            doc_id=doc.id,
            office_code=doc.office_code,
            serial_number=doc.serial_number,
            month=doc.month,
            year=doc.year,
            full_code=doc.full_code,
            title=doc.subject or doc.file_title or doc.filename,
            data=snapshot(doc),
            deleted_by=session.get("user", {}).get("name", ""),
        )
    )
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
