"""Unit tests for app.services.station_frames (pure, no Flask, no Mongo)."""

import doctest
import math
import sys
import unittest
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import grid_frames as gf  # noqa: E402
from app.services import station_frames as sf  # noqa: E402
from app.utils.geo import GREEK_CITIES  # noqa: E402

NOW = datetime(2026, 11, 9, 12, 30, tzinfo=timezone.utc)
HOUR = NOW.replace(minute=0)

#: Two stations as the collector stores them: one on the grid, one outside it.
AGIA_PARASKEVI = {
    "_id": "openaq:2162", "provider": "openaq", "provider_id": 2162, "name": "Αγ. Παρασκευή",
    "network": "ΕΔΠΑΡ (Ministry of Environment) via EEA / OpenAQ", "country": "GR",
    "lat": 37.995, "lon": 23.819, "location": {"type": "Point", "coordinates": [23.819, 37.995]},
    "elevation_m": None,
    "sensors": [{"sensor_id": 4431, "variable": "pm10", "units": "µg/m³"},
                {"sensor_id": 4432, "variable": "pm2_5", "units": "µg/m³"}],
    "variables": ["pm10", "pm2_5"], "grid": {"grid_id": "greece_0.1deg_v2", "cell_index": 1234},
    "is_monitor": True, "first_seen": datetime(2016, 1, 1), "last_seen": HOUR.replace(tzinfo=None),
    "updated_at": HOUR.replace(tzinfo=None),
}
OFFSHORE = {
    "_id": "openaq:9", "provider": "openaq", "provider_id": 9, "name": "Offshore",
    "network": "test", "country": "GR", "lat": 35.0, "lon": 26.5,
    "location": {"type": "Point", "coordinates": [26.5, 35.0]},
    "sensors": [{"sensor_id": 91, "variable": "pm10", "units": "µg/m³"}],
    "variables": ["pm10"], "grid": None, "is_monitor": True,
}


def obs(station_id, hours_from_now, **values) -> dict:
    """An env_station_obs document (timestamp naive, as pymongo returns it)."""
    stamp = (HOUR + timedelta(hours=hours_from_now)).replace(tzinfo=None)
    return {"station_id": station_id, "timestamp": stamp, "values": values, "provider": "openaq",
            "fetched_at": NOW.replace(tzinfo=None)}


def day_obs(station_id, day, values, variable="pm10", first_hour=0) -> list:
    """One env_station_obs document per hour of a Europe/Athens day, from its `first_hour`-th hour."""
    start = sf.local_day_start(day)
    return [{"station_id": station_id, "values": {variable: value},
             "timestamp": (start + timedelta(hours=first_hour + index)).replace(tzinfo=None)}
            for index, value in enumerate(values)]


def daily_frame(day, mean, maximum=None) -> dict:
    """A minimal env_grid_daily document (float32le+zlib)."""
    return {"grid_id": "g", "variable": "pm10", "date": day.isoformat(), "timezone": "Europe/Athens",
            "encoding": gf.ENCODING, "n_cells": len(mean),
            "mean": zlib.compress(np.asarray(mean, dtype="<f4").tobytes()),
            "max": zlib.compress(np.asarray(maximum if maximum is not None else mean, dtype="<f4").tobytes())}


def frame(values, hours_from_now=0) -> dict:
    """A minimal env_grid_hourly document (float32le+zlib, naive timestamp)."""
    return {"grid_id": "g", "variable": "pm10", "encoding": gf.ENCODING, "n_cells": len(values),
            "timestamp": (HOUR + timedelta(hours=hours_from_now)).replace(tzinfo=None),
            "values": zlib.compress(np.asarray(values, dtype="<f4").tobytes())}


class TestConstants(unittest.TestCase):
    def test_the_shared_figures(self):
        self.assertEqual(sf.STATIONS_COLLECTION, "env_stations")
        self.assertEqual(sf.OBS_COLLECTION, "env_station_obs")
        self.assertEqual(sf.MATCH_WINDOW_HOURS, 3)
        self.assertEqual(sf.MATCH_WINDOW_HOURS, gf.MATCH_WINDOW_HOURS, "one window rule for the whole map")
        self.assertEqual(sf.NEAREST_STATION_KM, 30)
        self.assertEqual(sf.MIN_PAIRS, 10)
        self.assertEqual((sf.SERIES_HOURS_MIN, sf.SERIES_HOURS_DEFAULT, sf.SERIES_HOURS_MAX), (24, 168, 720))
        self.assertEqual((sf.EVALUATION_DAYS_MIN, sf.EVALUATION_DAYS_DEFAULT, sf.EVALUATION_DAYS_MAX),
                         (1, 30, 180))
        self.assertEqual(sf.EVALUATION_DAILY_DAYS_MAX, 200)
        self.assertEqual(sf.RESOLUTIONS, ("hourly", "daily"))
        self.assertEqual(sf.LOCAL_TIMEZONE, "Europe/Athens")
        self.assertEqual(sf.MIN_HOURS_PER_DAY, 18, "the collector's MIN_VALID_HOURS_PER_DAY")
        self.assertIn(str(sf.MIN_HOURS_PER_DAY), sf.DAILY_NOTE)
        self.assertIn(sf.LOCAL_TIMEZONE, sf.DAILY_NOTE)

    def test_variable_pattern_is_a_plain_key(self):
        for good in ("pm10", "pm2_5", "relative_humidity_2m"):
            self.assertTrue(sf.VARIABLE_PATTERN.match(good), good)
        for bad in ("", "PM10", "values.pm10", "pm10 ", "$where", "2pm", "x" * 41):
            self.assertFalse(sf.VARIABLE_PATTERN.match(bad), repr(bad))

    def test_doctests(self):
        failed, attempted = doctest.testmod(sf)
        self.assertEqual(failed, 0)
        self.assertGreater(attempted, 40)


