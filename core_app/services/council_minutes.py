"""
services/council_minutes.py
The minutes of a council meeting as a Word file on the office letterhead: opening, members' table,
then a table of topics and decisions under each committee's bar, in the department's colours. Also reads such a file back.
"""

import io
import re
import zlib

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.table import Table
from docx.text.run import Run

GOLD = "947D27"  # drawn with this colour, then painted in the department's own (see _paint)
FONT = "Times New Roman"
DAYS = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
ATTENDANCE = {"": "", "present": "", "absent": "غائب", "excused": "معتذر"}
SKIPPED_DECISION = "تأجل عرض الموضوع."


def day_text(d):
    return f"{d.day}/{d.month}/{d.year}"


def opening_parts(m):
    """Opening paragraph as [(text, in gold)]."""
    if (m["opening"] or "").strip():
        return [(m["opening"].strip(), False)]
    parts = [("اجتمع ", False), (m["council_name"], True)]
    if m["time"]:
        parts += [(" في تمام الساعة ", False), (m["time"], True), ("،", False)]
    parts += [(" يوم ", False), (f"{DAYS[m['date'].weekday()]} الموافق {day_text(m['date'])}", True)]
    if m["dean"]:
        parts.append((f"، وبتشريف {m['dean']}", False))
    if m["chair"]:
        parts.append((f"، وبرئاسة {m['chair']}", False))
    return parts + [("، وعضوية كل من السادة الآتية أسماؤهم:" if m["members"] else ".", False)]


def mark(paragraph, name):
    """Name a paragraph, so that a click on it in the page preview opens what it came from."""
    ident = f'{nsdecls("w")} w:id="{100000 + zlib.crc32(name.encode()) % 800000}"'
    paragraph.append(parse_xml(f'<w:bookmarkStart {ident} w:name="_edit_{name}"/>'))
    paragraph.append(parse_xml(f"<w:bookmarkEnd {ident}/>"))
    return paragraph


def clean_blocks(raw):
    """Paragraphs added by hand to the minutes: [{place: before|after the topics, title, text}]."""
    out = []
    for b in raw if isinstance(raw, list) else []:
        if isinstance(b, dict):
            title, text = " ".join(str(b.get("title") or "").split())[:300], str(b.get("text") or "").strip()[:10000]
            if title or text:
                out.append({"place": "before" if b.get("place") == "before" else "after", "title": title, "text": text})
    return out[:12]


def opening_text(m):
    return "".join(t for t, _ in opening_parts(m))


def _run(text, size, gold=False, bold=True):
    r = parse_xml(
        f'<w:r {nsdecls("w")}><w:rPr><w:rFonts w:ascii="{FONT}" w:hAnsi="{FONT}" w:eastAsia="{FONT}" w:cs="{FONT}"/>'
        + ("<w:b/><w:bCs/>" if bold else "")
        + f'<w:color w:val="{GOLD if gold else "000000"}"/>'
        + f'<w:sz w:val="{int(size * 2)}"/><w:szCs w:val="{int(size * 2)}"/><w:rtl/><w:lang w:bidi="ar-EG"/></w:rPr></w:r>'
    )
    t = OxmlElement("w:t")
    t.text = text
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    r.append(t)
    return r


def _para(parts, size, align="right", before=0, after=0, line=1.0, keep=False, indent=0, hanging=0):
    """`parts`: text or [(text, gold)]. In a bidi paragraph jc=left is the right-hand side."""
    jc = {"right": "left", "left": "right", "center": "center", "both": "both"}[align]
    p = parse_xml(
        f"<w:p {nsdecls('w')}><w:pPr>" + ("<w:keepNext/>" if keep else "") + "<w:bidi/>"
        f'<w:spacing w:before="{int(before * 20)}" w:after="{int(after * 20)}" w:line="{int(line * 240)}" w:lineRule="auto"/>'
        f'<w:ind w:left="{indent}" w:right="0"'
        + (f' w:hanging="{hanging}"' if hanging else ' w:firstLine="0"')
        + f'/><w:jc w:val="{jc}"/></w:pPr></w:p>'
    )
    for text, gold in [(parts, False)] if isinstance(parts, str) else parts:
        if text:
            p.append(_run(text, size, gold))
    return p


