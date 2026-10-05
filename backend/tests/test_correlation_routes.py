"""Route-level tests for the correlation API (mongomock).

The engine itself is tested without a database in test_correlation.py. These
tests cover what the routes add on top: which reports an analysis is allowed
to see. The city view is the one that matters here, because the dashboard
offers it: a report belongs to the city its coordinates are nearest to, which
is also the city the engine matches it against, and not to whatever a
participant typed in the optional free-text `city` field.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import make_app, requires_mongomock, sign_up  # noqa: E402

PATRAS = (21.7346, 38.2466)   # (lon, lat), GeoJSON order
ATHENS = (23.7275, 37.9838)
REPORTS_IN_PATRAS = 30


def snapshot(city, when, olive):
    """An hourly env_snapshots document with one varying allergen."""
    return {
        "city": city, "timestamp": when,
        "pollen": {"olive_pollen": olive},
        "air_quality": {"dust": 1.0, "pm10": 5.0, "pm2_5": 2.0},
        "weather": {"temperature_2m": 20.0 + olive, "relative_humidity_2m": 50.0},
    }


def report(lon_lat, when, severity, typed_city="", user_id="participant-1"):
    """A real participant's report (no `synthetic` flag) at given coordinates."""
    return {
        "user_id": user_id, "timestamp": when,
        "location": {"type": "Point", "coordinates": list(lon_lat)},
        "city": typed_city,
        "symptoms": {"sneezing": severity}, "overall_severity": severity,
    }


