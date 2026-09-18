"""Unit tests for app.services.mailer (no network)."""

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import mailer  # noqa: E402
from app.services.otp import PURPOSE_RESET_PASSWORD, PURPOSE_VERIFY_EMAIL  # noqa: E402

RESEND_CONFIG = {
    "MAIL_BACKEND": "resend",
    "MAIL_FROM": "AllergyMap <no-reply@allergymap.example>",
    "RESEND_API_KEY": "re_test_key",
    "MAIL_ASYNC": False,
}


class TestMessageTexts(unittest.TestCase):
    def test_verification_email_carries_the_code(self):
        subject, text, html = mailer.render_code_email("042917", PURPOSE_VERIFY_EMAIL)
        self.assertIn("042917", subject)
        self.assertIn("042917", text)
        self.assertIn("042917", html)
        self.assertIn("ignore this email", text)

    def test_reset_email_says_what_it_is_for(self):
        subject, text, _ = mailer.render_code_email("111222", PURPOSE_RESET_PASSWORD)
        self.assertIn("password", subject.lower())
        self.assertIn("password stays the same", text)

    def test_unknown_purpose_is_refused(self):
        with self.assertRaises(ValueError):
            mailer.render_code_email("111222", "other")

    def test_existing_account_notice_has_no_code(self):
        subject, text, html = mailer.render_existing_account_email("https://allergymap.example")
        self.assertIn("already", subject.lower())
        self.assertNotRegex(text, r"\b\d{6}\b")
        self.assertIn("https://allergymap.example/login.html", text)

    def test_html_escapes_its_input(self):
        _, _, html = mailer.render_code_email("123456", PURPOSE_VERIFY_EMAIL,
                                              base_url='https://x.example/"><script>')
        self.assertNotIn("<script>", html)


class TestResendRequest(unittest.TestCase):
    def test_request_shape(self):
        request = mailer.build_resend_request(
            "re_key", "AllergyMap <a@b.example>", "george@example.com", "Subject", "Text", "<p>Html</p>"
        )
        self.assertEqual(request.full_url, "https://api.resend.com/emails")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer re_key")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        body = json.loads(request.data)
        self.assertEqual(body["from"], "AllergyMap <a@b.example>")
        self.assertEqual(body["to"], ["george@example.com"])
        self.assertEqual(body["subject"], "Subject")
        self.assertEqual(body["text"], "Text")
        self.assertEqual(body["html"], "<p>Html</p>")

    def test_successful_send(self):
        response = mock.MagicMock(status=200)
        response.__enter__.return_value = response
        with mock.patch("urllib.request.urlopen", return_value=response) as urlopen:
            mailer.send_email(RESEND_CONFIG, "g@example.com", "S", "T", "<p>H</p>")
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(urlopen.call_args.kwargs["timeout"], mailer.RESEND_TIMEOUT_SECONDS)

    def test_provider_error_becomes_mail_error_without_the_body(self):
        error = urllib.error.HTTPError(
            mailer.RESEND_ENDPOINT, 403, "Forbidden", {},
            io.BytesIO(b'{"message":"The allergymap.example domain is not verified"}'),
        )
        with mock.patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(mailer.MailError) as ctx:
                mailer.send_email(RESEND_CONFIG, "g@example.com", "123456 is your code", "123456", "")
        self.assertIn("403", str(ctx.exception))
        self.assertIn("not verified", str(ctx.exception))
        self.assertNotIn("123456", str(ctx.exception))

    def test_network_error_becomes_mail_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            with self.assertRaises(mailer.MailError):
                mailer.send_email(RESEND_CONFIG, "g@example.com", "S", "T", "H")

    def test_failed_dispatch_is_logged_not_raised(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            with self.assertLogs("allergymap.mail", level="ERROR") as logs:
                mailer.dispatch(RESEND_CONFIG, "george@example.com", "S", "T", "H")
        self.assertIn("g***@example.com", logs.output[0])
        self.assertNotIn("george@example.com", logs.output[0])


class TestLocalBackends(unittest.TestCase):
    def setUp(self):
        mailer.OUTBOX.clear()

    def test_memory_backend_collects_messages(self):
        mailer.send_code({"MAIL_BACKEND": "memory", "MAIL_ASYNC": False},
                         "a@b.gr", "123456", PURPOSE_VERIFY_EMAIL)
        self.assertEqual(len(mailer.OUTBOX), 1)
        self.assertEqual(mailer.OUTBOX[0]["to"], "a@b.gr")

    def test_console_backend_logs_the_message(self):
        with self.assertLogs("allergymap.mail", level="WARNING") as logs:
            mailer.send_code({"MAIL_BACKEND": "console", "MAIL_ASYNC": False},
                             "a@b.gr", "654321", PURPOSE_VERIFY_EMAIL)
        self.assertIn("654321", "\n".join(logs.output))
        self.assertIn(mailer.PLACEHOLDER_SENDER, "\n".join(logs.output))

    def test_async_dispatch_still_delivers(self):
        config = {"MAIL_BACKEND": "memory", "MAIL_ASYNC": True}
        with mock.patch("threading.Thread") as thread:
            mailer.send_code(config, "a@b.gr", "123456", PURPOSE_VERIFY_EMAIL)
            target = thread.call_args.kwargs["target"]
        target()   # run what the thread would have run
        self.assertEqual(len(mailer.OUTBOX), 1)


if __name__ == "__main__":
    unittest.main()