def _cell(width, paragraphs, fill=None, middle=False):
    tc = parse_xml(
        f'<w:tc {nsdecls("w")}><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>'
        + (f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else "")
        + ('<w:vAlign w:val="center"/>' if middle else "")
        + "</w:tcPr></w:tc>"
    )
    for p in paragraphs or [_para("", 12)]:
        tc.append(p)
    return tc


def _row(cells, height=0, header=False, split=False):
    tr = parse_xml(
        f"<w:tr {nsdecls('w')}><w:trPr>"
        + ("" if split else "<w:cantSplit/>")
        + (f'<w:trHeight w:val="{height}" w:hRule="atLeast"/>' if height else "")
        + ("<w:tblHeader/>" if header else "")
        + "</w:trPr></w:tr>"
    )
    for c in cells:
        tr.append(c)
    return tr


def _table(widths, rows):
    tbl = parse_xml(
        f'<w:tbl {nsdecls("w")}><w:tblPr><w:bidiVisual/><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:jc w:val="center"/><w:tblBorders>'
        + "".join(
            f'<w:{s} w:val="single" w:sz="6" w:space="0" w:color="000000"/>'
            for s in ("top", "left", "bottom", "right", "insideH", "insideV")
        )
        + '</w:tblBorders><w:tblLayout w:type="fixed"/><w:tblCellMar><w:left w:w="100" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tblCellMar></w:tblPr>'
        "<w:tblGrid>" + "".join(f'<w:gridCol w:w="{w}"/>' for w in widths) + "</w:tblGrid></w:tbl>"
    )
    for r in rows:
        tbl.append(r)
    return tbl


def _text_paragraphs(text, bullet=False, keep=False):
    lines = [re.sub(r"\s+", " ", l).strip() for l in (text or "").splitlines()]
    out = []
    for line in (l for l in lines if l):
        if bullet and not out:
            out.append(_para("➢ " + line, 12.5, "both", keep=keep, indent=300, hanging=300, before=2, after=2))
        else:
            out.append(
                _para(line, 12.5, "both", keep=keep, indent=300 if bullet else 0, after=2, before=0 if out else 2)
            )
    return out or [_para("", 12.5, keep=keep)]


