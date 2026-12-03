"""The crowdsensing map: cells, intensity and density (service, routes, simulated crowd)."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from support import make_app, requires_mongomock, sign_up  # noqa: E402

import seed_crowd_reports as seeder  # noqa: E402

from app.models.report import PUBLIC_REPORT_FILTER  # noqa: E402
from app.services import crowd_map as cm  # noqa: E402

NOW = datetime.now(timezone.utc)
MELISSIA = (38.0530, 23.8330)
VRILISSIA = (38.0340, 23.8300)
PATRAS = (38.2466, 21.7346)


def stored(position, overall, hours_ago=1.0, **extra):
    """A report document as the database holds it."""
    lat, lon = position
    return {"timestamp": NOW - timedelta(hours=hours_ago),
            "location": {"type": "Point", "coordinates": [lon, lat]},
            "overall_severity": overall, "vas": {}, "vas_max": 12, **extra}


def points(*reports):
    return [cm.point_of(report) for report in reports]


class CellTests(unittest.TestCase):

    def test_cells_halve_with_every_zoom_down_to_the_privacy_floor(self):
        sizes = [cm.cell_size(zoom)[0] for zoom in (3, 6, 7, 8, 9, 10, 11, 14)]
        self.assertEqual(sizes, [0.128, 0.128, 0.064, 0.032, 0.016, 0.008, 0.004, 0.004])
        self.assertEqual(cm.cell_size("not a zoom")[0], 0.128)
        lat_size, lon_size = cm.cell_size(11)
        self.assertGreaterEqual(lat_size * cm.KM_PER_DEGREE_LAT * 1000, 400)   # metres
        self.assertAlmostEqual(lon_size / lat_size, cm.LON_FACTOR)

    def test_neighbouring_suburbs_are_one_cell_far_out_and_two_close_up(self):
        self.assertEqual(cm.cell_of(*MELISSIA, cm.cell_size(6)), cm.cell_of(*VRILISSIA, cm.cell_size(6)))
        self.assertNotEqual(cm.cell_of(*MELISSIA, cm.cell_size(11)), cm.cell_of(*VRILISSIA, cm.cell_size(11)))

    def test_a_report_without_a_usable_position_is_left_out(self):
        self.assertIsNone(cm.point_of({"overall_severity": 4}))
        self.assertIsNone(cm.point_of({"location": {"coordinates": [200, 95]}, "overall_severity": 4}))
        point = cm.point_of(stored(PATRAS, 7, vas={"rhinitis": 9, "asthma": "x"}, at_work=True))
        self.assertEqual(point["scores"], {"overall": 7.0, "rhinitis": 9.0})
        self.assertFalse(point["simulated"])


class PayloadTests(unittest.TestCase):

    def test_intensity_and_density_are_kept_apart(self):
        # Many mild reports in one place, one strong report in another.
        crowd = [stored(PATRAS, 2) for _ in range(40)] + [stored(MELISSIA, 11)]
        body = cm.map_payload(points(*crowd), 8)
        by_count = {row[2]: row for row in body["cells"]}
        self.assertEqual(set(by_count), {1, 40})
        self.assertEqual((by_count[40][3], by_count[40][4]), (2.0, 2.0))     # dense, mild
        self.assertEqual((by_count[1][3], by_count[1][4]), (11.0, 11.0))     # sparse, strong
        self.assertEqual(body["reports"], {"total": 41, "real": 41, "simulated": 0})
        self.assertEqual((body["max_count"], body["cells_total"]), (40, 2))
        self.assertEqual(body["cells"][-1][2], 40)                           # densest drawn last
        self.assertEqual(body["scale"]["edges"], [3, 6, 9])
        self.assertEqual(body["scale_max"], 12)

    def test_the_mean_is_of_the_chosen_measure_and_of_those_who_answered_it(self):
        crowd = [stored(PATRAS, 2, vas={"asthma": 10}), stored(PATRAS, 4, vas={"asthma": 6}),
                 stored(PATRAS, 12)]
        overall = cm.map_payload(points(*crowd), 6)["cells"][0]
        asthma = cm.map_payload(points(*crowd), 6, "asthma")["cells"][0]
        self.assertEqual((overall[2], overall[3]), (3, 6.0))
        self.assertEqual((asthma[2], asthma[3], asthma[4]), (2, 8.0, 10.0))

    def test_a_box_keeps_only_its_cells_but_describes_the_whole_map(self):
        crowd = [stored(PATRAS, 2) for _ in range(6)] + [stored(MELISSIA, 9)]
        body = cm.map_payload(points(*crowd), 9, bbox=(23.5, 37.8, 24.1, 38.3))
        self.assertEqual(len(body["cells"]), 1)
        self.assertEqual(body["cells"][0][2:], [1, 9.0, 9.0])
        self.assertEqual((body["reports"]["total"], body["max_count"]), (7, 6))

    def test_density_reference_ignores_one_very_busy_cell(self):
        self.assertEqual(cm.density_reference([]), cm.MIN_REFERENCE)
        self.assertEqual(cm.density_reference([1, 1, 2]), cm.MIN_REFERENCE)
        self.assertEqual(cm.density_reference([10] * 9 + [5000]), 10)

    def test_bbox_parsing(self):
        self.assertIsNone(cm.parse_bbox(""))
        self.assertEqual(cm.parse_bbox("19,34,29,42"), (19.0, 34.0, 29.0, 42.0))
        for bad in ("1,2,3", "a,b,c,d", "29,34,19,42", "19,42,29,34"):
            with self.subTest(bbox=bad), self.assertRaises(ValueError):
                cm.parse_bbox(bad)

    def test_details_of_a_cell(self):
        crowd = [stored(MELISSIA, 8, vas={"rhinitis": 9, "work_impact": 5}, simulated_crowd=True),
                 stored(MELISSIA, 4, hours_ago=5), stored(VRILISSIA, 1)]
        details = cm.cell_details(points(*crowd), 11, *MELISSIA)
        self.assertEqual(details["reports"], {"total": 2, "real": 1, "simulated": 1})
        self.assertEqual([m["key"] for m in details["measures"]], list(cm.MEASURES))
        self.assertEqual(details["measures"][0],
                         {"key": "overall", "label": "All symptoms", "n": 2, "mean": 6.0, "max": 8.0})
        self.assertEqual(details["measures"][1]["n"], 1)                    # rhinitis
        self.assertEqual(details["work"], {"n": 1, "mean": 5.0, "max": 5.0})
        self.assertLess(details["bounds"]["south"], MELISSIA[0])
        self.assertGreater(details["bounds"]["north"], MELISSIA[0])
        empty = cm.cell_details(points(*crowd), 11, *PATRAS)
        self.assertEqual((empty["reports"]["total"], empty["measures"][0]["mean"]), (0, None))
        self.assertIsNone(empty["last_report_at"])


class PeriodTests(unittest.TestCase):

    def test_hours_back_from_now(self):
        period = cm.parse_period(None, None, None, NOW)
        self.assertEqual((period["kind"], period["hours"], period["until"]), ("hours", 168, None))
        self.assertEqual(period["since"], NOW - timedelta(hours=168))
        self.assertEqual(cm.parse_period("24", "", "", NOW)["key"], ("hours", 24))
        self.assertEqual(cm.parse_period(str(10 ** 6), None, None, NOW)["hours"], cm.MAX_HOURS)
        for bad in ("0", "-3", "week"):
            with self.subTest(hours=bad), self.assertRaises(ValueError):
                cm.parse_period(bad, None, None, NOW)

    def test_a_range_is_whole_days_in_athens_time(self):
        now = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
        period = cm.parse_period("24", "2026-11-23", "2026-11-25", now)     # a range wins over hours
        self.assertEqual((period["kind"], period["from_date"], period["to_date"], period["hours"]),
                         ("range", "2026-11-23", "2026-11-25", None))
        # Monday 00:00 in Athens (UTC+2 in winter) until Thursday 00:00.
        self.assertEqual(period["since"], datetime(2026, 11, 22, 22, 0, tzinfo=timezone.utc))
        self.assertEqual(period["until"], datetime(2026, 11, 25, 22, 0, tzinfo=timezone.utc))
        one_day = cm.parse_period(None, "2026-11-23", None, now)
        self.assertEqual((one_day["from_date"], one_day["to_date"]), ("2026-11-23", "2026-11-23"))
        summer = cm.parse_period(None, "2026-07-01", "2026-07-01", now)     # UTC+3 in summer
        self.assertEqual(summer["since"], datetime(2026, 6, 30, 21, 0, tzinfo=timezone.utc))

    def test_bad_ranges(self):
        now = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
        for first, last in (("2026-11-25", "2026-11-23"), ("monday", "2026-11-23"),
                            ("2026-12-02", "2026-12-03"), ("2025-01-01", "2026-11-23")):
            with self.subTest(first=first, last=last), self.assertRaises(ValueError):
                cm.parse_period(None, first, last, now)


class SimulatedCrowdTests(unittest.TestCase):

    def test_the_crowd_is_labelled_placed_and_on_the_scale(self):
        land = seeder.load_land()
        crowd = seeder.simulate_crowd(400, 30, seed=3, now=NOW, land=land)
        self.assertEqual(len(crowd), 400)
        for report in crowd:
            self.assertIs(report["synthetic"], True)
            self.assertIs(report["simulated_crowd"], True)
            self.assertNotIn("user_id", report)
            self.assertIn("Simulated", report["notes"])
            self.assertLessEqual(report["timestamp"], NOW)
            self.assertGreaterEqual(report["timestamp"], NOW - timedelta(days=31))
            scores = [report["overall_severity"], *report["vas"].values(), *report["symptoms"].values()]
            self.assertTrue(all(isinstance(s, int) and 0 <= s <= 12 for s in scores))
            self.assertEqual("work_impact" in report["vas"], report["at_work"])
            lon, lat = report["location"]["coordinates"]
            self.assertTrue(34.5 < lat < 42 and 19 < lon < 29.8)
        if land is not None:
            at_sea = sum(1 for r in crowd if not seeder.on_land(r["location"]["coordinates"][1],
                                                                r["location"]["coordinates"][0], land))
            self.assertLess(at_sea, 12)       # only a place whose own centre is off the coarse coastline
        positions = {tuple(report["location"]["coordinates"]) for report in crowd}
        self.assertGreater(len(positions), 390)        # exact positions, not city centres

    def test_the_same_seed_gives_the_same_crowd(self):
        first = seeder.simulate_crowd(50, 10, seed=5, now=NOW, land=None)
        again = seeder.simulate_crowd(50, 10, seed=5, now=NOW, land=None)
        other = seeder.simulate_crowd(50, 10, seed=6, now=NOW, land=None)
        self.assertEqual(first, again)
        self.assertNotEqual(first, other)


@requires_mongomock
class CrowdRouteTests(unittest.TestCase):

    def setUp(self):
        self.app, self.db = make_app()
        self.client = self.app.test_client()

    def test_real_reports_only_unless_the_simulated_crowd_is_asked_for(self):
        self.db.reports.insert_many(
            [stored(PATRAS, 6), stored(PATRAS, 2),
             stored(PATRAS, 12, synthetic=True),                               # the demo account's
             stored(MELISSIA, 9, synthetic=True, simulated_crowd=True)])
        body = self.client.get("/api/reports/crowd").get_json()
        self.assertEqual(body["reports"], {"total": 2, "real": 2, "simulated": 0})
        self.assertEqual(body["cells"][0][2:], [2, 4.0, 6.0])
        self.assertFalse(body["simulated_included"])
        self.assertTrue(body["simulated_available"])
        self.assertEqual(body["window_hours"], 168)
        self.assertEqual([m["key"] for m in body["measures"]], list(cm.MEASURES))

        body = self.client.get("/api/reports/crowd?simulated=1").get_json()
        self.assertEqual(body["reports"], {"total": 3, "real": 2, "simulated": 1})
        self.assertTrue(body["simulated_included"] and body["simulated_available"])

    def test_nothing_identifying_leaves_the_route(self):
        self.db.reports.insert_one(stored(PATRAS, 6, user_id="u1", notes="at home"))
        text = self.client.get("/api/reports/crowd?zoom=14").get_data(as_text=True)
        self.assertNotIn("u1", text)
        self.assertNotIn("at home", text)
        self.assertNotIn(str(PATRAS[0]), text)          # the cell's centre, never the position
        self.assertNotIn(str(PATRAS[1]), text)

    def test_window_measure_zoom_and_box(self):
        self.db.reports.insert_many([stored(PATRAS, 6, hours_ago=2, vas={"asthma": 3}),
                                     stored(PATRAS, 2, hours_ago=100),
                                     stored(MELISSIA, 9, hours_ago=3)])
        self.assertEqual(self.client.get("/api/reports/crowd?hours=24").get_json()["reports"]["total"], 2)
        asthma = self.client.get("/api/reports/crowd?measure=asthma").get_json()
        self.assertEqual((asthma["reports"]["total"], asthma["cells"][0][3]), (1, 3.0))
        boxed = self.client.get("/api/reports/crowd?zoom=10&bbox=21,38,22,39").get_json()
        self.assertEqual((len(boxed["cells"]), boxed["cell"]["zoom"], boxed["reports"]["total"]), (1, 10, 3))
        for bad in ("measure=mood", "hours=0", "hours=abc", "zoom=far", "bbox=1,2,3"):
            with self.subTest(query=bad):
                self.assertEqual(self.client.get(f"/api/reports/crowd?{bad}").status_code, 400)

    def test_a_range_of_days_counts_the_reports_of_those_athens_days(self):
        from zoneinfo import ZoneInfo
        athens = ZoneInfo("Europe/Athens")
        today = datetime.now(athens).date()
        monday, wednesday = today - timedelta(days=6), today - timedelta(days=4)

        def at(day, hour, minute):
            return datetime(day.year, day.month, day.day, hour, minute, tzinfo=athens).astimezone(timezone.utc)

        def report(position, overall, when):
            return {**stored(position, overall), "timestamp": when}

        self.db.reports.insert_many([
            report(PATRAS, 2, at(monday - timedelta(days=1), 23, 50)),      # Sunday night: out
            report(PATRAS, 4, at(monday, 0, 10)),                            # just into Monday: in
            report(PATRAS, 6, at(wednesday, 23, 50)),                        # end of Wednesday: in
            report(PATRAS, 12, at(wednesday + timedelta(days=1), 0, 10)),    # Thursday: out
        ])
        url = f"/api/reports/crowd?from={monday.isoformat()}&to={wednesday.isoformat()}"
        body = self.client.get(url).get_json()
        self.assertEqual(body["reports"]["total"], 2)
        self.assertEqual(body["cells"][0][2:], [2, 5.0, 6.0])
        self.assertEqual(body["period"], {"kind": "range", "from_date": monday.isoformat(),
                                          "to_date": wednesday.isoformat()})
        self.assertIsNone(body["window_hours"])
        one_day = self.client.get(f"/api/reports/crowd?from={monday.isoformat()}").get_json()
        self.assertEqual(one_day["reports"]["total"], 1)
        cell = self.client.get(f"/api/reports/crowd/cell?lat={PATRAS[0]}&lon={PATRAS[1]}"
                               f"&from={monday.isoformat()}&to={wednesday.isoformat()}").get_json()
        self.assertEqual((cell["reports"]["total"], cell["period"]["kind"]), (2, "range"))
        hours = self.client.get("/api/reports/crowd?hours=24").get_json()
        self.assertEqual((hours["period"]["kind"], hours["window_hours"]), ("hours", 24))
        for bad in (f"from={wednesday.isoformat()}&to={monday.isoformat()}", "from=monday",
                    f"from={(today + timedelta(days=2)).isoformat()}"):
            with self.subTest(query=bad):
                self.assertEqual(self.client.get(f"/api/reports/crowd?{bad}").status_code, 400)

    def test_cell_details_route(self):
        self.db.reports.insert_many([stored(MELISSIA, 8, vas={"rhinitis": 9}), stored(MELISSIA, 4)])
        url = f"/api/reports/crowd/cell?lat={MELISSIA[0]}&lon={MELISSIA[1]}&zoom=11"
        body = self.client.get(url).get_json()
        self.assertEqual(body["reports"]["total"], 2)
        self.assertEqual(body["measures"][0]["mean"], 6.0)
        self.assertTrue(body["last_report_at"].endswith(":00:00+00:00"))    # to the hour
        self.assertEqual(self.client.get("/api/reports/crowd/cell?lat=north&lon=1").status_code, 400)
        self.assertEqual(self.client.get("/api/reports/crowd/cell").status_code, 400)

    def test_a_submitted_report_reaches_the_map_with_its_exact_position_binned(self):
        sign_up(self.client, "reporter@example.com")
        self.assertEqual(self.client.get("/api/reports/crowd").get_json()["reports"]["total"], 0)
        response = self.client.post("/api/reports/", json={
            "lat": MELISSIA[0], "lon": MELISSIA[1], "symptoms": {"sneezing": 7},
            "vas": {"overall": 10, "rhinitis": 11, "asthma": 0, "conjunctivitis": 6, "work_impact": 3},
            "at_work": True})
        self.assertEqual(response.status_code, 201)
        saved = self.db.reports.find_one()
        self.assertEqual(saved["location"]["coordinates"], [MELISSIA[1], MELISSIA[0]])   # exact, as sent
        self.assertEqual((saved["overall_severity"], saved["vas"]["rhinitis"], saved["at_work"]), (10, 11, True))
        body = self.client.get("/api/reports/crowd?zoom=11").get_json()      # the cache was cleared
        self.assertEqual(body["cells"][0][2:], [1, 10.0, 10.0])
        for bad in ({"vas": [1, 2]}, {"vas": {"overall": "bad"}}, {"at_work": "yes"}):
            with self.subTest(body=bad):
                answer = self.client.post("/api/reports/", json={
                    "lat": 38.0, "lon": 23.7, "symptoms": {}, **bad})
                self.assertEqual(answer.status_code, 400)

    def test_reports_written_behind_the_cache_show_at_the_next_request(self):
        # Another worker, or the seeding script, writes to the collection
        # without going through this process: the cached window notices.
        self.db.reports.insert_one(stored(PATRAS, 6))
        self.assertEqual(self.client.get("/api/reports/crowd").get_json()["reports"]["total"], 1)
        self.db.reports.insert_one(stored(MELISSIA, 9))
        self.assertEqual(self.client.get("/api/reports/crowd").get_json()["reports"]["total"], 2)
        self.db.reports.delete_many({})
        self.assertEqual(self.client.get("/api/reports/crowd").get_json()["reports"]["total"], 0)

    def test_the_cells_of_a_window_are_made_once_per_measure_and_zoom(self):
        from unittest import mock
        self.db.reports.insert_many([stored(PATRAS, 6), stored(MELISSIA, 9)])
        with mock.patch.object(cm, "aggregate", wraps=cm.aggregate) as aggregate:
            first = self.client.get("/api/reports/crowd?zoom=8&bbox=21,38,22,39").get_json()
            other_box = self.client.get("/api/reports/crowd?zoom=8.6&bbox=23,37,24,39").get_json()
            self.assertEqual(aggregate.call_count, 1)             # same level, another box
            self.client.get("/api/reports/crowd?zoom=9")
            self.client.get("/api/reports/crowd?zoom=8&measure=asthma")
            self.assertEqual(aggregate.call_count, 3)
        self.assertEqual((len(first["cells"]), len(other_box["cells"])), (1, 1))
        self.assertNotEqual(first["cells"], other_box["cells"])

    def test_seeding_replaces_only_the_simulated_crowd(self):
        self.db.reports.insert_many([stored(PATRAS, 6), stored(PATRAS, 3, synthetic=True)])
        first = seeder.seed_crowd(self.db, count=120, days=7, seed=1, land=None)
        again = seeder.seed_crowd(self.db, count=80, days=7, seed=2, land=None)
        self.assertEqual((first["inserted"], first["removed"], again["removed"]), (120, 0, 120))
        self.assertEqual(self.db.reports.count_documents(seeder.CROWD_FILTER), 80)
        self.assertEqual(self.db.reports.count_documents({}), 82)
        # Invisible to every view of real participants, visible to the map on request.
        self.assertEqual(self.db.reports.count_documents(PUBLIC_REPORT_FILTER), 1)
        self.assertEqual(len(self.client.get("/api/reports/?days=30&limit=500").get_json()), 1)
        self.assertEqual(self.client.get("/api/reports/crowd?simulated=1").get_json()["reports"],
                         {"total": 81, "real": 1, "simulated": 80})
        self.assertEqual(seeder.remove_crowd(self.db), 80)
        self.assertEqual(self.db.reports.count_documents({}), 2)


if __name__ == "__main__":
    unittest.main()
