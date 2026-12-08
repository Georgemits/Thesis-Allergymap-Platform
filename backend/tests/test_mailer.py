"""Unit tests for app.services.mailer (no network)."""

import contextlib
import io
import json
import re
import smtplib
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import mailer  # noqa: E402
from app.services.otp import CODE_TTL_MINUTES, PURPOSE_RESET_PASSWORD, PURPOSE_VERIFY_EMAIL  # noqa: E402

RESEND_CONFIG = {
    "MAIL_BACKEND": "resend",
    "MAIL_FROM": "AllergyMap <no-reply@allergymap.example>",
    "RESEND_API_KEY": "re_test_key",
    "MAIL_ASYNC": False,
}

SMTP_CONFIG = {
    "SECRET_KEY": "x" * 40,
    "MAIL_BACKEND": "smtp",
    "MAIL_FROM": "",
    "SMTP_HOST": "smtp.gmail.com",
    "SMTP_PORT": 587,
    "SMTP_SECURITY": "starttls",
    "SMTP_USERNAME": "allergymap.test@gmail.com",
    # As Google displays an app password: four groups of four letters.
    "SMTP_PASSWORD": "abcd efgh ijkl mnop",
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


GREEK_LETTER = re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]")


class TestMessageLanguages(unittest.TestCase):
    """The same three messages in Greek, for a participant who chose Greek."""

    def test_greek_verification_email(self):
        subject, text, html = mailer.render_code_email("042917", PURPOSE_VERIFY_EMAIL, language="el")
        for part in (subject, text, html):
            self.assertIn("042917", part)
            self.assertRegex(part, GREEK_LETTER)
        self.assertIn("κωδικός επαλήθευσής", subject)
        self.assertIn(f"{CODE_TTL_MINUTES} λεπτά", text)
        self.assertNotIn("ignore this email", text)
        self.assertTrue(html.startswith('<div lang="el" '))

    def test_greek_reset_email_names_the_password_and_not_only_a_code(self):
        subject, text, _ = mailer.render_code_email("111222", PURPOSE_RESET_PASSWORD, language="el")
        self.assertIn("111222", subject)
        self.assertIn("κωδικό πρόσβασης", subject)
        self.assertIn("Ο κωδικός πρόσβασής σας μένει ο ίδιος", text)

    def test_greek_existing_account_notice_has_no_code_and_the_sign_in_link(self):
        subject, text, html = mailer.render_existing_account_email("https://allergymap.example", "el")
        self.assertRegex(subject, GREEK_LETTER)
        self.assertNotRegex(text, r"\b\d{6}\b")
        self.assertIn("Σύνδεση: https://allergymap.example/login.html", text)
        self.assertIn("Πανεπιστημίου Πατρών", html)

    def test_english_is_the_default_and_the_fallback(self):
        english = mailer.render_code_email("042917", PURPOSE_VERIFY_EMAIL)
        self.assertEqual(mailer.render_code_email("042917", PURPOSE_VERIFY_EMAIL, language="en"), english)
        self.assertEqual(mailer.render_code_email("042917", PURPOSE_VERIFY_EMAIL, language="fr"), english)
        self.assertNotIn(" lang=", english[2])
        self.assertEqual(mailer.render_existing_account_email(language="de"),
                         mailer.render_existing_account_email())

    def test_every_language_has_every_message_with_the_same_values(self):
        """A message added or reworded in English has to be written in Greek too."""
        def shape(node):
            if isinstance(node, dict):
                return {key: shape(value) for key, value in node.items()}
            if isinstance(node, list):
                return [shape(value) for value in node]
            return sorted(re.findall(r"\{(\w+)\}", node))

        english = shape(mailer.TEXTS["en"])
        self.assertEqual(set(mailer.LANGUAGES), {"en", "el"})
        for language in mailer.LANGUAGES:
            self.assertEqual(shape(mailer.TEXTS[language]), english, language)

    def test_greek_is_greek_and_written_as_the_site_writes_it(self):
        def texts(node):
            if isinstance(node, dict):
                for value in node.values():
                    yield from texts(value)
            elif isinstance(node, list):
                for value in node:
                    yield from texts(value)
            else:
                yield node

        for text in texts(mailer.TEXTS["el"]):
            if text == mailer.TEXTS["en"]["site"]:      # "AllergyMap: {url}", a name and an address
                continue
            self.assertRegex(text, GREEK_LETTER, text)
            self.assertNotRegex(text, "[\u00b7\u0387]", text)          # no raised dot between clauses
            self.assertNotRegex(text, r";\s+\S", text)                 # ";" is the Greek question mark

    def test_the_language_reaches_the_message_that_is_sent(self):
        mailer.OUTBOX.clear()
        config = {"MAIL_BACKEND": "memory", "MAIL_ASYNC": False}
        mailer.send_code(config, "a@example.com", "042917", PURPOSE_VERIFY_EMAIL, "el")
        mailer.send_existing_account_notice(config, "a@example.com", "el")
        mailer.send_code(config, "a@example.com", "042917", PURPOSE_VERIFY_EMAIL)
        greek_code, greek_notice, english_code = mailer.OUTBOX
        self.assertIn("κωδικός επαλήθευσής", greek_code["subject"])
        self.assertIn("Έχετε ήδη λογαριασμό", greek_notice["subject"])
        self.assertIn("verification code", english_code["subject"])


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


