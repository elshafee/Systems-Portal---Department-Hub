"""
services/council_mail.py
The e-mails of a council meeting: invitation, change of date, reminder and the approved minutes,
with a calendar file. Sent from the same account as the reminders (SMTP_* on the server).
"""
import html
import re
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

_EMAIL = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
_HOURS = ("الواحدة", "الثانية", "الثالثة", "الرابعة", "الخامسة", "السادسة", "السابعة", "الثامنة", "التاسعة", "العاشرة", "الحادية", "الثانية عشر")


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
    if hour < 12 and (re.search(r"مساء|عصر|ظهر", text) or (hour <= 6 and "صباح" not in text)) and not (hour == 11 and "ظهر" in text):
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
        stamp = lambda t: t.replace(tzinfo=cairo).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        stamp(start)
    except Exception:                                # no time-zone data here: the reader's own clock is used
        stamp = lambda t: t.strftime("%Y%m%dT%H%M%S")
    now = datetime.now(timezone.utc)
    safe = lambda t: one_line(t).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Horus University//Council//AR", "METHOD:PUBLISH", "BEGIN:VEVENT",
             f"UID:{x['uid']}", f"SEQUENCE:{int(now.timestamp()) // 60 - 29_000_000}", f"DTSTAMP:{now:%Y%m%dT%H%M%SZ}",
             f"DTSTART:{stamp(start)}", f"DTEND:{stamp(end)}", f"SUMMARY:{safe(x['title'])}", f"LOCATION:{safe(x['place'])}",
             f"DESCRIPTION:{safe(x['link'])}", "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Council", "TRIGGER:-PT1H", "END:VALARM",
             "END:VEVENT", "END:VCALENDAR"]
    out = []
    for line in lines:                               # lines are at most 75 bytes, never cut inside a letter
        part = ""
        for ch in line:
            if len((part + ch).encode()) > 73:
                out.append(part)
                part = " "
            part += ch
        out.append(part)
    return "\r\n".join(out) + "\r\n"


SUBJECTS = {"invite": "دعوة لحضور", "update": "تحديث موعد", "remind": "تذكير بحضور", "minutes": "محضر"}


