"""
services/reminders.py
The daily e-mail about late replies. Needs an e-mail account to send from, set on the server as
SMTP_HOST, SMTP_PORT (587 or 465), SMTP_USER, SMTP_PASSWORD and, if different from the user, SMTP_FROM.
"""

import html
import os
import re
import smtplib
import ssl
from datetime import date, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from urllib.parse import urlsplit

from models import Document, IncomingLetter

SOON_DAYS = 2
_ADDRESS = re.compile(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+")


def parse_addresses(text):
    seen = []
    for a in _ADDRESS.findall(text or ""):
        if a.lower() not in seen:
            seen.append(a.lower())
    return seen[:20]


def configured():
    return bool(os.environ.get("SMTP_HOST") and (os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER")))


def due_items(office_code):
    """Letters waiting for a reply and received letters waiting for an action, the latest first."""
    codes = ["CSED", "HUEED"] if office_code == "CSED" else [office_code]
    limit = date.today() + timedelta(days=SOON_DAYS)
    items = []
    for d in Document.query.filter(
        Document.office_code.in_(codes),
        Document.requires_response.is_(True),
        Document.response_status == "awaiting_response",
        Document.response_deadline.isnot(None),
        Document.response_deadline <= limit,
    ):
        items.append(
            {
                "kind": "out",
                "id": d.id,
                "code": d.full_code,
                "subject": d.subject or d.file_title or "",
                "party": d.recipient or "",
                "due": d.response_deadline,
            }
        )
    for i in IncomingLetter.query.filter(
        IncomingLetter.office_code.in_(codes),
        IncomingLetter.deleted_at.is_(None),
        IncomingLetter.status != "done",
        IncomingLetter.due_date.isnot(None),
        IncomingLetter.due_date <= limit,
    ):
        items.append(
            {"kind": "in", "id": i.id, "code": i.full_code, "subject": i.subject, "party": i.sender, "due": i.due_date}
        )
    for item in items:
        item["late"] = (date.today() - item["due"]).days
    return sorted(items, key=lambda i: i["due"])


def when(item):
    late = item["late"]
    return f"متأخر {late} يوم" if late > 0 else "اليوم" if late == 0 else f"متبقٍ {-late} يوم"


def message(office_name, items, link=""):
    m = EmailMessage()
    late = sum(i["late"] > 0 for i in items)
    m["Subject"] = f"تذكير المراسلات - {office_name}: {late} متأخر، {len(items) - late} قريب الموعد"
    e = html.escape
    names = {"out": "صادر بانتظار رد", "in": "وارد بانتظار إجراء"}
    m.set_content(
        "\n".join(f"{names[i['kind']]} | {i['code']} | {i['subject']} | {i['party']} | {when(i)}" for i in items)
        + f"\n\n{link}"
    )
    cell = 'style="border:1px solid #cbd5e1;padding:7px 9px;text-align:right"'
    rows = "".join(
        f"<tr><td {cell}>{names[i['kind']]}</td><td {cell} dir='ltr'>{e(i['code'])}</td><td {cell}>{e(i['subject'])}</td>"
        f"<td {cell}>{e(i['party'])}</td><td {cell}><b style='color:{'#c0392b' if i['late'] > 0 else '#9a6c00'}'>{when(i)}</b></td></tr>"
        for i in items
    )
    head = "".join(f"<th {cell}>{t}</th>" for t in ("النوع", "الرقم", "الموضوع", "الجهة", "الموعد"))
    m.add_alternative(
        f'<div dir="rtl" style="font:15px \'Times New Roman\',serif;color:#0f2744"><h2>{e(office_name)}</h2>'
        f'<table style="border-collapse:collapse"><tr style="background:#f1f5f9">{head}</tr>{rows}</table>'
        + (f'<p><a href="{e(link)}">فتح صفحة المتابعة</a></p>' if link else "")
        + "</div>",
        subtype="html",
    )
    return m


def sender_address():
    return os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER")


def own_name():
    """The public name this system gives the mail server. Without it the server records the internal name of
    the Vercel machine, which spam filters may count against the message."""
    address = os.environ.get("PUBLIC_BASE_URL") or os.environ.get("VERCEL_PROJECT_PRODUCTION_URL") or ""
    return urlsplit(address if "//" in address else f"//{address}").hostname or None


def connect():
    """A signed-in connection to the mail server; use it with `with`."""
    host, port = os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT") or 587)
    user, password = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASSWORD")
    context = ssl.create_default_context()
    server = (
        smtplib.SMTP_SSL(host, port, local_hostname=own_name(), timeout=20, context=context)
        if port == 465
        else smtplib.SMTP(host, port, local_hostname=own_name(), timeout=20)
    )
    try:
        if port != 465:
            server.ehlo()
            if server.has_extn("starttls"):
                server.starttls(context=context)
                server.ehlo()
            elif password:
                raise RuntimeError("The mail server offers no encryption; the password was not sent.")
        if user and password:
            server.login(user, password)
    except Exception:
        server.close()
        raise
    return server


def send(m, recipients):
    m["From"] = sender_address()
    m["To"] = m["From"]
    m["Date"] = formatdate(localtime=True)  # mail servers may refuse a message without these two
    m["Message-ID"] = make_msgid(domain=sender_address().rpartition("@")[2] or None)
    with connect() as server:
        server.send_message(m, to_addrs=recipients)
