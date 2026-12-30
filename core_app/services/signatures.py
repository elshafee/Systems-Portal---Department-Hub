"""
The signatures at the end of a letter and the QR code that verifies it: several people, several positions
for one person, and the place each was dragged to.
Runs last, on a finished letter: the first signature is the one the template already printed.
"""

import copy
import io
from zlib import crc32

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Emu, Pt
from docx.text.paragraph import Paragraph
from docx.text.run import Run

MAX_SIGNERS = 5  # besides the first one
SPACE_FOR_PEN = 680  # twentieths of a point above each signature, like the template's own


MAX_TITLES = 6  # positions one person may sign with


def clean_titles(raw):
    """Positions of one signer, one per line."""
    lines = (" ".join(line.split())[:200] for line in str(raw or "").splitlines())
    return "\n".join([line for line in lines if line][:MAX_TITLES])


def clean_place(raw):
    """[centre from the left edge of the text, distance below the text, width] in points, or None."""
    try:
        x, y, w = (round(float(v), 1) for v in raw)
    except (TypeError, ValueError):
        return None
    return [min(max(x, 0), 600), min(max(y, 0), 650), min(max(w, 0), 600)] if x == x and y == y and w == w else None


QR_SIZE = (45, 200)  # points: smaller does not scan from paper, bigger hides the page
QR_USUAL = Cm(2.1).pt
PAGE = (595.3, 841.9)  # A4 in points


def clean_size(raw):
    """The side of the QR code in points, or None for the usual one."""
    try:
        size = round(float(raw), 1)
    except (TypeError, ValueError):
        return None
    return min(max(size, QR_SIZE[0]), QR_SIZE[1]) if size == size else None


def clean_box(raw):
    """["first" or "last" page, left, top, side] of a QR code placed freely on the page, or None."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        x, y = round(float(raw[1]), 1), round(float(raw[2]), 1)
    except (TypeError, ValueError):
        return None
    size = clean_size(raw[3])
    if size is None or x != x or y != y:
        return None
    return [
        "last" if raw[0] == "last" else "first",
        round(min(max(x, 0), PAGE[0] - size), 1),
        round(min(max(y, 0), PAGE[1] - size), 1),
        size,
    ]


def clean_signers(raw):
    """[{title, name, place?}] from a form or from the saved options; empty rows are dropped."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            title, name = clean_titles(item.get("title")), " ".join(str(item.get("name") or "").split())[:200]
            if title or name:
                place = clean_place(item.get("place"))
                out.append({"title": title, "name": name, **({"place": place} if place else {})})
    return out[:MAX_SIGNERS]


def clean_main(raw):
    """What the user added to the first signature, {titles?, place?, qr?}: more positions and where it was dragged to."""
    raw = raw if isinstance(raw, dict) else {}
    found = {
        "titles": clean_titles(raw.get("titles")),
        "place": clean_place(raw.get("place")),
        "qr": clean_place(raw.get("qr")),
        "qr_box": clean_box(raw.get("qr_box")),
        "qr_size": clean_size(raw.get("qr_size")),
    }
    return {k: v for k, v in found.items() if v}


def signer_lines(signer):
    """The printed lines of one signature: every position, then the name."""
    return [line for line in (*signer["title"].split("\n"), signer["name"]) if line]


def _spacing(p, before, keep_next):
    pPr = p.get_or_add_pPr()
    for old in pPr.findall(qn("w:spacing")) + pPr.findall(qn("w:keepNext")):
        pPr.remove(old)
    para = Paragraph(p, None)
    para.paragraph_format.space_before = Pt(before / 20)
    para.paragraph_format.space_after = Pt(1)
    para.paragraph_format.line_spacing = 1.0
    para.paragraph_format.keep_with_next = keep_next


def _line(model, text):
    """A copy of the paragraph `model` with other words."""
    p = copy.deepcopy(model)
    runs = p.findall(qn("w:r"))
    for r in runs[1:]:
        p.remove(r)
    Run(runs[0], None).text = text
    return p


def _default_model():
    return parse_xml(
        f'<w:p {nsdecls("w")}><w:pPr><w:bidi/><w:jc w:val="center"/></w:pPr><w:r><w:rPr>'
        '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="Times New Roman" w:cs="Times New Roman"/>'
        '<w:b/><w:bCs/><w:sz w:val="24"/><w:szCs w:val="24"/><w:rtl/></w:rPr><w:t></w:t></w:r></w:p>'
    )


