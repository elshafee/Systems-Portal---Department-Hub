"""
services/signatures.py
More than one signature at the end of a letter, and the QR code that verifies it.
Runs last, on a finished letter: the first signature is the one the template already printed.
"""
import copy
import io

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.text.run import Run

MAX_SIGNERS = 5          # besides the first one
SPACE_FOR_PEN = 680      # twentieths of a point above each signature, like the template's own


def clean_signers(raw):
    """[{title, name}] from a form or from the saved options; empty rows are dropped."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            title, name = (" ".join(str(item.get(k) or "").split())[:200] for k in ("title", "name"))
            if title or name:
                out.append({"title": title, "name": name})
    return out[:MAX_SIGNERS]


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
        '<w:b/><w:bCs/><w:sz w:val="24"/><w:szCs w:val="24"/><w:rtl/></w:rPr><w:t></w:t></w:r></w:p>')


def _cell(width, paragraphs):
    tc = parse_xml(f'<w:tc {nsdecls("w")}><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>'
                   '<w:tcMar><w:top w:w="80" w:type="dxa"/><w:left w:w="80" w:type="dxa"/>'
                   '<w:bottom w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tcMar></w:tcPr></w:tc>')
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
        f'<w:tblGrid><w:gridCol w:w="{half}"/><w:gridCol w:w="{half}"/></w:tblGrid></w:tbl>')
    for i in range(0, len(blocks), 2):
        tr = parse_xml(f'<w:tr {nsdecls("w")}><w:trPr><w:cantSplit/></w:trPr></w:tr>')
        second = blocks[i + 1] if i + 1 < len(blocks) else []
        tr.append(_cell(half, second))           # first cell = right side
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


def add_signers(doc, signers):
    from services.word_editor import _text_width_dxa
    signers = clean_signers(signers)
    if not signers:
        return
    table, main = _main_signature(doc)
    model = main[-1] if main else _default_model()
    blocks = [[copy.deepcopy(p) for p in main]] if main else []
    blocks += [[_line(model, s[k]) for k in ("title", "name") if s[k]] for s in signers]
    grid = signature_grid(_text_width_dxa(doc), blocks)
    if table is not None:
        table._element.addprevious(grid)
        table._element.getparent().remove(table._element)
    else:
        doc.element.body.find(qn("w:sectPr")).addprevious(grid)
    if grid.getnext() is None or grid.getnext().tag != qn("w:p"):
        end = OxmlElement("w:p")                 # Word needs a paragraph after the last table
        grid.addnext(end)
        Paragraph(end, None).paragraph_format.space_after = Pt(0)


def qr_png(address):
    import qrcode
    code = qrcode.QRCode(box_size=10, border=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
    code.add_data(address)
    code.make(fit=True)
    out = io.BytesIO()
    code.make_image(fill_color="black", back_color="white").save(out, format="PNG")
    out.seek(0)
    return out


def add_qr(doc, address):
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
    picture.add_run().add_picture(qr_png(address), width=Cm(2.1))
    run = caption.add_run("امسح الرمز للتحقق من الخطاب")
    from services.word_editor import _set_run_font
    _set_run_font(run, size_pt=8)
    run._r.get_or_add_rPr().append(OxmlElement("w:rtl"))
