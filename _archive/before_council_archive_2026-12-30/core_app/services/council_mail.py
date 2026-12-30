"""
services/council_mail.py
The e-mails of a council meeting: invitation, change of date, reminder and the approved minutes,
with a calendar file. Sent from the same account as the reminders (SMTP_* on the server).
"""

import base64
import html
import os
import re
import smtplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

_EMAIL = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
_HOURS = (
    "الواحدة",
    "الثانية",
    "الثالثة",
    "الرابعة",
    "الخامسة",
    "السادسة",
    "السابعة",
    "الثامنة",
    "التاسعة",
    "العاشرة",
    "الحادية",
    "الثانية عشر",
)


def clean_email(value):
    """The address in lower case, '' for an empty box, None when it is not an address."""
    value = str(value or "").strip()
    return "" if not value else value.lower() if len(value) <= 200 and _EMAIL.fullmatch(value) else None


def clean_clock(value):
    return value if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(value or "")) else ""


def guess_clock(text):
    """'العاشرة والنصف صباحاً' → '10:30'. '' when the text is not understood."""
    text = str(text or "")
    found = re.search(r"\b(\d{1,2})(?:[:.](\d{2}))?\b", text)
    if found:
        hour, minute = int(found[1]), int(found[2] or 0)
    else:
        hour = 12 if "الثانية عشر" in text else next((i + 1 for i, w in enumerate(_HOURS[:11]) if w in text), 0)
        minute = 30 if "نصف" in text else 15 if "ربع" in text else 20 if "ثلث" in text else 0
        if hour and "إلا" in text and minute in (15, 20):
            hour, minute = hour - 1 or 12, 60 - minute
    if not 1 <= hour <= 23 or minute > 59:
        return ""
    if (
        hour < 12
        and (re.search(r"مساء|عصر|ظهر", text) or (hour <= 6 and "صباح" not in text))
        and not (hour == 11 and "ظهر" in text)
    ):
        hour += 12
    return f"{hour:02d}:{minute:02d}"


def one_line(text):
    return " ".join(str(text or "").split())


def calendar_file(x):
    """An .ics event. x: uid, day, clock, minutes, title, place, link."""
    start = datetime.combine(x["day"], datetime.strptime(x["clock"], "%H:%M").time())
    end = start + timedelta(minutes=x["minutes"])
    try:
        from zoneinfo import ZoneInfo

        cairo = ZoneInfo("Africa/Cairo")

        def stamp(t):
            return t.replace(tzinfo=cairo).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")

        stamp(start)
    except Exception:  # no time-zone data here: the reader's own clock is used

        def stamp(t):
            return t.strftime("%Y%m%dT%H%M%S")

    now = datetime.now(UTC)

    def safe(t):
        return one_line(t).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Horus University//Council//AR",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{x['uid']}",
        f"SEQUENCE:{int(now.timestamp()) // 60 - 29_000_000}",
        f"DTSTAMP:{now:%Y%m%dT%H%M%SZ}",
        f"DTSTART:{stamp(start)}",
        f"DTEND:{stamp(end)}",
        f"SUMMARY:{safe(x['title'])}",
        f"LOCATION:{safe(x['place'])}",
        f"DESCRIPTION:{safe(x['link'])}",
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        "DESCRIPTION:Council",
        "TRIGGER:-PT1H",
        "END:VALARM",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    out = []
    for line in lines:  # lines are at most 75 bytes, never cut inside a letter
        part = ""
        for ch in line:
            if len((part + ch).encode()) > 73:
                out.append(part)
                part = " "
            part += ch
        out.append(part)
    return "\r\n".join(out) + "\r\n"


SUBJECTS = {"invite": "دعوة لحضور", "update": "تحديث موعد", "remind": "تذكير بحضور", "minutes": "محضر"}


LOGOS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "assets", "email")
_TITLED = re.compile(
    r"(?:أ\s*\.|د\s*\.|م\s*\.|أ\.?\s*د\b|الأستاذ|الاستاذ|الدكتور|المهندس|(?:assoc|asst|assist|prof|dr|eng)\b)", re.I
)


_MONTHS = (
    "يناير",
    "فبراير",
    "مارس",
    "أبريل",
    "مايو",
    "يونيو",
    "يوليو",
    "أغسطس",
    "سبتمبر",
    "أكتوبر",
    "نوفمبر",
    "ديسمبر",
)
_DAYS = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
_ICONS = {"التاريخ": "calendar", "الساعة": "clock", "المكان": "pin"}


