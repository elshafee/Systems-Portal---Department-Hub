"""
services/docx_attach.py
Puts one Word letter behind another in a single file. The attached letter keeps its own
letterhead, styles, margins and number: it becomes a new section with its own header and footer.
"""

import copy
import hashlib
import posixpath
import uuid

from docx import Document
from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from lxml import etree

_STYLE_REFS = ("w:pStyle", "w:rStyle", "w:tblStyle", "w:basedOn", "w:next", "w:link")
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
# Live in separate parts that are not merged
_DROPPED = (
    "w:footnoteReference",
    "w:endnoteReference",
    "w:commentReference",
    "w:commentRangeStart",
    "w:commentRangeEnd",
)


def append_document(cover_path, source_path):
    """Append source_path to cover_path (saved in place), starting on a new page."""
    cover, source = Document(cover_path), Document(source_path)
    _Merger(cover, source).run()
    cover.save(cover_path)


class _Merger:
    def __init__(self, cover, source):
        self.cover, self.source = cover, source
        self.tag = "att" + uuid.uuid4().hex[:6]
        self.parts = {}  # source part -> its copy
        self.images = {
            hashlib.sha1(p.blob).digest(): p
            for p in cover.part.package.iter_parts()
            if p.content_type.startswith("image/")
        }

    def run(self):
        self.default_style = self._import_styles()
        self._import_numbering()
        body, new_body = self.cover.element.body, copy.deepcopy(self.source.element.body)
        for name in _DROPPED:
            for el in list(new_body.iter(qn(name))):
                el.getparent().remove(el)
        self._rename_styles(new_body, self.default_style)
        self._move_relationships(new_body)
        self._complete_headers(new_body)

        # The cover letter's page setup moves to a last tiny paragraph: that ends its section
        cover_sect = body.sectPr
        end = parse_xml(
            f'<w:p {nsdecls("w")}><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/>'
            '<w:rPr><w:sz w:val="2"/><w:szCs w:val="2"/></w:rPr></w:pPr></w:p>'
        )
        body.remove(cover_sect)
        end.pPr.append(cover_sect)
        body.append(end)
        for el in list(new_body):
            body.append(el)
        self._renumber(body)

    # -- styles ---------------------------------------------------------------
    def _import_styles(self):
        src, dst = self.source.styles.element, self.cover.styles.element
        default = None
        for style in src.findall(qn("w:style")):
            new = copy.deepcopy(style)
            if new.get(qn("w:default")) in ("1", "true", "on"):
                if new.get(qn("w:type")) == "paragraph":
                    default = new
                del new.attrib[qn("w:default")]
            new.set(qn("w:styleId"), self.tag + new.get(qn("w:styleId")))
            new.set(qn("w:customStyle"), "1")
            name = new.find(qn("w:name"))
            if name is not None:
                name.set(qn("w:val"), f"{self.tag} {name.get(qn('w:val'))}")
            self._prefix_refs(new)
            dst.append(new)
        if default is None:
            default = parse_xml(
                f'<w:style {nsdecls("w")} w:type="paragraph" w:styleId="{self.tag}Normal"><w:name w:val="{self.tag} Normal"/></w:style>'
            )
            dst.append(default)
        # The other document's defaults do not travel with it: write them into its base style
        for kind in ("rPr", "pPr"):
            found = src.find(f"{qn('w:docDefaults')}/{qn(f'w:{kind}Default')}/{qn(f'w:{kind}')}")
            if found is None:
                continue
            own = default.find(qn(f"w:{kind}"))
            if own is None:
                r_pr = default.find(qn("w:rPr"))
                own = OxmlElement(f"w:{kind}")
                if kind == "pPr" and r_pr is not None:
                    r_pr.addprevious(own)
                else:
                    default.append(own)
            merged = copy.deepcopy(found)  # keeps the schema order of the defaults
            for child in list(own):
                old = merged.find(child.tag)
                if old is not None:
                    merged.replace(old, child)
                else:
                    merged.append(child)
            own.getparent().replace(own, merged)
        return default.get(qn("w:styleId"))

    def _prefix_refs(self, root):
        for name in _STYLE_REFS:
            for ref in root.iter(qn(name)):
                ref.set(qn("w:val"), self.tag + (ref.get(qn("w:val")) or ""))

    def _rename_styles(self, root, default_style):
        self._prefix_refs(root)
        for p in root.iter(qn("w:p")):
            p_pr = p.find(qn("w:pPr"))
            if p_pr is None:
                p_pr = OxmlElement("w:pPr")
                p.insert(0, p_pr)
            if p_pr.find(qn("w:pStyle")) is None:
                ref = OxmlElement("w:pStyle")
                ref.set(qn("w:val"), default_style)
                p_pr.insert(0, ref)

    # -- lists ----------------------------------------------------------------
    def _import_numbering(self):
        rel = next((r for r in self.source.part.rels.values() if r.reltype == RT.NUMBERING), None)
        if rel is None:
            return
        own = next((r for r in self.cover.part.rels.values() if r.reltype == RT.NUMBERING), None)
        src = copy.deepcopy(rel.target_part.element)
        refs = [el for root in (self.source.element.body, self.cover.styles.element) for el in root.iter(qn("w:numId"))]
        refs = [el for el in refs if root_of(el) is not self.cover.styles.element or self._is_imported(el)]
        for el in src.iter(qn("w:pStyle"), qn("w:styleLink"), qn("w:numStyleLink")):
            el.set(qn("w:val"), self.tag + (el.get(qn("w:val")) or ""))
        for pic in list(src.iter(qn("w:numPicBullet"))):
            pic.getparent().remove(pic)
        if own is None:
            part = Part(
                PackURI(f"/word/{self.tag}numbering.xml"),
                CT.WML_NUMBERING,
                etree.tostring(src),
                self.cover.part.package,
            )
            self.cover.part.relate_to(part, RT.NUMBERING)
            return
        dst = own.target_part.element
        shift_abs = 1 + max([int(a.get(qn("w:abstractNumId"))) for a in dst.findall(qn("w:abstractNum"))] or [0])
        shift_num = 1 + max([int(n.get(qn("w:numId"))) for n in dst.findall(qn("w:num"))] or [0])
        first_num = dst.find(qn("w:num"))
        for a in src.findall(qn("w:abstractNum")):
            a.set(qn("w:abstractNumId"), str(int(a.get(qn("w:abstractNumId"))) + shift_abs))
            first_num.addprevious(a) if first_num is not None else dst.append(a)
        for n in src.findall(qn("w:num")):
            n.set(qn("w:numId"), str(int(n.get(qn("w:numId"))) + shift_num))
            ref = n.find(qn("w:abstractNumId"))
            ref.set(qn("w:val"), str(int(ref.get(qn("w:val"))) + shift_abs))
            dst.append(n)
        for el in refs:  # the source document is only in memory
            if el.get(qn("w:val")) not in (None, "0"):
                el.set(qn("w:val"), str(int(el.get(qn("w:val"))) + shift_num))

    def _is_imported(self, el):
        while el is not None and el.tag != qn("w:style"):
            el = el.getparent()
        return el is not None and el.get(qn("w:styleId")).startswith(self.tag)

    # -- pictures, headers, footers, links -------------------------------------
    def _copy_part(self, part):
        if part in self.parts:
            return self.parts[part]
        blob = part.blob
        if part.content_type.startswith("image/"):
            key = hashlib.sha1(blob).digest()
            if key in self.images:
                self.parts[part] = self.images[key]
                return self.images[key]
        folder, name = posixpath.split(str(part.partname))
        if part.content_type in (CT.WML_HEADER, CT.WML_FOOTER):
            root = etree.fromstring(blob)
            self._rename_styles(root, self.default_style)
            blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        new = Part(PackURI(f"{folder}/{self.tag}{name}"), part.content_type, blob, self.cover.part.package)
        self.parts[part] = new
        if part.content_type.startswith("image/"):
            self.images[hashlib.sha1(blob).digest()] = new
        for r_id, rel in part.rels.items():  # same ids, so the copied XML still fits
            target = rel.target_ref if rel.is_external else self._copy_part(rel.target_part)
            new.rels.add_relationship(rel.reltype, target, r_id, rel.is_external)
        return new

    def _move_relationships(self, root):
        rels, moved = self.source.part.rels, {}
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            for attr, old in list(el.attrib.items()):
                if not attr.startswith(_R) or old not in rels:
                    continue
                if old not in moved:
                    rel = rels[old]
                    moved[old] = (
                        self.cover.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
                        if rel.is_external
                        else self.cover.part.relate_to(self._copy_part(rel.target_part), rel.reltype)
                    )
                el.set(attr, moved[old])

    def _complete_headers(self, root):
        """A section without its own header would silently repeat the cover letter's letterhead."""
        first = next(root.iter(qn("w:sectPr")), None)
        if first is None:
            first = OxmlElement("w:sectPr")
            root.append(first)
        kinds = ["default"] + (["first"] if first.find(qn("w:titlePg")) is not None else [])
        for what, ctype, reltype, tag in (
            ("header", CT.WML_HEADER, RT.HEADER, "hdr"),
            ("footer", CT.WML_FOOTER, RT.FOOTER, "ftr"),
        ):
            for kind in kinds:
                if any(r.get(qn("w:type")) == kind for r in first.findall(qn(f"w:{what}Reference"))):
                    continue
                part = Part(
                    PackURI(f"/word/{self.tag}empty_{what}_{kind}.xml"),
                    ctype,
                    f"<w:{tag} {nsdecls('w')}><w:p/></w:{tag}>".encode(),
                    self.cover.part.package,
                )
                ref = OxmlElement(f"w:{what}Reference")
                ref.set(qn("w:type"), kind)
                ref.set(qn("r:id"), self.cover.part.relate_to(part, reltype))
                first.insert(0, ref)
        for t in first.findall(qn("w:type")):
            t.set(qn("w:val"), "nextPage")

    @staticmethod
    def _renumber(body):
        """Drawing and bookmark ids must be unique in a document."""
        i = 1
        for el in body.iter():
            if isinstance(el.tag, str) and el.tag.endswith("}docPr"):
                el.set("id", str(i))
                i += 1
        ids = {}
        for n, el in enumerate(body.iter(qn("w:bookmarkStart"), qn("w:bookmarkEnd"))):
            old = el.get(qn("w:id"))
            if el.tag == qn("w:bookmarkStart"):
                ids[old] = str(n)
            el.set(qn("w:id"), ids.get(old, str(n)))


def root_of(el):
    while el.getparent() is not None:
        el = el.getparent()
    return el
