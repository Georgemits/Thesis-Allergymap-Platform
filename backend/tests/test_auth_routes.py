"""Route-level tests for sign-up, sign-in and password reset (mongomock)."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import (  # noqa: E402
    OTHER_PASSWORD,
    STRONG_PASSWORD,
    last_code,
    make_app,
    requires_mongomock,
    sign_up,
)

EMAIL = "george@example.com"


@requires_mongomock
class AuthTestCase(unittest.TestCase):
    def setUp(self):
        from app.services import mailer

        self.app, self.db = make_app()
        self.client = self.app.test_client()
        self.outbox = mailer.OUTBOX

    def session_cookie(self, client=None):
        from app.services.sessions import COOKIE_NAME

        return (client or self.client).get_cookie(COOKIE_NAME)

    def me(self, client=None):
        return (client or self.client).get("/api/auth/me").get_json()["user"]


class TestSignUp(AuthTestCase):
    def test_full_flow_creates_a_verified_account_and_signs_in(self):
        response = self.client.post("/api/auth/register",
                                    json={"email": " George@Example.com ", "password": STRONG_PASSWORD})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["email"], EMAIL)
        self.assertEqual(response.headers["Cache-Control"], "no-store")

        # No account yet: it is created only when the code comes back.
        self.assertEqual(self.db.users.count_documents({}), 0)
        self.assertEqual(len(self.outbox), 1)
        self.assertNotIn(last_code(EMAIL), str(self.db.email_codes.find_one()))

        response = self.client.post("/api/auth/verify-email", json={
            "email": EMAIL, "code": last_code(EMAIL), "password": STRONG_PASSWORD,
        })
        self.assertEqual(response.status_code, 201)
        body = response.get_json()
        self.assertEqual(body["user"]["email"], EMAIL)
        self.assertNotIn("password_hash", body["user"])
        self.assertTrue(body["user"]["created_at"].endswith("+00:00"))

        cookie = self.session_cookie()
        self.assertIsNotNone(cookie)
        self.assertTrue(cookie.http_only)
        self.assertEqual(cookie.same_site, "Lax")
        self.assertEqual(self.me()["email"], EMAIL)

        stored = self.db.users.find_one({"email": EMAIL})
        self.assertNotEqual(stored["password_hash"], STRONG_PASSWORD)
        self.assertEqual(self.db.email_codes.count_documents({}), 0, "a used code must be gone")
        self.assertEqual(self.db.sessions.count_documents({}), 1)
        self.assertNotEqual(self.db.sessions.find_one()["token_hash"], cookie.value)

    def test_invalid_details_are_rejected_before_any_email(self):
        for body in ({"email": "nope", "password": STRONG_PASSWORD},
                     {"email": EMAIL, "password": "short"},
                     {"email": EMAIL},
                     {}):
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/api/auth/register", json=body).status_code, 400)
        self.assertEqual(self.outbox, [])

    def test_non_json_body_is_a_400_not_a_500(self):
        response = self.client.post("/api/auth/register", data="email=x", content_type="text/plain")
        self.assertEqual(response.status_code, 400)

    def test_registered_address_gets_the_same_answer_and_a_notice(self):
        sign_up(self.client, EMAIL)
        self.outbox.clear()
        other = self.app.test_client()
        existing = other.post("/api/auth/register", json={"email": EMAIL, "password": OTHER_PASSWORD})
        fresh = other.post("/api/auth/register", json={"email": "new@example.com", "password": OTHER_PASSWORD})

        self.assertEqual(existing.status_code, fresh.status_code)
        strip = lambda body: {k: v for k, v in body.items() if k != "email"}  # noqa: E731
        self.assertEqual(strip(existing.get_json()), strip(fresh.get_json()))
        notice = next(m for m in self.outbox if m["to"] == EMAIL)
        self.assertIn("already", notice["subject"].lower())
        self.assertNotRegex(notice["subject"], r"\d{6}")
        # The existing password is untouched.
        login = other.post("/api/auth/login", json={"email": EMAIL, "password": STRONG_PASSWORD})
        self.assertEqual(login.status_code, 200)

    def test_password_comes_from_whoever_holds_the_code(self):
        # An attacker registers the victim's address first with their own password...
        attacker = self.app.test_client()
        attacker.post("/api/auth/register", json={"email": EMAIL, "password": "attacker password"})
        # ...the victim receives the code and finishes with *their* password.
        victim = self.app.test_client()
        response = victim.post("/api/auth/verify-email", json={
            "email": EMAIL, "code": last_code(EMAIL), "password": STRONG_PASSWORD,
        })
        self.assertEqual(response.status_code, 201)
        bad = attacker.post("/api/auth/login", json={"email": EMAIL, "password": "attacker password"})
        self.assertEqual(bad.status_code, 401)

    def test_wrong_code_counts_and_five_wrong_codes_burn_it(self):
        self.client.post("/api/auth/register", json={"email": EMAIL, "password": STRONG_PASSWORD})
        right = last_code(EMAIL)
        wrong = f"{(int(right) + 1) % 1000000:06d}"
        for _ in range(5):
            response = self.client.post("/api/auth/verify-email",
                                        json={"email": EMAIL, "code": wrong, "password": STRONG_PASSWORD})
            self.assertEqual(response.status_code, 400)
        response = self.client.post("/api/auth/verify-email",
                                    json={"email": EMAIL, "code": right, "password": STRONG_PASSWORD})
        self.assertEqual(response.status_code, 400, "the right code is dead after five wrong ones")
        self.assertEqual(self.db.users.count_documents({}), 0)

    def test_expired_code_is_refused(self):
        self.client.post("/api/auth/register", json={"email": EMAIL, "password": STRONG_PASSWORD})
        past = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.db.email_codes.update_one({"email": EMAIL}, {"$set": {"expires_at": past}})
        response = self.client.post("/api/auth/verify-email", json={
            "email": EMAIL, "code": last_code(EMAIL), "password": STRONG_PASSWORD,
        })
        self.assertEqual(response.status_code, 400)

    def test_code_cannot_be_used_for_another_address(self):
        self.client.post("/api/auth/register", json={"email": EMAIL, "password": STRONG_PASSWORD})
        response = self.client.post("/api/auth/verify-email", json={
            "email": "someone.else@example.com", "code": last_code(EMAIL), "password": STRONG_PASSWORD,
        })
        self.assertEqual(response.status_code, 400)

    def test_malformed_code_is_a_clear_400(self):
        response = self.client.post("/api/auth/verify-email",
                                    json={"email": EMAIL, "code": "12ab", "password": STRONG_PASSWORD})
        self.assertEqual(response.status_code, 400)
        self.assertIn("6-digit", response.get_json()["error"])

    def test_resend_is_quiet_during_the_cooldown(self):
        self.client.post("/api/auth/register", json={"email": EMAIL, "password": STRONG_PASSWORD})
        first = last_code(EMAIL)
        again = self.client.post("/api/auth/register", json={"email": EMAIL, "password": STRONG_PASSWORD})
        self.assertEqual(again.status_code, 202)
        self.assertEqual(len(self.outbox), 1, "no second email inside the cooldown")
        self.assertEqual(last_code(EMAIL), first)

    def test_resend_after_cooldown_replaces_the_code(self):
        self.client.post("/api/auth/register", json={"email": EMAIL, "password": STRONG_PASSWORD})
        first = last_code(EMAIL)
        earlier = datetime.now(timezone.utc) - timedelta(minutes=2)
        self.db.email_codes.update_one({"email": EMAIL}, {"$set": {"created_at": earlier}})
        self.client.post("/api/auth/register", json={"email": EMAIL, "password": STRONG_PASSWORD})
        second = last_code(EMAIL)
        self.assertEqual(self.db.email_codes.count_documents({}), 1)
        if first != second:  # (a one-in-a-million collision is not a failure)
            old = self.client.post("/api/auth/verify-email",
                                   json={"email": EMAIL, "code": first, "password": STRONG_PASSWORD})
            self.assertEqual(old.status_code, 400)

    def test_hourly_send_limit_per_address(self):
        from app.services.otp import MAX_CODE_SENDS_PER_EMAIL

        for _ in range(MAX_CODE_SENDS_PER_EMAIL):
            self.db.email_codes.delete_many({})  # skip the cooldown
            self.assertEqual(self.client.post(
                "/api/auth/register", json={"email": EMAIL, "password": STRONG_PASSWORD}
            ).status_code, 202)
        response = self.client.post("/api/auth/register",
                                    json={"email": EMAIL, "password": STRONG_PASSWORD})
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response.headers)

    def test_existing_account_at_verification_time_is_a_409(self):
        self.client.post("/api/auth/register", json={"email": EMAIL, "password": STRONG_PASSWORD})
        code = last_code(EMAIL)
        sign_up(self.app.test_client(), EMAIL)  # a second tab finished first
        self.db.email_codes.delete_many({})
        from app.services import otp

        now = datetime.now(timezone.utc)
        self.db.email_codes.insert_one(otp.build_code_document(
            EMAIL, otp.PURPOSE_VERIFY_EMAIL,
            otp.hash_code(code, self.app.config["SECRET_KEY"], EMAIL, otp.PURPOSE_VERIFY_EMAIL), now,
        ))
        response = self.client.post("/api/auth/verify-email",
                                    json={"email": EMAIL, "code": code, "password": STRONG_PASSWORD})
        self.assertEqual(response.status_code, 409)

    def test_answer_says_whether_the_code_was_emailed(self):
        response = self.client.post("/api/auth/register",
                                    json={"email": EMAIL, "password": STRONG_PASSWORD})
        self.assertEqual(response.get_json()["delivery"], "email")

        # A local copy with no email service writes the code to its log.
        self.app.config.update(MAIL_BACKEND="console")
        with self.assertLogs("allergymap.mail", level="WARNING") as logs:
            response = self.client.post("/api/auth/register",
                                        json={"email": "new@example.com", "password": STRONG_PASSWORD})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["delivery"], "log")
        self.assertRegex("\n".join(logs.output), r"\b\d{6}\b")

    def test_sign_up_is_unavailable_without_a_mail_provider(self):
        self.app.config.update(MAIL_BACKEND="resend", RESEND_API_KEY="", MAIL_FROM="")
        response = self.client.post("/api/auth/register",
                                    json={"email": EMAIL, "password": STRONG_PASSWORD})
        self.assertEqual(response.status_code, 503)
        response = self.client.post("/api/auth/forgot-password", json={"email": EMAIL})
        self.assertEqual(response.status_code, 503)


class TestSignIn(AuthTestCase):
    def setUp(self):
        super().setUp()
        sign_up(self.app.test_client(), EMAIL)
        self.outbox.clear()

    def login(self, email=EMAIL, password=STRONG_PASSWORD, client=None, ip="10.0.0.1"):
        return (client or self.client).post(
            "/api/auth/login", json={"email": email, "password": password},
            environ_base={"REMOTE_ADDR": ip},
        )

    def test_login_logout_cycle(self):
        response = self.login(email="  GEORGE@example.com")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.me()["email"], EMAIL)
        self.assertIsNotNone(self.db.users.find_one({"email": EMAIL})["last_login_at"])

        response = self.client.post("/api/auth/logout")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.me())
        self.assertEqual(self.db.sessions.count_documents({}), 1, "only the sign-up session is left")

    def test_failures_look_identical(self):
        wrong_password = self.login(password="not the password")
        no_account = self.login(email="nobody@example.com")
        malformed = self.login(email="not-an-email")
        empty = self.client.post("/api/auth/login", json={})
        for response in (wrong_password, no_account, malformed, empty):
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.get_json(), wrong_password.get_json())

    def test_wrong_type_password_is_a_plain_failure(self):
        response = self.client.post("/api/auth/login", json={"email": EMAIL, "password": ["x"]})
        self.assertEqual(response.status_code, 401)

    def test_five_wrong_passwords_pause_the_address(self):
        for _ in range(5):
            self.assertEqual(self.login(password="wrong password!", ip="10.0.0.2").status_code, 401)
        blocked = self.login(ip="10.0.0.3")  # right password, different client
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked.headers["Retry-After"]), 0)

    def test_many_failures_from_one_client_pause_that_client(self):
        from app.utils.throttle import LOGIN_FAILURES_PER_IP

        for n in range(LOGIN_FAILURES_PER_IP):
            self.login(email=f"user{n}@example.com", password="whatever1", ip="10.9.9.9")
        self.assertEqual(self.login(ip="10.9.9.9").status_code, 429)
        self.assertEqual(self.login(ip="10.9.9.10").status_code, 200)

    def test_success_clears_the_address_counter(self):
        for _ in range(4):
            self.login(password="wrong password!")
        self.assertEqual(self.login().status_code, 200)
        for _ in range(4):
            self.login(password="wrong password!")
        self.assertEqual(self.login().status_code, 200)

    def test_signing_in_replaces_a_planted_session(self):
        from app.services.sessions import COOKIE_NAME

        self.client.set_cookie(COOKIE_NAME, "attacker-chosen-value")
        self.login()
        self.assertNotEqual(self.session_cookie().value, "attacker-chosen-value")

    def test_unknown_or_expired_session_is_signed_out(self):
        from app.services.sessions import COOKIE_NAME

        self.client.set_cookie(COOKIE_NAME, "made-up")
        self.assertIsNone(self.me())
        self.login()
        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.db.sessions.update_many({}, {"$set": {"expires_at": past}})
        self.assertIsNone(self.me())

    def test_session_of_a_deleted_account_is_worthless(self):
        self.login()
        self.db.users.delete_many({})
        self.assertIsNone(self.me())


class TestPasswordReset(AuthTestCase):
    def setUp(self):
        super().setUp()
        self.elsewhere = self.app.test_client()
        sign_up(self.elsewhere, EMAIL)  # signed in on another device
        self.outbox.clear()

    def test_reset_flow(self):
        response = self.client.post("/api/auth/forgot-password", json={"email": EMAIL})
        self.assertEqual(response.status_code, 202)
        response = self.client.post("/api/auth/reset-password", json={
            "email": EMAIL, "code": last_code(EMAIL), "password": OTHER_PASSWORD,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.me()["email"], EMAIL)
        self.assertIsNone(self.me(self.elsewhere), "other devices are signed out")

        fresh = self.app.test_client()
        old = fresh.post("/api/auth/login", json={"email": EMAIL, "password": STRONG_PASSWORD})
        new = fresh.post("/api/auth/login", json={"email": EMAIL, "password": OTHER_PASSWORD})
        self.assertEqual((old.status_code, new.status_code), (401, 200))

    def test_unknown_address_gets_the_same_answer_and_no_email(self):
        known = self.client.post("/api/auth/forgot-password", json={"email": EMAIL})
        unknown = self.client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
        self.assertEqual(known.status_code, unknown.status_code)
        self.assertEqual(set(known.get_json()), set(unknown.get_json()))
        self.assertEqual([m["to"] for m in self.outbox], [EMAIL])

    def test_unknown_address_behaves_like_a_known_one_afterwards(self):
        # A code is stored (and never sent) for an unknown address too, so a
        # wrong code does the same thing for both.
        self.client.post("/api/auth/forgot-password", json={"email": EMAIL})
        self.client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
        for address in (EMAIL, "nobody@example.com"):
            with self.subTest(address=address):
                self.assertEqual(self.db.email_codes.count_documents(
                    {"email": address, "purpose": "reset_password"}), 1)
                response = self.client.post("/api/auth/reset-password", json={
                    "email": address, "code": "000000", "password": OTHER_PASSWORD,
                })
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.db.email_codes.find_one({"email": address})["attempts"], 1)

    def test_verification_code_cannot_reset_a_password(self):
        self.client.post("/api/auth/register", json={"email": "x@example.com", "password": STRONG_PASSWORD})
        response = self.client.post("/api/auth/reset-password", json={
            "email": "x@example.com", "code": last_code("x@example.com"), "password": OTHER_PASSWORD,
        })
        self.assertEqual(response.status_code, 400)

    def test_weak_new_password_keeps_the_code_alive(self):
        self.client.post("/api/auth/forgot-password", json={"email": EMAIL})
        code = last_code(EMAIL)
        weak = self.client.post("/api/auth/reset-password",
                                json={"email": EMAIL, "code": code, "password": "short"})
        self.assertEqual(weak.status_code, 400)
        good = self.client.post("/api/auth/reset-password",
                                json={"email": EMAIL, "code": code, "password": OTHER_PASSWORD})
        self.assertEqual(good.status_code, 200)

    def test_reset_clears_a_sign_in_pause(self):
        for _ in range(5):
            self.client.post("/api/auth/login", json={"email": EMAIL, "password": "wrong guess!"})
        self.client.post("/api/auth/forgot-password", json={"email": EMAIL})
        self.client.post("/api/auth/reset-password",
                         json={"email": EMAIL, "code": last_code(EMAIL), "password": OTHER_PASSWORD})
        again = self.app.test_client().post("/api/auth/login",
                                            json={"email": EMAIL, "password": OTHER_PASSWORD})
        self.assertEqual(again.status_code, 200)

    def test_many_wrong_codes_from_one_client_are_paused(self):
        from app.utils.throttle import CODE_FAILURES_PER_IP

        for n in range(CODE_FAILURES_PER_IP):
            self.client.post("/api/auth/reset-password",
                             json={"email": f"u{n}@example.com", "code": "000000", "password": OTHER_PASSWORD})
        response = self.client.post("/api/auth/reset-password",
                                    json={"email": EMAIL, "code": "000000", "password": OTHER_PASSWORD})
        self.assertEqual(response.status_code, 429)


class TestEmailLanguage(AuthTestCase):
    """The emails are written in the language the request asks for (Accept-Language)."""

    GREEK = {"Accept-Language": "el"}

    def register(self, email=EMAIL, headers=None):
        return self.client.post("/api/auth/register", headers=headers,
                                json={"email": email, "password": STRONG_PASSWORD})

    def test_a_greek_page_gets_the_verification_code_in_greek(self):
        self.assertEqual(self.register(headers=self.GREEK).status_code, 202)
        message = self.outbox[-1]
        self.assertIn("κωδικός επαλήθευσής", message["subject"])
        self.assertIn("Γράψτε αυτόν τον κωδικό", message["text"])
        # The code is found and works as in English.
        verified = self.client.post("/api/auth/verify-email", headers=self.GREEK, json={
            "email": EMAIL, "code": last_code(EMAIL), "password": STRONG_PASSWORD})
        self.assertEqual(verified.status_code, 201)

    def test_without_the_header_and_for_other_languages_the_email_is_english(self):
        for index, headers in enumerate((None, {"Accept-Language": "en"}, {"Accept-Language": "fr-FR,fr;q=0.9"},
                                         {"Accept-Language": "en-GB,en;q=0.9,el;q=0.5"})):
            self.outbox.clear()
            self.register(email=f"person{index}@example.com", headers=headers)
            self.assertIn("verification code", self.outbox[-1]["subject"], headers)

    def test_a_browser_that_prefers_greek_gets_greek(self):
        self.register(headers={"Accept-Language": "el-GR,el;q=0.9,en;q=0.8"})
        self.assertIn("κωδικός επαλήθευσής", self.outbox[-1]["subject"])

    def test_the_notice_about_an_existing_account_is_in_greek_too(self):
        sign_up(self.app.test_client(), EMAIL)
        self.outbox.clear()
        self.assertEqual(self.register(headers=self.GREEK).status_code, 202)
        self.assertEqual(len(self.outbox), 1)
        self.assertIn("Έχετε ήδη λογαριασμό", self.outbox[0]["subject"])
        self.assertNotRegex(self.outbox[0]["text"], r"\b\d{6}\b")

    def test_the_password_reset_code_is_in_greek(self):
        sign_up(self.app.test_client(), EMAIL)
        self.outbox.clear()
        response = self.client.post("/api/auth/forgot-password", headers=self.GREEK, json={"email": EMAIL})
        self.assertEqual(response.status_code, 202)
        self.assertIn("κωδικό πρόσβασης", self.outbox[-1]["subject"])
        reset = self.client.post("/api/auth/reset-password", json={
            "email": EMAIL, "code": last_code(EMAIL), "password": OTHER_PASSWORD})
        self.assertEqual(reset.status_code, 200)

    def test_the_answer_to_the_page_is_the_same_in_both_languages(self):
        """The language changes the email only: status and body are what the page expects."""
        greek = self.register(email="a@example.com", headers=self.GREEK)
        english = self.register(email="b@example.com")
        self.assertEqual(greek.status_code, english.status_code)
        self.assertEqual(set(greek.get_json()), set(english.get_json()))


class TestChangePassword(AuthTestCase):
    def setUp(self):
        super().setUp()
        sign_up(self.client, EMAIL)
        self.elsewhere = self.app.test_client()
        self.elsewhere.post("/api/auth/login", json={"email": EMAIL, "password": STRONG_PASSWORD})

    def change(self, current, new):
        return self.client.post("/api/auth/change-password",
                                json={"current_password": current, "new_password": new})

    def test_change_keeps_this_session_and_ends_the_others(self):
        response = self.change(STRONG_PASSWORD, OTHER_PASSWORD)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["signed_out_elsewhere"], 1)
        self.assertIsNotNone(self.me())
        self.assertIsNone(self.me(self.elsewhere))

    def test_wrong_current_password(self):
        self.assertEqual(self.change("not it at all", OTHER_PASSWORD).status_code, 400)
        self.assertIsNotNone(self.me(self.elsewhere), "nothing changed")

    def test_same_password_is_refused(self):
        self.assertEqual(self.change(STRONG_PASSWORD, STRONG_PASSWORD).status_code, 400)

    def test_guessing_the_current_password_is_limited(self):
        for _ in range(5):
            self.change("guess guess guess", OTHER_PASSWORD)
        self.assertEqual(self.change(STRONG_PASSWORD, OTHER_PASSWORD).status_code, 429)

    def test_signed_out_is_401(self):
        response = self.app.test_client().post("/api/auth/change-password",
                                               json={"current_password": "x", "new_password": OTHER_PASSWORD})
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