def greeting(name):
    """A name that already carries a title is addressed by it; the others get the general form."""
    name = one_line(name)
    return f"سعادة {name}" if _TITLED.match(name) else f"السيد/ة {name}"


def clock_words(text):
    """'10:30' → '10:30 صباحاً'. A time written in words stays as written."""
    text = one_line(text)
    clock = guess_clock(text) if re.fullmatch(r"\d{1,2}[:.]\d{2}", text) else ""
    if not clock:
        return text
    hour, minute = int(clock[:2]), clock[3:]
    return f"{(hour - 1) % 12 + 1}:{minute} {'صباحاً' if hour < 12 else 'ظهراً' if hour == 12 else 'مساءً'}"


def build(kind, x):
    """x: name, title, council, day, day_text, time, place, text, topics [(n, section, title)], link, reply, address, reply_to, ics, calendar, file.
    Laid out with tables and inline styles only, because Outlook ignores most of the rest."""
    m, e = EmailMessage(), html.escape
    heading, council = one_line(f"{SUBJECTS[kind]} {x['title']}"), one_line(x["council"])
    m["Subject"] = f"{heading} - {council}"
    if x.get("reply_to"):
        m["Reply-To"] = x["reply_to"]
    intro = {
        "invite": f"يسعدنا دعوة سيادتكم لحضور {one_line(x['title'])}، وذلك وفقاً للبيانات التالية:",
        "update": "نحيط سيادتكم علماً بآخر بيانات الاجتماع، وهي تحل محل ما أُرسل من قبل:",
        "remind": f"نود تذكير سيادتكم بموعد {one_line(x['title'])}، وذلك وفقاً للبيانات التالية:",
        "minutes": f"مرفق مع هذه الرسالة المحضر المعتمد الخاص بـ{one_line(x['title'])}:",
    }[kind]
    facts = [("التاريخ", x["day_text"]), ("الساعة", clock_words(x["time"])), ("المكان", x["place"])]
    facts = [(k, one_line(v)) for k, v in facts if one_line(v)]
    asks = kind != "minutes"
    ask = (
        ""
        if not asks
        else "سبق أن أكدتم الحضور، ويمكنكم تعديل الرد في أي وقت."
        if x.get("reply") == "yes"
        else "نرجو من سيادتكم التكرم بتأكيد الحضور أو الاعتذار:"
    )
    private = (
        "الرابط الوارد في هذه الرسالة شخصي، ويُستخدم للرد على الدعوة ودخول الجلسة والتصويت باسمكم، لذا نرجو عدم مشاركته."
    )
    contact = "للاستفسار، يمكنكم الرد على هذه الرسالة مباشرة." if x.get("reply_to") else ""
    closing, topics = "وتفضلوا بقبول فائق الاحترام والتقدير،", x.get("topics") or []
    plain = [greeting(x["name"]), "تحية طيبة وبعد،", "", intro, *[f"{k}: {v}" for k, v in facts]]
    if x.get("text"):
        plain += ["", x["text"]]
    if topics:
        plain += ["", "جدول الأعمال:", *[f"({n}) {one_line(t)}" for n, _s, t in topics]]
    if asks:
        plain += ["", ask, x["link"]]
        if x.get("calendar"):
            plain += ["", "إضافة الموعد إلى التقويم:", x["calendar"]]
    plain += ["", closing, council]
    if asks or contact:
        plain += ["", *[t for t in (private if asks else "", contact) if t]]
    plain += ["", "Developed by ESSIC - Electronic Services & Scientific Innovation Center"]
    m.set_content("\n".join(plain))

    look = x["design"]
    bar, bar_text, accent, soft = (f"#{look[k]}" for k in ("bar", "bar_text", "accent", "soft"))
    pictures = {}  # carried inside the message, so nothing is loaded from the internet

    def picture(name, width, style="", alt=""):
        """An <img> of this department's picture, or '' when the file is missing: the message still goes out."""
        if name not in pictures:
            try:
                with open(os.path.join(LOGOS, f"{look['code']}{'' if name == 'logos' else '_' + name}.png"), "rb") as f:
                    pictures[name] = f.read()
            except OSError:
                return ""
        return f'<img src="cid:{name}" width="{width}" alt="{e(alt)}" style="display:block;border:0;{style}">'

    wide = "width:100%;height:auto"
    font = "font-family:'Times New Roman',Times,serif"
    table = 'role="presentation" dir="rtl" cellspacing="0" cellpadding="0" border="0" width="100%"'

    def row(inside, style):
        return f'<tr><td dir="rtl" align="right" style="{font};font-size:17px;line-height:1.7;color:#1f2937;text-align:right;{style}">{inside}</td></tr>'

    line = "border-bottom:1px solid #dfe3e8"
    cell = f"{font};font-size:17px;line-height:1.5;padding:11px 16px;text-align:right;vertical-align:top"
    rows = "".join(
        f'<tr><td width="44" style="padding:7px 0 7px 12px;vertical-align:middle">{picture(_ICONS[k], 44, "width:44px;height:44px")}</td>'
        f'<td dir="rtl" align="right" style="{font};padding:7px 0;text-align:right;vertical-align:middle;color:#1f2937">'
        f'<div style="font-size:14px;line-height:1.3;color:#4b5563">{k}</div><div style="font-size:18px;line-height:1.4;font-weight:bold">{e(v)}</div></td></tr>'
        for k, v in facts
    )
    day = x["day"]
    leaf = (
        f'<table {table} style="border:1px solid {bar};border-collapse:collapse"><tr><td align="center" bgcolor="{bar}" '
        f'style="{font};background:{bar};color:{bar_text};padding:6px 4px;font-size:17px;line-height:1.3;font-weight:bold;text-align:center">{_MONTHS[day.month - 1]}</td></tr>'
        f'<tr><td align="center" bgcolor="#ffffff" style="{font};background:#ffffff;color:#1f2937;padding:8px 4px 10px;text-align:center">'
        f'<div style="font-size:46px;line-height:1.05;font-weight:bold">{day.day}</div><div style="font-size:15px;line-height:1.4">{_DAYS[day.weekday()]} {day.year}</div></td></tr></table>'
    )
    details = (
        f'<table {table} bgcolor="#f8f9fb" style="background:#f8f9fb;border-right:4px solid {accent}"><tr>'
        f'<td width="124" style="width:124px;padding:16px 16px 16px 0;vertical-align:middle">{leaf}</td>'
        f'<td style="padding:10px 20px;vertical-align:middle"><table {table}>{rows}</table></td></tr></table>'
    )
    agenda, section = "", None
    for n, s, t in topics:
        if s != section:
            section = s
            if s:
                agenda += f'<tr><td colspan="2" bgcolor="{soft}" style="{cell};{line};background:{soft};color:#1f2937;font-weight:bold">{e(one_line(s))}</td></tr>'
        agenda += (
            f'<tr><td width="44" style="{cell};{line};color:{accent};font-weight:bold;white-space:nowrap">({n})</td>'
            f'<td style="{cell};{line};color:#1f2937">{e(one_line(t))}</td></tr>'
        )
    boxed = f'<table {table} style="border:1px solid #dfe3e8;border-top:2px solid {accent};border-collapse:collapse">'

    def button(answer, text, back, ink):
        return (
            f'<td bgcolor="{back}" align="center" style="background:{back};border:1px solid {bar}"><a href="{e(x["link"])}?r={answer}" '
            f'style="{font};display:inline-block;padding:12px 34px;font-size:17px;font-weight:bold;text-decoration:none;color:{ink}">{text}</a></td>'
        )

    head = picture("logos", 576, f"max-width:576px;{wide}", look["name"])
    body = f'<tr><td align="center" style="padding:22px 32px 18px">{head}</td></tr>' if head else ""
    body += (
        f'<tr><td dir="rtl" align="center" bgcolor="{bar}" style="{font};background:{bar};padding:18px 32px 12px;text-align:center;color:{bar_text}">'
        f'<div style="font-size:16px;line-height:1.5">{e(council)}</div><div style="font-size:23px;line-height:1.5;font-weight:bold">{e(heading)}</div></td></tr>'
        f'<tr><td style="padding:0;font-size:0;line-height:0">{picture("top", 638, wide)}</td></tr>'
    )
    body += row(f"<strong>{e(greeting(x['name']))}</strong><br>تحية طيبة وبعد،", "padding:16px 32px 0") + row(
        e(intro), "padding:12px 32px 14px"
    )
    body += row(details, "padding:0 32px")
    if x.get("text"):
        body += row(e(x["text"]).replace(chr(10), "<br>"), "padding:18px 32px 0")
    if agenda:
        body += row("<strong>جدول الأعمال</strong>", "padding:22px 32px 8px") + row(
            f"{boxed}{agenda}</table>", "padding:0 32px"
        )
    if asks:
        body += row(ask, "padding:22px 32px 12px")
        body += row(
            '<table role="presentation" dir="rtl" align="center" cellspacing="0" cellpadding="0" border="0" style="margin:0 auto"><tr>'
            f'{button("yes", "تأكيد الحضور", bar, bar_text)}<td width="12" style="width:12px">&nbsp;</td>{button("no", "اعتذار", "#ffffff", "#1f2937")}</tr></table>',
            "padding:0 32px",
        )
        if x.get("calendar"):
            body += row(
                f'<a href="{e(x["calendar"])}" style="color:#1f2937;text-decoration:underline">إضافة الموعد إلى التقويم</a>',
                "padding:14px 32px 0;font-size:16px;text-align:center",
            )
    body += row(f"{closing}<br><strong>{e(council)}</strong>", "padding:24px 32px 26px")
    notes = "<br>".join(t for t in (private if asks else "", contact) if t)
    if notes:
        body += row(
            notes, "padding:14px 32px 12px;border-top:1px solid #dfe3e8;font-size:14px;line-height:1.6;color:#4b5563"
        )
    body += (
        f'<tr><td style="padding:0;font-size:0;line-height:0">{picture("bottom", 638, wide)}</td></tr>'
        f'<tr><td dir="ltr" align="center" bgcolor="{bar}" style="{font};background:{bar};color:{bar_text};padding:4px 16px 18px;font-size:14px;line-height:1.5;text-align:center">'
        f"{picture('essic', 330, 'width:100%;max-width:330px;height:auto;margin:0 auto', 'Developed by ESSIC') or 'Developed by <strong>ESSIC</strong>'}</td></tr>"
    )
    glance = "، ".join(v for _k, v in facts)  # the line beside the subject in the list of messages
    m.add_alternative(
        f'<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1.0">'
        f"<title>{e(m['Subject'])}</title></head>"
        f'<body style="margin:0;padding:0;background:#eef0f3"><div style="display:none;max-height:0;overflow:hidden;font-size:1px;line-height:1px;color:#eef0f3">{e(glance)}</div>'
        f'<table {table} bgcolor="#eef0f3" style="background:#eef0f3"><tr><td align="center" style="padding:24px 10px">'
        f'<table role="presentation" dir="rtl" lang="ar" cellspacing="0" cellpadding="0" border="0" width="640" bgcolor="#ffffff" '
        f'style="width:100%;max-width:640px;background:#ffffff;border:1px solid #dfe3e8">{body}</table></td></tr></table></body></html>',
        subtype="html",
    )
    for name, data in pictures.items():
        m.get_payload()[1].add_related(
            data, maintype="image", subtype="png", cid=f"<{name}>", disposition="inline", filename=f"{name}.png"
        )
    if x.get("ics"):
        m.add_attachment(
            x["ics"].encode(), maintype="text", subtype="calendar", filename="council.ics", params={"charset": "UTF-8"}
        )
    if x.get("file"):
        name, data = x["file"]
        m.add_attachment(
            data,
            maintype="application",
            subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename=name,
        )
    return m