def _cell(width, paragraphs):
    tc = parse_xml(
        f'<w:tc {nsdecls("w")}><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>'
        '<w:tcMar><w:top w:w="80" w:type="dxa"/><w:left w:w="80" w:type="dxa"/>'
        '<w:bottom w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tcMar></w:tcPr></w:tc>'
    )
    for i, p in enumerate(paragraphs):
        _spacing(p, SPACE_FOR_PEN if i == 0 else 0, i < len(paragraphs) - 1)
        tc.append(p)
    if not paragraphs:
        tc.append(OxmlElement("w:p"))
    return tc


def signature_grid(width, blocks):
    """Borderless right-to-left table, two signatures a row, the first one on the left."""
    half = width // 2
    tbl = parse_xml(
        f'<w:tbl {nsdecls("w")}><w:tblPr><w:bidiVisual/><w:tblW w:w="{half * 2}" w:type="dxa"/><w:jc w:val="center"/>'
        '<w:tblLayout w:type="fixed"/></w:tblPr>'
        f'<w:tblGrid><w:gridCol w:w="{half}"/><w:gridCol w:w="{half}"/></w:tblGrid></w:tbl>'
    )
    for i in range(0, len(blocks), 2):
        tr = parse_xml(f"<w:tr {nsdecls('w')}><w:trPr><w:cantSplit/></w:trPr></w:tr>")
        second = blocks[i + 1] if i + 1 < len(blocks) else []
        tr.append(_cell(half, second))  # first cell = right side
        tr.append(_cell(half, blocks[i]))
        tbl.append(tr)
    return tbl


def _main_signature(doc):
    """(table, its signature paragraphs) printed by the template, or (None, [])."""
    from services.word_editor import _signature_tables

    for t in reversed(_signature_tables(doc)):
        for cell in t.rows[0].cells:
            lines = [p._p for p in cell.paragraphs if p.text.strip()]
            if lines:
                return t, lines
    return None, []


# ── Signatures that were dragged to a place of their own ──────────────────────
LINE_PT = 15.5  # height of one signature line
PEN_PT = SPACE_FOR_PEN / 20


def _rows_of(blocks, width):
    """Blocks side by side share a row; one that would cover another moves to the next row."""
    rows, base = [], 0.0
    for b in sorted(blocks, key=lambda b: b["y"]):
        half = min(b["w"], width) / 2
        centre = min(max(b["x"], half), width - half)
        b["left"], b["right"] = centre - half, centre + half
        row = rows[-1] if rows else None
        beside = row and all(b["right"] <= o["left"] + 4 or b["left"] >= o["right"] - 4 for o in row["blocks"])
        if not (beside and b["y"] < row["bottom"]):
            base = row["bottom"] if row else 0.0
            row = {"base": base, "bottom": base, "blocks": []}
            rows.append(row)
        b["top"] = max(b["y"], row["base"])
        row["blocks"].append(b)
        row["bottom"] = max(row["bottom"], b["top"] + b["h"])
    return rows


def placed_grid(width_dxa, blocks):
    """A borderless table that puts every block {paragraphs, x, y, w, h} (in points) where it was dragged to.
    A real table, not a floating box: the text can never run under a signature, and Word, the page
    preview and PDF all show the same thing."""
    rows = _rows_of(blocks, width_dxa / 20)

    def dxa(points):
        return min(max(round(points * 20), 0), width_dxa)

    edges = sorted({0, width_dxa, *(dxa(b[side]) for row in rows for b in row["blocks"] for side in ("left", "right"))})
    tbl = parse_xml(
        f'<w:tbl {nsdecls("w")}><w:tblPr><w:bidiVisual/><w:tblW w:w="{width_dxa}" w:type="dxa"/><w:jc w:val="center"/>'
        '<w:tblLayout w:type="fixed"/><w:tblCellMar><w:left w:w="0" w:type="dxa"/><w:right w:w="0" w:type="dxa"/>'
        "</w:tblCellMar></w:tblPr><w:tblGrid>"
        + "".join(f'<w:gridCol w:w="{b - a}"/>' for a, b in reversed(list(zip(edges, edges[1:]))))
        + "</w:tblGrid></w:tbl>"
    )
    for number, row in enumerate(rows):
        height = round((row["bottom"] - row["base"]) * 20)
        tr = parse_xml(
            f'<w:tr {nsdecls("w")}><w:trPr><w:cantSplit/><w:trHeight w:val="{height}" w:hRule="atLeast"/></w:trPr></w:tr>'
        )
        cells, at = [], 0
        for b in sorted(row["blocks"], key=lambda b: b["left"]):
            left, right = dxa(b["left"]), dxa(b["right"])
            if left > at:
                cells.append((at, left, None))
            cells.append((max(at, left), right, b))
            at = right
        if at < width_dxa:
            cells.append((at, width_dxa, None))
        for left, right, b in reversed(cells):  # the first cell of a right-to-left table is on the right
            span = sum(left <= e < right for e in edges)
            tc = parse_xml(
                f'<w:tc {nsdecls("w")}><w:tcPr><w:tcW w:w="{right - left}" w:type="dxa"/>'
                f'<w:gridSpan w:val="{span}"/><w:noWrap/></w:tcPr></w:tc>'
            )
            paragraphs = b["paragraphs"] if b else [OxmlElement("w:p")]
            for i, p in enumerate(paragraphs):
                if b:
                    para = Paragraph(p, None)
                    for ind in p.get_or_add_pPr().findall(qn("w:ind")):
                        p.pPr.remove(ind)
                    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    _spacing(
                        p,
                        (b["top"] - row["base"]) * 20 if i == 0 else 0,
                        number < len(rows) - 1 or i < len(paragraphs) - 1,
                    )
                tc.append(p)
            tr.append(tc)
        tbl.append(tr)
    return tbl


