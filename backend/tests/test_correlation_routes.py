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

from support import make_app, requires_mongomock  # noqa: E402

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


def report(lon_lat, when, severity, typed_city=""):
    """A real participant's report (no `synthetic` flag) at given coordinates."""
    return {
        "user_id": "participant-1", "timestamp": when,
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


if __name__ == "__main__":
    unittest.main()
