"""services/excel_register.py — the numbered letters (and the received ones) as an Excel file."""

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

STATUS = {"approved": "معتمد", "pending": "بانتظار الاعتماد", "rejected": "مرفوض"}
KIND = {
    "direct": "خطاب",
    "letter": "خطاب",
    "request": "طلب",
    "reserved": "رقم محجوز",
    "scanned": "مستند ممسوح",
    "council": "محضر مجلس",
}
REPLY = {
    "not_sent": "لم يُرسل",
    "awaiting_response": "بانتظار الرد",
    "no_response_needed": "لا يحتاج رداً",
    "received": "تم الرد",
}
INCOMING = {"new": "جديد", "working": "قيد التنفيذ", "done": "منتهٍ"}


def _sheet(ws, title, columns, rows):
    ws.title = title
    ws.sheet_view.rightToLeft = True
    line = Border(*[Side(style="thin", color="CBD5E1")] * 4)
    for c, (name, width) in enumerate(columns, 1):
        cell = ws.cell(1, c, name)
        cell.font = Font(name="Times New Roman", bold=True, color="FFFFFF", size=12)
        cell.fill = PatternFill("solid", fgColor="0F2744")
        cell.alignment, cell.border = Alignment(horizontal="center", vertical="center"), line
        ws.column_dimensions[get_column_letter(c)].width = width
    for r, row in enumerate(rows, 2):
        for c, value in enumerate(row, 1):
            cell = ws.cell(r, c)
            cell.value = value
            if isinstance(value, str):
                cell.data_type = "s"  # a subject starting with "=" is text, never a formula
            elif value is not None and hasattr(value, "year"):
                cell.number_format = "yyyy-mm-dd"
            cell.font, cell.border = Font(name="Times New Roman", size=12), line
            cell.alignment = Alignment(horizontal="right", vertical="top", wrap_text=True)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{max(1, len(rows) + 1)}"


def _day(value):
    return value.date() if hasattr(value, "date") else value


def build_decisions(rows):
    """rows: (meeting number, academic year, date, committee, topic, decision, state)."""
    wb = Workbook()
    names = ("المجلس", "العام", "التاريخ", "اللجنة", "الموضوع", "القرار", "الحالة")
    columns = list(zip(names, (9, 13, 13, 28, 60, 60, 14), strict=True))
    _sheet(wb.active, "القرارات", columns, rows)
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return out


def build(documents, incoming):
    wb = Workbook()
    _sheet(
        wb.active,
        "الصادر",
        [
            ("م", 6),
            ("الرقم", 26),
            ("التاريخ", 13),
            ("القسم", 10),
            ("النوع", 14),
            ("الموضوع", 45),
            ("الراسل", 30),
            ("المرسل إليه", 30),
            ("الحالة", 16),
            ("تاريخ الإرسال", 14),
            ("الرد", 16),
            ("موعد الرد", 13),
            ("أنشأه", 22),
        ],
        [
            [
                i,
                d.full_code,
                _day(d.created_at),
                d.office_code,
                KIND.get(d.doc_type, "ملف مرفوع"),
                d.subject or d.file_title or "",
                d.sender or "",
                d.recipient or "",
                STATUS.get(d.status, d.status or ""),
                _day(d.sent_date) if d.sent_date else None,
                REPLY.get(d.response_status, ""),
                d.response_deadline,
                d.username or "",
            ]
            for i, d in enumerate(documents, 1)
        ],
    )
    _sheet(
        wb.create_sheet(),
        "الوارد",
        [
            ("م", 6),
            ("رقم الوارد", 26),
            ("تاريخ الاستلام", 14),
            ("القسم", 10),
            ("الجهة المرسلة", 32),
            ("رقم خطابهم", 20),
            ("تاريخ خطابهم", 14),
            ("الموضوع", 45),
            ("المسؤول", 24),
            ("الموعد", 13),
            ("الحالة", 14),
            ("ملاحظات", 35),
        ],
        [
            [
                i,
                x.full_code,
                x.received_date,
                x.office_code,
                x.sender,
                x.sender_ref or "",
                x.letter_date,
                x.subject,
                x.assigned_to or "",
                x.due_date,
                INCOMING.get(x.status, x.status),
                x.notes or "",
            ]
            for i, x in enumerate(incoming, 1)
        ],
    )
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return out
