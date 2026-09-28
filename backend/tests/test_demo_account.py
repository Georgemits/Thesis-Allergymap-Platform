"""The demo account: simulated reports, labelled, and kept out of public views.

The environmental snapshots here are generated fixtures (mongomock), standing
in for the collected record the script reads in production.
"""

import random
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))

from support import STRONG_PASSWORD, make_app, requires_mongomock, sign_up  # noqa: E402

from app.services.timeseries import local_date, local_day_bounds  # noqa: E402

DEMO_EMAIL = "demo@example.com"
DEMO_PASSWORD = "a demo passphrase"


def plant_city(db, city="Patras", first=-70, last=3, seed=3):
    """Hourly snapshots with olive pollen varying day to day, from `first` to `last` days."""
    rng = random.Random(seed)
    today = local_date(datetime.now(timezone.utc))
    docs = []
    for offset in range(first, last + 1):
        olive = rng.choice([0.5, 5.0, 30.0, 120.0])
        start, _ = local_day_bounds(today + timedelta(days=offset))
        for hour in range(24):
            docs.append({
                "city": city, "timestamp": start + timedelta(hours=hour),
                "pollen": {"olive_pollen": olive, "grass_pollen": 0.0, "birch_pollen": 0.0,
                           "alder_pollen": 0.0, "ragweed_pollen": 0.0, "mugwort_pollen": 0.0},
                "air_quality": {"dust": 2.0, "pm10": 10.0, "pm2_5": 3.0},
                "weather": {"temperature_2m": 20.0 + rng.random() * 10,
                            "relative_humidity_2m": 40.0 + rng.random() * 30},
            })
    db.env_snapshots.insert_many(docs)


@requires_mongomock
class DemoAccountTests(unittest.TestCase):
    def setUp(self):
        from seed_demo_account import seed_demo_account

        self.app, self.db = make_app()
        plant_city(self.db)
        self.summary = seed_demo_account(self.db, DEMO_EMAIL, DEMO_PASSWORD, "Patras", days=60)
        self.demo = self.app.test_client()
        response = self.demo.post("/api/auth/login",
                                  json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD})
        self.assertEqual(response.status_code, 200, response.get_json())

    def test_account_and_reports_are_labelled(self):
        user = self.db.users.find_one({"email": DEMO_EMAIL})
        self.assertTrue(user["demo"])
        reports = list(self.db.reports.find({"user_id": str(user["_id"])}))
        self.assertGreaterEqual(len(reports), 10)
        self.assertTrue(all(r["synthetic"] for r in reports))
        self.assertTrue(all("Simulated" in r["notes"] for r in reports))
        # The pages learn it from the signed-in account.
        self.assertTrue(self.demo.get("/api/auth/me").get_json()["user"]["demo"])

    def test_the_personal_model_is_trained(self):
        body = self.demo.get("/api/profiles/me/risk").get_json()
        self.assertEqual(body["city"], "Patras")
        self.assertEqual(body["method"], "personal")
        self.assertEqual(body["model"]["report_days"], self.summary["report_days"])
        self.assertIn("olive_pollen", self.summary["hidden_triggers"])

    def test_simulated_reports_stay_out_of_public_views(self):
        public = self.app.test_client()
        self.assertEqual(public.get("/api/reports?city=Patras").get_json(), [])
        self.assertEqual(public.get("/api/reports/heatmap").get_json()["features"], [])
        self.assertEqual(public.get("/api/correlations?city=Patras").get_json()
                         ["reports_considered"], 0)
        # ...but the demo account's own view has them.
        mine = self.demo.get("/api/correlations/me").get_json()
        self.assertEqual(mine["my_reports"], self.summary["report_days"])
        self.assertEqual(mine["population"]["pairs"], 0)

    def test_real_reports_are_still_public(self):
        real = self.app.test_client()
        sign_up(real, "someone@example.com", STRONG_PASSWORD)
        real.post("/api/reports/", json={"lat": 38.2466, "lon": 21.7346, "city": "Patras",
                                         "symptoms": {"sneezing": 6}})
        self.assertEqual(len(self.app.test_client().get("/api/reports?city=Patras").get_json()), 1)

    def test_running_it_again_resets_the_reports(self):
        from seed_demo_account import seed_demo_account

        again = seed_demo_account(self.db, DEMO_EMAIL, DEMO_PASSWORD, "Patras", days=60)
        user = self.db.users.find_one({"email": DEMO_EMAIL})
        self.assertEqual(self.db.reports.count_documents({"user_id": str(user["_id"])}),
                         again["report_days"])
        self.assertEqual(self.db.users.count_documents({"email": DEMO_EMAIL}), 1)

    def test_never_touches_a_real_account(self):
        from seed_demo_account import seed_demo_account

        sign_up(self.app.test_client(), "real@example.com", STRONG_PASSWORD)
        with self.assertRaises(SystemExit):
            seed_demo_account(self.db, "real@example.com", DEMO_PASSWORD, "Patras", days=60)

    def test_refuses_without_collected_data(self):
        from seed_demo_account import seed_demo_account

        with self.assertRaises(SystemExit):
            seed_demo_account(self.db, "demo2@example.com", DEMO_PASSWORD, "Rhodes", days=60)


if __name__ == "__main__":
    unittest.main()
