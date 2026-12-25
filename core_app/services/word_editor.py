"""
services/word_editor.py

Safe placeholder replacement in Word (.docx) documents.
Replaces {{CODE_NUMBER}} in:
  - paragraphs
  - table cells
  - headers
  - footers

Preserves all formatting, fonts, Arabic text, logos, and layout.
"""

import copy
import os
import re

from docx import Document
from docx.enum.text import WD_BREAK, WD_PARAGRAPH_ALIGNMENT
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Pt, RGBColor
from docx.text.paragraph import Paragraph
from docx.text.run import Run

PLACEHOLDER = "{{CODE_NUMBER}}"


def apply_p_dir_and_align(paragraph, direction="rtl", alignment="right"):
    """
    Sets paragraph direction and alignment in strict compliance with OpenXML schema.
    In OpenXML with w:bidi w:val="1":
      w:jc w:val="left"  = leading edge (physical Right for RTL)
      w:jc w:val="right" = trailing edge (physical Left for RTL)
      w:jc w:val="both"  = justified (spans full margins)
      w:jc w:val="center"= centered
    Schema sequence in w:pPr:
      w:pStyle -> ... -> w:bidi -> w:spacing -> w:ind -> w:jc -> ... -> w:rPr -> w:sectPr
    """
    align_norm = (alignment or "").strip().lower()
    dir_norm = (direction or "").strip().lower()
    if dir_norm not in ("rtl", "ltr"):
        dir_norm = "rtl"

    pPr = paragraph._element.get_or_add_pPr()

    # 1. Remove any existing w:bidi and w:jc elements to prevent conflicts
    for child in list(pPr):
        if child.tag.endswith(("bidi", "jc")):
            pPr.remove(child)

    # 2. Insert w:bidi in schema-valid order (strictly before spacing, ind, jc, rPr, sectPr)
    bidi_val = "1" if dir_norm == "rtl" else "0"
    bidi = parse_xml(f'<w:bidi {nsdecls("w")} w:val="{bidi_val}"/>')

    if dir_norm == "rtl":
        if align_norm in ("both", "justify"):
            jc_val = "both"
        elif align_norm == "center":
            jc_val = "center"
        elif align_norm == "left":
            jc_val = "right"  # In Word RTL bidi, right is physical left
        else:  # 'right' or default for RTL
            jc_val = "left"  # In Word RTL bidi, left is physical right (leading margin)
    else:
        if align_norm in ("both", "justify"):
            jc_val = "both"
        elif align_norm == "center":
            jc_val = "center"
        elif align_norm == "right":
            jc_val = "right"
        else:
            jc_val = "left"

    jc = parse_xml(f'<w:jc {nsdecls("w")} w:val="{jc_val}"/>')

    pPr.insert_element_before(bidi, "w:spacing", "w:ind", "w:jc", "w:rPr", "w:sectPr")
    pPr.insert_element_before(jc, "w:rPr", "w:sectPr")

    # 3. Ensure paragraph mark formatting (w:pPr/w:rPr) matches direction
    rPr = pPr.find(qn("w:rPr"))
    if rPr is not None:
        for rtl_el in rPr.findall(qn("w:rtl")):
            rPr.remove(rtl_el)
        if dir_norm == "rtl":
            rPr.append(parse_xml(f'<w:rtl {nsdecls("w")} w:val="1"/>'))


def apply_run_rtl_and_lang(run, is_rtl=True):
    """Ensures run has proper w:rtl, w:lang, and w:rFonts properties for Arabic/English."""
    rPr = run._element.get_or_add_rPr()
    for child in list(rPr):
        if child.tag.endswith(("rtl", "lang")):
            rPr.remove(child)
    if is_rtl:
        rtl = parse_xml(f'<w:rtl {nsdecls("w")} w:val="1"/>')
        rPr.append(rtl)
        lang = parse_xml(f'<w:lang {nsdecls("w")} w:val="ar-SA" w:bidi="ar-SA"/>')
        rPr.append(lang)
        rFonts = rPr.find(qn("w:rFonts"))
        if rFonts is not None:
            font_name = rFonts.get(qn("w:ascii")) or rFonts.get(qn("w:hAnsi")) or "Arial Unicode MS"
            if not rFonts.get(qn("w:cs")):
                rFonts.set(qn("w:cs"), font_name)
    else:
        rtl = parse_xml(f'<w:rtl {nsdecls("w")} w:val="0"/>')
        rPr.append(rtl)
        lang = parse_xml(f'<w:lang {nsdecls("w")} w:val="en-US"/>')
        rPr.append(lang)


# An English phrase, or a letter number, inside Arabic text
_LATIN_PHRASE = re.compile(
    r"\d+ (?:ENG\.CSED|ESSIC|HUEED|CSED|AIE) \d{1,2}-(?:\d{1,2}-)?\d{4}"
    r"|(?<![A-Za-z0-9])\d*[A-Za-z](?:[A-Za-z0-9 .,&/'’+_:@#%-]*[A-Za-z0-9+#%])?"
    r"(?:(?<=Dr)\.|(?<=Eng)\.|(?<=Prof)\.|(?<=Mr)\.|(?<=Mrs)\.|(?<=No)\.)?"
)


def isolate_latin_phrases(doc):
    """Give English phrases in Arabic paragraphs their own left-to-right runs.
    Word and Pages lay out the spaces and dots of a right-to-left run from the right, so
    "Dr. HORRIA" was printed as "HORRIA .Dr" although the browser preview looked correct."""
    for r in list(doc.element.body.iter(qn("w:r"))):
        rPr, texts = r.find(qn("w:rPr")), r.findall(qn("w:t"))
        rtl = rPr.find(qn("w:rtl")) if rPr is not None else None
        if rtl is None or rtl.get(qn("w:val")) in ("0", "false", "off") or len(texts) != 1:
            continue
        if any(child.tag not in (qn("w:rPr"), qn("w:t")) for child in r):
            continue
        text, pieces, at = texts[0].text or "", [], 0
        for m in _LATIN_PHRASE.finditer(text):
            if not re.search(r"[^A-Za-z0-9]", m.group()):
                continue  # one word is never reordered
            if m.start() > at:
                pieces.append((text[at : m.start()], False))
            pieces.append((m.group(), True))
            at = m.end()
        if not any(latin for _, latin in pieces):
            continue
        if at < len(text):
            pieces.append((text[at:], False))
        for piece, latin in pieces:
            new = copy.deepcopy(r)
            t = new.find(qn("w:t"))
            t.text = piece
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            if latin:
                props = new.find(qn("w:rPr"))
                props.find(qn("w:rtl")).set(qn("w:val"), "0")
                lang = props.find(qn("w:lang"))
                if lang is not None:
                    lang.set(qn("w:val"), "en-US")
            r.addprevious(new)
        r.getparent().remove(r)


def _replace_in_paragraph(paragraph, replacement: str):
    """
    Replace placeholder in a paragraph while preserving run-level formatting.

    Word sometimes splits a placeholder across multiple runs (e.g. {{CODE_ and NUMBER}}).
    We reassemble the full paragraph text, detect the placeholder, then rebuild runs
    carefully to avoid formatting loss.
    """
    full_text = "".join(run.text for run in paragraph.runs)

    if PLACEHOLDER not in full_text:
        return  # nothing to do

    # Replace in the combined text
    new_text = full_text.replace(PLACEHOLDER, replacement)

    # Strategy: put all new text into the FIRST run, clear the rest.
    # This preserves the first run's character formatting for the replaced text.
    if not paragraph.runs:
        return

    paragraph.runs[0].text = new_text
    for run in paragraph.runs[1:]:
        run.text = ""


def _replace_in_table(table, replacement: str):
    """Iterate every cell and every paragraph inside a table."""
    for row in table.rows:
        for cell in row.cells:
            for paragraph in cell.paragraphs:
                _replace_in_paragraph(paragraph, replacement)
            # Tables can be nested
            for nested_table in cell.tables:
                _replace_in_table(nested_table, replacement)


def _replace_in_header_footer(section_part, replacement: str):
    """Replace placeholder inside a header or footer section part."""
    if section_part is None:
        return
    for paragraph in section_part.paragraphs:
        _replace_in_paragraph(paragraph, replacement)
    for table in section_part.tables:
        _replace_in_table(table, replacement)


def replace_placeholder(input_path: str, output_path: str, replacement: str, table_values_align: str = "right"):
    """
    Opens a .docx file, replaces all occurrences of {{CODE_NUMBER}} with
    the provided replacement string, and saves to output_path.

    Args:
        input_path:   Path to the source .docx template.
        output_path:  Path where the modified document will be saved.
        replacement:  The code string to substitute (e.g. '0031 ESSIC 05-2026').
    """
    doc = Document(input_path)

    # Guard against text writing over the bottom-left decorative shape in the Vice Dean (HUEED) template.
    # The shape rises up ~150-180 pt from the bottom edge; ensure bottom margin is at least 160 pt.
    is_vice_dean_doc = (
        "vice_dean" in input_path.lower() or "hueed" in input_path.lower() or "csed" in input_path.lower()
    )
    if not is_vice_dean_doc:
        for t in doc.tables:
            for row in t.rows:
                for cell in row.cells:
                    if "وكيل كلية الهندسة" in cell.text:
                        is_vice_dean_doc = True
                        break
    # Page layout (margins, footer line) only for real Vice Dean letters, never ESSIC
    is_vice_dean_layout = is_strict_vice_dean_doc(doc, input_path)
    if is_vice_dean_layout:
        apply_vice_dean_page_layout(doc)

    # 1. Body paragraphs
    for paragraph in doc.paragraphs:
        _replace_in_paragraph(paragraph, replacement)

    # 2. Body tables
    for table in doc.tables:
        _replace_in_table(table, replacement)

    # 3. Headers and footers across all sections
    for section in doc.sections:
        _replace_in_header_footer(section.header, replacement)
        _replace_in_header_footer(section.footer, replacement)
        _replace_in_header_footer(section.even_page_header, replacement)
        _replace_in_header_footer(section.even_page_footer, replacement)
        _replace_in_header_footer(section.first_page_footer, replacement)

    if is_vice_dean_doc:
        clean_vice_dean_tables(doc, table_values_align=table_values_align)

    doc.save(output_path)


def process_reserve_document(input_path: str, output_path: str, full_code: str, table_values_align: str = "right"):
    """
    Opens a .docx template when reserving a serial number.
    Replaces {{CODE_NUMBER}} with full_code.
    Replaces {{ESSIC}}, {{HUEED}}, {{AIE}} with empty string.
    Replaces all other placeholders ({{SEND_TO}}, {{SUBJECT}}, {{STACK_HOLDER}},
    {{POSITION}}, {{BODY_TEXT}}, {{SENDER}}, {{SENDER_TOP}}, etc.) with an empty single space " ".
    Preserves all paragraphs and layout intact without deleting empty lines.
    """
    import re

    doc = Document(input_path)

    # Guard against text writing over the bottom-left decorative shape in the Vice Dean (HUEED) template.
    # The shape rises up ~150-180 pt from the bottom edge; ensure bottom margin is at least 160 pt.
    is_vice_dean_doc = (
        "vice_dean" in input_path.lower() or "hueed" in input_path.lower() or "csed" in input_path.lower()
    )
    if not is_vice_dean_doc:
        for t in doc.tables:
            for row in t.rows:
                for cell in row.cells:
                    if "وكيل كلية الهندسة" in cell.text:
                        is_vice_dean_doc = True
                        break
    # Page layout (margins, footer line) only for real Vice Dean letters, never ESSIC
    is_vice_dean_layout = is_strict_vice_dean_doc(doc, input_path)
    if is_vice_dean_layout:
        apply_vice_dean_page_layout(doc)

    def _clean_text(text: str):
        if not text:
            return text, False
        modified = False
        if re.search(r"\{\{\s*CODE_NUMBER\s*\}\}", text):
            if full_code.startswith("No."):
                text = re.sub(r"Code\s*No\.?\s*\{\{\s*CODE_NUMBER\s*\}\}", full_code, text, flags=re.IGNORECASE)
            text = re.sub(r"\{\{\s*CODE_NUMBER\s*\}\}", full_code, text)
            modified = True
        for office_tag in ["ESSIC", "HUEED", "CSED", "AIE"]:
            pattern = r"\{\{\s*" + re.escape(office_tag) + r"\s*\}\}"
            if re.search(pattern, text):
                text = re.sub(pattern, "", text)
                modified = True
        if re.search(r"\{\{\s*[A-Za-z0-9_]+\s*\}\}", text):
            text = re.sub(r"\{\{\s*[A-Za-z0-9_]+\s*\}\}", " ", text)
            modified = True
        return text, modified

    def _process_p(p):
        full_text = "".join(r.text for r in p.runs)
        new_text, modified = _clean_text(full_text)
        if modified:
            if p.runs:
                p.runs[0].text = new_text
                for r in p.runs[1:]:
                    r.text = ""

    for p in doc.paragraphs:
        _process_p(p)

    def _process_t(table):
        for row in table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    _process_p(p)
                for nested_table in cell.tables:
                    _process_t(nested_table)

    for table in doc.tables:
        _process_t(table)

    for section in doc.sections:
        for part in [
            section.header,
            section.footer,
            section.even_page_header,
            section.even_page_footer,
            section.first_page_header,
            section.first_page_footer,
        ]:
            if part is not None:
                for p in part.paragraphs:
                    _process_p(p)
                for t in part.tables:
                    _process_t(t)

    if is_vice_dean_doc:
        clean_vice_dean_tables(doc, table_values_align=table_values_align)

    doc.save(output_path)


def update_code_in_docx(file_path: str, old_code: str, new_code: str):
    """
    Replaces old_code with new_code across paragraphs, tables, headers, footers in file_path.
    """
    if not old_code or old_code == new_code or not os.path.exists(file_path):
        return
    doc = Document(file_path)

    def _replace_in_p(p):
        full = "".join(r.text for r in p.runs)
        if old_code in full:
            new_t = full.replace(old_code, new_code)
            if p.runs:
                p.runs[0].text = new_t
                for r in p.runs[1:]:
                    r.text = ""

    def _replace_in_t(table):
        for row in table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    _replace_in_p(p)
                for nested in cell.tables:
                    _replace_in_t(nested)

    for p in doc.paragraphs:
        _replace_in_p(p)
    for t in doc.tables:
        _replace_in_t(t)
    for sec in doc.sections:
        for part in [
            sec.header,
            sec.footer,
            sec.even_page_header,
            sec.even_page_footer,
            sec.first_page_header,
            sec.first_page_footer,
        ]:
            if part is not None:
                for p in part.paragraphs:
                    _replace_in_p(p)
                for t in part.tables:
                    _replace_in_t(t)
    doc.save(file_path)


def format_vice_dean_code_paragraph(paragraph, full_text=None):
    """
    Formats the Vice Dean / CSED code paragraph so that:
      - 'No. X ' is deep blue (#002060)
      - 'ENG.CSED ' is gold (#AD8934)
      - 'DD-MM-YYYY' is deep blue (#002060)
    """
    if full_text is None:
        full_text = "".join(r.text for r in paragraph.runs)

    pattern = re.compile(r"^(.*?\bNo\.?\s*\d+\s+)(ENG\.CSED\s+|CSED\s+)(\d{1,2}-\d{1,2}-\d{4}.*)$", re.IGNORECASE)
    m = pattern.search(full_text.strip())
    if not m:
        return False

    part_no = m.group(1)
    part_office = m.group(2)
    part_date = m.group(3)

    # Preserve leading indentation if any was present in the original paragraph text
    leading_spaces = len(full_text) - len(full_text.lstrip())
    if leading_spaces > 0 and not part_no.startswith(" "):
        part_no = (" " * leading_spaces) + part_no

    for r in list(paragraph.runs):
        paragraph._element.remove(r._element)

    pPr = paragraph._element.get_or_add_pPr()
    existing_rPr = pPr.find(qn("w:rPr"))
    if existing_rPr is not None:
        pPr.remove(existing_rPr)

    def _add_styled_run(text, color_hex, rgb):
        r = paragraph.add_run(text)
        r.font.name = "Arial Unicode MS"
        r.font.size = Pt(11)
        r.bold = True
        r.font.color.rgb = rgb
        rPr = r._r.get_or_add_rPr()
        c_el = rPr.find(qn("w:color"))
        if c_el is not None:
            c_el.set(qn("w:val"), color_hex)
        else:
            c_el = parse_xml(f'<w:color {nsdecls("w")} w:val="{color_hex}"/>')
            rPr.append(c_el)
        for child in list(rPr):
            if "textFill" in child.tag:
                rPr.remove(child)
        w14_fill = parse_xml(
            f'<w14:textFill xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"><w14:solidFill><w14:srgbClr w14:val="{color_hex.upper()}"/></w14:solidFill></w14:textFill>'
        )
        rPr.append(w14_fill)
        return r

    _add_styled_run(part_no, "002060", RGBColor(0x00, 0x20, 0x60))
    _add_styled_run(part_office, "ad8934", RGBColor(0xAD, 0x89, 0x34))
    _add_styled_run(part_date, "002060", RGBColor(0x00, 0x20, 0x60))
    return True