class TestStations(unittest.TestCase):
    def test_station_payload_shape(self):
        payload = sf.station_payload(AGIA_PARASKEVI)
        self.assertEqual(set(payload), {"id", "provider", "name", "network", "lat", "lon", "elevation_m",
                                        "variables", "is_monitor", "grid_id", "cell_index", "first_seen",
                                        "last_seen"})
        self.assertEqual(payload["id"], "openaq:2162")
        self.assertEqual((payload["lat"], payload["lon"]), (37.995, 23.819))
        self.assertEqual(payload["variables"], ["pm10", "pm2_5"])
        self.assertEqual((payload["grid_id"], payload["cell_index"]), ("greece_0.1deg_v2", 1234))
        self.assertIsNone(payload["elevation_m"])
        self.assertTrue(payload["is_monitor"])
        self.assertEqual(payload["first_seen"], datetime(2016, 1, 1))
        self.assertNotIn("sensors", payload)
        self.assertNotIn("updated_at", payload)

    def test_station_payload_outside_the_grid(self):
        payload = sf.station_payload(OFFSHORE)
        self.assertIsNone(payload["grid_id"])
        self.assertIsNone(payload["cell_index"])

    def test_position_falls_back_to_the_geojson_point(self):
        self.assertEqual(sf.station_position(AGIA_PARASKEVI), (37.995, 23.819))
        self.assertEqual(sf.station_position({"location": {"type": "Point", "coordinates": [23.8, 38.0]}}),
                         (38.0, 23.8))
        self.assertEqual(sf.station_position({"_id": "x"}), (None, None))

    def test_station_cell_only_on_the_same_grid(self):
        self.assertEqual(sf.station_cell(AGIA_PARASKEVI, "greece_0.1deg_v2"), 1234)
        self.assertIsNone(sf.station_cell(AGIA_PARASKEVI, "greece_0.1deg_v3"))
        self.assertIsNone(sf.station_cell(AGIA_PARASKEVI, None))
        self.assertIsNone(sf.station_cell(OFFSHORE, "greece_0.1deg_v2"))

    def test_units_come_from_the_sensor_then_the_grid(self):
        self.assertEqual(sf.units_for(AGIA_PARASKEVI, "pm10"), "µg/m³")
        self.assertEqual(sf.units_for(OFFSHORE, "pm2_5"), gf.VARIABLES["pm2_5"]["unit"])
        self.assertEqual(sf.units_for(OFFSHORE, "relative_humidity_2m"), "%")
        self.assertIsNone(sf.units_for(OFFSHORE, "wind_speed_10m"), "not a grid variable")

    def test_variables_with_stations_and_stations_measuring(self):
        stations = [AGIA_PARASKEVI, OFFSHORE]
        self.assertEqual(sf.variables_with_stations(stations), ["pm10", "pm2_5"])
        self.assertEqual(sf.variables_with_stations([]), [])
        self.assertEqual([s["_id"] for s in sf.stations_measuring(stations, "pm10")],
                         ["openaq:2162", "openaq:9"])
        self.assertEqual([s["_id"] for s in sf.stations_measuring(stations, "pm2_5")], ["openaq:2162"])
        self.assertEqual(sf.stations_measuring(stations, "dust"), [])

    def test_source_names_the_provider_or_the_network(self):
        text = sf.source_for([AGIA_PARASKEVI, OFFSHORE])
        self.assertIn("ΕΔΠΑΡ", text)
        self.assertIn("OpenAQ", text)
        self.assertEqual(text.count("OpenAQ"), 1, "one sentence per provider, not per station")
        other = sf.source_for([{"provider": "meteo", "network": "A private network"}])
        self.assertEqual(other, "A private network")
        self.assertEqual(sf.source_for([]), sf.FALLBACK_SOURCE)


