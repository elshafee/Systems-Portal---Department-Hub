"""Councils: older minutes, when a meeting can be presented, editing the minutes, and the free QR code."""

import io
import json
import re
import unittest
import zipfile
from datetime import date, datetime, timedelta
from unittest import mock

import tests  # noqa: F401  (prepares the settings)

import sign_in
from app import app
from docx import Document
from models import CouncilMeeting, VerifyToken, db
from routes import council
from services import council_archive as reader
from services import signatures

PDF = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj "
    b"2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF"
)
PAGE_1 = {
    "number": "٤١",
    "date": "9/3/2025",
    "chair": "أ.د/ رئيس المجلس",
    "members": [{"name": "د/ عضو أول", "role": "عضواً"}, {"name": "د/ عضو أول", "role": "عضواً"}],
    "items": [
        {"section": "شئون الطلاب", "n": "1", "title": "موضوع أول", "decision": "الموافقة"},
        {"n": "2", "title": "موضوع مقطوع"},
    ],
}
PAGE_2 = {
    "items": [
        {"continued": True, "title": "بقية الموضوع", "decision": "التأجيل"},
        {"n": "3", "title": "موضوع ثالث"},
    ]
}


class Council(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        signed_in = mock.patch.object(sign_in, "valid", return_value=True)
        signed_in.start()
        self.addCleanup(signed_in.stop)
        with self.client.session_transaction() as s:
            s["user"] = {"email": "admin@example.edu", "name": "Admin"}
        self.client.get("/portal")
        page = self.client.get("/council").text
        self.csrf = {"X-CSRFToken": re.search(r'name="csrf-token" content="([^"]+)"', page).group(1)}

    def post(self, path, **more):
        return self.client.post(path, headers=self.csrf, **more)

    def meeting(self, day=None, status="draft", number=50, name="مجلس الاختبار", **options):
        """A meeting with two topics; its id."""
        day = day or date.today() + timedelta(days=3)
        form = {"name": name, "number": number, "year": "2026-2027", "date": day.isoformat(), "time": ""}
        answer = self.post("/council/new", data=form)
        key = int(re.search(r"/council/(\d+)", answer.location).group(1))
        for title in ("الموضوع الأول", "الموضوع الثاني"):
            answer = self.post(f"/api/council/{key}/topics", json={"action": "add", "title": title})
            self.assertEqual(answer.status_code, 200)
        with app.app_context():
            m = db.session.get(CouncilMeeting, key)
            m.status = status
            m.options = json.dumps({**council.load(m.options), **options})
            db.session.commit()
        return key

    def details(self, key, **more):
        with app.app_context():
            m = db.session.get(CouncilMeeting, key)
            body = {"council_name": m.council_name, "number": m.number, "date": m.meeting_date.isoformat()}
        answer = self.post(f"/api/council/{key}/details", json={**body, **more})
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json

    def minutes(self, key, mark=False):
        answer = self.client.get(f"/council/{key}/minutes.docx" + ("?mark=1" if mark else ""))
        self.assertEqual(answer.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(answer.data)) as z:
            return z.read("word/document.xml").decode()

    # ── Reading ──
    def test_pages_are_joined(self):
        m = reader.merge([PAGE_1, PAGE_2])
        self.assertEqual((m["number"], m["date"], len(m["members"])), ("41", "2025-03-09", 1))
        self.assertEqual([t["title"] for t in m["topics"]], ["موضوع أول", "موضوع مقطوع\nبقية الموضوع", "موضوع ثالث"])
        self.assertEqual(m["topics"][1]["decision"], "التأجيل")
        self.assertEqual(m["topics"][2]["section"], "شئون الطلاب")

    def test_strange_answers_do_not_break_the_reading(self):
        self.assertEqual(reader.parse('<think>{x}</think>```json\n{"number": 7, "items": "?"}\n```')["number"], "7")
        for text in ("", "لا أستطيع", "{", "[1]"):
            with self.subTest(text), self.assertRaises(ValueError):
                reader.parse(text)
        self.assertEqual(reader.merge([None, 3, {"members": [1], "items": [None]}])["topics"], [])

    def test_a_page_goes_only_to_a_private_provider(self):
        asked = []
        def look(name, key, picture):
            asked.append(name)
            return json.dumps(PAGE_1)
        with (
            app.app_context(),
            mock.patch("services.ai_generator.get_user_keys", return_value={"gemini": "k", "groq": "k"}),
            mock.patch.object(reader, "_look", side_effect=look),
        ):
            self.assertEqual(reader.read_page(b"x", "a@b.c")["model"], "Groq")
        with app.app_context(), mock.patch("services.ai_generator.get_user_keys", return_value={"gemini": "k"}):
            self.assertIn("error", reader.read_page(b"x", "a@b.c"))
        self.assertEqual(asked, ["Groq"])

    def test_reading_without_a_key_explains_itself(self):
        jpeg = (io.BytesIO(b"\xff\xd8\xff" + b"0" * 50), "page.jpg")
        answer = self.post("/api/council/archive/page", data={"page": jpeg})
        self.assertEqual(answer.status_code, 503)
        self.assertIn("مفتاح", answer.json["error"])

    # ── Older councils ──
    def test_an_older_council_is_kept_with_its_original(self):
        found = {**PAGE_1, "topics": PAGE_1["items"], "code": "م-41"}
        form = {"number": "41", "date": "2025-03-09", "found": json.dumps(found)}
        answer = self.post("/api/council/archive", data={**form, "file": (io.BytesIO(PDF), "old.pdf")})
        self.assertEqual(answer.status_code, 200, answer.text)
        page = self.client.get(answer.json["url"]).text
        self.assertIn("عرض الأصل", page)
        self.assertRegex(page, r'id="presentBtn"[^>]*hidden')
        key = re.search(r"/council/(\d+)", answer.json["url"]).group(1)
        self.assertEqual(self.client.get(f"/council/{key}/original").data, PDF)
        self.assertEqual(self.client.get(f"/council/{key}/present").status_code, 302)
        self.assertIn("موضوع أول", self.minutes(key))
        again = self.post("/api/council/archive", data={**form, "file": (io.BytesIO(PDF), "old.pdf")})
        self.assertEqual(again.status_code, 409)
        # Copying from it takes neither the scan nor the archive mark
        new = self.post("/council/new", data={"name": "x", "number": 42, "date": "2027-03-09", "copy_from": key})
        copy = re.search(r"/council/(\d+)", new.location).group(1)
        self.assertEqual(self.client.get(f"/council/{copy}/original").status_code, 404)

    def test_a_future_date_or_no_file_is_refused(self):
        late = (date.today() + timedelta(days=2)).isoformat()
        for number, day in (("1", late), ("", "2025-01-01"), ("1", "2025-01-01")):
            form = {"number": number, "date": day}
            with self.subTest(form):
                self.assertEqual(self.post("/api/council/archive", data=form).status_code, 400)

    def test_a_word_file_is_read_without_ai(self):
        key = self.meeting()
        data = self.client.get(f"/council/{key}/minutes.docx").data
        answer = self.post("/api/council/archive/word", data={"file": (io.BytesIO(data), "m.docx")})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual([t["title"] for t in answer.json["topics"]], ["الموضوع الأول", "الموضوع الثاني"])
        self.assertTrue(answer.json["date"], answer.json)

    # ── Presenting ──
    def test_when_a_council_can_be_presented(self):
        noon = datetime(2026, 5, 10, 12, 0)
        def m(day, status="draft", time="", **o):
            return CouncilMeeting(meeting_date=day, status=status, meeting_time=time, options=json.dumps(o))
        today, before = noon.date(), noon.date() - timedelta(days=1)
        with app.app_context():
            self.assertFalse(council.is_over(m(today), noon))
            self.assertTrue(council.is_over(m(before), noon))
            self.assertFalse(council.is_over(m(today, invite={"clock": "11:00", "minutes": 120}), noon))
            self.assertTrue(council.is_over(m(today, invite={"clock": "09:00", "minutes": 120}), noon))
            self.assertTrue(council.can_present(m(before, "live")))
            self.assertFalse(council.can_present(m(today + timedelta(days=9), "closed")))

    def test_the_button_and_the_page_go_away_together(self):
        for day, status, shown in ((3, "draft", True), (-1, "draft", False), (-1, "live", True), (3, "closed", False)):
            with self.subTest(day=day, status=status):
                key = self.meeting(date.today() + timedelta(days=day), status, number=60)
                button = re.search(r'id="presentBtn"[^>]*>', self.client.get(f"/council/{key}").text)[0]
                self.assertEqual("hidden" not in button, shown)
                self.assertEqual(f"/council/{key}/present" in self.client.get("/council").text, shown)
                self.assertEqual(self.client.get(f"/council/{key}/present").status_code, 200 if shown else 302)
                if not shown:
                    self.assertEqual(self.post(f"/api/council/{key}/live", json={"action": "start"}).status_code, 409)

    def test_a_session_ended_by_mistake_resumes_the_same_day(self):
        now = council.cairo_time(datetime.utcnow()).date()
        key = self.meeting(now, "closed")
        self.assertIn("/present", self.post(f"/council/{key}/resume").location)
        old = self.meeting(now - timedelta(days=1), "closed")
        self.assertNotIn("/present", self.post(f"/council/{old}/resume").location)

    # ── Editing the minutes ──
    def test_paragraphs_and_choices(self):
        key = self.meeting()
        blocks = [
            {"place": "before", "title": "تصديق", "text": "نص قبل"},
            {"place": "after", "title": "", "text": "نص بعد"},
        ]
        self.details(key, blocks=blocks)
        xml = self.minutes(key)
        self.assertLess(xml.index("نص قبل"), xml.index("الموضوع الأول"))
        self.assertLess(xml.index("الموضوع الثاني"), xml.index("نص بعد"))
        self.assertNotIn("_edit_", xml)
        marked = self.minutes(key, mark=True)
        for name in ("_edit_opening", "_edit_block_0", "_edit_block_1", "_edit_title_", "_edit_decision_"):
            self.assertIn(name, marked)
        self.details(key)  # a page that does not know the paragraphs keeps them
        self.assertIn("نص بعد", self.minutes(key))
        self.details(key, blocks=[])
        self.assertNotIn("نص بعد", self.minutes(key))

    def test_a_word_version_replaces_the_minutes(self):
        key = self.meeting()
        self.assertEqual(self.post(f"/council/{key}/issue").status_code, 302)
        doc = Document()
        doc.add_paragraph("نسخة معدلة باليد")
        out = io.BytesIO()
        doc.save(out)
        self.post(f"/council/{key}/own-minutes", data={"file": (io.BytesIO(out.getvalue()), "e.docx")})
        self.assertIn("نسخة معدلة باليد", self.minutes(key))
        with app.app_context():
            number = db.session.get(CouncilMeeting, key).document_id
        self.assertEqual(self.client.get(f"/download/{number}").data, out.getvalue())
        self.post(f"/council/{key}/own-minutes", data={"remove": "1"})
        self.assertIn("الموضوع الأول", self.minutes(key))

    def test_postponed_topics_are_carried_over(self):
        self.meeting(date.today() - timedelta(days=30), "closed", number=70, name="مجلس آخر")
        with app.app_context():
            for t in CouncilMeeting.query.filter_by(number=70).one().topics:
                t.title, t.outcome = f"مرحّل {t.position}", "deferred"
            db.session.commit()
        key = self.meeting(date.today() + timedelta(days=1), number=71, name="مجلس آخر")
        out = self.post(f"/api/council/{key}/topics", json={"action": "carry"}).json
        self.assertEqual(len(out["topics"]), 4)
        self.assertEqual(len(self.post(f"/api/council/{key}/topics", json={"action": "carry"}).json["topics"]), 4)

    def test_decisions_are_found(self):
        self.meeting(date.today() - timedelta(days=5), "closed", number=80)
        page = self.client.get("/council/decisions?q=الاول")
        self.assertEqual(page.status_code, 200)
        self.assertIn("الموضوع الأول", page.text)
        self.assertNotIn("الموضوع الثاني", page.text)
        self.assertEqual(self.client.get("/council/decisions?excel=1").data[:2], b"PK")

    # ── QR code ──
    def test_the_qr_code_stands_anywhere(self):
        key = self.meeting()
        self.assertNotIn("_qrbox_", self.minutes(key))
        self.details(key, qr={"on": True, "box": ["first", 250, 12, 90]})
        xml = self.minutes(key)
        self.assertIn("_qrbox_first_2500_120_900", xml)
        self.assertIn(f"<wp:posOffset>{250 * 12700}</wp:posOffset>", xml)
        self.assertIn(f'cx="{90 * 12700}"', xml)
        self.post(f"/council/{key}/issue")
        with app.app_context():
            number = db.session.get(CouncilMeeting, key).document_id
            self.assertEqual(VerifyToken.query.filter_by(doc_id=number).count(), 1)

    def test_places_and_sizes_are_kept_on_the_page(self):
        self.assertEqual(signatures.clean_box(["x", -5, 9999, 10]), ["first", 0, 796.9, 45])
        self.assertEqual(signatures.clean_box(["last", 590, 0, 500]), ["last", 395.3, 0, 200])
        for raw in (None, [], [1, 2], ["first", "a", 1, 50], ["first", float("nan"), 1, 50], {"a": 1}):
            self.assertIsNone(signatures.clean_box(raw))


if __name__ == "__main__":
    unittest.main()