LETTER_FONT = "Times New Roman"
VICE_DEAN_GOLD = "AD8934"


def is_strict_vice_dean_doc(doc, input_path: str) -> bool:
    """
    True only for real Vice Dean letters. (The older check also matched ESSIC letters,
    whose signature mentions "وكيل كلية الهندسة", and gave them the Vice Dean page layout.)
    """
    path = (input_path or "").lower()
    if any(k in path for k in ("vice_dean", "hueed", "csed")):
        return True
    if any(k in path for k in ("essic", "aie")):
        return False
    text = " ".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
    return "وكيل كلية الهندسة" in text and "مدير مركز الخدمات" not in text and "ESSIC" not in text


def apply_vice_dean_page_layout(doc):
    """Bottom margin clear of the corner wave, and a gold double footer line like the side frame."""
    # Same page design on every page: the template had "different odd & even pages" on with an
    # empty even-page header/footer, so page 2 lost its background and footer line.
    doc.settings.odd_and_even_pages_header_footer = False
    for s in doc.sections:
        s.bottom_margin = Pt(150)  # keep text clear of the bottom-left wave graphic (template uses 160)
        s.footer_distance = Pt(48)  # footer line sits just above the contact details
        footer_p = s.footer.paragraphs[0] if s.footer.paragraphs else s.footer.add_paragraph()
        pPr = footer_p._element.get_or_add_pPr()
        for old in pPr.xpath("w:pBdr"):
            pPr.remove(old)
        pBdr = parse_xml(
            f'<w:pBdr {nsdecls("w")}><w:top w:val="double" w:sz="12" w:space="4" w:color="{VICE_DEAN_GOLD}"/></w:pBdr>'
        )
        pPr.insert_element_before(
            pBdr,
            "w:shd",
            "w:tabs",
            "w:suppressAutoHyphens",
            "w:kinsoku",
            "w:wordWrap",
            "w:overflowPunct",
            "w:topLinePunct",
            "w:autoSpaceDE",
            "w:autoSpaceDN",
            "w:bidi",
            "w:adjustRightInd",
            "w:snapToGrid",
            "w:spacing",
            "w:ind",
            "w:contextualSpacing",
            "w:mirrorIndents",
            "w:suppressOverlap",
            "w:jc",
            "w:textDirection",
            "w:textAlignment",
            "w:textboxTightWrap",
            "w:outlineLvl",
            "w:divId",
            "w:cnfStyle",
            "w:rPr",
            "w:sectPr",
            "w:pPrChange",
        )
        # Indent from the left so the line does not cross the decorative corner wave graphic
        ind = pPr.find(qn("w:ind"))
        if ind is None:
            pPr.insert_element_before(
                parse_xml(f'<w:ind {nsdecls("w")} w:left="3400"/>'),
                "w:contextualSpacing",
                "w:mirrorIndents",
                "w:suppressOverlap",
                "w:jc",
                "w:textDirection",
                "w:textAlignment",
                "w:textboxTightWrap",
                "w:outlineLvl",
                "w:divId",
                "w:cnfStyle",
                "w:rPr",
                "w:sectPr",
                "w:pPrChange",
            )
        else:
            ind.set(qn("w:left"), "3400")


def _set_run_font(run, name=LETTER_FONT, size_pt=None):
    """Set the font for Latin *and* Arabic text (Arabic uses the w:cs font in Word)."""
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rFonts.set(qn(attr), name)
    for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:cstheme", "w:eastAsiaTheme", "w:hint"):
        if rFonts.get(qn(attr)) is not None:
            del rFonts.attrib[qn(attr)]
    if size_pt:
        run.font.size = Pt(size_pt)
        for szcs in rPr.findall(qn("w:szCs")):
            rPr.remove(szcs)
        szcs = OxmlElement("w:szCs")
        szcs.set(qn("w:val"), str(int(round(size_pt * 2))))
        rPr.append(szcs)


def _text_width_dxa(doc) -> int:
    s = doc.sections[0]
    return int((s.page_width - s.left_margin - s.right_margin) / 635)  # EMU -> twentieths of a point