@requires_mongomock
class CityScopeTests(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        snapshots, reports = [], []
        for i in range(REPORTS_IN_PATRAS):
            when = now - timedelta(hours=6 * i + 1)
            olive = float(i % 7)
            snapshots += [snapshot("Patras", when, olive), snapshot("Athens", when, olive)]
            # Made in Patras; the city is typed on only some of them, once misspelled.
            typed = "Patras" if i % 3 == 0 else ("Patra" if i == 1 else "")
            reports.append(report(PATRAS, when, int(olive), typed))
        # Typed as "Patras", but made in Athens: it belongs to Athens.
        reports.append(report(ATHENS, now - timedelta(hours=1), 5, "Patras"))
        self.db.env_snapshots.insert_many(snapshots)
        self.db.reports.insert_many(reports)

    def test_city_view_follows_the_coordinates(self):
        body = self.client.get("/api/correlations?city=Patras").get_json()
        self.assertEqual(body["city"], "Patras")
        self.assertEqual(body["reports_considered"], REPORTS_IN_PATRAS)
        self.assertEqual(body["pairs"], REPORTS_IN_PATRAS)
        olive = next(r for r in body["results"] if r["variable"] == "olive_pollen")
        self.assertFalse(olive["insufficient_data"])
        # Severity was set equal to the olive pollen value, so the rank
        # correlation is exactly 1 -- the planted relationship is recovered.
        self.assertAlmostEqual(olive["spearman"], 1.0, places=6)

    def test_a_report_counts_in_the_city_it_was_made_in(self):
        athens = self.client.get("/api/correlations?city=Athens").get_json()
        self.assertEqual(athens["reports_considered"], 1)
        everyone = self.client.get("/api/correlations").get_json()
        self.assertEqual(everyone["reports_considered"], REPORTS_IN_PATRAS + 1)

    def test_lags_and_combinations_use_the_same_city_scope(self):
        lags = self.client.get(
            "/api/correlations/lags?city=Patras&variable=olive_pollen").get_json()
        at_zero = next(scan for scan in lags["scans"] if scan["lag_hours"] == 0)
        self.assertEqual(at_zero["pairs"], REPORTS_IN_PATRAS)
        table = self.client.get(
            "/api/correlations/combinations?city=Patras&variable=olive_pollen").get_json()
        self.assertEqual(table["n"], REPORTS_IN_PATRAS)

    def test_unknown_city_is_400(self):
        for url in (
            "/api/correlations?city=Atlantis",
            "/api/correlations/lags?city=Atlantis",
            "/api/correlations/combinations?variable=olive_pollen&city=Atlantis",
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 400)
                self.assertIn("city must be one of", response.get_json()["error"])

    def test_empty_city_means_all_cities(self):
        body = self.client.get("/api/correlations?city=").get_json()
        self.assertIsNone(body["city"])
        self.assertEqual(body["reports_considered"], REPORTS_IN_PATRAS + 1)


MY_REPORTS = 30
OTHER_REPORTS = 12


@requires_mongomock
class OwnReportsTests(unittest.TestCase):
    """`/me/lags` and `/me/combinations`: one participant's reports, nobody else's."""

    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        sign_up(self.client, "maria@example.com")
        self.user_id = str(self.db.users.find_one({"email": "maria@example.com"})["_id"])
        self.client.put("/api/profiles/me", json={"allergens": {"olive_pollen": 2}})

        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        snapshots, reports = [], []
        for i in range(MY_REPORTS):
            when = now - timedelta(hours=6 * i + 1)
            olive = float(i % 7)
            snapshots.append(snapshot("Patras", when, olive))
            reports.append(report(PATRAS, when, int(olive), user_id=self.user_id))
        for i in range(OTHER_REPORTS):
            when = now - timedelta(hours=6 * i + 1)
            reports.append(report(PATRAS, when, 9 - (i % 7)))
        self.db.env_snapshots.insert_many(snapshots)
        self.db.reports.insert_many(reports)

    def test_signed_out_is_401(self):
        anonymous = self.app.test_client()
        for url in ("/api/correlations/me/lags",
                    "/api/correlations/me/combinations?variable=olive_pollen"):
            with self.subTest(url=url):
                self.assertEqual(anonymous.get(url).status_code, 401)

    def test_lag_scan_reads_only_my_reports_and_my_variables(self):
        response = self.client.get("/api/correlations/me/lags")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        body = response.get_json()
        self.assertEqual(body["lags_tested"], [0, 3, 6, 12, 24])
        at_zero = next(scan for scan in body["scans"] if scan["lag_hours"] == 0)
        self.assertEqual(at_zero["pairs"], MY_REPORTS)
        # The profile declares olive pollen; temperature and humidity always come along.
        self.assertEqual({r["variable"] for r in at_zero["results"]},
                         {"olive_pollen", "temperature", "humidity"})
        olive = next(r for r in at_zero["results"] if r["variable"] == "olive_pollen")
        self.assertAlmostEqual(olive["spearman"], 1.0, places=6)

    def test_public_scan_still_reads_everyone(self):
        body = self.app.test_client().get("/api/correlations/lags").get_json()
        at_zero = next(scan for scan in body["scans"] if scan["lag_hours"] == 0)
        self.assertEqual(at_zero["pairs"], MY_REPORTS + OTHER_REPORTS)

    def test_one_variable_can_be_named(self):
        body = self.client.get("/api/correlations/me/lags?variable=dust").get_json()
        self.assertEqual([r["variable"] for r in body["scans"][0]["results"]], ["dust"])

    def test_combination_table_reads_only_my_reports(self):
        response = self.client.get(
            "/api/correlations/me/combinations?variable=olive_pollen&modifier=temperature")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        table = response.get_json()
        self.assertEqual(table["n"], MY_REPORTS)
        self.assertTrue(table["available"])
        self.assertEqual(len(table["cells"]), 9)

    def test_a_city_parameter_does_not_widen_or_break_my_view(self):
        table = self.client.get(
            "/api/correlations/me/combinations?variable=olive_pollen&city=Atlantis").get_json()
        self.assertEqual(table["n"], MY_REPORTS)
        self.assertIsNone(table["city"])

    def test_bad_parameters_are_400(self):
        for url in ("/api/correlations/me/combinations",
                    "/api/correlations/me/combinations?variable=moonlight",
                    "/api/correlations/me/lags?symptom=boredom",
                    "/api/correlations/me/lags?days=never"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 400)

    def test_simulated_reports_stay_in_their_own_account(self):
        # The demo account's reports are flagged; it sees them, the public views do not.
        self.db.reports.update_many({"user_id": self.user_id}, {"$set": {"synthetic": True}})
        mine = self.client.get("/api/correlations/me/lags").get_json()
        self.assertEqual(mine["scans"][0]["pairs"], MY_REPORTS)
        public = self.app.test_client().get("/api/correlations/lags").get_json()
        self.assertEqual(public["scans"][0]["pairs"], OTHER_REPORTS)


if __name__ == "__main__":
    unittest.main()