class TestSmtpBackend(unittest.TestCase):
    def fake_server(self, factory_name="smtplib.SMTP"):
        """Replace the SMTP client class; returns (class mock, server mock)."""
        patcher = mock.patch(factory_name)
        factory = patcher.start()
        self.addCleanup(patcher.stop)
        server = factory.return_value
        server.__enter__.return_value = server
        return factory, server

    def test_message_has_a_text_and_an_html_version(self):
        message = mailer.build_smtp_message("AllergyMap <a@gmail.com>", "g@example.com",
                                            "123456 is your code", "Text 123456", "<p>Html</p>")
        self.assertEqual(message["To"], "g@example.com")
        self.assertEqual(message["Subject"], "123456 is your code")
        self.assertTrue(message["Message-ID"].endswith("@gmail.com>"))
        self.assertIsNotNone(message["Date"])
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        self.assertIn("Text 123456", message.get_body(("plain",)).get_content())
        self.assertIn("<p>Html</p>", message.get_body(("html",)).get_content())

    def test_gmail_send_uses_starttls_and_the_app_password_without_spaces(self):
        factory, server = self.fake_server()
        mailer.send_email(SMTP_CONFIG, "g@example.com", "S", "T", "<p>H</p>")
        factory.assert_called_once_with("smtp.gmail.com", 587, timeout=mailer.SMTP_TIMEOUT_SECONDS)
        server.starttls.assert_called_once()
        server.login.assert_called_once_with("allergymap.test@gmail.com", "abcdefghijklmnop")
        sent = server.send_message.call_args.args[0]
        self.assertEqual(sent["From"], "AllergyMap <allergymap.test@gmail.com>")
        self.assertEqual(sent["To"], "g@example.com")

    def test_ssl_mode_uses_tls_from_the_first_byte(self):
        factory, server = self.fake_server("smtplib.SMTP_SSL")
        config = dict(SMTP_CONFIG, SMTP_PORT=465, SMTP_SECURITY="ssl")
        mailer.send_email(config, "g@example.com", "S", "T", "H")
        self.assertEqual(factory.call_args.args, ("smtp.gmail.com", 465))
        server.starttls.assert_not_called()
        server.login.assert_called_once()

    def test_other_servers_keep_the_password_and_mail_from_is_the_sender(self):
        _, server = self.fake_server()
        config = dict(SMTP_CONFIG, SMTP_HOST="mail.example.org", SMTP_PASSWORD="pass word",
                      MAIL_FROM="AllergyMap <noreply@example.org>")
        mailer.send_email(config, "g@example.com", "S", "T", "H")
        server.login.assert_called_once_with("allergymap.test@gmail.com", "pass word")
        self.assertEqual(server.send_message.call_args.args[0]["From"],
                         "AllergyMap <noreply@example.org>")

    def test_refused_login_points_to_app_passwords_and_hides_the_code(self):
        _, server = self.fake_server()
        server.login.side_effect = smtplib.SMTPAuthenticationError(
            535, b"5.7.8 Username and Password not accepted.")
        with self.assertRaises(mailer.MailError) as ctx:
            mailer.send_email(SMTP_CONFIG, "g@example.com", "123456 is your code", "123456", "")
        self.assertIn("535", str(ctx.exception))
        self.assertIn("app password", str(ctx.exception))
        self.assertNotIn("123456", str(ctx.exception))

    def test_refused_recipient_is_not_repeated_in_the_error(self):
        _, server = self.fake_server()
        server.send_message.side_effect = smtplib.SMTPRecipientsRefused(
            {"george@example.com": (550, b"5.1.1 No such user")})
        with self.assertRaises(mailer.MailError) as ctx:
            mailer.send_email(SMTP_CONFIG, "george@example.com", "S", "T", "H")
        self.assertNotIn("george@example.com", str(ctx.exception))

    def test_unreachable_server_becomes_mail_error(self):
        factory, _ = self.fake_server()
        factory.side_effect = OSError("[Errno 101] Network is unreachable")
        with self.assertRaises(mailer.MailError) as ctx:
            mailer.send_email(SMTP_CONFIG, "g@example.com", "S", "T", "H")
        self.assertIn("smtp.gmail.com:587", str(ctx.exception))

    def test_background_send_receives_the_smtp_settings(self):
        # dispatch() copies the settings for its thread. A setting missing from
        # that copy would break every real send while synchronous tests pass.
        _, server = self.fake_server()
        config = dict(SMTP_CONFIG, MAIL_ASYNC=True)
        with mock.patch("threading.Thread") as thread:
            mailer.send_code(config, "g@example.com", "123456", PURPOSE_VERIFY_EMAIL)
            target = thread.call_args.kwargs["target"]
        target()   # run what the thread would have run
        server.login.assert_called_once_with("allergymap.test@gmail.com", "abcdefghijklmnop")
        self.assertIn("123456", server.send_message.call_args.args[0]["Subject"])


