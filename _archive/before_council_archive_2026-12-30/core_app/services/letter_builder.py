"""
services/letter_builder.py
One place that turns letter fields + options into a .docx on the office template.
Used by the final document, the live preview, the edit page and "convert to external",
so they can never drift apart.
"""

import json
import re

from services.signatures import clean_main, clean_signers
from services.word_editor import replace_placeholders

OPENING_SENTENCE = "يسعدنا أن نتقدم إلى سيادتكم بخالص التحية والتقدير وأطيب التمنيات بموفور الصحة والعافية"
OPENING_HTML = f'<p dir="rtl" style="text-align: right;">{OPENING_SENTENCE}</p>'

_OFFICE_CODES = ("ENG.CSED", "ESSIC", "HUEED", "CSED", "AIE")
# Never edited: embedded pictures, and full letter numbers quoted in the text ("0031 ESSIC 05-2026")
_PROTECTED = re.compile(
    r"(data:image/[a-z+.-]+;base64,[A-Za-z0-9+/=\s]+"
    r"|(?:No\.\s*)?\d+\s+(?:ENG\.CSED|ESSIC|HUEED|CSED|AIE)\s+\d{1,2}-(?:\d{1,2}-)?\d{4})",
    re.IGNORECASE,
)


def strip_office_codes(text):
    """Remove office abbreviations from text, never touching pictures or quoted letter numbers."""
    if not text:
        return ""
    parts = _PROTECTED.split(text)  # odd items are the protected pieces
    for i in range(0, len(parts), 2):
        for code in _OFFICE_CODES:
            code = re.escape(code)
            parts[i] = re.sub(rf"\(\s*{code}\s*\)", "", parts[i], flags=re.IGNORECASE)
            parts[i] = re.sub(code, "", parts[i], flags=re.IGNORECASE)
    return "".join(parts).strip()


def has_opening(body):
    return bool(re.search(r"(يسعدنا|يسرنا|يطيب لنا)", re.sub(r"<[^>]+>", "", body or "")[:200]))


def with_opening(body):
    """Body with the standard opening sentence in front (unless it already opens like that)."""
    body = body or ""
    if has_opening(body):
        return body
    if "<" in body:
        return OPENING_HTML + body
    return f"{OPENING_SENTENCE}\n{body}" if body.strip() else OPENING_HTML


def _json_dict(raw):
    try:
        data = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _json_list(raw):
    try:
        data = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return []
    return data if isinstance(data, list) else []


def options_from_form(form, stored=None):
    """Layout choices of a letter. They are saved with it so it can be rebuilt later.
    `stored` supplies what the submitting page does not send (the edit page has no table builder)."""
    stored = stored or {}
    tables = stored.get("tables_data", [])
    if "tables_data" in form or "table_data" in form:
        tables = _json_list(form.get("tables_data") or form.get("table_data"))
        if tables and isinstance(tables[0], list) and tables[0] and not isinstance(tables[0][0], list):
            tables = [tables]
    styles = _json_list(form.get("table_styles")) if "table_styles" in form else stored.get("table_styles", [])
    align = (form.get("table_values_align") or "right").strip().lower()
    options = {
        "remove_header_table": form.get("remove_header_table") == "1",
        "remove_signature": form.get("remove_signature") == "1",
        "table_values_align": align if align in ("left", "right", "auto") else "right",
        "signer_name": (form.get("signer_name") or "").strip(),
        # A report taken from a PDF keeps its wording, office names in brackets included
        "keep_office_codes": form.get("keep_office_codes", "1" if stored.get("keep_office_codes") else "") == "1",
        "tables_data": tables,
        "table_styles": styles,
        # More signatures after the first one, and the address behind the verification QR code
        "signers": clean_signers(_json_list(form.get("signers"))) if "signers" in form else stored.get("signers", []),
        "qr_token": stored.get("qr_token", ""),
    }
    if "qr_token" in form:
        token = form.get("qr_token") or ""
        options["qr_token"] = token if form.get("add_qr") == "1" and re.fullmatch(r"[\w-]{10,40}", token) else ""
    # More positions for the first signer, and where the signature and the QR code were dragged to
    main = clean_main(
        _json_dict(form.get("main_signature")) if "main_signature" in form else stored.get("main_signature")
    )
    if main:
        options["main_signature"] = main
    if stored.get("cover_for"):
        options["cover_for"] = stored["cover_for"]  # the letter this one forwards
    return options


def load_options(doc):
    """Saved options of a document, or None for letters made before they were saved."""
    data = None
    try:
        data = json.loads(doc.render_options) if doc.render_options else None
    except (ValueError, TypeError):
        pass
    return data if isinstance(data, dict) else None


def verify_address(token):
    """Public address that confirms a letter, or None when the letter has no QR code."""
    if not token:
        return None
    import os

    from flask import has_request_context, request

    base = os.environ.get("PUBLIC_BASE_URL", "").strip() or (request.host_url if has_request_context() else "")
    return f"{base.rstrip('/')}/v/{token}" if base else None


def build_letter(
    template_path, output_path, code, office_cfg, fields, options, image_paths=None, image_sizes=None, mark=False
):
    """fields: recipient, subject, holder_name, position, sender, full_body, is_internal, manager_is_sender.
    `mark` names the signatures in the file, for the page preview where they can be dragged."""
    from services.ai_generator import normalize_recipient

    f = {
        k: strip_office_codes(fields.get(k) or "")
        for k in ("recipient", "subject", "holder_name", "position", "sender", "full_body")
    }
    if options.get("keep_office_codes"):
        f.update({k: (fields.get(k) or "").strip() for k in ("subject", "full_body")})
    align = options.get("table_values_align", "right")
    pre, post = ("‫", "‬") if align == "right" else ("", "")

    def wrap(t):
        return f"{pre}{t}{post}"

    sender_top = f["sender"] or strip_office_codes(office_cfg.get("manager_title", ""))
    employee_signs = bool(fields.get("is_internal")) and not fields.get("manager_is_sender")
    employee_signature = None
    if employee_signs:
        employee_signature = {"title": f["sender"], "name": (options.get("signer_name") or "").strip()}

    replace_placeholders(
        template_path,
        output_path,
        {
            "{{CODE_NUMBER}}": code,
            "{{SEND_TO}}": wrap(normalize_recipient(f["recipient"])) if f["recipient"] else "",
            "{{SUBJECT}}": wrap(f["subject"]),
            "{{STACK_HOLDER}}": wrap(f["holder_name"]),
            "{{POSITION}}": wrap(f["position"]),
            "{{BODY_TEXT}}": wrap(f["full_body"]),
            "{{SENDER}}": "",  # the employee's signature goes in the signature table
            "{{SENDER_TOP}}": wrap(sender_top),
            "{{ESSIC}}": "",
            "{{HUEED}}": "",
            "{{CSED}}": "",
            "{{AIE}}": "",
        },
        tables_data=options.get("tables_data") or [],
        table_styles=options.get("table_styles") or [],
        image_paths=image_paths,
        image_sizes=image_sizes,
        remove_header_table=bool(options.get("remove_header_table")),
        table_values_align=align,
        remove_signature=bool(options.get("remove_signature")),
        employee_signature=employee_signature,
        signers=options.get("signers"),
        main_signature=options.get("main_signature"),
        mark_signatures=mark,
        qr_address=verify_address(options.get("qr_token")),
    )