def as_page(message):
    """The message as a web page, for the preview."""
    page = message.get_body(("html",)).get_content()
    for part in message.walk():
        if part.get("Content-ID"):
            page = page.replace(
                f'cid:{part["Content-ID"].strip("<>")}"',
                "data:image/png;base64," + base64.b64encode(part.get_content()).decode() + '"',
            )
    return page


def why(error):
    """What went wrong, in the user's words."""
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return "رفض خادم البريد اسم المستخدم أو كلمة المرور. راجع SMTP_USER وSMTP_PASSWORD."
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return "رفض خادم البريد هذا العنوان."
    if isinstance(error, (OSError, smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)) and not isinstance(
        error, smtplib.SMTPResponseException
    ):
        return "تعذر الاتصال بخادم البريد. حاول مرة أخرى."
    if isinstance(error, smtplib.SMTPResponseException):
        raw = (
            error.smtp_error.decode("utf-8", "replace")
            if isinstance(error.smtp_error, bytes)
            else str(error.smtp_error)
        )
        detail = one_line(raw)[:200]
        return f"لم يقبل خادم البريد الرسالة ({type(error).__name__} {error.smtp_code}: {detail})."
    return f"لم يقبل خادم البريد الرسالة ({type(error).__name__})."


def post(server, sender, sender_name, message, to):
    message["From"], message["To"] = formataddr((one_line(sender_name), sender)), to
    if not message.get("Date"):
        message["Date"] = formatdate(localtime=True)
    if not message.get("Message-ID"):
        domain = sender.split("@", 1)[1] if "@" in sender else None
        message["Message-ID"] = make_msgid(domain=domain)
    server.send_message(message, from_addr=sender, to_addrs=[to])