def _width_of(paragraphs, per_letter):
    longest = max((len("".join(t.text or "" for t in p.iter(qn("w:t"))).strip()) for p in paragraphs), default=0)
    return longest * per_letter + 8


def _room_for(item, measured):
    """Points a signature needs. The page measured it when it was dragged; its words may have changed since."""
    if item.get("width"):
        return item["width"]
    return max(measured + 6, _width_of(item["paragraphs"], 4.1)) if measured else _width_of(item["paragraphs"], 5.2)


def mark_block(paragraphs, name):
    """Name the lines of a signature so that the page preview can pick it up and drag it."""
    for i, p in enumerate(paragraphs):
        mark = f'{nsdecls("w")} w:id="{9000 + (crc32(f"{name}{i}".encode())) % 90000}"'
        p.append(parse_xml(f'<w:bookmarkStart {mark} w:name="_sig_{name}_{i}"/>'))
        p.append(parse_xml(f"<w:bookmarkEnd {mark}/>"))


def arrange(width_dxa, items, mark=False):
    """The table with all the signatures. items: [{name, paragraphs, place, height?, width?}]."""
    if mark:
        for item in items:
            mark_block(item["paragraphs"], item["name"])
    if not any(item.get("place") for item in items):
        return signature_grid(width_dxa, [item["paragraphs"] for item in items])
    width = width_dxa / 20
    lowest = max(i["place"][1] + (i.get("height") or len(i["paragraphs"]) * LINE_PT) for i in items if i.get("place"))
    blocks, waiting = [], 0
    for item in items:
        place = item.get("place")
        if not place:  # added after the others were dragged: under them, two a row
            place = [width * (0.25 if waiting % 2 == 0 else 0.75), lowest + PEN_PT + (waiting // 2) * 80, 0]
            waiting += 1
        blocks.append(
            {
                "paragraphs": item["paragraphs"],
                "x": place[0],
                "y": place[1],
                "w": _room_for(item, place[2]),
                "h": item.get("height") or len(item["paragraphs"]) * LINE_PT,
            }
        )
    return placed_grid(width_dxa, blocks)


def add_signers(doc, signers, main=None, qr_address=None, mark=False):
    """All the signatures of a finished letter, and its QR code."""
    extra = clean_main(main)
    free = extra.get("qr_box") if qr_address else None
    _add_signers(doc, clean_signers(signers), extra, None if free else qr_address, mark)
    if free:
        place_qr(doc, qr_address, free)


def _add_signers(doc, signers, extra, qr_address, mark):
    from services.word_editor import _text_width_dxa

    size = extra.get("qr_size") or QR_USUAL
    table, lines = _main_signature(doc)
    if extra.get("titles") and lines:
        for title in extra["titles"].split("\n"):  # under the first position, above the name
            lines[-1].addprevious(_line(lines[-1], title)) if len(lines) > 1 else lines[-1].addnext(
                _line(lines[-1], title)
            )
        table, lines = _main_signature(doc)
    dragged = bool(extra.get("place") or (extra.get("qr") and qr_address) or any(s.get("place") for s in signers))
    if not signers and not dragged:  # the template's own signature stays as it is
        if qr_address:
            add_qr(doc, qr_address, mark, size)
        if mark and lines:
            mark_block(lines, "main")
        return
    model = lines[-1] if lines else _default_model()
    items = []
    if lines:
        items.append({"name": "main", "paragraphs": [copy.deepcopy(p) for p in lines], "place": extra.get("place")})
    for i, s in enumerate(signers):
        items.append(
            {"name": str(i), "paragraphs": [_line(model, t) for t in signer_lines(s)], "place": s.get("place")}
        )
    if dragged and qr_address:
        place = extra.get("qr") or [_text_width_dxa(doc) / 20 * 0.75, 8, 0]
        items.append(qr_item(doc, qr_address, size, place))
    grid = arrange(_text_width_dxa(doc), items, mark)
    if table is not None:
        table._element.addprevious(grid)
        table._element.getparent().remove(table._element)
    else:
        doc.element.body.find(qn("w:sectPr")).addprevious(grid)
    if grid.getnext() is None or grid.getnext().tag != qn("w:p"):
        end = OxmlElement("w:p")  # Word needs a paragraph after the last table
        grid.addnext(end)
        Paragraph(end, None).paragraph_format.space_after = Pt(0)
    if qr_address and not dragged:
        add_qr(doc, qr_address, mark, size)


def qr_png(address):
    import qrcode

    code = qrcode.QRCode(box_size=10, border=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
    code.add_data(address)
    code.make(fit=True)
    out = io.BytesIO()
    code.make_image(fill_color="black", back_color="white").save(out, format="PNG")
    out.seek(0)
    return out


def _fill_qr(picture, caption, address, size=QR_USUAL):
    from services.word_editor import _set_run_font

    picture.add_run().add_picture(qr_png(address), width=Emu(round(size * 12700)))
    run = caption.add_run("امسح الرمز للتحقق من الخطاب")
    _set_run_font(run, size_pt=8)
    run._r.get_or_add_rPr().append(OxmlElement("w:rtl"))


def _qr_paragraphs(doc, address, size=QR_USUAL):
    picture, caption = doc.add_paragraph(), doc.add_paragraph()
    _fill_qr(picture, caption, address, size)
    for p in (picture, caption):
        p._p.getparent().remove(p._p)
    return [picture._p, caption._p]


def qr_item(doc, address, size=None, place=None):
    """The QR code as one of the blocks of arrange()."""
    size = size or QR_USUAL
    return {
        "name": "qr",
        "paragraphs": _qr_paragraphs(doc, address, size),
        "place": place,
        "height": size + 12.5,
        "width": max(82, size + 8),
    }


def place_qr(doc, address, box):
    """The QR code over the page itself, measured from the page's top left corner: it moves nothing, so it can
    stand beside the logos or in the margin. The bookmark tells the page preview where it belongs."""
    page, x, y, size = clean_box(box)
    body = doc.element.body
    paragraphs = body.findall(qn("w:p"))
    holder = Paragraph(paragraphs[-1 if page == "last" else 0], doc._body) if paragraphs else doc.add_paragraph()
    run = holder.add_run()
    run.add_picture(qr_png(address), width=Emu(round(size * 12700)))
    inline = run._r.find(".//" + qn("wp:inline"))
    anchor = parse_xml(
        f'<wp:anchor {nsdecls("wp")} distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="251700000" '
        'behindDoc="0" locked="0" layoutInCell="0" allowOverlap="1"><wp:simplePos x="0" y="0"/>'
        f'<wp:positionH relativeFrom="page"><wp:posOffset>{round(x * 12700)}</wp:posOffset></wp:positionH>'
        f'<wp:positionV relativeFrom="page"><wp:posOffset>{round(y * 12700)}</wp:posOffset></wp:positionV></wp:anchor>'
    )
    for child in list(inline):
        anchor.append(child)
        if child.tag == qn("wp:extent"):
            anchor.append(parse_xml(f'<wp:effectExtent {nsdecls("wp")} l="0" t="0" r="0" b="0"/>'))
            anchor.append(parse_xml(f"<wp:wrapNone {nsdecls('wp')}/>"))
    inline.getparent().replace(inline, anchor)
    name = "_".join(str(round(v * 10)) for v in (x, y, size))
    ident = f'{nsdecls("w")} w:id="8999"'
    run._r.addprevious(parse_xml(f'<w:bookmarkStart {ident} w:name="_qrbox_{page}_{name}"/>'))
    run._r.addnext(parse_xml(f"<w:bookmarkEnd {ident}/>"))


def add_qr(doc, address, mark=False, size=QR_USUAL):
    """In the empty place beside a single signature, otherwise on its own line under the letter."""
    table, _main = _main_signature(doc)
    empty = next((c for c in table.rows[0].cells if not c.text.strip()), None) if table is not None else None
    if empty is not None:
        picture, caption = empty.paragraphs[0], empty.add_paragraph()
    else:
        picture, caption = doc.add_paragraph(), doc.add_paragraph()
    for p in (picture, caption):
        pPr = p._p.get_or_add_pPr()
        for child in list(pPr):
            pPr.remove(child)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER if empty is not None else WD_ALIGN_PARAGRAPH.RIGHT
        p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(0)
    picture.paragraph_format.space_before = Pt(8)
    picture.paragraph_format.keep_with_next = True
    _fill_qr(picture, caption, address, size)
    if mark:
        mark_block([picture._p, caption._p], "qr")
