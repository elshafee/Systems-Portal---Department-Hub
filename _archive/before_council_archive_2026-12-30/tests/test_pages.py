"""Who may open what, and that the main pages answer."""

import re
import unittest
from unittest import mock

import tests  # noqa: F401  (prepares the settings)

import sign_in
from app import app

PAGES = (
    "/portal",
    "/",
    "/documents",
    "/tracking",
    "/incoming",
    "/council",
    "/contacts",
    "/templates",
    "/trash",
    "/stamp",
)


class Pages(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def enter(self):
        signed_in = mock.patch.object(sign_in, "valid", return_value=True)
        signed_in.start()
        self.addCleanup(signed_in.stop)
        with self.client.session_transaction() as s:
            s["user"] = {"email": "admin@example.edu", "name": "Admin"}

    def test_visitors_are_sent_to_sign_in(self):
        for page in PAGES:
            with self.subTest(page):
                answer = self.client.get(page)
                self.assertEqual(answer.status_code, 302)
                self.assertIn("/login", answer.location)

    def test_unknown_people_are_shown_whom_to_ask(self):
        self.assertNotIn("ask-title", self.client.get("/login").text)
        page = self.client.get("/login").text
        token = re.search(r'name="csrf-token" content="([^"]+)"', page).group(1)
        answer = self.client.post("/login", data={"email": "nobody@example.edu", "csrf_token": token})
        self.assertEqual(answer.status_code, 302)
        page = self.client.get("/login").text
        self.assertIn("ask-title", page)
        self.assertIn("deeplink/compose?to=ESSIC-Support%40horus.edu.eg", page.replace("@", "%40"))
        self.assertIn("nobody@example.edu", page)
        self.assertNotIn("ask-title", self.client.get("/login").text)

    def test_pages_open_after_signing_in(self):
        self.enter()
        for page in PAGES:
            with self.subTest(page):
                self.assertEqual(self.client.get(page).status_code, 200)

    def test_forms_without_the_security_token_are_refused(self):
        self.enter()
        self.assertGreaterEqual(self.client.post("/contacts/add", data={"name": "x"}).status_code, 400)

    def test_scheduled_addresses_need_the_secret(self):
        self.assertIn(self.client.get("/api/keep-alive").status_code, (302, 401, 403))


if __name__ == "__main__":
    unittest.main()
