"""
services/pdf_stamp.py

Prints a document number on a scanned PDF, at the place the user picked on screen.
static/js/stamp.js draws the same box in the browser: keep box_metrics() and its JS twin in step.
"""
import io
import re

from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.errors import PyPdfError
from reportlab.lib.colors import HexColor, white
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

FONT = "Times-Bold"
MIN_SIZE, MAX_SIZE = 8, 36


class StampError(ValueError):
    """The PDF cannot be used; the message is shown to the user."""


def label_text(full_code, office_code, style="full"):
    """What is printed: with the office's usual prefix, or the bare code for paper that already has one."""
    office = (office_code or "").upper()
    if office in ("CSED", "HUEED"):
        return full_code if style == "full" else re.sub(r"^No\.\s*", "", full_code)
    if style != "full":
        return full_code
    return f"{'Code No.' if office == 'AIE' else 'Ref No:'} {full_code}"


def clean_options(raw):
    """Validated stamp settings. x and y are 0..1 of the free space, so the box never leaves the page."""
    def number(key, default, low, high):
        try:
            value = float(raw.get(key, default))
        except (TypeError, ValueError):
            return default
        return min(max(value, low), high) if value == value else default

    color = str(raw.get("color") or "")
    return {
        "x": number("x", 0.05, 0, 1),
        "y": number("y", 0.03, 0, 1),
        "page": int(number("page", 1, 1, 100000)),
        "all_pages": str(raw.get("all_pages")) in ("1", "True", "true"),
        "size": number("size", 14, MIN_SIZE, MAX_SIZE),
        "color": color if re.fullmatch(r"#[0-9a-fA-F]{6}", color) else "#000000",
        "frame": str(raw.get("frame")) in ("1", "True", "true"),
        "background": str(raw.get("background")) in ("1", "True", "true"),
        "label": "code" if raw.get("label") == "code" else "full",
    }


def box_metrics(text, size, page_w, page_h):
    """Font size, padding, width and height of the stamp on a page of this size (points)."""
    short = min(page_w, page_h)
    if not 250 <= short <= 900:      # some scanners write pixels as points: keep the printed proportions
        size = size * short / 595.28
    pad = size * 0.3
    width = stringWidth(text, FONT, size) + 2 * pad
    if width > page_w:
        size, pad, width = size * page_w / width, pad * page_w / width, page_w
    return size, pad, width, size * 1.2 + 2 * pad


def read_pdf(source):
    """Open a PDF (path or bytes) and make sure it can be stamped."""
    try:
        reader = PdfReader(io.BytesIO(source) if isinstance(source, bytes) else source)
        if reader.is_encrypted and not reader.decrypt(""):
            raise StampError("الملف محمي بكلمة مرور. احفظه بدون حماية ثم ارفعه مرة أخرى.")
        if not len(reader.pages):
            raise StampError("الملف لا يحتوي على أي صفحة.")
        return reader
    except StampError:
        raise
    except Exception as e:
        print(f"[Stamp] unreadable PDF: {e}")
        raise StampError("تعذر فتح الملف. تأكد أنه ملف PDF سليم.") from e


def _page_geometry(page):
    """Displayed width and height, and the matrix from displayed coordinates to the page's own."""
    media, crop = page.mediabox, page.cropbox
    x0, y0 = max(media.left, crop.left), max(media.bottom, crop.bottom)
    x1, y1 = min(media.right, crop.right), min(media.top, crop.top)
    if x1 <= x0 or y1 <= y0:
        x0, y0, x1, y1 = media.left, media.bottom, media.right, media.top
    x0, y0, w, h = float(x0), float(y0), float(x1 - x0), float(y1 - y0)
    return {
        0: (w, h, (1, 0, 0, 1, x0, y0)),
        90: (h, w, (0, 1, -1, 0, x0 + w, y0)),
        180: (w, h, (-1, 0, 0, -1, x0 + w, y0 + h)),
        270: (h, w, (0, -1, 1, 0, x0, y0 + h)),
    }[page.rotation % 360]


def _overlay(text, opts, width, height):
    size, pad, box_w, box_h = box_metrics(text, opts["size"], width, height)
    left = opts["x"] * max(width - box_w, 0)
    bottom = height - opts["y"] * max(height - box_h, 0) - box_h
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(width, height))
    c.setFillColor(white)
    c.setStrokeColor(HexColor(opts["color"]))
    c.setLineWidth(size * 0.07)
    if opts["background"] or opts["frame"]:
        c.rect(left, bottom, box_w, box_h, stroke=int(opts["frame"]), fill=int(opts["background"]))
    c.setFillColor(HexColor(opts["color"]))
    c.setFont(FONT, size)
    c.drawString(left + pad, bottom + box_h - pad - size * 0.9375, text)
    c.save()
    buf.seek(0)
    return PdfReader(buf).pages[0]


def stamp_pdf(source, output_path, text, opts):
    """Write a copy of source with text printed on the chosen page (or on every page)."""
    reader = read_pdf(source)
    total = len(reader.pages)
    if opts["page"] > total:
        raise StampError(f"الملف يحتوي على {total} صفحة فقط.")
    targets = range(total) if opts["all_pages"] else [opts["page"] - 1]
    try:
        writer = PdfWriter(clone_from=reader)
        for i in targets:
            page = writer.pages[i]
            width, height, matrix = _page_geometry(page)
            page.merge_transformed_page(_overlay(text, opts, width, height), Transformation(matrix), over=True)
        with open(output_path, "wb") as f:
            writer.write(f)
    except (PyPdfError, KeyError, TypeError, ValueError, AttributeError) as e:
        print(f"[Stamp] failed: {e}")
        raise StampError("تعذر وضع الرقم على هذا الملف. جرّب حفظه كملف PDF جديد ثم ارفعه.") from e
