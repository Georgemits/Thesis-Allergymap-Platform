"""Route-level tests for the risk forecast (mongomock).

The snapshots are fixtures planted around the current day, shaped like the
collector's documents. They prove the route reads the right window and city
and reports what is missing; they are not data.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import make_app, requires_mongomock, sign_up  # noqa: E402

from app.services.timeseries import local_date, local_day_bounds  # noqa: E402

RISK = "/api/profiles/me/risk"


def plant_days(db, city, olive_by_offset):
    """Store 24 hourly snapshots for each local day at the given offsets from today."""
    today = local_date(datetime.now(timezone.utc))
    docs = []
    for offset, olive in olive_by_offset.items():
        start, _ = local_day_bounds(today + timedelta(days=offset))
        for hour in range(24):
            docs.append({
                "city": city,
                "timestamp": start + timedelta(hours=hour),
                "pollen": {"olive_pollen": olive},
                "air_quality": {"dust": 5.0, "pm10": 10.0, "pm2_5": 3.0},
                "weather": {"temperature_2m": 24.0, "relative_humidity_2m": 55.0},
            })
    db.env_snapshots.insert_many(docs)


@requires_mongomock
class RiskRouteTests(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        sign_up(self.client, "risk@example.com")

    def save(self, allergens, city=None):
        body = {"allergens": allergens}
        if city is not None:
            body["city"] = city
        return self.client.put("/api/profiles/me", json=body)

    def test_signed_out_is_401(self):
        self.assertEqual(self.app.test_client().get(RISK).status_code, 401)

    def test_says_what_is_missing(self):
        self.assertEqual(self.client.get(RISK).get_json()["status"], "no_profile")
        self.save({"olive_pollen": 3})
        self.assertEqual(self.client.get(RISK).get_json()["status"], "no_city")
        self.save({"olive_pollen": 3}, city="Patras")
        body = self.client.get(RISK).get_json()
        self.assertEqual((body["status"], body["city"]), ("no_data", "Patras"))

    def test_forecast_and_alert_from_the_profile_city(self):
        # Olive: low today, moderate tomorrow, high in two days (NAB trees).
        plant_days(self.db, "Patras", {-1: 2.0, 0: 2.0, 1: 20.0, 2: 100.0, 3: 2.0})
        plant_days(self.db, "Athens", {0: 5000.0, 1: 5000.0, 2: 5000.0, 3: 5000.0})
        self.save({"olive_pollen": 3}, city="Patras")

        response = self.client.get(RISK)
        body = response.get_json()
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["method"], "profile")
        self.assertEqual([d["days_ahead"] for d in body["days"]], [0, 1, 2, 3])
        self.assertEqual([d["score"] for d in body["days"]], [25, 50, 75, 25])
        self.assertEqual(body["alert"]["days_ahead"], 1)
        self.assertEqual(body["alert"]["driver"], "olive_pollen")

    def test_city_parameter_overrides_the_profile(self):
        plant_days(self.db, "Athens", {0: 5000.0, 1: 5000.0, 2: 5000.0, 3: 5000.0})
        self.save({"olive_pollen": 1}, city="Patras")
        body = self.client.get(RISK + "?city=Athens").get_json()
        self.assertEqual(body["city"], "Athens")
        self.assertEqual({d["score"] for d in body["days"]}, {33})
        self.assertEqual(self.client.get(RISK + "?city=Atlantis").status_code, 400)

    def test_old_snapshots_are_outside_the_window(self):
        plant_days(self.db, "Patras", {-30: 5000.0})
        self.save({"olive_pollen": 3}, city="Patras")
        self.assertEqual(self.client.get(RISK).get_json()["status"], "no_data")


@requires_mongomock
class ProfileCityTests(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        sign_up(self.client, "city@example.com")

    def test_city_is_saved_and_cleared(self):
        saved = self.client.put("/api/profiles/me",
                                json={"allergens": {"olive_pollen": 2}, "city": "Volos"})
        self.assertEqual(saved.get_json()["profile"]["city"], "Volos")
        cleared = self.client.put("/api/profiles/me", json={"allergens": {"olive_pollen": 2}})
        self.assertNotIn("city", cleared.get_json()["profile"])

    def test_unknown_city_is_400(self):
        response = self.client.put("/api/profiles/me",
                                   json={"allergens": {}, "city": "Atlantis"})
        self.assertEqual(response.status_code, 400)

    def test_catalogue_lists_the_cities(self):
        cities = self.app.test_client().get("/api/profiles/allergens").get_json()["cities"]
        self.assertIn("Patras", cities)
        self.assertEqual(len(cities), 10)


if __name__ == "__main__":
    unittest.main()
