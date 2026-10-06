"""Route-level tests: signed-in data, erasure, request checks, the map (mongomock)."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pymongo.errors import DuplicateKeyError  # noqa: E402

from support import STRONG_PASSWORD, make_app, mongomock, requires_mongomock, sign_up  # noqa: E402

from app.services.correlation import report_city  # noqa: E402
from app.utils.geo import GREEK_CITIES  # noqa: E402

EMAIL = "george@example.com"
REPORT = {"lat": 38.2466, "lon": 21.7346, "city": "Patras",
          "symptoms": {"sneezing": 7, "itchy_eyes": 4}, "notes": "near my home"}


@requires_mongomock
class SignedInTestCase(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        sign_up(self.client, EMAIL)
        self.user_id = str(self.db.users.find_one({"email": EMAIL})["_id"])


class TestProtectedRoutes(SignedInTestCase):
    def test_signed_out_requests_are_401(self):
        anonymous = self.app.test_client()
        for method, url, body in (
            ("post", "/api/reports/", REPORT),
            ("get", "/api/profiles/me", None),
            ("put", "/api/profiles/me", {"allergens": {}}),
            ("delete", "/api/profiles/me", None),
            ("get", "/api/correlations/me", None),
            ("get", "/api/correlations/me/lags", None),
            ("get", "/api/correlations/me/combinations?variable=olive_pollen", None),
            ("delete", "/api/users/me", {"password": STRONG_PASSWORD}),
        ):
            with self.subTest(url=url, method=method):
                response = getattr(anonymous, method)(url, json=body)
                self.assertEqual(response.status_code, 401)

    def test_old_device_header_is_not_a_credential(self):
        anonymous = self.app.test_client()
        response = anonymous.get("/api/profiles/me",
                                 headers={"X-Device-Id": "3f2a9c1e-7b4d-4a6f-9e21-0c8d5b1a2f30"})
        self.assertEqual(response.status_code, 401)

    def test_report_is_attributed_to_the_account_not_the_body(self):
        body = dict(REPORT, user_id="someone-else")
        response = self.client.post("/api/reports/", json=body)
        self.assertEqual(response.status_code, 201)
        stored = self.db.reports.find_one()
        self.assertEqual(stored["user_id"], self.user_id)

    def test_bad_report_values_are_400_not_500(self):
        for body in (dict(REPORT, lat="north"), dict(REPORT, symptoms={"cough": "a lot"}),
                     dict(REPORT, symptoms=[1, 2])):
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/api/reports/", json=body).status_code, 400)

    def test_report_with_coordinates_is_filed_under_the_nearest_city(self):
        # Sent from Patras; whatever the body says in `city` is not trusted.
        response = self.client.post("/api/reports/", json=dict(REPORT, city="Athens"))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["city"], "Patras")
        stored = self.db.reports.find_one()
        self.assertEqual(stored["city"], "Patras")
        self.assertEqual(stored["location_source"], "device")
        self.assertEqual(stored["location"]["coordinates"], [21.7346, 38.2466])

    def test_report_without_coordinates_takes_the_chosen_city(self):
        # The browser gave no position: the participant picked a city instead.
        body = {"city": "Volos", "symptoms": {"sneezing": 6}}
        response = self.client.post("/api/reports/", json=body)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["location_source"], "city")
        stored = self.db.reports.find_one()
        self.assertEqual(stored["city"], "Volos")
        self.assertEqual(stored["location_source"], "city")
        lat, lon = GREEK_CITIES["Volos"]
        self.assertEqual(stored["location"]["coordinates"], [lon, lat])
        # ...and the analysis matches it with that city's conditions.
        self.assertEqual(report_city(stored), "Volos")

    def test_report_needs_a_usable_position(self):
        symptoms = {"sneezing": 3}
        for body in (
            {"symptoms": symptoms},                                   # nothing at all
            {"symptoms": symptoms, "city": "Atlantis"},               # not a collected city
            {"symptoms": symptoms, "city": ""},
            {"symptoms": symptoms, "lat": 38.2},                      # half a position
            {"symptoms": symptoms, "lat": 138.2, "lon": 21.7},        # off the globe
            {"symptoms": symptoms, "lat": 38.2, "lon": float("nan")},
            {"symptoms": symptoms, "lat": None, "lon": None},
        ):
            with self.subTest(body=body):
                response = self.client.post("/api/reports/", json=body)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())
        self.assertEqual(self.db.reports.count_documents({}), 0)

    def test_profile_round_trip_is_keyed_by_account(self):
        empty = self.client.get("/api/profiles/me")
        self.assertEqual((empty.status_code, empty.get_json()), (200, {"profile": None}))
        saved = self.client.put("/api/profiles/me", json={"allergens": {"olive_pollen": 3}})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.db.allergy_profiles.find_one()["user_id"], self.user_id)
        self.assertEqual(self.client.get("/api/profiles/me").get_json()["profile"]["allergens"],
                         {"olive_pollen": 3})
        # The profile follows the account to another browser.
        other = self.app.test_client()
        other.post("/api/auth/login", json={"email": EMAIL, "password": STRONG_PASSWORD})
        self.assertEqual(other.get("/api/profiles/me").status_code, 200)
        self.assertEqual(self.client.delete("/api/profiles/me").get_json(), {"deleted": 1})

    def test_personal_correlations_use_the_account(self):
        self.client.put("/api/profiles/me", json={"allergens": {"olive_pollen": 2}})
        self.client.post("/api/reports/", json=REPORT)
        body = self.client.get("/api/correlations/me").get_json()
        self.assertEqual(body["allergens"], ["olive_pollen"])
        self.assertEqual(body["my_reports"], 1)

    def test_personal_responses_are_not_cached(self):
        response = self.client.get("/api/profiles/me")
        self.assertEqual(response.headers["Cache-Control"], "no-store")


class TestPublicReports(SignedInTestCase):
    def test_public_listing_hides_who_where_and_notes(self):
        self.client.post("/api/reports/", json=REPORT)
        listing = self.app.test_client().get("/api/reports?city=Patras").get_json()
        self.assertEqual(len(listing), 1)
        self.assertEqual(set(listing[0]), {"timestamp", "city", "overall_severity", "symptoms"})
        self.assertTrue(listing[0]["timestamp"].endswith("+00:00"))

    def _stored(self, lon_lat, typed_city, days_ago=1.0, severity=4, **extra):
        """A report as the form stored it before October 2026: typed city, no `location_source`."""
        return {
            "user_id": "someone", "timestamp": datetime.now(timezone.utc) - timedelta(days=days_ago),
            "location": {"type": "Point", "coordinates": list(lon_lat)},
            "city": typed_city, "symptoms": {"sneezing": severity}, "overall_severity": severity,
            "notes": "private", **extra,
        }

    def test_listing_puts_old_reports_in_the_city_of_their_coordinates(self):
        patras, athens = (21.7346, 38.2466), (23.7275, 37.9838)
        self.db.reports.insert_many([
            self._stored(patras, ""),            # city left empty
            self._stored(patras, "Patra"),       # misspelled
            self._stored(patras, "my street"),   # not a city at all
            self._stored(athens, "Patras"),      # typed Patras, made in Athens
        ])
        public = self.app.test_client()
        listed = public.get("/api/reports?city=Patras").get_json()
        self.assertEqual(len(listed), 3)
        # What was typed is not shown either: only the collected city is.
        self.assertEqual({report["city"] for report in listed}, {"Patras"})
        self.assertEqual([r["city"] for r in public.get("/api/reports?city=Athens").get_json()],
                         ["Athens"])
        for report in listed:
            self.assertEqual(set(report), {"timestamp", "city", "overall_severity", "symptoms"})

    def test_listing_without_a_city_names_each_reports_city(self):
        self.db.reports.insert_many([
            self._stored((21.7346, 38.2466), ""), self._stored((23.7275, 37.9838), "Patras"),
        ])
        listed = self.app.test_client().get("/api/reports").get_json()
        self.assertEqual(sorted(report["city"] for report in listed), ["Athens", "Patras"])

    def test_listing_looks_back_thirty_days_unless_told_otherwise(self):
        self.db.reports.insert_many([
            self._stored((21.7346, 38.2466), "", days_ago=5),
            self._stored((21.7346, 38.2466), "", days_ago=45),
        ])
        public = self.app.test_client()
        self.assertEqual(len(public.get("/api/reports?city=Patras").get_json()), 1)
        self.assertEqual(len(public.get("/api/reports?city=Patras&days=60").get_json()), 2)

    def test_listing_limit_counts_the_city_s_own_reports_newest_first(self):
        self.db.reports.insert_many(
            [self._stored((23.7275, 37.9838), "", days_ago=0.1 * i, severity=1) for i in range(1, 6)]
            + [self._stored((21.7346, 38.2466), "", days_ago=2 + i, severity=5 + i) for i in range(3)]
        )
        listed = self.app.test_client().get("/api/reports?city=Patras&limit=2").get_json()
        self.assertEqual([report["overall_severity"] for report in listed], [5, 6])

    def test_listing_leaves_out_simulated_reports(self):
        self.db.reports.insert_many([
            self._stored((21.7346, 38.2466), "Patras"),
            self._stored((21.7346, 38.2466), "Patras", synthetic=True),
        ])
        self.assertEqual(len(self.app.test_client().get("/api/reports?city=Patras").get_json()), 1)

    def test_listing_refuses_bad_parameters(self):
        public = self.app.test_client()
        for url in ("/api/reports?city=Atlantis", "/api/reports?days=0", "/api/reports?days=soon",
                    "/api/reports?limit=-3"):
            with self.subTest(url=url):
                self.assertEqual(public.get(url).status_code, 400)

    def test_heatmap_rounds_positions(self):
        self.client.post("/api/reports/", json=REPORT)
        feature = self.app.test_client().get("/api/reports/heatmap").get_json()["features"][0]
        self.assertEqual(feature["geometry"]["coordinates"], [21.73, 38.25])
        self.assertEqual(set(feature["properties"]), {"severity"})


class TestErasure(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.client.put("/api/profiles/me", json={"allergens": {"olive_pollen": 3}})
        self.client.post("/api/reports/", json=REPORT)
        self.client.post("/api/reports/", json=REPORT)
        self.elsewhere = self.app.test_client()
        self.elsewhere.post("/api/auth/login", json={"email": EMAIL, "password": STRONG_PASSWORD})

    def test_erase_anonymises_reports_and_ends_every_session(self):
        response = self.client.delete("/api/users/me", json={"password": STRONG_PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["deleted"], {
            "user": 1, "profile": 1, "sessions": 2, "reports_deleted": 0, "reports_anonymized": 2,
        })
        self.assertEqual(self.db.users.count_documents({}), 0)
        self.assertEqual(self.db.reports.count_documents({}), 2)
        self.assertEqual(self.db.reports.count_documents({"user_id": {"$exists": True}}), 0)
        self.assertIsNone(self.client.get("/api/auth/me").get_json()["user"])
        self.assertIsNone(self.elsewhere.get("/api/auth/me").get_json()["user"])

    def test_erase_can_delete_reports(self):
        response = self.client.delete("/api/users/me?delete_reports=true",
                                      json={"password": STRONG_PASSWORD})
        self.assertEqual(response.get_json()["deleted"]["reports_deleted"], 2)
        self.assertEqual(self.db.reports.count_documents({}), 0)

    def test_erase_needs_the_password(self):
        for body in ({"password": "wrong password"}, {}, None):
            with self.subTest(body=body):
                response = self.client.delete("/api/users/me", json=body)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.db.users.count_documents({}), 1)


@requires_mongomock
class TestRequestChecks(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()

    def test_cross_site_writes_are_refused(self):
        body = {"email": EMAIL, "password": STRONG_PASSWORD}
        for headers in ({"Origin": "https://evil.example"},
                        {"Origin": "null"},
                        {"Referer": "https://evil.example/page"}):
            with self.subTest(headers=headers):
                response = self.client.post("/api/auth/login", json=body, headers=headers)
                self.assertEqual(response.status_code, 403)

    def test_same_site_writes_pass_with_or_without_a_port(self):
        body = {"email": EMAIL, "password": STRONG_PASSWORD}
        for origin in ("http://localhost", "http://localhost:8090"):
            with self.subTest(origin=origin):
                response = self.client.post("/api/auth/login", json=body,
                                            headers={"Origin": origin, "Host": "localhost:8090"})
                self.assertEqual(response.status_code, 401)  # reached the view

    def test_reads_are_not_origin_checked(self):
        response = self.client.get("/api/auth/me", headers={"Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 200)

    def test_security_headers(self):
        response = self.client.get("/health")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "strict-origin-when-cross-origin")

    def test_no_wildcard_cors(self):
        response = self.client.get("/api/profiles/allergens", headers={"Origin": "https://evil.example"})
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)

    def test_placeholder_secret_is_refused_on_https(self):
        from app.config import check_config

        with self.assertRaises(RuntimeError):
            check_config({"SECRET_KEY": "change-me", "SESSION_COOKIE_SECURE": True,
                          "MAIL_BACKEND": "console"})
        check_config({"SECRET_KEY": "change-me", "SESSION_COOKIE_SECURE": False,
                      "MAIL_BACKEND": "console", "TESTING": True})
        with self.assertRaises(RuntimeError):
            check_config({"SECRET_KEY": "x" * 40, "MAIL_BACKEND": "carrier-pigeon"})

    def test_mail_settings_are_checked_per_backend(self):
        from app.config import check_config, mail_is_configured

        smtp = {"SECRET_KEY": "x" * 40, "MAIL_BACKEND": "smtp", "SMTP_HOST": "smtp.gmail.com",
                "SMTP_PORT": 587, "SMTP_SECURITY": "starttls",
                "SMTP_USERNAME": "a@gmail.com", "SMTP_PASSWORD": "app-password"}
        self.assertTrue(mail_is_configured(smtp))
        self.assertFalse(mail_is_configured(dict(smtp, SMTP_PASSWORD="")))
        self.assertFalse(mail_is_configured({"MAIL_BACKEND": "resend", "RESEND_API_KEY": "k"}))
        with self.assertRaises(RuntimeError):
            check_config(dict(smtp, SMTP_SECURITY="none"))
        with self.assertLogs("allergymap.config", level="ERROR") as logs:
            check_config(dict(smtp, SMTP_PASSWORD=""))
        self.assertIn("SMTP_PASSWORD", "\n".join(logs.output))
        with self.assertLogs("allergymap.config", level="WARNING") as logs:
            check_config({"SECRET_KEY": "x" * 40, "MAIL_BACKEND": "console"})
        self.assertIn("not emailed", "\n".join(logs.output))


@requires_mongomock
class TestIndexesAndCleanup(unittest.TestCase):
    def setUp(self):
        self.db = mongomock.MongoClient()["legacy"]
        # A database as the device-identity model left it.
        self.db.users.create_index("device_id", unique=True)
        self.db.users.create_index("username", unique=True, sparse=True)
        self.db.allergy_profiles.create_index("device_id", unique=True)
        self.db.users.insert_many([{"device_id": "3f2a9c1e-7b4d-4a6f-9e21-0c8d5b1a2f30"},
                                   {"device_id": "0b6f1c2e-1111-4a6f-9e21-0c8d5b1a2f31"}])
        self.db.allergy_profiles.insert_one({"device_id": "3f2a9c1e-7b4d-4a6f-9e21-0c8d5b1a2f30"})
        self.db.reports.insert_many([
            {"user_id": "3f2a9c1e-7b4d-4a6f-9e21-0c8d5b1a2f30", "overall_severity": 3},
            {"user_id": "66e9c1d2a4b5c6d7e8f90123", "overall_severity": 5},
        ])

    def test_old_unique_index_would_block_the_second_account(self):
        # The trap the startup code removes: documents without a device_id all
        # count as device_id = null under a plain unique index.
        self.db.users.insert_one({"email": "a@example.com"})
        with self.assertRaises(DuplicateKeyError):
            self.db.users.insert_one({"email": "b@example.com"})

    def test_startup_drops_the_indexes_that_would_block_accounts(self):
        from app.db_indexes import drop_obsolete_indexes

        dropped = drop_obsolete_indexes(self.db)
        self.assertEqual(sorted(dropped), [
            "allergy_profiles.device_id_1", "users.device_id_1", "users.username_1",
        ])
        # Two new accounts (no device_id) now coexist with the old documents.
        self.db.users.insert_many([{"email": "a@example.com"}, {"email": "b@example.com"}])
        self.db.allergy_profiles.insert_many([{"user_id": "1"}, {"user_id": "2"}])
        self.assertEqual(drop_obsolete_indexes(self.db), [])

    def test_current_indexes_are_idempotent_and_keep_emails_unique(self):
        # On a clean database: mongomock does not apply partialFilterExpression
        # while *building* an index (real MongoDB does, see db_indexes.py), so
        # the partial behaviour over leftover documents is not tested here.
        from app.db_indexes import ensure_indexes

        fresh = mongomock.MongoClient()["fresh"]
        ensure_indexes(fresh)
        ensure_indexes(fresh)
        fresh.users.insert_one({"email": "a@example.com"})
        with self.assertRaises(DuplicateKeyError):
            fresh.users.insert_one({"email": "a@example.com"})
        fresh.users.insert_one({"note": "a document without an email is not indexed"})
        fresh.users.insert_one({"note": "neither is this one"})
        self.assertIn("expireAfterSeconds", fresh.sessions.index_information()["expires_at_1"])

    def test_cleanup_counts_then_applies(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        import cleanup_device_identity as cleanup

        self.assertEqual(cleanup.count_leftovers(self.db),
                         {"users": 2, "allergy_profiles": 1, "reports_with_device_id": 1})
        self.assertEqual(cleanup.apply_cleanup(self.db),
                         {"users": 2, "allergy_profiles": 1, "reports_with_device_id": 1})
        self.assertEqual(self.db.reports.count_documents({}), 2, "reports are kept")
        self.assertEqual(self.db.reports.count_documents({"user_id": {"$exists": True}}), 1)
        self.assertEqual(cleanup.count_leftovers(self.db),
                         {"users": 0, "allergy_profiles": 0, "reports_with_device_id": 0})


@requires_mongomock
class TestMapEndpoint(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        docs = []
        for hours in range(-6, 49):
            docs.append({
                "city": "Athens",
                "timestamp": now + timedelta(hours=hours),
                "location": {"type": "Point", "coordinates": [23.7275, 37.9838]},
                "pollen": {"olive_pollen": 100.0 + hours, "grass_pollen": 0.0},
                "air_quality": {"pm10": 30.0, "pm2_5": 12.0, "dust": 5.0, "european_aqi": 45},
                "weather": {"temperature_2m": 25.0, "relative_humidity_2m": 60.0},
                "pollen_source": "open_meteo",
            })
        self.db.env_snapshots.insert_many(docs)

    def test_now_uses_the_current_hour_not_the_forecast_tail(self):
        body = self.client.get("/api/env/map").get_json()
        athens = next(c for c in body["cities"] if c["city"] == "Athens")
        olive = athens["readings"]["olive_pollen"]
        self.assertEqual(olive["value"], 100.0, "the reading for now, not +48 h")
        self.assertFalse(olive["is_forecast"])
        self.assertEqual(athens["air_quality"]["band"], "Moderate")
        self.assertEqual(len(body["cities"]), 10, "every known city is listed")
        patras = next(c for c in body["cities"] if c["city"] == "Patras")
        self.assertFalse(patras["has_data"])

    def test_offset_selects_a_forecast_hour(self):
        body = self.client.get("/api/env/map?offset_hours=24").get_json()
        athens = next(c for c in body["cities"] if c["city"] == "Athens")
        self.assertEqual(athens["readings"]["olive_pollen"]["value"], 124.0)
        self.assertTrue(athens["readings"]["olive_pollen"]["is_forecast"])

    def test_scale_and_horizon_are_reported(self):
        body = self.client.get("/api/env/map").get_json()
        olive = next(a for a in body["allergens"] if a["key"] == "olive_pollen")
        self.assertGreater(olive["reference"], 100)
        self.assertTrue(olive["available_until"].endswith("+00:00"))
        grass = next(a for a in body["allergens"] if a["key"] == "grass_pollen")
        self.assertIsNone(grass["reference"], "all zeros: no scale")

    def test_invalid_offsets(self):
        for value in ("-1", "97", "abc", "1.5"):
            with self.subTest(value=value):
                self.assertEqual(self.client.get(f"/api/env/map?offset_hours={value}").status_code, 400)

    def test_capabilities_report_the_range_the_collection_holds(self):
        """The dashboard's date pickers offer what is stored, not what one provider call returns."""
        self.db.env_snapshots.insert_one({
            "city": "Athens", "timestamp": datetime(2026, 5, 25, 21, 0, tzinfo=timezone.utc),
            "pollen": {}, "air_quality": {}, "weather": {},
        })
        body = self.client.get("/api/env/capabilities").get_json()
        self.assertEqual(body["collected"]["from"], "2026-05-25T21:00:00+00:00")
        last = datetime.fromisoformat(body["collected"]["to"])
        self.assertGreater(last, datetime.now(timezone.utc), "the last stored hour is a forecast")
        # The provider limits are still there for whoever needs them.
        self.assertEqual(body["open_meteo"]["max_past_days"], 92)
        self.assertEqual(body["google_pollen"]["max_forecast_days"], 5)

    def test_capabilities_of_an_empty_collection(self):
        self.db.env_snapshots.delete_many({})
        body = self.client.get("/api/env/capabilities").get_json()
        self.assertEqual(body["collected"], {"from": None, "to": None})


if __name__ == "__main__":
    unittest.main()