class TestSendTestEmailScript(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        import send_test_email

        self.script = send_test_email
        mailer.OUTBOX.clear()

    def run_script(self, config, *patches):
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(self.script, "load_config", return_value=config))
            stack.enter_context(mock.patch("sys.stdout", out))
            for extra in patches:
                stack.enter_context(extra)
            status = self.script.main(["me@example.com"])
        return status, out.getvalue()

    def test_reads_the_same_settings_as_the_app(self):
        self.assertEqual(self.script.load_config("testing")["MAIL_BACKEND"], "memory")

    def test_success(self):
        status, output = self.run_script({"SECRET_KEY": "x" * 40, "MAIL_BACKEND": "memory"})
        self.assertEqual(status, 0)
        self.assertIn("Accepted", output)
        self.assertEqual(mailer.OUTBOX[-1]["to"], "me@example.com")

    def test_failure_prints_the_reason(self):
        with self.assertLogs("allergymap.config", level="INFO"):
            status, output = self.run_script(
                SMTP_CONFIG, mock.patch("smtplib.SMTP", side_effect=OSError("unreachable")))
        self.assertEqual(status, 1)
        self.assertIn("Not sent: Could not talk to smtp.gmail.com:587", output)

    def test_incomplete_settings_are_reported(self):
        with self.assertLogs("allergymap.config", level="ERROR"):
            status, output = self.run_script(dict(SMTP_CONFIG, SMTP_PASSWORD=""))
        self.assertEqual(status, 1)
        self.assertIn("incomplete", output)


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