def _page_field(name):
    out = []
    for kind in ("begin", None, "separate", "1", "end"):
        r = parse_xml(
            f'<w:r {nsdecls("w")}><w:rPr><w:rFonts w:ascii="{FONT}" w:hAnsi="{FONT}" w:cs="{FONT}"/><w:b/><w:sz w:val="20"/></w:rPr></w:r>'
        )
        if kind is None:
            r.append(parse_xml(f'<w:instrText {nsdecls("w")} xml:space="preserve"> {name} </w:instrText>'))
        elif kind == "1":
            r.append(parse_xml(f"<w:t {nsdecls('w')}>1</w:t>"))
        else:
            r.append(parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="{kind}"/>'))
        out.append(r)
    return out


def _page_numbers(doc):
    """ "Page 1 of 16" above the footer line."""
    for s in doc.sections:
        for footer in [s.footer] + ([s.first_page_footer] if s.different_first_page_header_footer else []):
            p = parse_xml(
                f'<w:p {nsdecls("w")}><w:pPr><w:spacing w:before="0" w:after="40"/><w:ind w:left="0" w:right="0" w:firstLine="0"/><w:jc w:val="right"/></w:pPr></w:p>'
            )

            def plain(t):
                return parse_xml(
                    f'<w:r {nsdecls("w")}><w:rPr><w:rFonts w:ascii="{FONT}" w:hAnsi="{FONT}" w:cs="{FONT}"/><w:sz w:val="20"/></w:rPr><w:t xml:space="preserve">{t}</w:t></w:r>'
                )

            p.append(plain("Page "))
            for r in _page_field("PAGE"):
                p.append(r)
            p.append(plain(" of "))
            for r in _page_field("NUMPAGES"):
                p.append(r)
            footer._element.insert(0, p)


def _letterhead(template_path, code):
    """The office template with only its logos and the number line left in the body."""
    from services import word_editor as we

    doc = Document(template_path)
    logos = doc.tables[0] if doc.tables else None
    number = next((p for p in doc.paragraphs if "{{CODE_NUMBER}}" in p.text), None)
    for el in list(doc.element.body):
        if (
            el.tag != qn("w:sectPr")
            and not (logos is not None and el is logos._element)
            and not (number is not None and el is number._p)
        ):
            doc.element.body.remove(el)
    if number is not None:
        text = re.sub(r"\{\{\s*CODE_NUMBER\s*\}\}", code, number.text)
        if code.startswith("No."):
            text = re.sub(r"Code\s*No\.?\s*(?=No\.)", "", text)
        holder = next((r for r in number.runs if r.text.strip()), None)
        for r in number.runs:
            if r._r is not holder._r and r.text.strip():
                r._r.getparent().remove(r._r)
        holder.text = text
    for shd in doc.element.body.xpath("./w:tbl/w:tblPr/w:shd | ./w:tbl/w:tr/w:tblPrEx/w:shd"):
        shd.getparent().remove(shd)  # the light blue behind the logos
    if "vice_dean" in template_path:
        we.apply_vice_dean_page_layout(doc)
        we.polish_vice_dean_letter(doc)
        if number is not None:
            we.format_vice_dean_code_paragraph(number)
    elif "aie" in template_path.rsplit("/", 1)[-1]:
        we.polish_aie_letter(doc)
    return doc, number


def _bottom_line(paragraph):
    pPr = paragraph._p.get_or_add_pPr()
    for old in pPr.findall(qn("w:pBdr")):
        pPr.remove(old)
    line = parse_xml(
        f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="18" w:space="4" w:color="B4871A"/></w:pBdr>'
    )
    before = (
        "pStyle",
        "keepNext",
        "keepLines",
        "pageBreakBefore",
        "framePr",
        "widowControl",
        "numPr",
        "suppressLineNumbers",
    )
    at = sum(1 for c in pPr if c.tag in {qn("w:" + t) for t in before})
    pPr.insert(at, line)


def _paint(elements, design):
    """Bars, the text on them and highlighted words take the department's colours."""
    for el in elements:
        for tc in el.iter(qn("w:tc")):
            shd = tc.find(f"{qn('w:tcPr')}/{qn('w:shd')}")
            if shd is not None and shd.get(qn("w:fill")) == GOLD:
                shd.set(qn("w:fill"), design["bar"])
                for color in tc.iter(qn("w:color")):
                    color.set(qn("w:val"), design["bar_text"])
        for color in el.iter(qn("w:color")):
            if color.get(qn("w:val")) == GOLD:
                color.set(qn("w:val"), design["accent"])


def numbered(topics, with_skipped=False):
    """[(number, topic)] as printed: skipped topics are left out, or kept as postponed."""
    kept = [t for t in topics if with_skipped or not t["skipped"]]
    return list(enumerate(kept, 1))


def build(template_path, output, code, m):
    """m: number, year, council_name, date, time, opening, dean, chair, members, topics, signers, with_skipped, show_votes, design;
    optional: blocks, qr {address, box, size, place}, mark."""
    from services import word_editor as we
    from services.signatures import arrange, place_qr, qr_item, signer_lines

    doc, number = _letterhead(template_path, code)
    end = doc.element.body.find(qn("w:sectPr"))
    added = []

    def add(el):
        added.append(el)
        end.addprevious(el)

    width = we._text_width_dxa(doc)

    add(
        _para(
            [
                ("محضر اجتماع المجلس رقم (", False),
                (str(m["number"]), True),
                (f") للعام الأكاديمي {m['year']}" if m["year"] else ")", False),
            ],
            15,
            "center",
            before=8,
        )
    )
    add(
        _para(
            [("جلسة ", False), (DAYS[m["date"].weekday()], True), (" الموافق ", False), (day_text(m["date"]), True)],
            15,
            "center",
            before=4,
            after=6,
        )
    )
    marks = m.get("mark", False)

    def named(paragraph, name):
        return mark(paragraph, name) if marks else paragraph

    add(named(_para(opening_parts(m), 13.5, "both", after=6, line=1.1), "opening"))

    if m["members"]:
        w = [600, 0, 1900, 2300]
        w[1] = width - sum(w)
        head = _row(
            [_cell(x, [_para(t, 13, "center")], GOLD, True) for x, t in zip(w, ("م", "الاسم", "الحالة", "التوقيع"))],
            header=True,
        )
        rows = [
            _row(
                [
                    _cell(w[0], [_para(str(i), 13, "center")], GOLD, True),
                    _cell(w[1], [_para(p["name"], 13, "center")], middle=True),
                    _cell(
                        w[2], [_para(ATTENDANCE.get(p["attendance"]) or p["role"] or "عضواً", 13, "center")], middle=True
                    ),
                    _cell(w[3], [], middle=True),
                ],
                height=520,
            )
            for i, p in enumerate(m["members"], 1)
        ]
        add(_table(w, [head] + rows))

    def add_blocks(place):
        for i, b in enumerate(m.get("blocks") or []):
            if b["place"] != place:
                continue
            add(_para("", 6, before=6, keep=True))
            if b["title"]:
                bar = named(_para(b["title"], 14, "center", before=2, after=2, keep=True), f"block_{i}")
                add(_table([width], [_row([_cell(width, [bar], GOLD, True)])]))
                add(_para("", 4, keep=True))
            lines = [line for line in b["text"].splitlines() if line.strip()]
            for line in lines:
                add(named(_para(" ".join(line.split()), 13, "both", after=4, line=1.1), f"block_{i}"))

    add_blocks("before")
    label = 1900
    w = [label, width - label]
    section, rows, first = object(), [], True

    def flush():
        if rows:
            add(_table(w, rows))
            rows.clear()

    for n, t in numbered(m["topics"], m.get("with_skipped")):
        if t["section"] != section:
            flush()
            section = t["section"]
            gap = _para("", 6, before=0 if first else 8, keep=True)
            if first and m["members"]:
                gap.append(parse_xml(f'<w:r {nsdecls("w")}><w:br w:type="page"/></w:r>'))
            add(gap)
            if section:
                add(
                    _table(
                        [width],
                        [
                            _row(
                                [_cell(width, [_para(section, 14, "center", before=2, after=2, keep=True)], GOLD, True)]
                            )
                        ],
                    )
                )
                add(_para("", 4, keep=True))
            if first:
                rows.append(
                    _row(
                        [
                            _cell(w[0], [_para("م", 13, "center", keep=True)], GOLD, True),
                            _cell(w[1], [_para("الموضوعات", 13, "center", keep=True)], GOLD, True),
                        ]
                    )
                )
            first = False
        decision = t["decision"] or (SKIPPED_DECISION if t["skipped"] else "")
        if m.get("show_votes") and t.get("votes"):
            decision += (
                f"\n(التصويت: {t['votes']['yes']} موافق، {t['votes']['no']} غير موافق، {t['votes']['abstain']} ممتنع)"
            )
        title = _text_paragraphs(t["title"], bullet=True, keep=True)
        named(title[0], f"title_{t.get('id')}")
        for i, name in enumerate(t["files"], 1):
            title.append(
                _para(f"مرفق{f' {i}' if len(t['files']) > 1 else ''}: {name}", 11, "right", keep=True, indent=300)
            )
        answer = _text_paragraphs(decision)
        named(answer[0], f"decision_{t.get('id')}")
        long = len(t["title"]) > 1500
        rows.append(
            _row(
                [
                    _cell(
                        w[0],
                        [_para("الموضوع", 12.5, "center", keep=True), _para(f"({n})", 12.5, "center", keep=True)],
                        middle=True,
                    ),
                    _cell(w[1], title, middle=True),
                ],
                split=long,
            )
        )
        rows.append(
            _row(
                [_cell(w[0], [_para("القرار", 12.5, "center")], GOLD, True), _cell(w[1], answer)],
                height=560 if decision.strip() else 1000,
                split=len(decision) > 1500,
            )
        )
    flush()
    add_blocks("after")

    signatures = [
        {
            "name": str(i),
            "paragraphs": [_para(line, 12.5, "center") for line in signer_lines(s)],
            "place": s.get("place"),
        }
        for i, s in enumerate(m["signers"])
    ]
    qr = m.get("qr") or {}
    if qr.get("address") and not qr.get("box"):
        signatures.append(qr_item(doc, qr["address"], qr.get("size"), qr.get("place")))
    if signatures:
        add(_para("", 6, before=6, keep=True))
        add(arrange(width, signatures, m.get("mark", False)))
    add(_para("", 2))
    _paint(added, m["design"])
    if "essic" in template_path.rsplit("/", 1)[-1] and number is not None:  # the gold line of this letterhead
        _bottom_line(number)
    if "vice_dean" in template_path:
        _page_numbers(doc)
    for t in doc.element.body.iter(qn("w:r")):
        we._set_run_font(Run(t, None))
    we.isolate_latin_phrases(doc)
    if qr.get("address") and qr.get("box"):
        place_qr(doc, qr["address"], qr["box"])
    doc.save(output)


# ── Reading an agenda ─────────────────────────────────────────────────────────


def _plain(text):
    return re.sub(r"[\u0640\u200e\u200f\u202a-\u202e]", "", text or "").strip()


def _cell_lines(cell):
    lines = []
    for p in cell.paragraphs:
        text = re.sub(r"\s+", " ", _plain(p.text)).strip()
        text = re.sub(r"^[➢►▪•·\uf0a7\uf0d8\uf0b7]\s*", "" if not lines else "- ", text)
        if text:
            listed = p._p.pPr is not None and p._p.pPr.numPr is not None
            lines.append(("- " if lines and listed and not re.match(r"[-\d]", text) else "") + text)
    for t in cell.tables:
        lines += [" | ".join(re.sub(r"\s+", " ", _plain(c.text)) for c in r.cells) for r in t.rows]
    return "\n".join(lines)


def read_docx(data):
    """Members and topics of minutes written in the same table design."""
    doc = Document(io.BytesIO(data))
    members, topics, section = [], [], ""
    for el in doc.element.body.iterchildren():
        if el.tag != qn("w:tbl"):
            text = _plain("".join(t.text or "" for t in el.iter(qn("w:t")))) if el.tag == qn("w:p") else ""
            shaded = el.tag == qn("w:p") and any(
                s.get(qn("w:fill")) not in (None, "auto", "FFFFFF") for s in el.iter(qn("w:shd"))
            )
            if shaded and text and len(text) < 200:
                section = text
            continue
        rows = Table(el, doc).rows
        people = None
        for row in rows:
            cells = []
            for c in row.cells:  # merged cells are listed once per column
                if not cells or c._tc is not cells[-1]._tc:
                    cells.append(c)
            texts = [_plain(c.text) for c in cells]
            if any("الاسم" == t for t in texts) and any("التوقيع" in t for t in texts):
                people = next(i for i, t in enumerate(texts) if t == "الاسم")
                continue
            if people is not None:
                if len(texts) > people and texts[people]:
                    role = next((t for i, t in enumerate(texts) if i != people and t and not t.isdecimal()), "عضواً")
                    members.append({"name": re.sub(r"\s+", " ", texts[people]), "role": role})
                continue
            if (
                len([t for t in texts if t]) == 1
                and len(cells) == 1
                and len(texts[0]) < 250
                and not el.findall(".//" + qn("w:drawing"))
            ):
                section = re.sub(r"\s+", " ", texts[0])
                continue
            head = next((i for i, t in enumerate(texts) if re.match(r"(الموضوع|القرار)(?!ات)", t)), None)
            if head is None or len(cells) < 2 or len(texts[head]) > 25:
                continue
            body = "\n".join(filter(None, (_cell_lines(c) for i, c in enumerate(cells) if i != head)))
            if texts[head].startswith("الموضوع"):
                if body:
                    topics.append({"section": section, "title": body, "decision": ""})
            elif topics and not topics[-1]["decision"]:
                topics[-1]["decision"] = body
    return {"members": members, "topics": topics}


def first_words(data):
    """The paragraphs of a Word file outside its tables: number, date and opening of the meeting."""
    doc = Document(io.BytesIO(data))
    return "\n".join(p.text for p in doc.paragraphs if p.text.strip())[:6000]


def read_lines(text):
    """One topic a line; a line starting with # opens a committee."""
    topics, section = [], None
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("#"):
            section = line.lstrip("# ").strip()
        elif line:
            title, _, decision = line.partition("=>")
            topics.append(
                {
                    "section": section,
                    "title": re.sub(r"^(?:[-•➢]|\d+\s*[-.)])\s*", "", title).strip(),
                    "decision": decision.strip(),
                }
            )
    return [t for t in topics if t["title"]]
