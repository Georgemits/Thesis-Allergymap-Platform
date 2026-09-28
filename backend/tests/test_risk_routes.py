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
class PersonalModelRouteTests(unittest.TestCase):
    """The personal model takes over once enough reports exist (item #8)."""

    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        sign_up(self.client, "model@example.com")
        self.user_id = str(self.db.users.find_one({"email": "model@example.com"})["_id"])
        self.client.put("/api/profiles/me",
                        json={"allergens": {"olive_pollen": 1}, "city": "Patras"})

    def plant_history(self, report_days):
        """Past days alternate high / low olive; the participant feels the high ones."""
        olive = {offset: (300.0 if offset % 2 else 2.0) for offset in range(-report_days - 1, 0)}
        olive.update({0: 2.0, 1: 2.0, 2: 300.0, 3: 2.0})   # the forecast
        plant_days(self.db, "Patras", olive)
        today = local_date(datetime.now(timezone.utc))
        reports = []
        for offset in range(-report_days, 0):
            noon, _ = local_day_bounds(today + timedelta(days=offset))
            worst = 8 if olive[offset] > 100 else 1
            reports.append({
                "user_id": self.user_id,
                "timestamp": noon + timedelta(hours=12),
                "location": {"type": "Point", "coordinates": [21.7346, 38.2466]},
                "city": "Patras",
                "symptoms": {"sneezing": worst, "itchy_eyes": 0},
                "overall_severity": round(worst / 6),
            })
        self.db.reports.insert_many(reports)

    def test_profile_only_until_enough_reports(self):
        self.plant_history(report_days=5)
        body = self.client.get(RISK).get_json()
        self.assertEqual(body["method"], "profile")
        self.assertEqual(body["model"]["status"], "not_enough_days")
        self.assertEqual(body["model"]["report_days"], 5)

    def test_personal_model_learns_what_the_profile_understated(self):
        # Declared "mild" (1): the profile alone scores the high-olive forecast
        # day 25, no alert. Thirty days of reports say olive affects them a lot.
        self.plant_history(report_days=30)
        body = self.client.get(RISK).get_json()
        self.assertEqual(body["method"], "personal")
        self.assertEqual(body["model"]["status"], "fitted")
        self.assertEqual(body["model"]["report_days"], 30)
        self.assertEqual(body["model"]["weight"], 0.6)
        self.assertEqual(body["model"]["effects"][0]["factor"], "olive_pollen")
        self.assertEqual(body["model"]["effects"][0]["direction"], "raises")

        high_day = body["days"][2]
        self.assertEqual(high_day["profile_score"], 25)
        self.assertGreater(high_day["model_probability"], 70)
        self.assertGreaterEqual(high_day["score"], 50)
        self.assertEqual(body["alert"]["days_ahead"], 2)
        self.assertEqual(body["alert"]["driver"], "olive_pollen")

    def test_other_participants_reports_are_not_learned_from(self):
        self.plant_history(report_days=30)
        other = self.app.test_client()
        sign_up(other, "someone-else@example.com")
        other.put("/api/profiles/me", json={"allergens": {"olive_pollen": 1}, "city": "Patras"})
        body = other.get(RISK).get_json()
        self.assertEqual(body["method"], "profile")
        self.assertEqual(body["model"]["report_days"], 0)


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