class TestObservations(unittest.TestCase):
    def test_observation_value(self):
        document = obs("openaq:2162", -1, pm10=31.0, pm2_5=17.5)
        self.assertEqual(sf.observation_value(document, "pm10"), 31.0)
        self.assertEqual(sf.observation_value(document, "pm2_5"), 17.5)
        self.assertIsNone(sf.observation_value(document, "dust"))
        self.assertIsNone(sf.observation_value({"values": {}}, "pm10"))
        self.assertIsNone(sf.observation_value({}, "pm10"))
        self.assertIsNone(sf.observation_value({"values": {"pm10": float("nan")}}, "pm10"))

    def test_observation_at_takes_the_latest_within_the_window(self):
        documents = [obs("s", -4, pm10=4.0), obs("s", -3, pm10=3.0), obs("s", -1, pm10=1.0),
                     obs("s", 1, pm10=99.0)]
        chosen = sf.observation_at(documents, HOUR)
        self.assertEqual(chosen["values"]["pm10"], 1.0, "the newest at or before the hour; the future is not")
        self.assertEqual(sf.observation_at(documents, HOUR - timedelta(hours=2))["values"]["pm10"], 3.0)
        self.assertEqual(sf.observation_at(documents, HOUR - timedelta(hours=1))["values"]["pm10"], 1.0)

    def test_observation_at_window_edges(self):
        self.assertIsNotNone(sf.observation_at([obs("s", -3, pm10=1.0)], HOUR), "exactly 3 h old counts")
        self.assertIsNone(sf.observation_at([obs("s", -4, pm10=1.0)], HOUR), "4 h old does not")
        self.assertIsNone(sf.observation_at([obs("s", 1, pm10=1.0)], HOUR), "the future does not")
        self.assertIsNone(sf.observation_at([], HOUR))
        self.assertIsNotNone(sf.observation_at(iter([obs("s", 0, pm10=1.0)]), HOUR), "a cursor works")

    def test_latest_per_station(self):
        documents = [obs("a", -2, pm10=2.0), obs("b", -1, pm10=1.0), obs("a", -1, pm10=1.5),
                     obs("a", -3, pm10=3.0)]
        latest = sf.latest_per_station(documents)
        self.assertEqual(set(latest), {"a", "b"})
        self.assertEqual(latest["a"]["values"]["pm10"], 1.5)
        self.assertEqual(latest["b"]["values"]["pm10"], 1.0)
        self.assertEqual(sf.latest_per_station([]), {})

    def test_round_value(self):
        self.assertEqual(sf.round_value(31.26), 31.3)
        self.assertEqual(sf.round_value(np.float32(0.0)), 0.0)
        self.assertIs(type(sf.round_value(np.float32(17.5))), float, "no numpy scalars reach the encoder")
        self.assertIsNone(sf.round_value(None))
        self.assertIsNone(sf.round_value(float("nan")))

    def test_levels_and_scales_are_the_grids_or_none(self):
        self.assertEqual(sf.level_of("pm10", 31.0), {"index": 1, "name": "low"})
        self.assertEqual(sf.level_of("pm2_5", 17.5), {"index": 2, "name": "moderate"})
        self.assertEqual(sf.level_of("pm10", 0.0), {"index": 0, "name": "none"})
        self.assertIsNone(sf.level_of("pm10", None))
        self.assertIsNone(sf.level_of("relative_humidity_2m", 60.0), "no levels for a weather variable")
        self.assertIsNone(sf.level_of("wind_speed_10m", 5.0), "not a grid variable")
        self.assertEqual(sf.scale_for("pm10"), gf.scale_for("pm10"))
        self.assertEqual(sf.scale_for("relative_humidity_2m")["kind"], "classes")
        self.assertIsNone(sf.scale_for("wind_speed_10m"))


class TestFrames(unittest.TestCase):
    def test_frame_values_and_cell_value(self):
        document = frame([24.0, float("nan"), 60.0])
        values = sf.frame_values(document, 3)
        self.assertEqual(values.dtype, np.dtype("<f4"))
        self.assertEqual(sf.cell_value(values, 0), 24.0)
        self.assertIsNone(sf.cell_value(values, 1), "NaN is no value")
        self.assertEqual(sf.cell_value(values, 2), 60.0)
        self.assertIsNone(sf.cell_value(values, 3), "outside the frame")
        self.assertIsNone(sf.cell_value(values, -1))
        self.assertIsNone(sf.cell_value(values, None))
        self.assertIs(type(sf.cell_value(values, 0)), float)

    def test_frame_value_decodes_and_picks(self):
        document = frame([24.0, float("nan"), 60.0])
        self.assertEqual(sf.frame_value(document, 2, 3), 60.0)
        self.assertIsNone(sf.frame_value(document, 1, 3))
        with self.assertRaises(ValueError):
            sf.frame_value(document, 0, 4)   # the grid says 4 cells, the frame holds 3

    def test_cell_values_by_hour_decodes_each_frame_once(self):
        frames = [frame([1.0, 2.0, float("nan")], -1), frame([4.0, 5.0, 6.0], 0)]
        calls = []
        original = sf.frame_values

        def counting(document, n_cells):
            calls.append(document["timestamp"])
            return original(document, n_cells)

        sf.frame_values = counting
        try:
            result = sf.cell_values_by_hour(iter(frames), 3, {0, 2, 2, None})
        finally:
            sf.frame_values = original
        self.assertEqual(len(calls), 2)
        self.assertEqual(set(result), {HOUR - timedelta(hours=1), HOUR})
        for stamp in result:
            self.assertEqual(stamp.tzinfo, timezone.utc, "naive stored stamps come back aware")
        self.assertEqual(result[HOUR - timedelta(hours=1)], {0: 1.0, 2: None})
        self.assertEqual(result[HOUR], {0: 4.0, 2: 6.0})
        self.assertEqual(sf.cell_values_by_hour([], 3, {0}), {})

    def test_nearest_frame_time(self):
        have = {HOUR + timedelta(hours=h) for h in (-3, -1, 1, 2)}
        self.assertEqual(sf.nearest_frame_time(have, HOUR), HOUR - timedelta(hours=1), "a tie: the earlier")
        self.assertEqual(sf.nearest_frame_time(have, HOUR - timedelta(hours=1)), HOUR - timedelta(hours=1))
        self.assertEqual(sf.nearest_frame_time(have, HOUR + timedelta(hours=2)), HOUR + timedelta(hours=2))
        self.assertEqual(sf.nearest_frame_time(have, HOUR - timedelta(hours=2)), HOUR - timedelta(hours=3),
                         "1 h earlier is as near as 1 h later, so the earlier wins")
        self.assertEqual(sf.nearest_frame_time(have, HOUR + timedelta(hours=5)), HOUR + timedelta(hours=2),
                         "3 h away is still within the window")
        self.assertIsNone(sf.nearest_frame_time(have, HOUR + timedelta(hours=6)))
        self.assertIsNone(sf.nearest_frame_time(have, HOUR - timedelta(hours=7)))
        self.assertIsNone(sf.nearest_frame_time(set(), HOUR))

    def test_nearest_frame_time_takes_dict_keys_and_lists_and_floors_minutes(self):
        frames = {HOUR - timedelta(hours=2): {}}
        self.assertEqual(sf.nearest_frame_time(frames, HOUR), HOUR - timedelta(hours=2))
        self.assertEqual(sf.nearest_frame_time(list(frames), HOUR), HOUR - timedelta(hours=2))
        self.assertEqual(sf.nearest_frame_time(frames, NOW), HOUR - timedelta(hours=2),
                         "12:30 is the 12:00 hour")
        self.assertEqual(sf.nearest_frame_time(frames, HOUR, window_hours=1), None)


