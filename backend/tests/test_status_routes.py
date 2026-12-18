"""Route-level tests for the health status page's endpoints (mongomock):
GET /api/status and GET /api/reports/me/summary.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import make_app, requires_mongomock, sign_up  # noqa: E402

from app.routes.status import clear_status_cache  # noqa: E402
from app.services.timeseries import local_date, local_day_bounds  # noqa: E402

STATUS = "/api/status"
SUMMARY = "/api/reports/me/summary"


def plant_day(db, city, offset, olive, pm10=10.0, temperature=20.0):
    """Store 24 hourly snapshots for the local day `offset` days from today."""
    today = local_date(datetime.now(timezone.utc))
    start, _ = local_day_bounds(today + timedelta(days=offset))
    db.env_snapshots.insert_many([{
        "city": city,
        "timestamp": start + timedelta(hours=hour),
        "pollen": {"olive_pollen": olive, "grass_pollen": 0.0, "birch_pollen": 0.0,
                   "alder_pollen": 0.0, "ragweed_pollen": 0.0, "mugwort_pollen": 0.0},
        "air_quality": {"dust": 5.0, "pm10": pm10, "pm2_5": 3.0},
        "weather": {"temperature_2m": temperature, "relative_humidity_2m": 55.0},
    } for hour in range(24)])


@requires_mongomock
class CityStatusTests(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()

    def test_a_city_is_required_and_must_be_collected(self):
        for query in ("", "?city=", "?city=Atlantis"):
            with self.subTest(query=query):
                response = self.client.get(STATUS + query)
                self.assertEqual(response.status_code, 400)
                body = response.get_json()
                self.assertIn("Athens", body["error"])
                self.assertEqual(len(body["cities"]), 10)

    def test_todays_status_reads_the_citys_own_snapshots(self):
        plant_day(self.db, "Patras", -1, olive=2.0)
        plant_day(self.db, "Patras", 0, olive=120.0, pm10=50.0)
        plant_day(self.db, "Patras", 1, olive=1600.0)
        plant_day(self.db, "Athens", 0, olive=0.0)
        response = self.client.get(STATUS + "?city=Patras")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["city"], "Patras")
        self.assertEqual(body["date"], local_date(datetime.now(timezone.utc)).isoformat())
        self.assertEqual(body["overall"]["level"], {"index": 3, "name": "high"})
        self.assertEqual(body["overall"]["driver"], "olive_pollen")
        self.assertEqual(body["overall"]["groups"]["particles"]["level"]["name"], "moderate")
        olive = next(r for r in body["readings"] if r["key"] == "olive_pollen")
        self.assertEqual((olive["value"], olive["previous"], olive["change"]), (120.0, 2.0, 118.0))
        self.assertEqual(olive["outlook"][0]["level"]["name"], "very high")
        self.assertEqual(body["outlook"][0]["level"]["name"], "very high")
        self.assertIsNone(body["outlook"][2]["level"])
        self.assertTrue(body["generated_at"].endswith("+00:00"))
        athens = self.client.get(STATUS + "?city=Athens").get_json()
        self.assertEqual(athens["overall"]["groups"]["pollen"]["level"]["name"], "none")

    def test_it_is_public_and_cached_for_five_minutes(self):
        plant_day(self.db, "Athens", 0, olive=20.0)
        response = self.client.get(STATUS + "/?city=Athens")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=300")
        # The cached answer is served until the cache is cleared.
        self.db.env_snapshots.delete_many({})
        self.assertEqual(self.client.get(STATUS + "?city=Athens").get_json()["overall"]["coverage"],
                         "complete")
        clear_status_cache()
        self.assertEqual(self.client.get(STATUS + "?city=Athens").get_json()["overall"]["coverage"],
                         "none")

    def test_a_city_with_nothing_collected_is_not_an_error_and_not_remembered(self):
        response = self.client.get(STATUS + "?city=Rhodes")
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["overall"]["coverage"], "none")
        self.assertIsNone(body["overall"]["level"])
        self.assertEqual(len(body["readings"]), 11)
        plant_day(self.db, "Rhodes", 0, olive=20.0)
        self.assertEqual(self.client.get(STATUS + "?city=Rhodes").get_json()["overall"]["coverage"],
                         "complete")

    def test_old_snapshots_are_outside_the_window(self):
        plant_day(self.db, "Athens", -5, olive=5000.0)
        body = self.client.get(STATUS + "?city=Athens").get_json()
        self.assertEqual(body["overall"]["coverage"], "none")


@requires_mongomock
class MySummaryTests(unittest.TestCase):
    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()
        sign_up(self.client, "summary@example.com")
        self.user_id = str(self.db.users.find_one({"email": "summary@example.com"})["_id"])

    def plant(self, user_id, days_ago, overall, **symptoms):
        self.db.reports.insert_one({
            "user_id": user_id, "timestamp": datetime.now(timezone.utc) - timedelta(days=days_ago),
            "location": {"type": "Point", "coordinates": [23.73, 37.98]}, "city": "Athens",
            "symptoms": symptoms, "overall_severity": overall, "notes": "private note",
        })

    def test_signed_out_is_401(self):
        self.assertEqual(self.app.test_client().get(SUMMARY).status_code, 401)

    def test_a_new_account_gets_an_empty_summary(self):
        response = self.client.get(SUMMARY)
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["reports"], 0)
        self.assertIsNone(body["last_report_at"])
        self.assertEqual(body["days"], 30)

    def test_only_my_own_reports_are_summarised(self):
        self.plant(self.user_id, 0.1, 6, sneezing=8)
        self.plant(self.user_id, 2, 2, sneezing=2)
        self.plant("someone-else", 1, 10, sneezing=10)
        body = self.client.get(SUMMARY).get_json()
        self.assertEqual(body["reports"], 2)
        self.assertEqual([reading["overall"] for reading in body["readings"]], [2.0, 6.0])
        self.assertEqual(body["symptoms"]["sneezing"], {"mean": 5.0, "max": 8.0})
        self.assertEqual(body["top_symptom"], "sneezing")
        self.assertTrue(body["last_report_at"].endswith("+00:00"))

    def test_the_window_can_be_chosen_and_is_capped(self):
        self.plant(self.user_id, 1, 4)
        self.plant(self.user_id, 45, 8)
        self.assertEqual(self.client.get(SUMMARY).get_json()["reports"], 1)
        self.assertEqual(self.client.get(SUMMARY + "?days=60").get_json()["reports"], 2)
        self.assertEqual(self.client.get(SUMMARY + "?days=99999").get_json()["days"], 365)
        for bad in ("abc", "0", "-3"):
            with self.subTest(days=bad):
                self.assertEqual(self.client.get(f"{SUMMARY}?days={bad}").status_code, 400)

    def test_a_range_of_days_is_whole_athens_days(self):
        today = local_date(datetime.now(timezone.utc))

        def at(day, hour):
            start, _ = local_day_bounds(day)
            return start + timedelta(hours=hour)

        monday, wednesday = today - timedelta(days=9), today - timedelta(days=7)
        for stamp, overall in ((at(monday - timedelta(days=1), 23.5), 12),     # the night before: out
                               (at(monday, 0.5), 8), (at(monday + timedelta(days=1), 12), 10),
                               (at(wednesday, 23.5), 3),
                               (at(wednesday + timedelta(days=1), 0.5), 12)):  # the next morning: out
            self.db.reports.insert_one({"user_id": self.user_id, "timestamp": stamp, "symptoms": {},
                                        "overall_severity": overall})
        body = self.client.get(f"{SUMMARY}?from={monday.isoformat()}&to={wednesday.isoformat()}").get_json()
        self.assertEqual((body["from"], body["to"], body["days"], body["reports"]),
                         (monday.isoformat(), wednesday.isoformat(), 3, 3))
        self.assertEqual([(reading["date"], reading["overall"]) for reading in body["readings"]],
                         [(monday.isoformat(), 8.0), ((monday + timedelta(days=1)).isoformat(), 10.0),
                          (wednesday.isoformat(), 3.0)])
        self.assertEqual(body["readings"][0]["time"], "00:30")
        self.assertEqual(body["episodes"]["overall"], [{
            "start": monday.isoformat(), "last": (monday + timedelta(days=1)).isoformat(),
            "peak": {"date": (monday + timedelta(days=1)).isoformat(), "score": 10.0},
            "dropped": wednesday.isoformat(), "ongoing": False, "days": 2, "report_days": 2,
        }])
        self.assertEqual(body["symptom_days"]["overall"], 2)
        one_day = self.client.get(f"{SUMMARY}?from={monday.isoformat()}").get_json()
        self.assertEqual((one_day["days"], one_day["reports"]), (1, 1))
        for bad in (f"from={wednesday.isoformat()}&to={monday.isoformat()}", "from=monday",
                    f"from={(today + timedelta(days=2)).isoformat()}",
                    f"from={(today - timedelta(days=400)).isoformat()}&to={today.isoformat()}"):
            with self.subTest(query=bad):
                self.assertEqual(self.client.get(f"{SUMMARY}?{bad}").status_code, 400)

    def test_the_answer_is_never_cached_and_carries_no_free_text(self):
        self.plant(self.user_id, 1, 4)
        response = self.client.get(SUMMARY)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("private note", response.get_data(as_text=True))
        self.assertNotIn("user_id", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