def _fit_table_to_text_width(table, width_dxa, equal_columns=False):
    """Make a table exactly as wide as the text area, with no left indent, centred."""
    tblPr = table._element.tblPr
    for name in ("w:tblW", "w:tblInd", "w:jc"):
        for el in tblPr.findall(qn(name)):
            tblPr.remove(el)
    tblPr.append(parse_xml(f'<w:tblW {nsdecls("w")} w:w="{width_dxa}" w:type="dxa"/>'))
    tblPr.append(parse_xml(f'<w:jc {nsdecls("w")} w:val="center"/>'))
    tblPr.append(parse_xml(f'<w:tblInd {nsdecls("w")} w:w="0" w:type="dxa"/>'))
    _normalize_tblPr(tblPr)
    cols = table._element.xpath("./w:tblGrid/w:gridCol")
    if not cols:
        return
    old = [int(c.get(qn("w:w")) or 0) for c in cols]
    total = sum(old) or 1
    new = [width_dxa // len(cols)] * len(cols) if equal_columns else [round(w * width_dxa / total) for w in old]
    for c, w in zip(cols, new):
        c.set(qn("w:w"), str(w))
    for r in table.rows:
        for c, w in zip(r.cells, new):
            tcW = c._tc.get_or_add_tcPr().find(qn("w:tcW"))
            if tcW is not None:
                tcW.set(qn("w:w"), str(w))
                tcW.set(qn("w:type"), "dxa")


# Every logo of every letterhead is 1.4 cm high (EMU); the logo row's height is in twentieths of a point
LOGO_H, ESSIC_LOGO_ROW_H = 504000, 943


def _match_essic_header(table):
    """Give a logo table the same logo and row heights as ESSIC, keeping each logo's proportions."""
    for ext in table._element.xpath(".//wp:inline/wp:extent"):
        cx, cy = int(ext.get("cx")), int(ext.get("cy"))
        h, w = LOGO_H, round(cx * LOGO_H / cy)
        targets = [ext] + ext.getparent().xpath(".//pic:spPr/a:xfrm/a:ext")
        for el in targets:
            el.set("cx", str(w))
            el.set("cy", str(h))
    for trh in table._element.xpath("./w:tr[1]/w:trPr/w:trHeight"):
        trh.set(qn("w:val"), str(ESSIC_LOGO_ROW_H))
        trh.set(qn("w:hRule"), "atLeast")


def polish_vice_dean_letter(doc):
    """Layout and typography fixes for the Vice Dean letter (logos, sender table, fonts, greeting)."""
    width = _text_width_dxa(doc)

    for t in doc.tables:
        if is_body_table(t):
            continue
        xml = t._element.xml
        text = re.sub(r"[\u0640\s\u200e\u200f\u202a-\u202e:：]", "", " ".join(c.text for r in t.rows for c in r.cells))
        # Logo row: centred on the page, each logo centred in its cell
        if "<w:drawing" in xml and len(t.rows) == 1 and len(t.columns) == 3:
            _fit_table_to_text_width(t, width, equal_columns=True)
            _match_essic_header(t)
            for c in t.rows[0].cells:
                for p in c.paragraphs:
                    apply_p_dir_and_align(p, "ltr", "center")
        # Sender / recipient / subject table: same width as the text, a little air inside the gold lines
        elif len(t.rows) == 3 and any(k in text for k in ("الراسل", "المرسل", "الموضوع")):
            _fit_table_to_text_width(t, width)
            for c in t.rows[0].cells:
                for p in c.paragraphs:
                    p.paragraph_format.space_before = Pt(6)
            for c in t.rows[-1].cells:
                for p in c.paragraphs:
                    p.paragraph_format.space_after = Pt(6)
        # Signature: Times New Roman like the rest of the letter
        elif "محمد كمال" in text or "وكيلكلية" in text:
            for r in t.rows:
                for c in r.cells:
                    for p in c.paragraphs:
                        for run in p.runs:
                            _set_run_font(run)

    paras = doc.paragraphs
    # Body text size (12.5 pt for long letters, 14 pt for short ones) = most common size in the body
    sizes = [
        run.font.size.pt
        for p in paras
        if p.style is not None and p.style.name == "Normal"
        for run in p.runs
        if run.font.size and run.text.strip()
    ]
    body_pt = max(set(sizes), key=sizes.count) if sizes else 12.5

    for i, p in enumerate(paras):
        t = p.text
        if "عناية" in t:
            for run in p.runs:
                _set_run_font(run)
            # Breathing room below the sender table's bottom gold line
            p.paragraph_format.space_before = Pt(12)
            if i + 1 < len(paras):  # the position line under the name
                for run in paras[i + 1].runs:
                    _set_run_font(run)
        elif "يسعدنا" in t or "يسرنا" in t:
            # Same font and size as the body; one line at that size
            for run in p.runs:
                _set_run_font(run, size_pt=body_pt)


def _set_paragraph_border(paragraph, side, color=VICE_DEAN_GOLD, size_eighths=12, space_pt=6):
    """Add a single line on one side ('top'/'bottom') of a paragraph, schema-ordered in w:pPr."""
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = pPr.find(qn("w:pBdr"))
    if pBdr is None:
        pBdr = OxmlElement("w:pBdr")
        pPr.insert_element_before(
            pBdr,
            "w:shd",
            "w:tabs",
            "w:suppressAutoHyphens",
            "w:kinsoku",
            "w:wordWrap",
            "w:overflowPunct",
            "w:topLinePunct",
            "w:autoSpaceDE",
            "w:autoSpaceDN",
            "w:bidi",
            "w:adjustRightInd",
            "w:snapToGrid",
            "w:spacing",
            "w:ind",
            "w:contextualSpacing",
            "w:mirrorIndents",
            "w:suppressOverlap",
            "w:jc",
            "w:textDirection",
            "w:textAlignment",
            "w:textboxTightWrap",
            "w:outlineLvl",
            "w:divId",
            "w:cnfStyle",
            "w:rPr",
            "w:sectPr",
            "w:pPrChange",
        )
    for old in pBdr.findall(qn(f"w:{side}")):
        pBdr.remove(old)
    el = OxmlElement(f"w:{side}")
    el.set(qn("w:val"), "single")
    el.set(qn("w:sz"), str(size_eighths))
    el.set(qn("w:space"), str(space_pt))
    el.set(qn("w:color"), color)
    # order inside w:pBdr: top, left, bottom, right, between, bar
    if side == "top":
        pBdr.insert(0, el)
    else:
        pBdr.append(el)


def _polish_aie_header(doc):
    """Logo table: no fill, three logos on one centred line, department name in its own row below."""
    import copy

    for t in doc.tables:
        if is_body_table(t) or len(t.rows) != 1 or len(t.columns) != 3 or "<w:drawing" not in t._element.xml:
            continue
        tbl = t._element
        # 1. Remove the blue fill everywhere in the table
        for shd in tbl.iter(qn("w:shd")):
            shd.set(qn("w:val"), "clear")
            shd.set(qn("w:fill"), "auto")
            shd.set(qn("w:color"), "auto")
        # 2. Move text-only paragraphs (the department name) out of the logo cells
        moved = []
        for c in t.rows[0].cells:
            for p in list(c.paragraphs):
                if "<w:drawing" not in p._p.xml and p.text.strip():
                    moved.append(p._p)
                    p._p.getparent().remove(p._p)
            for p in c.paragraphs:
                apply_p_dir_and_align(p, "ltr", "center")
                p.paragraph_format.space_before = Pt(0)
                p.paragraph_format.space_after = Pt(0)
        _fit_table_to_text_width(t, _text_width_dxa(doc), equal_columns=True)
        _match_essic_header(t)
        if not moved:
            return
        # 3. New full-width row with the name, centred under the middle logo
        tr0 = tbl.findall(qn("w:tr"))[0]
        tr = copy.deepcopy(tr0)
        for tc in tr.findall(qn("w:tc"))[1:]:
            tr.remove(tc)
        tc = tr.find(qn("w:tc"))
        for child in list(tc):
            if child.tag != qn("w:tcPr"):
                tc.remove(child)
        tcPr = tc.find(qn("w:tcPr"))
        tcW = tcPr.find(qn("w:tcW"))
        tcW.set(qn("w:w"), str(_text_width_dxa(doc)))
        tcW.addnext(parse_xml(f'<w:gridSpan {nsdecls("w")} w:val="3"/>'))
        for el in tr.iter(qn("w:trHeight")):
            el.getparent().remove(el)
        for p in moved:
            tc.append(p)
        tr0.addnext(tr)
        from docx.text.paragraph import Paragraph

        for p in moved:
            para = Paragraph(p, None)
            apply_p_dir_and_align(para, "rtl", "center")
            para.paragraph_format.space_before = Pt(2)
            para.paragraph_format.space_after = Pt(0)
        return


def polish_aie_letter(doc):
    """AIE letter: gold lines above and below the sender / recipient / subject block, like the Vice Dean letter."""

    def norm(t):
        return re.sub(r"[\u0640\s\u200e\u200f\u202a-\u202e]", "", t)

    _polish_aie_header(doc)

    paras = doc.paragraphs
    for p in paras:
        if "Code No" in p.text:
            # Physical left edge. RTL + physical 'left' (jc=right with bidi) renders the same in Word and the preview
            apply_p_dir_and_align(p, "rtl", "left")
            break
    first = next((p for p in paras if norm(p.text).startswith("الراسل")), None)
    last = next((p for p in paras if norm(p.text).startswith("الموضوع")), None)
    if first is not None and last is not None:
        _set_paragraph_border(first, "top", space_pt=10)  # air between the line and the text
        _set_paragraph_border(last, "bottom", space_pt=10)
    for p in paras:
        if "عناية" in p.text:
            p.paragraph_format.space_before = Pt(18)  # room below the bottom line
            break


LIST_INDENT_DXA = 425  # 0.75 cm per list level
SIGNATURE_FONT_PT = 12  # standard size for the signature block of an official letter
SIGNATURE_COL_DXA = 6500  # ~11.5 cm: room for the title and the name on one line each


def _fit_signature_cell(table, row, sig_cell):
    """Keep each signature line (title, name) on a single line at the standard size."""
    # 1. Standard signature size: shrink anything larger than 12 pt (never enlarge).
    for p in sig_cell.paragraphs:
        for run in p.runs:
            if run.font.size is None or run.font.size.pt > SIGNATURE_FONT_PT:
                run.font.size = Pt(SIGNATURE_FONT_PT)
                rPr = run._element.get_or_add_rPr()
                for szcs in rPr.findall(qn("w:szCs")):
                    rPr.remove(szcs)
                szcs = OxmlElement("w:szCs")
                szcs.set(qn("w:val"), str(SIGNATURE_FONT_PT * 2))
                rPr.append(szcs)

    # 2. Widen the signature column, taking the space from the empty column beside it.
    cells = row.cells
    grid_cols = table._element.xpath("./w:tblGrid/w:gridCol")
    if len(cells) == 2 and len(grid_cols) == 2:
        sig_idx = 1 if cells[1] is sig_cell or cells[1]._tc is sig_cell._tc else 0
        total = sum(int(g.get(qn("w:w")) or 0) for g in grid_cols) or 9020
        sig_w = min(SIGNATURE_COL_DXA, total - 1000)
        widths = [0, 0]
        widths[sig_idx], widths[1 - sig_idx] = sig_w, total - sig_w
        for g, w in zip(grid_cols, widths):
            g.set(qn("w:w"), str(w))
        for r in table.rows:
            for c, w in zip(r.cells, widths):
                tcPr = c._tc.get_or_add_tcPr()
                tcW = tcPr.find(qn("w:tcW"))
                if tcW is None:
                    tcW = OxmlElement("w:tcW")
                    tcPr.insert(0, tcW)
                tcW.set(qn("w:w"), str(w))
                tcW.set(qn("w:type"), "dxa")

    # 3. Ask Word not to wrap the signature lines.
    tcPr = sig_cell._tc.get_or_add_tcPr()
    if tcPr.find(qn("w:noWrap")) is None:
        nw = OxmlElement("w:noWrap")
        anchor = tcPr.find(qn("w:tcMar"))
        if anchor is None:
            anchor = tcPr.find(qn("w:vAlign"))
        if anchor is not None:
            anchor.addprevious(nw)
        else:
            tcPr.append(nw)


def enhance_signature_table(table):
    """
    Enhances the signature table layout:
    1. Ensures w:bidiVisual is applied so the signature column (col 1) is physically on the LEFT in RTL documents.
    2. Applies w:cantSplit to table row(s) to prevent breaking across page boundaries.
    3. Adds cell top breathing space (w:tcMar top="160" / 8 pt).
    4. Sets generous space_before="1080" (54 pt / ~1.9 cm) ON TOP of the signature block (above job title)
       specifically to provide ample space for physical pen signature and official stamp while keeping 1-page fit.
    5. Keeps the person's name directly attached below the job title with no gap (space_before="0").
    6. Any intermediate title paragraphs get clean spacing and w:keepNext.
    """
    tblPr = table._element.xpath("w:tblPr")
    if tblPr and not tblPr[0].xpath("w:bidiVisual"):
        tblPr[0].append(parse_xml(f"<w:bidiVisual {nsdecls('w')}/>"))

    for r in table.rows:
        trPr = r._tr.get_or_add_trPr()
        for trh in trPr.xpath("w:trHeight"):
            trPr.remove(trh)
        if not trPr.xpath("w:cantSplit"):
            trPr.append(parse_xml(f"<w:cantSplit {nsdecls('w')}/>"))

        # In the signature cell (col 1 if 2 columns, or cell with text):
        sig_cell = None
        if len(r.cells) >= 2 and r.cells[1].text.strip():
            sig_cell = r.cells[1]
        elif len(r.cells) == 1 and r.cells[0].text.strip():
            sig_cell = r.cells[0]

        if sig_cell is not None:
            _fit_signature_cell(table, r, sig_cell)
            tcPr = sig_cell._tc.get_or_add_tcPr()

            # Add compact cell margins for breathing space without excessive height
            tcMar = tcPr.find(qn("w:tcMar"))
            if tcMar is not None:
                tcPr.remove(tcMar)
            tcMar = parse_xml(
                f'<w:tcMar {nsdecls("w")}><w:top w:w="80" w:type="dxa"/><w:bottom w:w="80" w:type="dxa"/><w:left w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tcMar>'
            )
            tcPr.append(tcMar)

            paragraphs = sig_cell.paragraphs
            if len(paragraphs) == 1:
                p = paragraphs[0]
                pPr = p._p.get_or_add_pPr()
                for old in list(pPr):
                    if old.tag.endswith(("spacing", "keepNext")):
                        pPr.remove(old)
                kn = parse_xml(f"<w:keepNext {nsdecls('w')}/>")
                sp = parse_xml(
                    f'<w:spacing {nsdecls("w")} w:before="680" w:after="20" w:line="240" w:lineRule="auto"/>'
                )
                pPr.insert_element_before(
                    kn,
                    "w:keepLines",
                    "w:pageBreakBefore",
                    "w:framePr",
                    "w:widowControl",
                    "w:numPr",
                    "w:pBdr",
                    "w:shd",
                    "w:tabs",
                    "w:bidi",
                    "w:spacing",
                    "w:ind",
                    "w:jc",
                    "w:rPr",
                    "w:sectPr",
                )
                pPr.insert_element_before(sp, "w:ind", "w:jc", "w:rPr", "w:sectPr")
            elif len(paragraphs) >= 2:
                # 1. Top paragraph (Job Title): generous space ON TOP of the signature block for physical pen signature & official stamp
                p_top = paragraphs[0]
                pPr_top = p_top._p.get_or_add_pPr()
                for old in list(pPr_top):
                    if old.tag.endswith(("spacing", "keepNext")):
                        pPr_top.remove(old)
                # 680 dxa = 34 pt = ~1.2 cm ample dedicated space on top of the signature block for signing and stamping while fitting on 1 page
                kn_top = parse_xml(f"<w:keepNext {nsdecls('w')}/>")
                sp_top = parse_xml(
                    f'<w:spacing {nsdecls("w")} w:before="680" w:after="20" w:line="240" w:lineRule="auto"/>'
                )
                pPr_top.insert_element_before(
                    kn_top,
                    "w:keepLines",
                    "w:pageBreakBefore",
                    "w:framePr",
                    "w:widowControl",
                    "w:numPr",
                    "w:pBdr",
                    "w:shd",
                    "w:tabs",
                    "w:bidi",
                    "w:spacing",
                    "w:ind",
                    "w:jc",
                    "w:rPr",
                    "w:sectPr",
                )
                pPr_top.insert_element_before(sp_top, "w:ind", "w:jc", "w:rPr", "w:sectPr")

                # 2. Middle paragraphs (if multiple titles like in ESSIC): directly attached below
                for p_mid in paragraphs[1:-1]:
                    pPr_mid = p_mid._p.get_or_add_pPr()
                    for old in list(pPr_mid):
                        if old.tag.endswith(("spacing", "keepNext")):
                            pPr_mid.remove(old)
                    kn_mid = parse_xml(f"<w:keepNext {nsdecls('w')}/>")
                    sp_mid = parse_xml(
                        f'<w:spacing {nsdecls("w")} w:before="0" w:after="20" w:line="240" w:lineRule="auto"/>'
                    )
                    pPr_mid.insert_element_before(
                        kn_mid,
                        "w:keepLines",
                        "w:pageBreakBefore",
                        "w:framePr",
                        "w:widowControl",
                        "w:numPr",
                        "w:pBdr",
                        "w:shd",
                        "w:tabs",
                        "w:bidi",
                        "w:spacing",
                        "w:ind",
                        "w:jc",
                        "w:rPr",
                        "w:sectPr",
                    )
                    pPr_mid.insert_element_before(sp_mid, "w:ind", "w:jc", "w:rPr", "w:sectPr")

                # 3. Last paragraph (Person Name): directly attached right under the title (no gap, Option 1)
                p_name = paragraphs[-1]
                pPr_name = p_name._p.get_or_add_pPr()
                for old in list(pPr_name):
                    if old.tag.endswith(("spacing", "keepNext")):
                        pPr_name.remove(old)
                sp_name = parse_xml(
                    f'<w:spacing {nsdecls("w")} w:before="0" w:after="20" w:line="240" w:lineRule="auto"/>'
                )
                pPr_name.insert_element_before(sp_name, "w:ind", "w:jc", "w:rPr", "w:sectPr")


BODY_TABLE_MARKER = "BODY_TABLE"

_TBLPR_ORDER = [
    "tblStyle",
    "tblpPr",
    "tblOverlap",
    "bidiVisual",
    "tblStyleRowBandSize",
    "tblStyleColBandSize",
    "tblW",
    "jc",
    "tblCellSpacing",
    "tblInd",
    "tblBorders",
    "shd",
    "tblLayout",
    "tblCellMar",
    "tblLook",
    "tblCaption",
    "tblDescription",
]


def _normalize_tblPr(tblPr):
    """Keep one of each child, in the order the OOXML schema requires (last value wins)."""
    latest = {}
    for child in list(tblPr):
        latest[child.tag.split("}")[-1]] = child
        tblPr.remove(child)
    for name in _TBLPR_ORDER:
        if name in latest:
            tblPr.append(latest.pop(name))
    for child in latest.values():
        tblPr.append(child)


def is_body_table(table) -> bool:
    """True for tables the user inserted into the letter body (never restyled by cleanup)."""
    tblPr = table._element.tblPr
    cap = tblPr.find(qn("w:tblCaption")) if tblPr is not None else None
    return cap is not None and cap.get(qn("w:val")) == BODY_TABLE_MARKER


def clean_vice_dean_tables(doc, table_values_align: str = "right"):
    """
    Cleans up Vice Dean document tables to ensure:
    1. No blue shading (cadfff) or white borders in Table 0, Table 1, Table 2.
    2. Table 1 values (Column 0: Sender, Recipient, Subject) alignment is configurable (default: right)
       and colored in gold (#AD8934), with any blue font (081F5C) or underlines removed.
    3. Paragraph 1 (Code paragraph) has No. X & Date in deep blue (#002060) and ENG.CSED in gold (#AD8934).
    """
    val_align = (table_values_align or "right").lower()

    for _t_idx, t in enumerate(doc.tables):
        if is_body_table(t):
            continue
        tblPr = t._element.tblPr
        shd = tblPr.find(qn("w:shd"))
        if shd is not None:
            tblPr.remove(shd)

        # Check if table is metadata table (الراسل, المرسل إليه, الموضوع)
        is_metadata_tbl = False
        if len(t.rows) == 3 and len(t.columns) == 2:
            t_text_clean = re.sub(
                r"[\u0640\s\u200e\u200f\u202a-\u202e\:\：]", "", " ".join(c.text for r in t.rows for c in r.cells)
            )
            if any(k in t_text_clean for k in ["الراسل", "المرسل", "SENDER_TOP", "SEND_TO", "SUBJECT", "الموضوع"]):
                is_metadata_tbl = True

        # Table 0 (Header/Logo) and Table 2 (Signature) should have nil borders
        if not is_metadata_tbl:
            bdr = tblPr.find(qn("w:tblBorders"))
            if bdr is not None:
                tblPr.remove(bdr)
            new_bdr = parse_xml(
                f"<w:tblBorders {nsdecls('w')}>"
                f'  <w:top w:val="nil"/>'
                f'  <w:left w:val="nil"/>'
                f'  <w:bottom w:val="nil"/>'
                f'  <w:right w:val="nil"/>'
                f'  <w:insideH w:val="nil"/>'
                f'  <w:insideV w:val="nil"/>'
                f"</w:tblBorders>"
            )
            tblPr.append(new_bdr)
            for row in t.rows:
                for cell in row.cells:
                    tcPr = cell._tc.get_or_add_tcPr()
                    tcShd = tcPr.find(qn("w:shd"))
                    if tcShd is not None:
                        tcPr.remove(tcShd)
                    tcBdr = tcPr.find(qn("w:tcBorders"))
                    if tcBdr is not None:
                        tcPr.remove(tcBdr)

            # If signature table (col 0 empty, col 1 has signature text), apply signature layout enhancements
            if len(t.columns) == 2:
                for row in t.rows:
                    if len(row.cells) == 2 and not row.cells[0].text.strip() and row.cells[1].text.strip():
                        enhance_signature_table(t)
                        break

        elif is_metadata_tbl:
            # Table 1: Metadata table (الراسل, المرسل إليه, الموضوع)
            bdr = tblPr.find(qn("w:tblBorders"))
            if bdr is not None:
                tblPr.remove(bdr)
            new_bdr = parse_xml(
                f"<w:tblBorders {nsdecls('w')}>"
                f'  <w:top w:val="nil"/>'
                f'  <w:left w:val="nil"/>'
                f'  <w:bottom w:val="nil"/>'
                f'  <w:right w:val="nil"/>'
                f'  <w:insideH w:val="nil"/>'
                f'  <w:insideV w:val="nil"/>'
                f"</w:tblBorders>"
            )
            tblPr.append(new_bdr)

            for r_idx in range(3):
                row_el = t.rows[r_idx]._tr
                trPr = row_el.get_or_add_trPr()
                for trh in trPr.xpath("w:trHeight"):
                    trPr.remove(trh)
                trPr.append(parse_xml(f'<w:trHeight {nsdecls("w")} w:val="360" w:hRule="atLeast"/>'))
                for c_idx in range(2):
                    cell = t.cell(r_idx, c_idx)
                    tcPr = cell._tc.get_or_add_tcPr()
                    tcShd = tcPr.find(qn("w:shd"))
                    if tcShd is not None:
                        tcPr.remove(tcShd)
                    tcBdr = tcPr.find(qn("w:tcBorders"))
                    if tcBdr is not None:
                        tcPr.remove(tcBdr)
                    tcMar = tcPr.find(qn("w:tcMar"))
                    if tcMar is not None:
                        tcPr.remove(tcMar)
                    tcPr.append(
                        parse_xml(
                            f'<w:tcMar {nsdecls("w")}><w:top w:w="40" w:type="dxa"/><w:bottom w:w="40" w:type="dxa"/><w:left w:w="60" w:type="dxa"/><w:right w:w="60" w:type="dxa"/></w:tcMar>'
                        )
                    )

                    top_val = "single" if r_idx == 0 else "nil"
                    top_color = "ad8934" if r_idx == 0 else "auto"
                    top_sz = "16" if r_idx == 0 else "0"

                    bottom_val = "single" if r_idx == 2 else "nil"
                    bottom_color = "ad8934" if r_idx == 2 else "auto"
                    bottom_sz = "16" if r_idx == 2 else "0"

                    new_tcBdr = parse_xml(
                        f"<w:tcBorders {nsdecls('w')}>"
                        f'  <w:top w:val="{top_val}" w:color="{top_color}" w:sz="{top_sz}" w:space="0" w:shadow="0" w:frame="0"/>'
                        f'  <w:left w:val="nil"/>'
                        f'  <w:bottom w:val="{bottom_val}" w:color="{bottom_color}" w:sz="{bottom_sz}" w:space="0" w:shadow="0" w:frame="0"/>'
                        f'  <w:right w:val="nil"/>'
                        f"</w:tcBorders>"
                    )
                    tcPr.append(new_tcBdr)

                    for p in cell.paragraphs:
                        pPr = p._p.get_or_add_pPr()
                        sp = pPr.find(qn("w:spacing"))
                        if sp is not None:
                            pPr.remove(sp)
                        pPr.insert_element_before(
                            parse_xml(
                                f'<w:spacing {nsdecls("w")} w:before="0" w:after="20" w:line="240" w:lineRule="auto"/>'
                            ),
                            "w:ind",
                            "w:jc",
                            "w:rPr",
                        )

                    if c_idx == 1:
                        # Label column: always right-aligned (RTL)
                        for p in cell.paragraphs:
                            apply_p_dir_and_align(p, "rtl", "right")
                    else:
                        # Value column: configurable alignment (default: left)
                        for p in cell.paragraphs:
                            if val_align == "right":
                                apply_p_dir_and_align(p, "rtl", "right")
                            elif val_align == "left":
                                apply_p_dir_and_align(p, "ltr", "left")
                            else:  # 'auto'
                                p_txt = p.text
                                has_ar = bool(re.search(r"[\u0600-\u06FF]", p_txt))
                                if has_ar:
                                    apply_p_dir_and_align(p, "rtl", "right")
                                else:
                                    apply_p_dir_and_align(p, "ltr", "left")

                            # Value column: set font color to gold (#AD8934) and remove underline/blue
                            for r in p.runs:
                                r.font.color.rgb = RGBColor(0xAD, 0x89, 0x34)
                                rPr = r._r.get_or_add_rPr()
                                c_el = rPr.find(qn("w:color"))
                                if c_el is not None:
                                    c_el.set(qn("w:val"), "ad8934")
                                u_el = rPr.find(qn("w:u"))
                                if u_el is not None:
                                    rPr.remove(u_el)
                                for child in list(rPr):
                                    if "textFill" in child.tag:
                                        rPr.remove(child)
                                w14_fill = parse_xml(
                                    '<w14:textFill xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"><w14:solidFill><w14:srgbClr w14:val="AD8934"/></w14:solidFill></w14:textFill>'
                                )
                                rPr.append(w14_fill)
                                if val_align == "right":
                                    apply_run_rtl_and_lang(r, is_rtl=True)
                                elif val_align == "left":
                                    apply_run_rtl_and_lang(r, is_rtl=False)

    # Style code paragraph: No. X and Date in deep blue (#002060), ENG.CSED in gold (#AD8934)
    for p in doc.paragraphs[:5]:
        p_text = p.text
        if "ENG.CSED" in p_text or "No." in p_text or "{{CODE_NUMBER}}" in p_text:
            if format_vice_dean_code_paragraph(p, p_text):
                break


CLOSING_KEYS = ("وتفضلوا بقبول", "وتفضلوا بقبول فائق الاحترام")
SIGNATURE_KEYS = ("محمد كمال", "وكيل كلية", "رئيس قسم", "مدير مركز", "عميد كلية", "{{SENDER}}", "SENDER}}")


def _body_blocks(doc):
    return [el for el in doc.element.body.iterchildren() if el.tag in (qn("w:p"), qn("w:tbl"))]


def _el_text(el):
    return "".join(t.text or "" for t in el.iter(qn("w:t")))


def remove_closing_line(doc):
    """Remove the fixed closing line («وتفضلوا بقبول فائق الاحترام والتقدير»)."""
    for el in _body_blocks(doc):
        if el.tag == qn("w:p") and any(k in _el_text(el) for k in CLOSING_KEYS):
            el.getparent().remove(el)


def remove_signature_block(doc):
    """Remove the signature (title + name) that follows the closing line, paragraph or table."""
    blocks = _body_blocks(doc)
    start = next((i for i, el in enumerate(blocks) if any(k in _el_text(el) for k in CLOSING_KEYS)), None)
    if start is None:
        # no closing line: only look at the last few blocks
        start = max(0, len(blocks) - 8)
    for el in blocks[start:]:
        txt = _el_text(el)
        if any(k in txt for k in CLOSING_KEYS):
            continue
        if any(k in txt for k in SIGNATURE_KEYS) and el.getparent() is not None:
            el.getparent().remove(el)


CLOSING_COLOR = RGBColor(0xB4, 0x87, 0x1A)  # colour of «وتفضلوا بقبول فائق الاحترام والتقدير»
FIXED_LINE_PT = 14  # greeting and closing line
ADDRESSEE_SPACE_PT = 18  # gap between the sender table and «عناية السيد»


def _signature_tables(doc):
    """The template's signature table(s): two columns, no logos, not the sender table, not a user table."""
    out = []
    for t in doc.tables:
        if is_body_table(t) or len(t.rows) != 1 or len(t.columns) != 2 or "<w:drawing" in t._element.xml:
            continue
        out.append(t)
    return out


def _set_bold(run, bold=True):
    run.font.bold = bold
    run.font.cs_bold = bold  # Arabic glyphs follow the complex-script flag


def set_employee_signature(doc, title="", name=""):
    """Internal letter: the employee signs in the manager's place, in the same layout
    (same cell, colour and size): intro line, title, name."""
    lines = [l for l in ("مقدمه لسيادتكم", title, name) if l]
    for t in _signature_tables(doc):
        cell = next((c for r in t.rows for c in r.cells if c.text.strip()), None)
        if cell is None:
            continue
        paras = [p for p in cell.paragraphs if p.text.strip()]
        model = copy.deepcopy(paras[-1]._p)
        for p in cell.paragraphs[1:]:
            p._p.getparent().remove(p._p)
        first = cell.paragraphs[0]._p
        for line in lines:
            new = copy.deepcopy(model)
            first.addprevious(new)
            para = Paragraph(new, cell)
            for r in para.runs[1:]:
                r._r.getparent().remove(r._r)
            para.runs[0].text = line
        first.getparent().remove(first)
        return


def apply_letter_typography(doc, has_fixed_lines=True):
    """Rules shared by every office, applied last: one font, bold signature, matching greeting and
    closing lines, and room between the sender table and «عناية السيد»."""
    # 1. Times New Roman everywhere (body, tables, header and footer)
    parts = [doc.element.body]
    for s in doc.sections:
        for hf in (
            s.header,
            s.footer,
            s.first_page_header,
            s.first_page_footer,
            s.even_page_header,
            s.even_page_footer,
        ):
            if not hf.is_linked_to_previous:
                parts.append(hf._element)
    for part in parts:
        for r in part.iter(qn("w:r")):
            _set_run_font(Run(r, None))

    # The templates' own tables (logos, sender, signature) carry a light blue table fill: remove it.
    # Tables the user added keep their colours.
    for t in doc.tables:
        if not is_body_table(t):
            for shd in t._element.xpath("./w:tblPr/w:shd | ./w:tr/w:tblPrEx/w:shd"):
                shd.getparent().remove(shd)

    # 2. Signature in bold
    for t in _signature_tables(doc):
        for r in t._element.iter(qn("w:r")):
            _set_bold(Run(r, None))

    if not has_fixed_lines:
        return  # free-form letter: greeting, addressee and closing line were removed

    # 3. Greeting and closing line: same colour, size and weight
    paras = doc.paragraphs
    greeting = next((p for p in paras if "تحية طيبة" in p.text), None)
    closing = next((p for p in reversed(paras) if any(k in p.text for k in CLOSING_KEYS)), None)
    for p in (greeting, closing):
        if p is None:
            continue
        for run in p.runs:
            _set_run_font(run, size_pt=FIXED_LINE_PT)
            _set_bold(run)
            for fill in run._r.xpath('./w:rPr/*[local-name()="textFill"]'):
                fill.getparent().remove(fill)  # would override the colour below
            for c in run._r.xpath("./w:rPr/w:color"):
                c.getparent().remove(c)  # drop theme colour attributes too
            run.font.color.rgb = CLOSING_COLOR

    # 4. Space above «عناية السيد»
    for p in paras:
        if p.text.strip(" \u202a\u202b\u202c").startswith("عناية"):
            p.paragraph_format.space_before = Pt(ADDRESSEE_SPACE_PT)
            break

    # 5. One centre line: addressee, position, greeting and closing on the middle of the text area
    #    (the ESSIC template indents the addressee, which pushed it off centre)
    start = next((i for i, p in enumerate(paras) if p.text.strip(" \u202a\u202b\u202c").startswith("عناية")), None)
    end = next((i for i, p in enumerate(paras) if "تحية طيبة" in p.text), None)
    block = paras[start : end + 1] if start is not None and end is not None and start <= end <= start + 4 else []
    for p in block + ([closing] if closing is not None else []):
        pPr = p._p.get_or_add_pPr()
        for ind in pPr.findall(qn("w:ind")):
            pPr.remove(ind)
        # explicit zeros: the paragraph style may carry an indent of its own
        pPr.insert_element_before(
            parse_xml(f'<w:ind {nsdecls("w")} w:left="0" w:right="0" w:firstLine="0"/>'),
            "w:contextualSpacing",
            "w:mirrorIndents",
            "w:suppressOverlap",
            "w:jc",
            "w:textDirection",
            "w:textAlignment",
            "w:textboxTightWrap",
            "w:outlineLvl",
            "w:divId",
            "w:cnfStyle",
            "w:rPr",
            "w:sectPr",
            "w:pPrChange",
        )
        apply_p_dir_and_align(p, "rtl", "center")
        for run in reversed(p.runs):  # trailing spaces count in a centred line
            run_text = run.text.rstrip(" ")
            if run_text != run.text:
                run.text = run_text
            if run_text:
                break


def fit_essic_sender_table(doc):
    """The ESSIC sender table is wider than the text area: bring it back between the margins."""
    for t in doc.tables:
        text = re.sub(r"[\u0640\s]", "", " ".join(c.text for r in t.rows for c in r.cells))
        if is_body_table(t) or len(t.rows) != 3 or len(t.columns) != 2 or "الراسل" not in text:
            continue
        cols = t._element.xpath("./w:tblGrid/w:gridCol")
        width, label = _text_width_dxa(doc), int(cols[1].get(qn("w:w")))
        cols[0].set(qn("w:w"), str(width - label))  # the label column keeps its width
        _fit_table_to_text_width(t, width)
        return


def _has_visual(p):
    """True if a text-less paragraph holds an inserted picture."""
    x = p._p
    # Only real pictures (a blip = embedded image). Decorative line shapes in the templates
    # stay subject to the cleanup, as before.
    return bool(x.xpath('.//w:drawing[.//*[local-name()="blip"]]'))


_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_DATA_URL_RE = re.compile(
    r'src\s*=\s*["\']data:image/(png|jpe?g|gif|bmp|webp);base64,([A-Za-z0-9+/=\s]+)["\']', re.IGNORECASE
)
MAX_IMAGE_WIDTH_IN = 6.0  # never wider than the text area


def _css_px(tag, prop):
    m = re.search(rf'(?:^|[;"\'\s]){prop}\s*:\s*([\d.]+)\s*px', tag, re.IGNORECASE)
    if not m:
        m = re.search(rf'\b{prop}\s*=\s*["\']?([\d.]+)', tag, re.IGNORECASE)
    try:
        return float(m.group(1)) if m else None
    except ValueError:
        return None


def extract_inline_images(html_text, image_paths, image_sizes):
    """Replace every <img src="data:..."> in the body with its own {{IMAGE_N}} paragraph.
    Size comes from the image's width in the editor (CSS px, 96 per inch); the height follows
    the picture's real aspect ratio. Returns (new_html, temp_files)."""
    import base64
    import tempfile

    temp_files = []

    def repl(m):
        tag = m.group(0)
        d = _DATA_URL_RE.search(tag)
        if not d:
            return ""  # remote/blob images cannot be embedded
        try:
            data = base64.b64decode(re.sub(r"\s+", "", d.group(2)))
        except Exception:
            return ""
        ext = "jpg" if d.group(1).lower().startswith("jp") else d.group(1).lower()
        fd, path = tempfile.mkstemp(suffix="." + ext)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        temp_files.append(path)
        w_px = _css_px(tag, "width")
        w_in = min(MAX_IMAGE_WIDTH_IN, w_px / 96.0) if w_px else 3.0
        image_paths.append(path)
        image_sizes.append({"width": round(w_in, 2), "height": 0})  # 0 = keep aspect ratio
        return '</p><p style="text-align: center;">{{IMAGE_%d}}</p><p>' % len(image_paths)

    new_html = _IMG_TAG_RE.sub(repl, html_text)
    new_html = re.sub(r"<p[^>]*>\s*</p>", "", new_html)
    return new_html, temp_files


def extract_html_tables(html_text: str, start_index: int = 1):
    """
    Pull every top-level <table> out of rich-editor HTML (e.g. pasted from Word,
    Excel or a web page) and replace it with a {{TABLE_N}} placeholder paragraph,
    so it is rendered as a real Word table by the existing TABLE_N mechanism.

    Returns (new_html, tables, designs) where tables is a list of row lists of cell text.
    Rows are padded so every row has the same number of cells.
    """
    from html.parser import HTMLParser

    if not html_text or "<table" not in html_text.lower():
        return html_text, [], []

    class _TableParser(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.rows, self.row, self.cell = [], None, None
            self.depth = 0  # nested-table depth inside the outer table
            self.colspan = 1
            self.skip = 0  # inside <style>/<script>

        def handle_starttag(self, tag, attrs):
            if tag in ("style", "script"):
                self.skip += 1
            elif tag == "table":
                self.depth += 1
            elif self.depth == 1 and tag == "tr":
                self.row = []
            elif self.depth == 1 and tag in ("td", "th"):
                if self.row is None:
                    self.row = []
                self.cell = []
                try:
                    self.colspan = max(1, min(50, int(dict(attrs).get("colspan") or 1)))
                except ValueError:
                    self.colspan = 1
            elif tag in ("br", "p", "div", "li") and self.cell is not None and self.cell:
                self.cell.append(" ")

        def handle_endtag(self, tag):
            if tag in ("style", "script"):
                self.skip = max(0, self.skip - 1)
            elif tag == "table":
                self.depth -= 1
            elif self.depth == 1 and tag in ("td", "th") and self.cell is not None:
                text = re.sub(r"\s+", " ", "".join(self.cell).replace("\xa0", " ")).strip()
                self.row.append(text)
                self.row.extend([""] * (self.colspan - 1))
                self.cell = None
            elif self.depth == 1 and tag == "tr" and self.row is not None:
                if self.row:
                    self.rows.append(self.row)
                self.row = None

        def handle_data(self, data):
            if self.cell is not None and not self.skip:
                self.cell.append(data)

    # Find top-level <table>...</table> spans (handles nested tables).
    spans, depth, start = [], 0, None
    for m in re.finditer(r"<table\b[^>]*>|</table\s*>", html_text, flags=re.IGNORECASE):
        if m.group(0)[1] != "/":
            if depth == 0:
                start = m.start()
            depth += 1
        elif depth > 0:
            depth -= 1
            if depth == 0:
                spans.append((start, m.end()))

    tables, designs, out, last = [], [], [], 0
    for s, e in spans:
        parser = _TableParser()
        parser.feed(html_text[s:e])
        parser.close()
        design = re.search(r'^<table\b[^>]*data-design="(\w*)"', html_text[s:e], flags=re.IGNORECASE)
        # Pasted tables often carry empty rows; a table made in the editor may be meant to stay empty
        rows = [r for r in parser.rows if design or any(c for c in r)]
        out.append(html_text[last:s])
        if rows:
            width = max(len(r) for r in rows)
            rows = [r + [""] * (width - len(r)) for r in rows]
            tables.append(rows)
            designs.append(design.group(1) if design else "")
            out.append(f'<p dir="rtl" style="text-align: center;">{{{{TABLE_{start_index + len(tables) - 1}}}}}</p>')
        last = e
    out.append(html_text[last:])
    return "".join(out), tables, designs


DEFAULT_TABLE_STYLE = {
    "header_bg": "343176",
    "header_color": "FFFFFF",
    "body_bg": "F4F6F9",
    "body_color": "000000",
    "border_color": "343176",
    "border_size": 4,
    "font_size": 0,
    "align": "center",
    "header_row": True,
    "header_bold": True,
    "full_width": True,
}


# "Design" choices of a table inserted in the letter editor (no entry = the default navy header)
EDITOR_TABLE_DESIGNS = {
    "gold": {"header_bg": "AD8934", "border_color": "AD8934", "body_bg": "FFFFFF"},
    "plain": {"header_bg": "FFFFFF", "header_color": "000000", "body_bg": "FFFFFF", "border_color": "000000"},
    "clear": {
        "header_bg": "FFFFFF",
        "header_color": "000000",
        "body_bg": "FFFFFF",
        "border_size": 0,
        "header_bold": False,
    },
}


def normalize_table_style(raw) -> dict:
    """Validate one table-design dict from the form; unknown/invalid values fall back to defaults."""
    style = dict(DEFAULT_TABLE_STYLE)
    if not isinstance(raw, dict):
        return style

    def color(v, default):
        v = str(v or "").strip().lstrip("#")
        return v.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", v) else default

    for key in ("header_bg", "header_color", "body_bg", "body_color", "border_color"):
        if key in raw:
            style[key] = color(raw.get(key), style[key])
    try:
        # border width in eighths of a point (Word's w:sz); 0 = no borders
        style["border_size"] = max(0, min(48, int(float(raw.get("border_size", style["border_size"])))))
    except (TypeError, ValueError):
        pass
    try:
        fs = float(raw.get("font_size", 0) or 0)
        style["font_size"] = fs if 6 <= fs <= 36 else 0
    except (TypeError, ValueError):
        pass
    if raw.get("align") in ("center", "right", "left"):
        style["align"] = raw["align"]
    for key in ("header_row", "header_bold", "full_width"):
        if key in raw:
            style[key] = bool(raw[key]) and raw[key] not in ("0", "false", "off")
    return style


def replace_placeholders(
    input_path: str,
    output_path: str,
    replacements: dict,
    remove_manager_sig: bool = False,
    tables_data: list = None,
    image_paths: list = None,
    table_data: list = None,
    image_sizes: list = None,
    remove_header_table: bool = False,
    table_values_align: str = "right",
    **kwargs,
):
    """
    Opens a .docx file, replaces multiple occurrences of keys in `replacements` dict
    with their corresponding values, and saves to output_path.
    If remove_manager_sig is True, it removes the hardcoded manager signature lines.
    If remove_header_table is True, it removes the metadata table (الراسل/المرسل إليه/الموضوع).
    table_values_align controls the alignment of values inside the metadata table ('left', 'right', 'auto').
    """
    if tables_data is None and table_data is not None:
        tables_data = table_data
    table_styles = kwargs.get("table_styles") or []
    if not isinstance(table_styles, list):
        table_styles = []

    # Tables pasted straight into the rich body editor arrive as raw HTML <table>s,
    # which the body HTML parser cannot render. Convert them to {{TABLE_N}} entries
    # appended after any tables built with the table builder.
    body_html = replacements.get("{{BODY_TEXT}}")
    if body_html and "<" in body_html:
        # Content pasted from Word/Excel carries <style> blocks and comments that
        # would otherwise leak into the letter as visible text.
        cleaned = re.sub(r"<(style|script|xml)\b[^>]*>.*?</\1\s*>", "", body_html, flags=re.IGNORECASE | re.DOTALL)
        cleaned = re.sub(r"<!--.*?-->", "", cleaned, flags=re.DOTALL)
        cleaned = re.sub(r"<o:p>\s*</o:p>", "", cleaned, flags=re.IGNORECASE)
        if cleaned != body_html:
            replacements = dict(replacements)
            replacements["{{BODY_TEXT}}"] = body_html = cleaned
    if body_html and "<table" in body_html.lower():
        tables_data = list(tables_data or [])
        new_body, pasted_tables, designs = extract_html_tables(body_html, start_index=len(tables_data) + 1)
        if pasted_tables:
            replacements = dict(replacements)
            replacements["{{BODY_TEXT}}"] = new_body
            # Design chosen in the editor; tables from the table builder keep their own
            first = len(tables_data)
            kwargs["table_styles"] = (table_styles + [None] * first)[:first] + [
                EDITOR_TABLE_DESIGNS.get(d) for d in designs
            ]
            tables_data.extend(pasted_tables)

    # Images inserted straight into the editor travel inside the body as data: URLs.
    # Turn each one into an {{IMAGE_N}} placeholder backed by a temp file.
    inline_image_files = []
    if body_html and "<img" in body_html.lower():
        image_paths = list(image_paths or [])
        image_sizes = list(image_sizes or [])
        image_sizes += [None] * (len(image_paths) - len(image_sizes))
        new_body, inline_image_files = extract_inline_images(body_html, image_paths, image_sizes)
        replacements = dict(replacements)
        replacements["{{BODY_TEXT}}"] = body_html = new_body
    try:
        _replace_placeholders_doc(
            input_path,
            output_path,
            replacements,
            remove_manager_sig,
            tables_data,
            image_paths,
            table_data,
            image_sizes,
            remove_header_table,
            table_values_align,
            **kwargs,
        )
    finally:
        for f in inline_image_files:
            try:
                os.remove(f)
            except OSError:
                pass


def _replace_placeholders_doc(
    input_path,
    output_path,
    replacements,
    remove_manager_sig,
    tables_data,
    image_paths,
    table_data,
    image_sizes,
    remove_header_table,
    table_values_align,
    **kwargs,
):
    table_styles = kwargs.get("table_styles") or []
    if not isinstance(table_styles, list):
        table_styles = []
    doc = Document(input_path)

    # Option to remove metadata header table and "عناية" greeting completely
    if remove_header_table:
        # 1. Remove metadata header table
        tables_to_remove = []
        for t in doc.tables:
            if len(t.rows) == 3 and len(t.columns) == 2:
                t_text_clean = re.sub(
                    r"[\u0640\s\u200e\u200f\u202a-\u202e\:\：]", "", " ".join(c.text for r in t.rows for c in r.cells)
                )
                if any(k in t_text_clean for k in ["الراسل", "المرسل", "SENDER_TOP", "SEND_TO", "SUBJECT", "الموضوع"]):
                    tables_to_remove.append(t)
        for t in tables_to_remove:
            parent = t._element.getparent()
            if parent is not None:
                parent.remove(t._element)

        # 2. Remove "عناية" paragraphs (عناية السيد / STACK_HOLDER and POSITION) and fixed preamble in free-form mode
        paras_to_remove = []
        for p in doc.paragraphs[:10]:
            p_text = p.text
            if any(
                k in p_text
                for k in [
                    "STACK_HOLDER",
                    "عناية",
                    "POSITION",
                    "تحية طيبة",
                    "يسعدنا أن نتقدم إلى سيادتكم بخالص التحية والتقدير",
                ]
            ):
                paras_to_remove.append(p)
        for p in paras_to_remove:
            parent = p._element.getparent()
            if parent is not None:
                parent.remove(p._element)

    # The opening sentence is part of the editable body text in every office, so the copy
    # printed in the Vice Dean template is always dropped (otherwise it would appear twice).
    for p in doc.paragraphs[:10]:
        if "يسعدنا أن نتقدم إلى سيادتكم بخالص التحية والتقدير" in p.text:
            p._element.getparent().remove(p._element)

    # Clean leading empty paragraphs before/after code number in top header
    for p in list(doc.paragraphs)[:3]:
        if not p.text.strip():
            parent = p._element.getparent()
            if parent is not None:
                parent.remove(p._element)

    # Guard against text writing over the bottom-left decorative shape in the Vice Dean (HUEED) template.
    # The shape rises up ~150-180 pt from the bottom edge; ensure bottom margin is at least 160 pt.
    is_vice_dean_doc = (
        "vice_dean" in input_path.lower() or "hueed" in input_path.lower() or "csed" in input_path.lower()
    )
    if not is_vice_dean_doc:
        for t in doc.tables:
            for row in t.rows:
                for cell in row.cells:
                    if "وكيل كلية الهندسة" in cell.text:
                        is_vice_dean_doc = True
                        break
    # Page layout (margins, footer line) only for real Vice Dean letters, never ESSIC
    is_vice_dean_layout = is_strict_vice_dean_doc(doc, input_path)
    if is_vice_dean_layout:
        apply_vice_dean_page_layout(doc)

    # After the template has been identified: the checks above read the manager's title in the signature
    if kwargs.get("employee_signature") and not kwargs.get("remove_signature"):
        set_employee_signature(doc, **kwargs["employee_signature"])
    if kwargs.get("remove_signature"):
        remove_signature_block(doc)
    if remove_header_table:
        # Free-form letter: no fixed closing line either
        remove_closing_line(doc)

    kept_paragraphs = []  # blank lines, lines and page breaks the user added on purpose

    def _is_kept(p):
        return any(p._p is el for el in kept_paragraphs)

    def _replace_in_p(paragraph):
        full_text = "".join(run.text for run in paragraph.runs)
        modified = False
        modified_body = False

        for k, v in replacements.items():
            if k in full_text:
                if k == "{{CODE_NUMBER}}" and str(v).startswith("No."):
                    full_text = re.sub(
                        r"Code\s*No\.?\s*\{\{\s*CODE_NUMBER\s*\}\}", str(v), full_text, flags=re.IGNORECASE
                    )
                if k == "{{BODY_TEXT}}":
                    modified_body = True
                    # Clean up Body Text and remove any wrapping directional marks
                    raw_v = (v or "").replace("\u202b", "").replace("\u202a", "").replace("\u202c", "").strip()

                    # Enforce limits (allow more room if tables or images or rich html are included)
                    has_media = bool(re.search(r"\{\{(?:TABLE|IMAGE)_\d+\}\}", raw_v))
                    MAX_WORDS = 800 if has_media else 400
                    MAX_CHARS = 8000 if has_media else 4000
                    words = raw_v.split()
                    if len(words) > MAX_WORDS and not ("<" in raw_v and ">" in raw_v):
                        raw_v = " ".join(words[:MAX_WORDS])
                    if len(raw_v) > MAX_CHARS and not ("<" in raw_v and ">" in raw_v):
                        raw_v = raw_v[:MAX_CHARS].rsplit(" ", 1)[0]

                    v = raw_v

                full_text = full_text.replace(k, v)
                modified = True

        if modified:
            if not full_text.strip():
                paragraph._element.getparent().remove(paragraph._element)
            elif paragraph.runs:
                if modified_body:
                    from html.parser import HTMLParser

                    def parse_color_to_rgb(val):
                        if not val:
                            return None
                        val = val.strip().lower()
                        # rgb(...)
                        rgb_match = re.search(r"rgba?\s*\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", val)
                        if rgb_match:
                            try:
                                r = min(255, max(0, int(rgb_match.group(1))))
                                g = min(255, max(0, int(rgb_match.group(2))))
                                b = min(255, max(0, int(rgb_match.group(3))))
                                return (r, g, b)
                            except Exception:
                                pass

                        # hex #RRGGBB or #RGB
                        hex_match = re.search(r"#([0-9a-f]{6}|[0-9a-f]{3})\b", val)
                        if hex_match:
                            h = hex_match.group(1)
                            if len(h) == 3:
                                h = "".join([c * 2 for c in h])
                            r = int(h[0:2], 16)
                            g = int(h[2:4], 16)
                            b = int(h[4:6], 16)
                            return (r, g, b)

                        named_colors = {
                            "black": (0, 0, 0),
                            "white": (255, 255, 255),
                            "red": (220, 38, 38),
                            "blue": (37, 99, 235),
                            "green": (22, 163, 74),
                            "yellow": (234, 179, 8),
                            "orange": (234, 88, 12),
                            "purple": (124, 58, 237),
                            "gray": (107, 114, 128),
                            "grey": (107, 114, 128),
                            "navy": (31, 78, 121),
                            "darkblue": (30, 58, 138),
                            "gold": (217, 119, 6),
                            "maroon": (128, 0, 0),
                            "teal": (13, 148, 136),
                        }
                        for name, rgb in named_colors.items():
                            if f"color:{name}" in val.replace(" ", "") or val == name:
                                return rgb

                        return None

                    def parse_highlight(val):
                        if not val:
                            return None
                        val = val.strip().lower()
                        if "yellow" in val or "#fef08a" in val or "#ffff00" in val:
                            return "yellow"
                        if "green" in val or "#bbf7d0" in val:
                            return "green"
                        if "blue" in val or "cyan" in val or "#bae6fd" in val:
                            return "cyan"
                        if "pink" in val or "magenta" in val or "#fbce8" in val or "#fbcfe8" in val:
                            return "magenta"
                        if "orange" in val or "#fed7aa" in val:
                            return "darkYellow"
                        return None

                    def parse_block_style(style):
                        """Line spacing and indent set with the toolbar (unitless line-height, margins in px)."""
                        out = {}
                        m = re.search(r"line-height: ([\d.]+)\s*(?:;|$)", style)
                        if m and 0.8 <= float(m.group(1)) <= 4:
                            out["line_spacing"] = float(m.group(1))
                        m = re.search(r"margin-(?:right|left|inline-start): ([\d.]+)px", style)
                        if m:
                            out["indent_px"] = min(300.0, float(m.group(1)))
                        return out

                    class DocxHTMLParser(HTMLParser):
                        def __init__(self):
                            super().__init__()
                            self.paragraphs = []
                            self.current_runs = []
                            self.current_align = "right"
                            self.current_dir = "rtl"
                            self.align_stack = ["right"]
                            self.dir_stack = ["rtl"]
                            self.current_heading = 0
                            self.list_stack = []
                            self.ol_counter_stack = []

                            self.base_format = {
                                "bold": False,
                                "italic": False,
                                "underline": False,
                                "strike": False,
                                "vert": None,
                                "size": None,
                                "color": None,
                                "highlight": None,
                            }
                            self.format_stack = [self.base_format.copy()]
                            self.tag_stack = []
                            self.in_li = False
                            self.pending_li_prefix = None
                            self.pending_li_fmt = None
                            self.block_styles = [{}]  # line spacing / indent of the open blocks

                        def _add_special(self, kind):
                            """blank line, horizontal line or page break"""
                            self.paragraphs.append(
                                {
                                    "kind": kind,
                                    "runs": [],
                                    "alignment": self.current_align,
                                    "direction": self.current_dir,
                                    **self.block_styles[-1],
                                }
                            )

                        def _flush_paragraph(self):
                            runs_to_flush = [r for r in self.current_runs if r.get("text")]
                            if runs_to_flush:
                                p_text = "".join(r.get("text", "") for r in runs_to_flush)
                                if p_text.strip():
                                    has_arabic = bool(re.search(r"[\u0600-\u06FF]", p_text))
                                    final_dir = "rtl" if has_arabic else self.current_dir
                                    final_align = self.current_align
                                    self.paragraphs.append(
                                        {
                                            "runs": runs_to_flush,
                                            "alignment": final_align,
                                            "direction": final_dir,
                                            "heading_level": self.current_heading,
                                            **self.block_styles[-1],
                                        }
                                    )
                                elif "\xa0" in p_text and not self.in_li:
                                    self._add_special("blank")  # <p>&nbsp;</p>
                            self.current_runs = []

                        def handle_starttag(self, tag, attrs):
                            attrs_dict = dict(attrs)
                            style = re.sub(r"\s*:\s*", ": ", (attrs_dict.get("style") or "").lower())
                            align_attr = attrs_dict.get("align", "").lower()
                            dir_attr = attrs_dict.get("dir", "").lower()

                            new_align = None
                            if "text-align: center" in style or align_attr == "center":
                                new_align = "center"
                            elif "text-align: left" in style or align_attr == "left":
                                new_align = "left"
                            elif "text-align: justify" in style or align_attr == "justify":
                                new_align = "both"
                            elif "text-align: right" in style or align_attr == "right":
                                new_align = "right"

                            new_dir = None
                            if "direction: ltr" in style or dir_attr == "ltr":
                                new_dir = "ltr"
                            elif "direction: rtl" in style or dir_attr == "rtl":
                                new_dir = "rtl"

                            # Void tags never go on the format stack: nothing would take them off again
                            if tag == "br":
                                if not self.in_li:
                                    if any(r["text"].strip() for r in self.current_runs):
                                        self._flush_paragraph()
                                    else:
                                        self.current_runs = []
                                        self._add_special("blank")
                                return
                            if tag == "hr":
                                self._flush_paragraph()
                                is_break = "page-break" in (attrs_dict.get("class") or "")
                                self._add_special("page_break" if is_break else "line")
                                return
                            if tag in ("img", "input", "meta", "link", "col", "wbr"):
                                return

                            if tag in ["h1", "h2", "h3", "h4", "h5", "h6", "p", "div"]:
                                if not self.in_li:
                                    self._flush_paragraph()
                                parent_dir = self.dir_stack[-1] if self.dir_stack else "rtl"
                                parent_align = self.align_stack[-1] if self.align_stack else "right"

                                self.current_dir = new_dir if new_dir else parent_dir
                                if new_align:
                                    self.current_align = new_align
                                elif not self.list_stack:
                                    self.current_align = "left" if self.current_dir == "ltr" else "right"
                                else:
                                    self.current_align = parent_align

                                self.dir_stack.append(self.current_dir)
                                self.align_stack.append(self.current_align)
                                self.block_styles.append({**self.block_styles[-1], **parse_block_style(style)})

                                if tag == "h1":
                                    self.current_heading = 1
                                elif tag == "h2":
                                    self.current_heading = 2
                                elif tag in ["h3", "h4", "h5", "h6"]:
                                    self.current_heading = 3
                                else:
                                    self.current_heading = 0
                            elif tag == "ul":
                                self.list_stack.append("ul")
                                self.ol_counter_stack.append(0)
                            elif tag == "ol":
                                self.list_stack.append("ol")
                                start = attrs_dict.get("start") or "1"
                                self.ol_counter_stack.append(int(start) if start.isdigit() else 1)
                            elif tag == "li":
                                self._flush_paragraph()
                                self.in_li = True
                                self.block_styles.append({**self.block_styles[-1], **parse_block_style(style)})
                                parent_dir = self.dir_stack[-1] if self.dir_stack else "rtl"
                                parent_align = self.align_stack[-1] if self.align_stack else "right"
                                self.current_dir = new_dir if new_dir else parent_dir
                                self.current_align = (
                                    new_align if new_align else ("left" if self.current_dir == "ltr" else "right")
                                )
                                self.current_heading = 0

                                if self.list_stack and self.list_stack[-1] == "ol":
                                    count = self.ol_counter_stack[-1]
                                    self.pending_li_prefix = f"{count}.\t"
                                    self.ol_counter_stack[-1] += 1
                                else:
                                    self.pending_li_prefix = "•\t" if len(self.list_stack) < 2 else "◦\t"
                                self.pending_li_fmt = self.format_stack[-1].copy()
                                self.block_styles[-1]["list_level"] = max(1, len(self.list_stack))

                            overrides = {}
                            weight = re.search(r"font-weight: (\w+)", style)
                            if weight:
                                overrides["bold"] = weight.group(1) in ("bold", "bolder", "600", "700", "800", "900")
                            elif tag in ["strong", "b"]:
                                overrides["bold"] = True
                            if tag in ["em", "i"] or "font-style: italic" in style:
                                overrides["italic"] = True
                            # browsers write either text-decoration or text-decoration-line
                            decoration = " ".join(re.findall(r"text-decoration(?:-line)?: ([^;]+)", style))
                            if tag in ["u", "ins"] or "underline" in decoration:
                                overrides["underline"] = True
                            if tag in ["s", "strike", "del"] or "line-through" in decoration:
                                overrides["strike"] = True
                            if tag == "sup" or "vertical-align: super" in style:
                                overrides["vert"] = "superscript"
                            elif tag == "sub" or "vertical-align: sub" in style:
                                overrides["vert"] = "subscript"
                            # The toolbar writes sizes in points; px sizes are only the browser's own noise
                            size = re.search(r"font-size: ([\d.]+)pt", style)
                            if size and 6 <= float(size.group(1)) <= 72:
                                overrides["size"] = round(float(size.group(1)) * 2) / 2

                            color_val = None
                            if "color:" in style:
                                m = re.search(r"(?:^|;)\s*color\s*:\s*([^;]+)", style)
                                if m:
                                    color_val = m.group(1).strip()
                            elif tag == "font" and "color" in attrs_dict:
                                color_val = attrs_dict["color"].strip()

                            if color_val:
                                rgb = parse_color_to_rgb(color_val)
                                if rgb:
                                    overrides["color"] = rgb

                            bg_val = None
                            if "background-color:" in style:
                                m = re.search(r"(?:^|;)\s*background-color\s*:\s*([^;]+)", style)
                                if m:
                                    bg_val = m.group(1).strip()
                            elif tag == "mark":
                                bg_val = "yellow"

                            if bg_val:
                                hl = parse_highlight(bg_val)
                                if hl:
                                    overrides["highlight"] = hl

                            new_fmt = self.format_stack[-1].copy()
                            new_fmt.update(overrides)
                            self.format_stack.append(new_fmt)
                            self.tag_stack.append(tag)

                        def handle_endtag(self, tag):
                            if tag in self.tag_stack:
                                for i in range(len(self.tag_stack) - 1, -1, -1):
                                    if self.tag_stack[i] == tag:
                                        self.tag_stack.pop(i)
                                        self.format_stack.pop(i + 1)
                                        break

                            if tag in ["h1", "h2", "h3", "h4", "h5", "h6", "p", "div"]:
                                if not self.in_li:
                                    self._flush_paragraph()
                                self.current_heading = 0
                                if len(self.dir_stack) > 1:
                                    self.dir_stack.pop()
                                    self.current_dir = self.dir_stack[-1]
                                if len(self.align_stack) > 1:
                                    self.align_stack.pop()
                                    self.current_align = self.align_stack[-1]
                                if len(self.block_styles) > 1:
                                    self.block_styles.pop()
                            elif tag == "li":
                                self._flush_paragraph()
                                self.in_li = "li" in self.tag_stack  # still inside the parent item
                                if len(self.block_styles) > 1:
                                    self.block_styles.pop()
                                self.pending_li_prefix = None
                                self.current_heading = 0
                            elif tag in ["ul", "ol"]:
                                self._flush_paragraph()
                                if self.list_stack:
                                    self.list_stack.pop()
                                if self.ol_counter_stack:
                                    self.ol_counter_stack.pop()

                        def handle_data(self, data):
                            text = data.replace("\r", "")
                            if not text:
                                return
                            fmt = self.format_stack[-1]

                            if not self.in_li and "\n" in text:
                                lines = text.split("\n")
                                for idx, line in enumerate(lines):
                                    if idx > 0:
                                        self._flush_paragraph()
                                    if line:
                                        self.current_runs.append({**fmt, "text": line})
                            else:
                                if self.in_li and self.pending_li_prefix and text.strip():
                                    prefix = self.pending_li_prefix
                                    self.pending_li_prefix = None
                                    pfmt = self.pending_li_fmt or fmt
                                    self.current_runs.append(
                                        {
                                            "text": prefix,
                                            "bold": True,
                                            "italic": False,
                                            "underline": False,
                                            "color": pfmt.get("color"),
                                            "highlight": None,
                                            "size": pfmt.get("size"),
                                        }
                                    )
                                if text.strip() or "\xa0" in text or len(self.current_runs) > 0:
                                    self.current_runs.append({**fmt, "text": text})

                    clean_full_text = (
                        full_text.replace("\u202b", "").replace("\u202a", "").replace("\u202c", "").strip()
                    )

                    parser = DocxHTMLParser()
                    parser.feed(clean_full_text)
                    parser._flush_paragraph()

                    parsed_paragraphs = parser.paragraphs
                    while parsed_paragraphs and parsed_paragraphs[-1].get("kind") == "blank":
                        parsed_paragraphs.pop()  # the editor always ends with an empty line
                    total_body_words = len(re.sub(r"<[^>]+>", " ", clean_full_text).split())
                    is_dense_body = sum(1 for q in parsed_paragraphs if not q.get("kind")) > 4 or total_body_words > 140
                    body_sz = "25" if is_dense_body else "28"  # 12.5 pt vs 14 pt
                    body_pt = Pt(12.5) if is_dense_body else Pt(14)

                    # Save base run properties from the very first run, if any
                    base_rPr = None
                    if paragraph.runs and paragraph.runs[0]._element.rPr is not None:
                        base_rPr = copy.deepcopy(paragraph.runs[0]._element.rPr)

                    # Remove original placeholder runs completely from XML
                    for r_elem in list(paragraph._element.xpath("w:r")):
                        paragraph._element.remove(r_elem)

                    current_p = paragraph

                    for p_data in parsed_paragraphs:
                        if (current_p.runs and any(r.text for r in current_p.runs)) or _is_kept(current_p):
                            new_p_element = OxmlElement("w:p")
                            current_p._element.addnext(new_p_element)
                            current_p = Paragraph(new_p_element, current_p._parent)

                        # Clean up inherited pPr properties that might conflict with desired alignment/direction
                        pPr = current_p._element.get_or_add_pPr()
                        for child in list(pPr):
                            if child.tag.endswith(("pStyle", "jc", "bidi", "rPr", "ind")):
                                pPr.remove(child)

                        p_dir = p_data.get("direction", "rtl")
                        p_align = p_data.get("alignment", "right" if p_dir == "rtl" else "left")

                        fmt = current_p.paragraph_format
                        fmt.space_before = Pt(0)
                        fmt.space_after = Pt(0)
                        fmt.line_spacing = 1.0

                        heading_level = p_data.get("heading_level", 0)
                        if heading_level == 1:
                            fmt.space_before = Pt(3) if is_dense_body else Pt(6)
                            fmt.space_after = Pt(1.5) if is_dense_body else Pt(3)
                        elif heading_level == 2:
                            fmt.space_before = Pt(2) if is_dense_body else Pt(4)
                            fmt.space_after = Pt(1) if is_dense_body else Pt(2)
                        elif heading_level == 3:
                            fmt.space_before = Pt(2) if is_dense_body else Pt(3)
                            fmt.space_after = Pt(1) if is_dense_body else Pt(2)
                        else:
                            fmt.space_before = Pt(0)
                            fmt.space_after = Pt(1.5) if is_dense_body else Pt(2)

                        # Set paragraph properties in strict OpenXML schema order:
                        apply_p_dir_and_align(current_p, p_dir, p_align)
                        if p_data.get("line_spacing"):
                            fmt.line_spacing = p_data["line_spacing"]
                        if p_data.get("list_level") and not p_data.get("kind"):
                            # hanging indent: wrapped lines start under the text, sub-items further in
                            ind = OxmlElement("w:ind")
                            ind.set(
                                qn("w:left"),
                                str(LIST_INDENT_DXA * p_data["list_level"] + round(p_data.get("indent_px", 0) * 15)),
                            )
                            ind.set(qn("w:hanging"), str(LIST_INDENT_DXA))
                            current_p._p.get_or_add_pPr().insert_element_before(ind, "w:jc", "w:rPr", "w:sectPr")
                        elif p_data.get("indent_px"):
                            # w:start is the leading edge: the right side of an Arabic paragraph
                            ind = OxmlElement("w:ind")
                            ind.set(qn("w:left"), str(round(p_data["indent_px"] * 15)))  # px -> twips
                            current_p._p.get_or_add_pPr().insert_element_before(ind, "w:jc", "w:rPr", "w:sectPr")

                        kind = p_data.get("kind")
                        if kind:
                            kept_paragraphs.append(current_p._p)
                            if kind == "page_break":
                                fmt.space_after = Pt(0)
                                run = current_p.add_run()
                                run.add_break(WD_BREAK.PAGE)
                                _set_run_font(run, size_pt=1)
                                fmt.line_spacing = Pt(1)
                            elif kind == "line":
                                fmt.space_after = Pt(6)
                                fmt.line_spacing = Pt(8)
                                _set_paragraph_border(current_p, "bottom", color="7F7F7F", size_eighths=6, space_pt=1)
                            else:
                                mark = parse_xml(
                                    f'<w:rPr {nsdecls("w")}><w:sz w:val="{body_sz}"/><w:szCs w:val="{body_sz}"/></w:rPr>'
                                )
                                current_p._p.get_or_add_pPr().insert_element_before(mark, "w:sectPr")
                            continue

                        for run_info in p_data.get("runs", []):
                            text_part = run_info["text"]
                            pieces = re.split(r"(\{\{TABLE_\d+\}\}|\{\{IMAGE_\d+\}\})", text_part)

                            for part in pieces:
                                if not part:
                                    continue

                                table_match = re.fullmatch(r"\{\{TABLE_(\d+)\}\}", part)
                                if table_match:
                                    if tables_data:
                                        try:
                                            idx = int(table_match.group(1)) - 1
                                            if 0 <= idx < len(tables_data):
                                                t_data = tables_data[idx]
                                                t_style = normalize_table_style(
                                                    table_styles[idx] if idx < len(table_styles) else None
                                                )
                                                if t_data:
                                                    from docx.enum.table import WD_TABLE_ALIGNMENT

                                                    new_table = doc.add_table(rows=len(t_data), cols=len(t_data[0]))

                                                    new_table.autofit = True

                                                    try:
                                                        new_table.style = "Table Grid"
                                                    except Exception:
                                                        pass

                                                    new_table.alignment = WD_TABLE_ALIGNMENT.CENTER
                                                    tblPr = new_table._element.xpath("w:tblPr")
                                                    if tblPr:
                                                        tblW = OxmlElement("w:tblW")
                                                        if t_style["full_width"]:
                                                            tblW.set(qn("w:w"), "5000")
                                                            tblW.set(qn("w:type"), "pct")
                                                        else:
                                                            tblW.set(qn("w:w"), "0")
                                                            tblW.set(qn("w:type"), "auto")
                                                        tblPr[0].append(tblW)

                                                        bidiVisual = OxmlElement("w:bidiVisual")
                                                        tblPr[0].append(bidiVisual)

                                                        tblBorders = OxmlElement("w:tblBorders")
                                                        for border_name in [
                                                            "top",
                                                            "left",
                                                            "bottom",
                                                            "right",
                                                            "insideH",
                                                            "insideV",
                                                        ]:
                                                            border = OxmlElement(f"w:{border_name}")
                                                            if t_style["border_size"] > 0:
                                                                border.set(qn("w:val"), "single")
                                                                border.set(qn("w:sz"), str(t_style["border_size"]))
                                                                border.set(qn("w:space"), "0")
                                                                border.set(qn("w:color"), t_style["border_color"])
                                                            else:
                                                                border.set(qn("w:val"), "nil")
                                                            tblBorders.append(border)
                                                        tblPr[0].append(tblBorders)

                                                        caption = OxmlElement("w:tblCaption")
                                                        caption.set(qn("w:val"), BODY_TABLE_MARKER)
                                                        tblPr[0].append(caption)
                                                        _normalize_tblPr(tblPr[0])

                                                    for r_idx, row_data in enumerate(t_data):
                                                        for c_idx, cell_value in enumerate(row_data):
                                                            cell = new_table.cell(r_idx, c_idx)
                                                            cell.text = ""
                                                            p = cell.paragraphs[0]
                                                            # RTL-aware: maps the physical side to Word's mirrored jc values
                                                            apply_p_dir_and_align(p, "rtl", t_style["align"])

                                                            run = p.add_run(str(cell_value))

                                                            rPr = run._element.get_or_add_rPr()
                                                            rtl = OxmlElement("w:rtl")
                                                            rtl.set(qn("w:val"), "1")
                                                            rPr.append(rtl)

                                                            tcPr = cell._element.get_or_add_tcPr()
                                                            shd = OxmlElement("w:shd")
                                                            shd.set(qn("w:val"), "clear")
                                                            shd.set(qn("w:color"), "auto")

                                                            if t_style["font_size"]:
                                                                run.font.size = Pt(t_style["font_size"])
                                                            if r_idx == 0 and t_style["header_row"]:
                                                                shd.set(qn("w:fill"), t_style["header_bg"])
                                                                run.bold = t_style["header_bold"]
                                                                run.font.color.rgb = RGBColor.from_string(
                                                                    t_style["header_color"]
                                                                )
                                                            else:
                                                                shd.set(qn("w:fill"), t_style["body_bg"])
                                                                run.font.color.rgb = RGBColor.from_string(
                                                                    t_style["body_color"]
                                                                )

                                                            tcPr.append(shd)
                                                    tbl_xml = new_table._element
                                                    tbl_xml.getparent().remove(tbl_xml)

                                                    dummy_before_xml = OxmlElement("w:p")
                                                    current_p._element.addnext(dummy_before_xml)
                                                    dummy_before_xml.addnext(tbl_xml)

                                                    dummy_p_xml = OxmlElement("w:p")
                                                    tbl_xml.addnext(dummy_p_xml)
                                                    current_p = Paragraph(dummy_p_xml, current_p._parent)

                                                    # Re-apply RTL and spacing to the new paragraph
                                                    current_p.alignment = WD_PARAGRAPH_ALIGNMENT.JUSTIFY
                                                    fmt = current_p.paragraph_format
                                                    fmt.space_before = Pt(0)
                                                    fmt.space_after = Pt(0)
                                                    fmt.line_spacing = 1.0
                                                    pPr = current_p._element.get_or_add_pPr()
                                                    bidi = OxmlElement("w:bidi")
                                                    bidi.set(qn("w:val"), "1")
                                                    pPr.append(bidi)
                                        except Exception as e:
                                            print("Table error:", e)
                                    continue

                                img_match = re.fullmatch(r"\{\{IMAGE_(\d+)\}\}", part)
                                if img_match:
                                    if image_paths:
                                        try:
                                            idx = int(img_match.group(1)) - 1
                                            if 0 <= idx < len(image_paths):
                                                img_path = image_paths[idx]
                                                if img_path and os.path.exists(img_path):
                                                    from docx.shared import Inches

                                                    w_in = 1.0
                                                    h_in = 1.0
                                                    if (
                                                        image_sizes
                                                        and idx < len(image_sizes)
                                                        and isinstance(image_sizes[idx], dict)
                                                    ):
                                                        try:
                                                            w_in = float(image_sizes[idx].get("width") or 1.0)
                                                        except (ValueError, TypeError):
                                                            w_in = 1.0
                                                        try:
                                                            h_raw = image_sizes[idx].get("height")
                                                            h_in = (
                                                                0.0 if h_raw in (0, "0", 0.0) else float(h_raw or 1.0)
                                                            )
                                                        except (ValueError, TypeError):
                                                            h_in = 1.0

                                                    img_p_xml = OxmlElement("w:p")
                                                    current_p._element.addnext(img_p_xml)
                                                    img_p = Paragraph(img_p_xml, current_p._parent)

                                                    # Keep alignment of the image paragraph
                                                    if p_align == "center":
                                                        img_p.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
                                                    elif p_align == "left":
                                                        img_p.alignment = WD_PARAGRAPH_ALIGNMENT.LEFT
                                                    else:
                                                        img_p.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER

                                                    run = img_p.add_run()
                                                    if w_in > 0 and h_in > 0:
                                                        run.add_picture(
                                                            img_path, width=Inches(w_in), height=Inches(h_in)
                                                        )
                                                    elif w_in > 0:
                                                        run.add_picture(img_path, width=Inches(w_in))
                                                    else:
                                                        run.add_picture(img_path, width=Inches(1.0), height=Inches(1.0))

                                                    dummy_p_xml = OxmlElement("w:p")
                                                    img_p_xml.addnext(dummy_p_xml)
                                                    current_p = Paragraph(dummy_p_xml, current_p._parent)

                                                    # Re-apply alignment and RTL to the following paragraph
                                                    if p_align == "center":
                                                        current_p.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
                                                    elif p_align == "left":
                                                        current_p.alignment = WD_PARAGRAPH_ALIGNMENT.LEFT
                                                    elif p_align == "justify":
                                                        current_p.alignment = WD_PARAGRAPH_ALIGNMENT.JUSTIFY
                                                    else:
                                                        current_p.alignment = WD_PARAGRAPH_ALIGNMENT.RIGHT

                                                    apply_p_dir_and_align(current_p, p_dir, p_align)
                                        except Exception as e:
                                            print("Image error:", e)
                                    continue

                                run = current_p.add_run()
                                if base_rPr is not None:
                                    cloned_rPr = copy.deepcopy(base_rPr)
                                    for child in list(cloned_rPr):
                                        if "textFill" in child.tag:
                                            cloned_rPr.remove(child)
                                        elif child.tag.endswith(("rtl", "lang")):
                                            cloned_rPr.remove(child)
                                    run._element.insert(0, cloned_rPr)

                                has_ar = bool(re.search(r"[\u0600-\u06FF]", part))
                                apply_run_rtl_and_lang(run, is_rtl=(p_dir == "rtl" or has_ar))

                                if heading_level == 1:
                                    run.bold = True
                                    run.font.size = Pt(14) if is_dense_body else Pt(16)
                                    if run_info.get("color"):
                                        r, g, b = run_info["color"]
                                        run.font.color.rgb = RGBColor(r, g, b)
                                    else:
                                        run.font.color.rgb = RGBColor(31, 78, 121)
                                elif heading_level == 2:
                                    run.bold = True
                                    run.font.size = Pt(13) if is_dense_body else Pt(14)
                                    if run_info.get("color"):
                                        r, g, b = run_info["color"]
                                        run.font.color.rgb = RGBColor(r, g, b)
                                    else:
                                        run.font.color.rgb = RGBColor(31, 78, 121)
                                elif heading_level == 3:
                                    run.bold = True
                                    run.font.size = Pt(12) if is_dense_body else Pt(12.5)
                                    if run_info.get("color"):
                                        r, g, b = run_info["color"]
                                        run.font.color.rgb = RGBColor(r, g, b)
                                else:
                                    run.font.size = body_pt
                                    rPr = run._element.get_or_add_rPr()
                                    for child in list(rPr):
                                        if child.tag.endswith(("sz", "szCs")):
                                            rPr.remove(child)
                                    rPr.append(parse_xml(f'<w:sz {nsdecls("w")} w:val="{body_sz}"/>'))
                                    rPr.append(parse_xml(f'<w:szCs {nsdecls("w")} w:val="{body_sz}"/>'))
                                    if run_info.get("color"):
                                        r, g, b = run_info["color"]
                                        run.font.color.rgb = RGBColor(r, g, b)

                                # Arabic text only follows the complex-script variants (bCs, iCs, szCs)
                                if heading_level or run_info.get("bold"):
                                    _set_bold(run)
                                if run_info.get("italic"):
                                    run.italic = run.font.cs_italic = True
                                if run_info.get("underline"):
                                    run.underline = True
                                if run_info.get("strike"):
                                    run.font.strike = True
                                if run_info.get("vert"):
                                    setattr(run.font, run_info["vert"], True)
                                if run_info.get("size"):
                                    _set_run_font(run, size_pt=run_info["size"])

                                if run_info.get("highlight"):
                                    rPr = run._element.get_or_add_rPr()
                                    existing_hl = rPr.find(qn("w:highlight"))
                                    if existing_hl is not None:
                                        existing_hl.set(qn("w:val"), run_info["highlight"])
                                    else:
                                        hl = OxmlElement("w:highlight")
                                        hl.set(qn("w:val"), run_info["highlight"])
                                        rPr.append(hl)

                                run.text = part

                else:
                    # Normal replacement without paragraph splitting
                    # Strip any accidental LTR marks \u202a from values
                    clean_text = full_text.replace("\u202a", "").replace("\u202a", "")
                    paragraph.runs[0].text = clean_text
                    for run in paragraph.runs[1:]:
                        run.text = ""

                    is_meta_field = any(
                        m_ph in k
                        for m_ph in ["{{SENDER_TOP}}", "{{STACK_HOLDER}}", "{{POSITION}}", "{{SUBJECT}}", "{{SEND_TO}}"]
                    )
                    has_ar = bool(re.search(r"[\u0600-\u06FF]", clean_text))
                    if is_meta_field or has_ar:
                        target_align = "center" if paragraph.alignment == WD_PARAGRAPH_ALIGNMENT.CENTER else "right"
                        apply_p_dir_and_align(paragraph, "rtl", target_align)
                        for r in paragraph.runs:
                            apply_run_rtl_and_lang(r, is_rtl=True)
                    elif paragraph.alignment is not None:
                        apply_p_dir_and_align(
                            paragraph,
                            "ltr",
                            "center" if paragraph.alignment == WD_PARAGRAPH_ALIGNMENT.CENTER else "left",
                        )

                    if is_vice_dean_doc:
                        if "{{CODE_NUMBER}}" in k or "ENG.CSED" in clean_text or "No." in clean_text:
                            if not format_vice_dean_code_paragraph(paragraph, clean_text):
                                paragraph.runs[0].font.color.rgb = RGBColor(0xAD, 0x89, 0x34)
                                paragraph.runs[0].bold = True
                        elif is_meta_field:
                            paragraph.runs[0].font.color.rgb = RGBColor(0xAD, 0x89, 0x34)

    def _replace_in_t(table):
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    _replace_in_p(paragraph)
                for nested_table in cell.tables:
                    _replace_in_t(nested_table)

    def _replace_in_hf(section_part):
        if section_part is None:
            return
        for paragraph in section_part.paragraphs:
            _replace_in_p(paragraph)
        for table in section_part.tables:
            _replace_in_t(table)

    # If employee is sender, remove manager signature paragraphs
    if remove_manager_sig:
        manager_texts = [
            "مدير مركز الخدمات الإلكترونية",
            "محمد كمال عبد السلام",
            "وكيل كلية الهندسة",
            "وكيل كلية الهندسة لخدمة المجتمع",
            "رئيس قسم هندسة الذكاء الاصطناعي",
            "رئيس قسم هندسة الذكاء الاصطناعى",
            "رئيس قسم الهندسة الطبية الحيوية",
            os.environ.get("SYSTEM_MANAGER_SIG", ""),
            os.environ.get("SYSTEM_MANAGER_NAME", ""),
        ]
        manager_texts = [m for m in manager_texts if m]
        # Also include prefixed versions
        manager_texts += [f"و{m}" for m in list(manager_texts)]

        def _remove_manager_p(p):
            text = p.text
            if any(m_text in text for m_text in manager_texts):
                p._element.getparent().remove(p._element)

        for p in doc.paragraphs:
            _remove_manager_p(p)

        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for p in cell.paragraphs:
                        _remove_manager_p(p)
                    for nested_table in cell.tables:
                        for nested_row in nested_table.rows:
                            for nested_cell in nested_row.cells:
                                for nested_p in nested_cell.paragraphs:
                                    _remove_manager_p(nested_p)

    for paragraph in doc.paragraphs:
        _replace_in_p(paragraph)
    for table in doc.tables:
        _replace_in_t(table)

    # Format and align all table cells that contain Arabic text (including static labels)
    for table in doc.tables:
        if is_body_table(table):
            continue  # user tables keep the alignment chosen in the table designer
        for row in table.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    p_text = "".join(r.text for r in p.runs)
                    if re.search(r"[\u0600-\u06FF]", p_text):
                        if p.alignment == WD_PARAGRAPH_ALIGNMENT.CENTER:
                            apply_p_dir_and_align(p, "rtl", "center")
                        else:
                            apply_p_dir_and_align(p, "rtl", "right")
                        for r in p.runs:
                            apply_run_rtl_and_lang(r, is_rtl=True)
        tblPr = table._element.xpath("w:tblPr")
        if tblPr:
            # Check table type:
            # 1. Metadata/sender table (labels in the right column, e.g. الراسل, المرسل إليه, الموضوع)
            is_metadata_table = False
            for row in table.rows:
                if len(row.cells) >= 2:
                    c1_clean = re.sub(r"[\u0640\s\u200e\u200f\u202a-\u202e\:\：]", "", row.cells[-1].text)
                    if any(lbl in c1_clean for lbl in ["الراسل", "المرسل", "الموضوع"]):
                        is_metadata_table = True
                        break

            # 2. Signature table (2 columns: col 0 is empty, col 1 contains signature title/name)
            is_signature_table = False
            if not is_metadata_table and len(table.columns) == 2:
                for row in table.rows:
                    if len(row.cells) == 2 and not row.cells[0].text.strip() and row.cells[1].text.strip():
                        is_signature_table = True
                        break

            if is_metadata_table:
                # Metadata table has Col 0 = value, Col 1 = label.
                # It must NOT have bidiVisual so Col 1 (label) stays on the physical right, Col 0 (value) on the left.
                for bv in tblPr[0].xpath("w:bidiVisual"):
                    tblPr[0].remove(bv)
                for r in table.rows:
                    if len(r.cells) >= 2:
                        val_cell = r.cells[0]
                        lbl_cell = r.cells[1]
                        for p in val_cell.paragraphs:
                            if table_values_align == "right":
                                apply_p_dir_and_align(p, "rtl", "right")
                                for run in p.runs:
                                    apply_run_rtl_and_lang(run, is_rtl=True)
                            elif table_values_align == "left":
                                apply_p_dir_and_align(p, "ltr", "left")
                                for run in p.runs:
                                    apply_run_rtl_and_lang(run, is_rtl=False)
                            else:  # 'auto'
                                has_ar = bool(re.search(r"[\u0600-\u06FF]", p.text))
                                apply_p_dir_and_align(p, "rtl" if has_ar else "ltr", "right" if has_ar else "left")
                                for run in p.runs:
                                    apply_run_rtl_and_lang(run, is_rtl=has_ar)
                        for p in lbl_cell.paragraphs:
                            apply_p_dir_and_align(p, "rtl", "right")
                            for run in p.runs:
                                apply_run_rtl_and_lang(run, is_rtl=True)
            elif is_signature_table:
                # Signature table has Col 0 = empty, Col 1 = signature text.
                # In Word RTL layouts, w:bidiVisual is REQUIRED so Col 1 displays on the physical LEFT.
                enhance_signature_table(table)

    # Ensure closing salutation stays anchored with signature block and clean up empty spacing paragraphs
    salutation_keywords = [
        "وتفضلوا بقبول",
        "فائق الاحترام",
        "مع وافر الاحترام",
        "شاكرين لسيادتكم",
        "شاكرين حسن تعاونكم",
    ]
    doc_paras = list(doc.paragraphs)
    for idx, p in enumerate(doc_paras):
        txt = p.text.strip()
        if any(s in txt for s in salutation_keywords):
            pPr = p._p.get_or_add_pPr()
            for old in list(pPr):
                if old.tag.endswith(("spacing", "keepNext")):
                    pPr.remove(old)
            kn = parse_xml(f"<w:keepNext {nsdecls('w')}/>")
            sp = parse_xml(f'<w:spacing {nsdecls("w")} w:before="60" w:after="160" w:line="240" w:lineRule="auto"/>')
            pPr.insert_element_before(
                kn,
                "w:keepLines",
                "w:pageBreakBefore",
                "w:framePr",
                "w:widowControl",
                "w:numPr",
                "w:pBdr",
                "w:shd",
                "w:tabs",
                "w:bidi",
                "w:spacing",
                "w:ind",
                "w:jc",
                "w:rPr",
                "w:sectPr",
            )
            pPr.insert_element_before(sp, "w:ind", "w:jc", "w:rPr", "w:sectPr")

            # Also ensure the preceding paragraph stays anchored with salutation so body does not detach
            if idx > 0:
                p_prev = doc_paras[idx - 1]
                if _is_kept(p_prev):
                    pass
                elif not p_prev.text.strip():
                    parent = p_prev._element.getparent()
                    if parent is not None:
                        parent.remove(p_prev._element)
                else:
                    pPr_prev = p_prev._p.get_or_add_pPr()
                    if not pPr_prev.xpath("w:keepNext"):
                        kn_prev = parse_xml(f"<w:keepNext {nsdecls('w')}/>")
                        pPr_prev.insert_element_before(
                            kn_prev,
                            "w:keepLines",
                            "w:pageBreakBefore",
                            "w:framePr",
                            "w:widowControl",
                            "w:numPr",
                            "w:pBdr",
                            "w:shd",
                            "w:tabs",
                            "w:bidi",
                            "w:spacing",
                            "w:ind",
                            "w:jc",
                            "w:rPr",
                            "w:sectPr",
                        )
            break

    # If manager signature is active (no employee SENDER text), clean up trailing empty paragraphs between salutation and signature table
    if not replacements.get("{{SENDER}}"):
        empty_paras_to_remove = []
        found_salutation = False
        for p in doc.paragraphs:
            txt = p.text.strip()
            if any(s in txt for s in salutation_keywords):
                found_salutation = True
                continue
            if found_salutation:
                if not txt and not _has_visual(p) and not _is_kept(p):
                    empty_paras_to_remove.append(p)
                else:
                    break
        for ep in empty_paras_to_remove:
            ep._element.getparent().remove(ep._element)

    # Clean up any remaining stray empty paragraphs in the body to avoid wasting vertical space
    for p in list(doc.paragraphs):
        if not p.text.strip() and not _has_visual(p) and not _is_kept(p):
            parent = p._element.getparent()
            if parent is not None:
                parent.remove(p._element)

    for section in doc.sections:
        _replace_in_hf(section.header)
        _replace_in_hf(section.footer)
        _replace_in_hf(section.even_page_header)
        _replace_in_hf(section.even_page_footer)
        _replace_in_hf(section.first_page_header)
        _replace_in_hf(section.first_page_footer)

    if is_vice_dean_doc:
        clean_vice_dean_tables(doc, table_values_align=table_values_align)
    if is_vice_dean_layout:
        polish_vice_dean_letter(doc)
    elif "aie" in (input_path or "").lower():
        polish_aie_letter(doc)
    elif "essic" in (input_path or "").lower():
        fit_essic_sender_table(doc)
    apply_letter_typography(doc, has_fixed_lines=not remove_header_table)
    from services.signatures import add_signers

    add_signers(
        doc,
        kwargs.get("signers"),
        main=kwargs.get("main_signature"),
        qr_address=kwargs.get("qr_address"),
        mark=kwargs.get("mark_signatures", False),
    )
    isolate_latin_phrases(doc)

    doc.save(output_path)


def clean_bidi(text: str) -> str:
    """Remove Unicode directional marks and clean text."""
    if not text:
        return ""
    return re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", text).strip()


def normalize_label(text: str) -> str:
    """Normalize Arabic text for reliable label matching."""
    cleaned = clean_bidi(text)
    cleaned = re.sub(r"[\u0640]", "", cleaned)
    cleaned = re.sub(r"[:\-—/\\.]", " ", cleaned)
    cleaned = re.sub(r"[إأآا]", "ا", cleaned)
    cleaned = re.sub(r"[ة]", "ه", cleaned)
    cleaned = re.sub(r"[ى]", "ي", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def is_placeholder(val: str) -> bool:
    """Check if value is a meaningless placeholder returned by AI or empty."""
    if not val:
        return True
    norm = normalize_label(val)
    placeholders = {
        "غير مذكور",
        "غير محدد",
        "غير معرف",
        "لا يوجد",
        "بدون",
        "لايوجد",
        "none",
        "null",
        "n/a",
        "not specified",
        "not mentioned",
        "-",
        "--",
        "...",
        "مجهول",
    }
    return norm in placeholders or any(p == norm for p in placeholders)


def _paragraph_pictures_html(doc, p):
    """Embedded pictures of a paragraph as <img src="data:..."> at their size in the document."""
    import base64

    out = []
    for drawing in p._p.xpath(".//w:drawing"):
        blips = drawing.xpath('.//*[local-name()="blip"]')
        if not blips:
            continue
        rid = blips[0].get(qn("r:embed"))
        part = doc.part.related_parts.get(rid) if rid else None
        if part is None or not getattr(part, "content_type", "").startswith("image/"):
            continue
        ctype = part.content_type
        if ctype not in ("image/png", "image/jpeg", "image/gif", "image/bmp", "image/webp"):
            continue  # e.g. EMF/WMF: browsers cannot show them
        ext = drawing.xpath('.//*[local-name()="extent"]')
        width_px = 288
        if ext and ext[0].get("cx"):
            width_px = max(24, min(576, round(int(ext[0].get("cx")) / 9525)))
        data = base64.b64encode(part.blob).decode()
        out.append(f'<img src="data:{ctype};base64,{data}" style="width: {width_px}px; max-width: 100%;">')
    return "".join(out)


def _rows_to_html_table(rows):
    import html as _h

    out = ['<table border="1" style="border-collapse: collapse; width: 100%;">']
    for row in rows:
        out.append("<tr>" + "".join(f"<td>{_h.escape(v or '')}</td>" for v in row) + "</tr>")
    out.append("</table>")
    return "".join(out)


def _emit_following_tables(p, content_tables, out):
    """Append (once) any content tables that directly follow paragraph p in the document."""
    nxt = p._p.getnext()
    while nxt is not None and nxt.tag == qn("w:tbl"):
        if nxt in content_tables:
            out.append(content_tables.pop(nxt))
        nxt = nxt.getnext()


def _paragraph_style_css(p):
    """Physical alignment of a Word paragraph as CSS (bidi: jc=left is the right edge)."""
    pPr = p._p.pPr
    jc = pPr.find(qn("w:jc")).get(qn("w:val")) if pPr is not None and pPr.find(qn("w:jc")) is not None else None
    bidi_el = pPr.find(qn("w:bidi")) if pPr is not None else None
    rtl = bidi_el is None or bidi_el.get(qn("w:val")) not in ("0", "false")
    if jc in ("center",):
        align = "center"
    elif jc in ("both", "distribute"):
        align = "justify"
    elif jc in ("right", "end"):
        align = "left" if rtl else "right"
    else:
        align = "right"
    return f"text-align: {align};"


def extract_document_details(file_or_path, user_email: str = None, default_sender: str = ""):
    """
    Extract structured fields and tables from a Word document (.docx).
    Works for official templates (e.g. ESSIC, AIE, Vice Dean) and external documents.
    Extracts:
      - sender (الراسل)
      - recipient (المرسل إليه)
      - subject (الموضوع)
      - holder_name (عناية ...)
      - position (الصفة)
      - full_body (النص المجرد)
      - full_body_html (النص بتنسيق الألوان والفقرات)
      - tables_data (الجداول غير الترويسية/التوقيعية)
    """
    import html
    import logging

    logger = logging.getLogger(__name__)

    if hasattr(file_or_path, "seek"):
        file_or_path.seek(0)

    doc = Document(file_or_path)

    fields = {
        "sender": "",
        "recipient": "",
        "subject": "",
        "holder_name": "",
        "position": "",
        "full_body": "",
        "full_body_html": "",
    }
    tables_data = []
    content_tables = {}  # w:tbl element -> HTML, placed back in the body where it stood

    # 1. Inspect tables
    for t_idx, table in enumerate(doc.tables):
        is_metadata_table = False
        is_signature_table = False
        is_logo_table = t_idx == 0 and len(table.rows) <= 2 and len(table.columns) <= 3

        # Signature check
        for row in table.rows:
            for c in row.cells:
                norm_c = normalize_label(c.text)
                if any(
                    k in norm_c
                    for k in [
                        "رئيس قسم",
                        "وكيل كليه",
                        "مدير مركز",
                        "عميد الكليه",
                        "محمد كمال عبد السلام",
                        "مقدمه لسيادتكم",
                    ]
                ):
                    is_signature_table = True
                    break
            if is_signature_table:
                break

        # Metadata table check (col 0 = value, col 1 = label OR vice versa)
        for row in table.rows:
            cell_texts = [clean_bidi(c.text) for c in row.cells]
            if len(row.cells) >= 2:
                c0_norm = normalize_label(cell_texts[0])
                c1_norm = normalize_label(cell_texts[1])

                label_cell = None
                val_cell = None

                if any(k in c1_norm for k in ["راسل", "مرسل", "موضوع", "شان", "عنايه", "صفه", "منصب", "وظيفه"]):
                    label_cell = c1_norm
                    val_cell = cell_texts[0]
                elif any(k in c0_norm for k in ["راسل", "مرسل", "موضوع", "شان", "عنايه", "صفه", "منصب", "وظيفه"]):
                    label_cell = c0_norm
                    val_cell = " ".join(cell_texts[1:])

                if label_cell and val_cell:
                    is_metadata_table = True
                    # Check recipient before sender because "المرسل إليه" contains "المرسل"
                    if (
                        "مرسل اليه" in label_cell
                        or ("مرسل" in label_cell and "الي" in label_cell)
                        or label_cell == "الي"
                    ):
                        if not fields["recipient"]:
                            fields["recipient"] = val_cell
                    elif "راسل" in label_cell or ("مرسل" in label_cell and "الي" not in label_cell):
                        if not fields["sender"]:
                            fields["sender"] = val_cell
                    elif "موضوع" in label_cell or "شان" in label_cell:
                        if not fields["subject"]:
                            fields["subject"] = val_cell
                    elif "عنايه" in label_cell:
                        if not fields["holder_name"]:
                            fields["holder_name"] = val_cell
                    elif any(k in label_cell for k in ["صفه", "منصب", "وظيفه"]):
                        if not fields["position"]:
                            fields["position"] = val_cell

        if not is_metadata_table and not is_signature_table and not is_logo_table:
            tbl_rows = []
            for row in table.rows:
                row_vals = [clean_bidi(c.text) for c in row.cells]
                if any(row_vals):
                    tbl_rows.append(row_vals)
            if tbl_rows:
                tables_data.append(tbl_rows)
                content_tables[table._tbl] = _rows_to_html_table(tbl_rows)

    # 2. Inspect paragraphs
    body_paragraphs_plain = []
    body_paragraphs_html = []
    found_greeting = False
    passed_header = False

    for p in doc.paragraphs:
        txt = clean_bidi(p.text)
        pics_html = _paragraph_pictures_html(doc, p) if (found_greeting or passed_header) else ""
        if not txt:
            if found_greeting or passed_header:
                if p._p.xpath('.//w:br[@w:type="page"]'):
                    body_paragraphs_html.append('<hr class="page-break">')
                elif p._p.xpath("./w:pPr/w:pBdr/w:bottom"):
                    body_paragraphs_html.append("<hr>")
            if pics_html:
                body_paragraphs_html.append(f'<p style="text-align: center;">{pics_html}</p>')
            if found_greeting or passed_header:
                _emit_following_tables(p, content_tables, body_paragraphs_html)
            continue
        clean_line = re.sub(r"[\u0640]", "", txt)
        norm_txt = normalize_label(txt)

        # Skip Ref / Code line
        if (
            re.search(r"(?:ref|code)\s*no\s*[:.]?", norm_txt, re.IGNORECASE)
            or norm_txt.startswith("ref no")
            or norm_txt.startswith("code no")
        ):
            continue

        # Check inline label: value
        m_recip = re.match(r"^(?:المرسل\s*إليه|المرسل\s*اليه|إلى|إلي)\s*[:\-]\s*(.*)$", clean_line)
        if m_recip and not fields["recipient"]:
            fields["recipient"] = clean_bidi(m_recip.group(1))
            continue

        m_sender = re.match(r"^(?:الراسل|المرسل)\s*[:\-]\s*(.*)$", clean_line)
        if m_sender and not fields["sender"]:
            fields["sender"] = clean_bidi(m_sender.group(1))
            continue

        m_subj = re.match(r"^(?:الموضوع|بشأن|بخصوص)\s*[:\-]\s*(.*)$", clean_line)
        if m_subj and not fields["subject"]:
            fields["subject"] = clean_bidi(m_subj.group(1))
            continue

        # Check عناية
        if "عنايه" in norm_txt:
            passed_header = True
            m_holder = re.search(r"عناي[هة]\s*(?:السيد(?:\s*الاستاذ)?(?:\s*الدكتور)?\s*[/:\-]?\s*)?(.*)", clean_line)
            if m_holder and not fields["holder_name"]:
                fields["holder_name"] = clean_bidi(m_holder.group(1))
            continue

        # Check greeting
        if "تحيه طيبه وبعد" in norm_txt:
            found_greeting = True
            passed_header = True
            continue

        # Check sign-offs
        if any(
            s in norm_txt
            for s in ["وتفضلوا بقبول", "فائق الاحترام", "مع وافر الاحترام", "شاكرين لسيادتكم", "شاكرين حسن تعاونكم"]
        ):
            break

        # Check signatures
        if any(s in norm_txt for s in ["مدير مركز", "وكيل كليه", "رئيس قسم", "محمد كمال عبد السلام", "مقدمه لسيادتكم"]):
            break

        # Position line under عناية before greeting
        if passed_header and not found_greeting and not fields["position"]:
            if len(txt.split()) <= 6 and any(
                pos in norm_txt for pos in ["استاذ", "عميد", "وكيل", "رئيس", "مدير", "مهندس", "دكتور", "مدرس"]
            ):
                fields["position"] = txt
                continue

        # Body paragraphs
        if found_greeting or passed_header:
            body_paragraphs_plain.append(txt)
            p_runs_html = []
            for run in p.runs:
                # keep the run's own spaces: words often sit in separate runs
                r_txt = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", run.text or "")
                if not r_txt:
                    continue
                escaped = html.escape(r_txt)
                color_hex = None
                if run.font and run.font.color and run.font.color.rgb:
                    color_hex = f"#{run.font.color.rgb}"

                style_parts = []
                if color_hex:
                    style_parts.append(f"color:{color_hex}")

                run_tag = escaped
                if style_parts:
                    run_tag = f'<span style="{";".join(style_parts)}">{run_tag}</span>'
                if run.bold:
                    run_tag = f"<strong>{run_tag}</strong>"
                if run.italic:
                    run_tag = f"<em>{run_tag}</em>"
                if run.underline:
                    run_tag = f"<u>{run_tag}</u>"
                p_runs_html.append(run_tag)

            p_style = _paragraph_style_css(p)
            if p_runs_html:
                body_paragraphs_html.append(f'<p dir="rtl" style="{p_style}">{"".join(p_runs_html)}</p>')
            else:
                body_paragraphs_html.append(f'<p dir="rtl" style="{p_style}">{html.escape(txt)}</p>')
            if pics_html:
                body_paragraphs_html.append(f'<p style="text-align: center;">{pics_html}</p>')
            _emit_following_tables(p, content_tables, body_paragraphs_html)

    # 3. Clean placeholders from initial extraction
    for k in fields:
        if is_placeholder(fields[k]):
            fields[k] = ""

    # 4. If key fields or body are missing (unstructured document), fall back to AI
    if not fields["recipient"] or not fields["subject"] or not body_paragraphs_plain:
        try:
            full_text_parts = []
            for _ti, table in enumerate(doc.tables):
                t_lines = []
                for row in table.rows:
                    row_str = " | ".join(clean_bidi(c.text) for c in row.cells if clean_bidi(c.text))
                    if row_str:
                        t_lines.append(row_str)
                if t_lines:
                    full_text_parts.append("\n".join(t_lines))

            for p in doc.paragraphs:
                pt = clean_bidi(p.text)
                if pt:
                    full_text_parts.append(pt)

            combined_text = "\n\n".join(full_text_parts)
            if combined_text.strip():
                from services.ai_generator import extract_document_fields

                ai_fields = extract_document_fields(combined_text, user_email or "")
                if ai_fields and isinstance(ai_fields, dict):
                    for k in ["recipient", "subject", "holder_name", "position", "sender", "full_body"]:
                        val = ai_fields.get(k, "")
                        if not fields.get(k) and val and not is_placeholder(val):
                            fields[k] = val
        except Exception as ai_err:
            logger.warning(f"AI fallback extraction failed: {ai_err}")

    # 5. Final fallback assignments
    if not fields["full_body"] and body_paragraphs_plain:
        fields["full_body"] = "\n".join(body_paragraphs_plain)

    if not fields["full_body_html"] and body_paragraphs_html:
        # tables that did not follow a body paragraph go at the end of the body
        body_paragraphs_html.extend(content_tables.values())
        content_tables.clear()
        fields["full_body_html"] = "".join(body_paragraphs_html)
    if fields["full_body_html"] and not content_tables:
        tables_data = []  # every table now sits inside the body HTML: no second copy

    if fields["full_body"] and not fields["full_body_html"]:
        fields["full_body_html"] = "".join(
            f'<p dir="rtl" style="text-align: right;">{html.escape(l)}</p>'
            for l in fields["full_body"].split("\n")
            if l.strip()
        )

    if not fields["sender"] and default_sender and not is_placeholder(default_sender):
        fields["sender"] = default_sender

    for k in fields:
        if is_placeholder(fields[k]):
            fields[k] = ""

    return fields, tables_data