class TestDays(unittest.TestCase):
    """The daily evaluation's calendar: Europe/Athens days, 18 hours for a mean."""

    WINTER = date(2026, 11, 8)
    SUMMER = date(2026, 7, 15)
    CLOCKS_BACK = date(2026, 10, 25)      # 25 hours long
    CLOCKS_FORWARD = date(2026, 3, 29)    # 23 hours long

    def test_local_day_of_an_instant(self):
        utc = timezone.utc
        self.assertEqual(sf.local_day(datetime(2026, 11, 8, 21, 30, tzinfo=utc)), "2026-11-08",
                         "23:30 in Athens in winter")
        self.assertEqual(sf.local_day(datetime(2026, 11, 8, 22, 0, tzinfo=utc)), "2026-11-09",
                         "midnight in Athens in winter")
        self.assertEqual(sf.local_day(datetime(2026, 7, 14, 20, 59, tzinfo=utc)), "2026-07-14")
        self.assertEqual(sf.local_day(datetime(2026, 7, 14, 21, 0, tzinfo=utc)), "2026-07-15",
                         "midnight in Athens in summer")
        self.assertEqual(sf.local_day(datetime(2026, 11, 8, 22, 0)), "2026-11-09", "naive is UTC")
        athens_evening = datetime(2026, 11, 8, 23, 30, tzinfo=timezone(timedelta(hours=2)))
        self.assertEqual(sf.local_day(athens_evening), "2026-11-08")
        self.assertEqual(sf.local_day(datetime(2026, 11, 8, 22, 0, tzinfo=utc), "UTC"), "2026-11-08")

    def test_local_day_start_and_the_length_of_a_day(self):
        self.assertEqual(sf.local_day_start(self.WINTER), datetime(2026, 11, 7, 22, tzinfo=timezone.utc))
        self.assertEqual(sf.local_day_start(self.SUMMER), datetime(2026, 7, 14, 21, tzinfo=timezone.utc))
        for day, hours in ((self.WINTER, 24), (self.SUMMER, 24), (self.CLOCKS_BACK, 25),
                           (self.CLOCKS_FORWARD, 23)):
            start, end = sf.daily_window_bounds(day, day)
            self.assertEqual(end - start, timedelta(hours=hours), day)
            self.assertEqual(sf.local_day(start), day.isoformat())
            self.assertEqual(sf.local_day(end - timedelta(hours=1)), day.isoformat())
            self.assertEqual(sf.local_day(end), (day + timedelta(days=1)).isoformat(), "the end is excluded")
        start, end = sf.daily_window_bounds(date(2026, 10, 20), date(2026, 10, 26))
        self.assertEqual(end - start, timedelta(hours=7 * 24 + 1), "a week holding the 25-hour day")

    def test_daily_window_ends_yesterday(self):
        noon = datetime(2026, 11, 9, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(sf.daily_window(noon, 1), (date(2026, 11, 8), date(2026, 11, 8)))
        self.assertEqual(sf.daily_window(noon, 30), (date(2026, 10, 10), date(2026, 11, 8)))
        first, last = sf.daily_window(noon, 200)
        self.assertEqual((last - first).days, 199)
        just_before = datetime(2026, 11, 9, 21, 59, tzinfo=timezone.utc)   # 23:59 on the 9th in Athens
        just_after = datetime(2026, 11, 9, 22, 0, tzinfo=timezone.utc)     # 00:00 on the 10th
        self.assertEqual(sf.daily_window(just_before, 1)[1], date(2026, 11, 8))
        self.assertEqual(sf.daily_window(just_after, 1)[1], date(2026, 11, 9))
        self.assertEqual(sf.daily_window(noon, 3, "UTC"), (date(2026, 11, 6), date(2026, 11, 8)))

    def test_a_daily_mean_needs_eighteen_hours(self):
        values = [float(v) for v in range(1, 25)]
        self.assertEqual(sf.station_daily_means(day_obs("a", self.WINTER, values), "pm10"),
                         {"a": {"2026-11-08": 12.5}})
        self.assertEqual(sf.station_daily_means(day_obs("a", self.WINTER, values[:18]), "pm10"),
                         {"a": {"2026-11-08": 9.5}})
        self.assertEqual(sf.station_daily_means(day_obs("a", self.WINTER, values[:17]), "pm10"), {},
                         "seventeen hours are no day, and a station without a day is absent")
        self.assertEqual(sf.station_daily_means(day_obs("a", self.WINTER, values[:17]), "pm10", min_hours=17),
                         {"a": {"2026-11-08": 9.0}})
        self.assertEqual(sf.station_daily_means([], "pm10"), {})

    def test_hours_are_grouped_by_athens_day_not_utc_day(self):
        # 22:00 UTC on the 7th to 21:00 UTC on the 8th is the whole of the 8th in Athens.
        docs = day_obs("a", self.WINTER, [10.0] * 24)
        self.assertEqual(docs[0]["timestamp"], datetime(2026, 11, 7, 22))
        self.assertEqual(docs[-1]["timestamp"], datetime(2026, 11, 8, 21))
        self.assertEqual(sf.station_daily_means(docs, "pm10"), {"a": {"2026-11-08": 10.0}})
        self.assertEqual(sf.station_daily_means(docs, "pm10", tz_name="UTC"), {"a": {"2026-11-08": 10.0}},
                         "in UTC the same hours are 2 of the 7th and 22 of the 8th")
        # Seventeen hours of the 8th, with the hours either side of it: 21:00 UTC on the 7th
        # (23:00 on the 7th in Athens) and 22:00 UTC on the 8th (00:00 on the 9th).
        docs = day_obs("a", self.WINTER, [10.0] * 17)
        docs += day_obs("a", self.WINTER, [10.0], first_hour=-1)
        docs += day_obs("a", self.WINTER, [10.0], first_hour=24)
        self.assertEqual(docs[-2]["timestamp"], datetime(2026, 11, 7, 21))
        self.assertEqual(docs[-1]["timestamp"], datetime(2026, 11, 8, 22))
        self.assertEqual(sf.station_daily_means(docs, "pm10"), {})
        self.assertEqual(sf.station_daily_means(docs, "pm10", min_hours=1),
                         {"a": {"2026-11-07": 10.0, "2026-11-08": 10.0, "2026-11-09": 10.0}})

    def test_the_days_the_clocks_change(self):
        back = day_obs("a", self.CLOCKS_BACK, [float(v) for v in range(25)])
        self.assertEqual(sf.station_daily_means(back, "pm10"), {"a": {"2026-10-25": 12.0}},
                         "all 25 hours belong to the day")
        self.assertEqual(sf.station_daily_means(back + day_obs("a", self.CLOCKS_BACK, [99.0], first_hour=25),
                                                "pm10", min_hours=1),
                         {"a": {"2026-10-25": 12.0, "2026-10-26": 99.0}})
        forward = day_obs("a", self.CLOCKS_FORWARD, [float(v) for v in range(23)])
        self.assertEqual(sf.station_daily_means(forward, "pm10"), {"a": {"2026-03-29": 11.0}})
        spill = day_obs("a", self.CLOCKS_FORWARD, [1.0] * 24)   # the 24th hour is the 30th's first
        self.assertEqual(sf.station_daily_means(spill, "pm10", min_hours=1),
                         {"a": {"2026-03-29": 1.0, "2026-03-30": 1.0}})

    def test_stations_days_and_missing_values_are_kept_apart(self):
        docs = (day_obs("a", self.WINTER, [10.0] * 20) + day_obs("b", self.WINTER, [30.0] * 18)
                + day_obs("a", self.SUMMER, [20.0] * 24) + day_obs("b", self.SUMMER, [5.0] * 17)
                + day_obs("b", self.SUMMER, [float("nan")], first_hour=17)
                + day_obs("b", self.SUMMER, [None], first_hour=18)
                + day_obs("b", self.SUMMER, [7.0], variable="pm2_5", first_hour=19))
        means = sf.station_daily_means(iter(docs), "pm10")
        self.assertEqual(means, {"a": {"2026-11-08": 10.0, "2026-07-15": 20.0}, "b": {"2026-11-08": 30.0}},
                         "NaN, null and another variable's value are not hours of pm10")
        self.assertEqual(sf.station_daily_means(docs, "pm2_5", min_hours=1), {"b": {"2026-07-15": 7.0}})
        aware = [dict(doc, timestamp=doc["timestamp"].replace(tzinfo=timezone.utc)) for doc in docs]
        self.assertEqual(sf.station_daily_means(aware, "pm10"), means, "aware and naive stamps agree")

    def test_daily_cell_values_decode_the_mean_once_per_frame(self):
        frames = [daily_frame(self.WINTER, [28.0, float("nan"), 3.0], [90.0, 91.0, 92.0]),
                  daily_frame(self.SUMMER, [12.5, 45.0, 3.0])]
        calls = []
        original = sf.daily_frame_values

        def counting(document, n_cells, stat="mean"):
            calls.append((document["date"], stat))
            return original(document, n_cells, stat)

        sf.daily_frame_values = counting
        try:
            values = sf.daily_cell_values(iter(frames), 3, [0, 1, 1, None, 7])
        finally:
            sf.daily_frame_values = original
        self.assertEqual(calls, [("2026-11-08", "mean"), ("2026-07-15", "mean")])
        self.assertEqual(values, {"2026-11-08": {0: 28.0, 1: None, 7: None},
                                  "2026-07-15": {0: 12.5, 1: 45.0, 7: None}},
                         "the mean, not the maximum; NaN and an index outside the frame are None")
        self.assertEqual(sf.daily_cell_values([], 3, [0]), {})
        self.assertEqual(float(sf.daily_frame_values(frames[0], 3, "max")[0]), 90.0)
        with self.assertRaises(ValueError):
            sf.daily_cell_values(frames, 4, [0])

    def test_daily_pairs(self):
        means = {"a": {"2026-11-08": 25.0, "2026-11-07": 15.0, "2026-11-06": 9.0},
                 "b": {"2026-11-08": 50.0, "2026-11-07": 40.0},
                 "off_grid": {"2026-11-08": 12.0}, "other_grid": {"2026-11-08": 8.0}}
        cells = {"a": 0, "b": 1, "off_grid": None}       # "other_grid" has no entry at all
        frames = {"2026-11-08": {0: 28.0, 1: 45.0}, "2026-11-07": {0: 12.0, 1: None}}
        pairs = sf.daily_pairs(means, cells, frames)
        self.assertEqual(pairs, {"a": [("2026-11-07", 15.0, 12.0), ("2026-11-08", 25.0, 28.0)],
                                 "b": [("2026-11-08", 50.0, 45.0)]},
                         "no frame on the 6th, an empty cell on the 7th, no cell at all: no pair")
        self.assertEqual(sf.daily_pairs(means, cells, {}), {})
        self.assertEqual(sf.daily_pairs({}, cells, frames), {})
        self.assertEqual(sf.daily_pairs({"a": {"2026-11-08": 25.0}}, {"a": 0}, {"2026-11-08": {0: 0.0}}),
                         {"a": [("2026-11-08", 25.0, 0.0)]}, "a modelled zero is a value")

    def test_daily_series(self):
        pairs = {"a": [("2026-11-07", 15.0, 12.0), ("2026-11-08", 25.0, 28.0)],
                 "b": [("2026-11-08", 50.0, 45.0), ("2026-11-05", 1.0, 2.0)],
                 "c": [("2026-11-08", 10.0, 10.1)]}
        series = sf.daily_series(pairs)
        self.assertEqual(series, [
            {"date": "2026-11-05", "n": 1, "mean_obs": 1.0, "mean_model": 2.0},
            {"date": "2026-11-07", "n": 1, "mean_obs": 15.0, "mean_model": 12.0},
            {"date": "2026-11-08", "n": 3, "mean_obs": round(85 / 3, 2), "mean_model": round(83.1 / 3, 2)},
        ], "oldest first, a day without a pair absent")
        self.assertEqual(sf.daily_series({}), [])
        numpy_pairs = {"a": [("2026-11-08", np.float32(1.0), np.float32(2.0))]}
        for key, value in sf.daily_series(numpy_pairs)[0].items():
            self.assertIn(type(value), (int, float, str), key)

    def test_from_observations_to_statistics(self):
        # Two stations, two days, hand-computed: the route does exactly this.
        docs = (day_obs("a", self.WINTER, [20.0] * 10 + [30.0] * 10)
                + day_obs("a", date(2026, 11, 7), [10.0] * 9 + [20.0] * 9)
                + day_obs("b", self.WINTER, [50.0] * 24) + day_obs("b", date(2026, 11, 7), [60.0] * 17))
        frames = sf.daily_cell_values([daily_frame(self.WINTER, [28.0, 45.0]),
                                       daily_frame(date(2026, 11, 7), [12.0, 66.0])], 2, [0, 1])
        pairs = sf.daily_pairs(sf.station_daily_means(docs, "pm10"), {"a": 0, "b": 1}, frames)
        flat = [(observed, modelled) for rows in pairs.values() for _, observed, modelled in rows]
        self.assertEqual(sorted(flat), [(15.0, 12.0), (25.0, 28.0), (50.0, 45.0)])
        stats = sf.evaluation_stats(flat)
        self.assertEqual((stats["n"], stats["mean_obs"], stats["mean_model"]), (3, 30.0, round(85 / 3, 2)))
        self.assertEqual(stats["bias"], round(-5 / 3, 2))
        self.assertEqual(stats["mae"], round(11 / 3, 2))
        self.assertEqual(stats["rmse"], round(math.sqrt(43 / 3), 2))
        self.assertEqual([point["n"] for point in sf.daily_series(pairs)], [1, 2])


class TestStatistics(unittest.TestCase):
    def test_no_pairs(self):
        self.assertEqual(sf.evaluation_stats([]), {"n": 0, "mean_obs": None, "mean_model": None, "bias": None,
                                                   "mae": None, "rmse": None, "r": None})

    def test_hand_computed_three_pairs(self):
        stats = sf.evaluation_stats([(10, 12), (20, 18), (30, 33)])
        self.assertEqual(stats["n"], 3)
        self.assertEqual(stats["mean_obs"], 20.0)
        self.assertEqual(stats["mean_model"], 21.0)
        self.assertEqual(stats["bias"], 1.0, "mean of model - obs: (2 - 2 + 3) / 3")
        self.assertEqual(stats["mae"], round(7 / 3, 2))
        self.assertEqual(stats["rmse"], round(math.sqrt(17 / 3), 2))
        self.assertIsNone(stats["r"], "a coefficient needs MIN_PAIRS pairs")

    def test_bias_is_signed_model_minus_observation(self):
        self.assertEqual(sf.evaluation_stats([(10, 7)])["bias"], -3.0, "the model reads low")
        self.assertEqual(sf.evaluation_stats([(10, 13)])["bias"], 3.0, "the model reads high")
        self.assertEqual(sf.evaluation_stats([(10, 7)])["mae"], 3.0)
        self.assertEqual(sf.evaluation_stats([(10, 7)])["rmse"], 3.0)

    def test_pearson_from_ten_pairs(self):
        pairs = [(x, 2 * x + 1) for x in range(10)]
        self.assertEqual(sf.evaluation_stats(pairs)["r"], 1.0)
        self.assertEqual(sf.evaluation_stats([(x, -x) for x in range(10)])["r"], -1.0)
        self.assertIsNone(sf.evaluation_stats(pairs[:9])["r"], "nine pairs are one too few")
        noisy = [(1, 2), (2, 1), (3, 5), (4, 3), (5, 7), (6, 5), (7, 9), (8, 7), (9, 11), (10, 9)]
        r = sf.evaluation_stats(noisy)["r"]
        self.assertTrue(0.85 < r < 0.95, r)
        self.assertEqual(r, round(r, 3))

    def test_zero_variance_has_no_coefficient_but_keeps_the_rest(self):
        stats = sf.evaluation_stats([(x, 5.0) for x in range(12)])
        self.assertEqual(stats["n"], 12)
        self.assertIsNone(stats["r"])
        self.assertEqual(stats["mean_model"], 5.0)
        self.assertEqual(stats["mean_obs"], 5.5)
        self.assertEqual(stats["bias"], -0.5)
        self.assertIsNone(sf.evaluation_stats([(3.0, x) for x in range(12)])["r"])

    def test_takes_numpy_and_generators(self):
        pairs = ((np.float32(1.0), np.float32(2.0)) for _ in range(3))
        stats = sf.evaluation_stats(pairs)
        self.assertEqual((stats["n"], stats["bias"]), (3, 1.0))
        for key, value in stats.items():
            self.assertIn(type(value), (int, float, type(None)), key)


class TestGeography(unittest.TestCase):
    def test_haversine_is_the_shared_one(self):
        athens, thessaloniki = GREEK_CITIES["Athens"], GREEK_CITIES["Thessaloniki"]
        distance = sf.haversine_km(*athens, *thessaloniki)
        self.assertTrue(295 < distance < 310, distance)
        self.assertEqual(sf.haversine_km(*athens, *athens), 0.0)

    def test_nearest_station_within_reach(self):
        stations = [AGIA_PARASKEVI, OFFSHORE]
        found = sf.nearest_station(stations, *GREEK_CITIES["Athens"])
        self.assertIsNotNone(found)
        station, km = found
        self.assertEqual(station["_id"], "openaq:2162")
        self.assertTrue(0 < km < 10, km)
        self.assertEqual(km, round(km, 1))
        self.assertIsNone(sf.nearest_station(stations, *GREEK_CITIES["Patras"]), "none within 30 km")
        self.assertIsNone(sf.nearest_station([], 38.0, 23.8))

    def test_nearest_station_honours_max_km_and_skips_stations_without_a_position(self):
        self.assertIsNotNone(sf.nearest_station([AGIA_PARASKEVI], *GREEK_CITIES["Patras"], max_km=300))
        self.assertIsNone(sf.nearest_station([{"_id": "nowhere", "variables": ["pm10"]}], 38.0, 23.8))
        nearest, _ = sf.nearest_station([OFFSHORE, AGIA_PARASKEVI], 37.99, 23.82)
        self.assertEqual(nearest["_id"], "openaq:2162")


class TestPayloads(unittest.TestCase):
    def test_model_reading(self):
        reading = sf.model_reading("pm10", np.float32(24.04), HOUR)
        self.assertEqual(reading, {"value": 24.0, "level": {"index": 1, "name": "low"}, "frame_at": HOUR})
        self.assertIsNone(sf.model_reading("pm10", None, HOUR))
        self.assertIsNone(sf.model_reading("pm10", float("nan"), HOUR))
        self.assertIsNone(sf.model_reading("pm10", 24.0, None))

    def test_measurement_entry_has_the_documented_keys(self):
        model = sf.model_reading("pm10", 24.0, HOUR - timedelta(hours=1))
        entry = sf.measurement_entry(AGIA_PARASKEVI, "pm10", 31.04, HOUR - timedelta(hours=1), model)
        self.assertEqual(set(entry), {"id", "name", "network", "lat", "lon", "value", "units", "observed_at",
                                      "level", "model", "cell_index"})
        self.assertEqual(entry["id"], "openaq:2162")
        self.assertEqual(entry["value"], 31.0)
        self.assertEqual(entry["units"], "µg/m³")
        self.assertEqual(entry["level"], {"index": 1, "name": "low"})
        self.assertEqual(entry["model"]["value"], 24.0)
        self.assertEqual(entry["cell_index"], 1234)
        self.assertEqual(entry["observed_at"], HOUR - timedelta(hours=1))
        without = sf.measurement_entry(OFFSHORE, "pm10", 5.0, HOUR, None)
        self.assertIsNone(without["model"])
        self.assertIsNone(without["cell_index"])
        self.assertEqual(without["level"], {"index": 0, "name": "none"})

    def test_listing_payload(self):
        entry = sf.measurement_entry(AGIA_PARASKEVI, "pm10", 31.0, HOUR, None)
        payload = sf.listing_payload("pm10", HOUR, [entry], [AGIA_PARASKEVI, OFFSHORE])
        self.assertEqual(set(payload), {"variable", "at", "window_hours", "units", "scale", "stations",
                                        "count", "source", "note"})
        self.assertEqual((payload["variable"], payload["at"], payload["window_hours"]), ("pm10", HOUR, 3))
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["units"], "µg/m³")
        self.assertEqual(payload["scale"]["name"], "eaqi_pm10")
        self.assertIn("OpenAQ", payload["source"])
        self.assertIn("not model estimates", payload["note"])
        empty = sf.listing_payload("pm10", HOUR, [], [])
        self.assertEqual((empty["count"], empty["stations"], empty["units"]), (0, [], None))

    def test_series_hours_and_payload(self):
        hours = sf.series_hours(HOUR, 24)
        self.assertEqual(len(hours), 24)
        self.assertEqual(hours[0], HOUR - timedelta(hours=23))
        self.assertEqual(hours[-1], HOUR)
        self.assertEqual(hours, sorted(hours))
        series = [{"t": t, "obs": 1.0 if i % 2 else None, "model": 2.0} for i, t in enumerate(hours)]
        payload = sf.series_payload(AGIA_PARASKEVI, "pm2_5", 24, hours[0], HOUR, series)
        self.assertEqual(payload["id"], "openaq:2162")
        self.assertEqual(payload["name"], "Αγ. Παρασκευή")
        self.assertEqual((payload["variable"], payload["units"], payload["hours"]), ("pm2_5", "µg/m³", 24))
        self.assertEqual((payload["from"], payload["to"]), (hours[0], HOUR))
        self.assertEqual(payload["window_hours"], 3)
        self.assertEqual(payload["count"], 12)
        self.assertIs(payload["series"], series)
        self.assertEqual(payload["scale"]["name"], "eaqi_pm2_5")
        self.assertIn("OpenAQ", payload["source"])

    def test_evaluation_payload(self):
        rows = [{"id": "openaq:2162", "name": "Αγ. Παρασκευή", **sf.evaluation_stats([(1, 2)])}]
        payload = sf.evaluation_payload("pm10", 30, HOUR - timedelta(days=30), HOUR, rows,
                                        sf.evaluation_stats([(1, 2)]), 1, [AGIA_PARASKEVI])
        common = {"variable", "resolution", "days", "from", "to", "min_pairs", "stations", "stations_listed",
                  "stations_with_pairs", "overall", "pairs", "source", "note"}
        self.assertEqual(set(payload), common | {"window_hours"})
        self.assertEqual((payload["days"], payload["pairs"], payload["min_pairs"]), (30, 1, 10))
        self.assertEqual((payload["resolution"], payload["window_hours"]), ("hourly", 3))
        self.assertEqual((payload["from"], payload["to"]), (HOUR - timedelta(days=30), HOUR))
        self.assertEqual((payload["stations_listed"], payload["stations_with_pairs"]), (1, 1))
        self.assertEqual(payload["note"], sf.NOTE)
        self.assertEqual(payload["stations"][0]["bias"], 1.0)
        self.assertEqual(set(payload["stations"][0]), {"id", "name", "n", "mean_obs", "mean_model", "bias",
                                                        "mae", "rmse", "r"})
        self.assertEqual(payload["overall"]["n"], 1)

        rows.append({"id": "openaq:9", "name": "Offshore", **sf.evaluation_stats([])})
        series = [{"date": "2026-11-08", "n": 1, "mean_obs": 1.0, "mean_model": 2.0}]
        daily = sf.evaluation_payload("pm10", 30, "2026-10-10", "2026-11-08", rows,
                                      sf.evaluation_stats([(1, 2)]), 1, [AGIA_PARASKEVI, OFFSHORE],
                                      resolution="daily", series=series)
        self.assertEqual(set(daily), common | {"timezone", "min_hours_per_day", "series"})
        self.assertEqual((daily["resolution"], daily["timezone"], daily["min_hours_per_day"]),
                         ("daily", "Europe/Athens", 18))
        self.assertEqual((daily["from"], daily["to"]), ("2026-10-10", "2026-11-08"))
        self.assertEqual((daily["stations_listed"], daily["stations_with_pairs"]), (2, 1))
        self.assertEqual(daily["series"], series)
        self.assertEqual(daily["note"], sf.DAILY_NOTE)
        empty = sf.evaluation_payload("pm10", 1, "2026-11-08", "2026-11-08", [], sf.evaluation_stats([]),
                                      0, [], resolution="daily")
        self.assertEqual(empty["series"], [])
        self.assertEqual((empty["stations_listed"], empty["stations_with_pairs"]), (0, 0))

    def test_without_empty_rows(self):
        rows = [{"id": "openaq:2162", "name": "Αγ. Παρασκευή", **sf.evaluation_stats([(1, 2)])},
                {"id": "openaq:9", "name": "Offshore", **sf.evaluation_stats([])}]
        payload = sf.evaluation_payload("pm10", 30, HOUR - timedelta(days=30), HOUR, rows,
                                        sf.evaluation_stats([(1, 2)]), 1, [AGIA_PARASKEVI, OFFSHORE])
        trimmed = sf.without_empty_rows(payload)
        self.assertEqual([row["id"] for row in trimmed["stations"]], ["openaq:2162"])
        self.assertEqual((trimmed["stations_listed"], trimmed["stations_with_pairs"]), (2, 1),
                         "the counts still say how many were left out")
        self.assertEqual(len(payload["stations"]), 2, "the cached payload is not changed")
        self.assertEqual({k: v for k, v in trimmed.items() if k != "stations"},
                         {k: v for k, v in payload.items() if k != "stations"})

    def test_nearest_station_payload(self):
        document = obs("openaq:2162", -1, pm10=31.04, pm2_5=float("nan"))
        payload = sf.nearest_station_payload(AGIA_PARASKEVI, 4.2, document)
        self.assertEqual(payload, {"id": "openaq:2162", "name": "Αγ. Παρασκευή",
                                   "network": AGIA_PARASKEVI["network"], "distance_km": 4.2,
                                   "observed_at": HOUR - timedelta(hours=1), "values": {"pm10": 31.0}})
        without = sf.nearest_station_payload(AGIA_PARASKEVI, 4.2, None)
        self.assertIsNone(without["observed_at"])
        self.assertEqual(without["values"], {})


if __name__ == "__main__":
    unittest.main()
