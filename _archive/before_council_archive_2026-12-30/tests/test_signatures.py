"""The signatures at the end of a letter: several positions, several people, and dragged places."""

import io
import unittest

from docx import Document as Word

from tests import ROOT

from offices import OFFICE_CONFIGS
from services.letter_builder import build_letter
from services.signatures import clean_main, clean_signers

FIELDS = {"recipient": "عميد الكلية", "subject": "حجز قاعة", "full_body": "نص الخطاب", "sender": "مدير المركز"}


def letter(office="ESSIC", mark=False, **options):
    out = io.BytesIO()
    config = OFFICE_CONFIGS[office]
    build_letter(str(ROOT / "core_app" / config["template"]), out, "0001", config, FIELDS, options, mark=mark)
    out.seek(0)
    return Word(out)


def last_lines(doc):
    return [p.text.strip() for row in doc.tables[-1].rows for c in row.cells for p in c.paragraphs if p.text.strip()]


class Cleaning(unittest.TestCase):
    def test_several_positions_are_kept_one_per_line(self):
        found = clean_signers([{"title": " عميد \n\n مدير   الجودة ", "name": "أ"}, {"title": "", "name": " "}])
        self.assertEqual(found, [{"title": "عميد\nمدير الجودة", "name": "أ"}])

    def test_wrong_places_are_ignored_and_far_ones_pulled_in(self):
        for wrong in ("x", [1], [1, "a", 2], [float("nan"), 1, 2], None):
            self.assertEqual(clean_main({"place": wrong}), {})
        self.assertEqual(clean_main({"place": [-50, 9999, 100]}), {"place": [0, 650, 100.0]})


class Letters(unittest.TestCase):
    def test_every_department_prints_all_positions(self):
        for office in OFFICE_CONFIGS:
            with self.subTest(office):
                lines = last_lines(
                    letter(
                        office,
                        main_signature={"titles": "رئيس لجنة المختبرات"},
                        signers=[{"title": "أمين المجلس\nمدير الجودة", "name": "سارة"}],
                    )
                )
                for text in ("رئيس لجنة المختبرات", "أمين المجلس", "مدير الجودة", "سارة"):
                    self.assertIn(text, lines)
                self.assertLess(lines.index("أمين المجلس"), lines.index("سارة"))

    def test_dragged_signatures_fill_the_text_width_exactly(self):
        places = ([100, 0, 150], [100, 10, 150], [380, 300, 120], [599, 650, 600])
        for main in places:
            for other in places:
                with self.subTest(main=main, other=other):
                    signers = [{"title": "أمين", "name": "سارة", "place": other}]
                    table = letter(main_signature={"place": main}, signers=signers).tables[-1]._tbl
                    widths = [int(g.get(g.keys()[0])) for g in table.tblGrid]
                    self.assertTrue(all(w > 0 for w in widths))
                    for row in table.tr_lst:
                        self.assertEqual(sum(tc.grid_span for tc in row.tc_lst), len(widths))
                        self.assertEqual(sum(tc.width.twips for tc in row.tc_lst), sum(widths))

    def test_marks_are_only_in_the_preview(self):
        signers = [{"title": "أمين", "name": "سارة"}]
        self.assertNotIn("_sig_", letter(signers=signers).element.xml)
        self.assertIn("_sig_main_0", letter(signers=signers, mark=True).element.xml)


if __name__ == "__main__":
    unittest.main()