def build(kind, x):
    """x: name, title, council, day_text, time, place, text, topics [(n, section, title)], link, reply, address, reply_to, ics, calendar, file."""
    m, e = EmailMessage(), html.escape
    m["Subject"] = one_line(f"{SUBJECTS[kind]} {x['title']}")
    if x.get("reply_to"):
        m["Reply-To"] = x["reply_to"]
    intro = {"invite": f"تتشرف إدارة {x['council']} بدعوة سيادتكم لحضور الاجتماع التالي:",
             "update": "نحيط سيادتكم علماً بآخر بيانات الاجتماع، وهي تحل محل ما أُرسل من قبل:",
             "remind": "نذكّر سيادتكم بموعد الاجتماع التالي:",
             "minutes": "مرفق مع هذه الرسالة المحضر المعتمد للاجتماع التالي:"}[kind]
    facts = [("الاجتماع", x["title"]), ("التاريخ", x["day_text"]), ("الساعة", x["time"]), ("المكان", x["place"])]
    facts = [(k, one_line(v)) for k, v in facts if one_line(v)]
    asks = kind != "minutes"
    ask = "" if not asks else "سبق أن أكدتم الحضور. يمكنكم تعديل الرد من الرابط." if x.get("reply") == "yes" else "نرجو تأكيد الحضور أو الاعتذار من الرابط التالي."
    private = "هذا الرابط خاص بكم، ويُدخلكم الجلسة باسمكم للمتابعة والتصويت. نرجو عدم إعادة إرساله."
    topics = x.get("topics") or []
    plain = [f"السيد/ة {x['name']}", "تحية طيبة وبعد،", intro, *[f"{k}: {v}" for k, v in facts]]
    if x.get("text"):
        plain += ["", x["text"]]
    if topics:
        plain += ["", "جدول الأعمال:", *[f"({n}) {one_line(t)}" for n, _s, t in topics]]
    if asks:
        plain += ["", ask, x["link"], private]
        if x.get("calendar"):
            plain += ["", "إضافة الموعد إلى التقويم:", x["calendar"]]
    m.set_content("\n".join(plain + ["", "وتفضلوا بقبول فائق الاحترام والتقدير،"]))

    look = x["design"]
    cell = f"border:1px solid #{look['accent']};padding:9px 12px;text-align:right;vertical-align:top"
    rows = "".join(f'<tr><td style="{cell};background:#{look["soft"]};font-weight:bold;white-space:nowrap">{k}</td><td style="{cell}">{e(v)}</td></tr>' for k, v in facts)
    agenda, section = "", None
    for n, s, t in topics:
        if s != section:
            section = s
            if s:
                agenda += f'<tr><td colspan="2" style="{cell};background:#{look["bar"]};color:#{look["bar_text"]};font-weight:bold;text-align:center">{e(one_line(s))}</td></tr>'
        agenda += f'<tr><td style="{cell};text-align:center;white-space:nowrap">({n})</td><td style="{cell}">{e(one_line(t))}</td></tr>'
    button = lambda answer, text, look: (f'<a href="{e(x["link"])}?r={answer}" style="display:inline-block;padding:11px 26px;margin:0 0 8px 8px;'
                                         f'text-decoration:none;font-weight:bold;border:2px solid #0f2744;{look}">{text}</a>')
    body = (f'<div dir="rtl" lang="ar" style="font-family:\'Times New Roman\',Times,serif;font-size:17px;line-height:1.7;color:#0f2744;max-width:640px;margin:0 auto;text-align:right">'
            f'<div style="border-top:5px solid #{look["bar"]};border-bottom:1px solid #{look["accent"]};padding:12px 0;font-size:20px;font-weight:bold">{e(one_line(x["council"]))}</div>'
            f'<p>السيد/ة {e(x["name"])}<br>تحية طيبة وبعد،</p><p>{e(intro)}</p><table dir="rtl" cellspacing="0" style="border-collapse:collapse;width:100%;font-size:17px">{rows}</table>')
    if x.get("text"):
        body += f'<p>{e(x["text"]).replace(chr(10), "<br>")}</p>'
    if asks:
        body += (f'<p>{ask}</p><p>{button("yes", "سأحضر", "background:#0f2744;color:#ffffff")}{button("no", "أعتذر", "background:#ffffff;color:#0f2744")}</p>'
                 f'<p style="font-size:14px;color:#475569">{private}</p>')
        if x.get("calendar"):
            body += f'<p><a href="{e(x["calendar"])}" style="color:#0f2744">إضافة الموعد إلى التقويم</a></p>'
    if agenda:
        body += f'<p style="font-weight:bold;margin-bottom:6px">جدول الأعمال</p><table dir="rtl" cellspacing="0" style="border-collapse:collapse;width:100%;font-size:16px">{agenda}</table>'
    body += '<p>وتفضلوا بقبول فائق الاحترام والتقدير،</p></div>'
    m.add_alternative(
        f'<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1.0">'
        f'<title>{e(m["Subject"])}</title></head>'
        f'<body style="margin:0;padding:16px;background:#ffffff">{body}</body></html>',
        subtype="html",
    )
    if x.get("ics"):
        m.add_attachment(x["ics"].encode(), maintype="text", subtype="calendar", filename="council.ics", params={"charset": "UTF-8"})
    if x.get("file"):
        name, data = x["file"]
        m.add_attachment(data, maintype="application", subtype="vnd.openxmlformats-officedocument.wordprocessingml.document", filename=name)
    return m


def why(error):
    """What went wrong, in the user's words."""
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return "رفض خادم البريد اسم المستخدم أو كلمة المرور. راجع SMTP_USER وSMTP_PASSWORD."
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return "رفض خادم البريد هذا العنوان."
    if isinstance(error, (OSError, smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)) and not isinstance(error, smtplib.SMTPResponseException):
        return "تعذر الاتصال بخادم البريد. حاول مرة أخرى."
    if isinstance(error, smtplib.SMTPResponseException):
        raw = error.smtp_error.decode("utf-8", "replace") if isinstance(error.smtp_error, bytes) else str(error.smtp_error)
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
