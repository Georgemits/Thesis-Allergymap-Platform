"""Fill the crowdsensing map with a simulated crowd. THESE REPORTS ARE NOT REAL.

The crowdsensing map (`app.services.crowd_map`) draws where participants
reported symptoms, coloured by how strong the reports are and made more
opaque where there are more of them. With the handful of real reports a
project in development has, the map is nearly empty and cannot be judged.
This script writes many simulated reports, each at an exact position, so
that the map can be seen working at every zoom, and it labels them:

* every report carries ``synthetic: true``, which keeps it out of every view
  of real participants (report listing, dashboard, population and city
  correlations: ``app.models.report.PUBLIC_REPORT_FILTER``), and
  ``simulated_crowd: true``, which is what lets the crowdsensing map draw it;
* the map draws them only while its "Simulated reports" switch is on, and
  says how many of the reports on screen are simulated;
* no report is linked to an account, and each says "Simulated report" in its
  notes, so a raw view of the database says it too.

How the crowd is made:

* **Where.** Most reports are placed around about a hundred Greek cities,
  towns and suburbs, in proportion to their population, with a spread that
  grows with the place; the rest are scattered over the whole country. A
  position that falls in the sea is drawn again (the coastline is
  ``frontend/data/greece.geojson``, when the file is there).
* **When.** Over the last ``--days`` days, more of them recent, and more in
  the morning and the evening than at night.
* **How strong.** Greece is covered by a smooth field of "how bad things are"
  with a few stronger areas that build up towards today, and every place is
  a little better or worse off than the field around it, so that the map has
  something to show: areas of many mild reports, areas of few strong ones,
  neighbouring suburbs that differ, and everything between. A report's answer to "Symptoms today?" is the
  field at its place and time plus a personal difference; the disease
  questions and the six symptoms follow from it.

The numbers mean nothing about any real place. They are there to exercise
the map.

Running it again replaces the simulated crowd (the old one is deleted
first); real reports and the demo account's are never touched.

**Filling what is empty (``--fill``).** A crowd stops at the moment it was
made, and the days after it are empty on the map. With ``--fill`` nothing is
deleted and nothing is replaced: the script looks at the last ``--days``
days, finds every stretch of more than `EMPTY_AFTER_HOURS` hours in which
the crowd has no report (the days since it was made, a day that stops early,
a day missing in between), and writes reports into those stretches only, up
to now. A day gets about as many reports as the crowd has on an average day
(or ``--per-day``), spread over its hours like the rest. The places and the
stronger areas are those of the crowd, at the strength they had reached when
it was made, so the map goes on from where it stopped; this holds when
``--seed`` is the one the crowd was made with (the default, unless another
was given). Running ``--fill`` again right away adds nothing.

Usage (from backend/)::

    python scripts/seed_crowd_reports.py                       # 100 000 reports, 30 days
    python scripts/seed_crowd_reports.py --count 300000 --days 60
    python scripts/seed_crowd_reports.py --fill                # add reports where the crowd has none
    python scripts/seed_crowd_reports.py --fill --per-day 5000 --days 60
    python scripts/seed_crowd_reports.py --remove              # delete the simulated crowd

With Docker (from the docker/ directory)::

    docker compose run --rm backend python scripts/seed_crowd_reports.py
    docker compose run --rm backend python scripts/seed_crowd_reports.py --fill
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pymongo import MongoClient
from pymongo.uri_parser import parse_uri

# Make `app` importable when the script is run as a file.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.report import (  # noqa: E402
    LOCATION_FROM_DEVICE,
    SIMULATED_CROWD_FIELD,
    VAS_MAX,
    VAS_SCALE_FIELD,
)
from app.routes.site import frontend_dir  # noqa: E402
from app.utils.geo import nearest_city  # noqa: E402

DEFAULT_COUNT = 100000
DEFAULT_DAYS = 30
DEFAULT_SEED = 12
#: Written into every simulated report, so a raw database view says it too.
NOTE = "Simulated report (simulated crowd)"
#: What selects the simulated crowd in the reports collection.
CROWD_FILTER = {SIMULATED_CROWD_FIELD: True}
#: Share of the reports scattered over the whole country instead of a place.
RURAL_SHARE = 0.15
#: Where the scattered reports are drawn from: west, south, east, north.
GREECE_BOX = (19.6, 34.9, 28.3, 41.7)
#: Tries to find land for one report before it is placed at its place's centre.
LAND_TRIES = 12
#: Reports written per insert.
BATCH = 5000
KM_PER_DEGREE = 111.2
ATHENS_UTC_OFFSET_HOURS = 2
#: With --fill: a stretch without a report of the crowd is empty when it is
#: longer than this. Shorter ones are the crowd's own quiet hours of the night.
EMPTY_AFTER_HOURS = 6
#: With --fill: a day gets up to this share more or fewer reports than asked.
DAY_VARIATION = 0.15

#: Places the crowd lives in: name, latitude, longitude, population in
#: thousands (rounded, only their proportions matter).
PLACES = (
    # Attica, by municipality, so that neighbouring suburbs can be told apart.
    ("Athens", 37.9838, 23.7275, 660), ("Piraeus", 37.9420, 23.6465, 165),
    ("Peristeri", 38.0133, 23.6913, 140), ("Kallithea", 37.9550, 23.7020, 100),
    ("Glyfada", 37.8650, 23.7530, 90), ("Marousi", 38.0500, 23.8080, 72),
    ("Kifisia", 38.0740, 23.8110, 70), ("Chalandri", 38.0210, 23.7990, 74),
    ("Melissia", 38.0530, 23.8330, 23), ("Vrilissia", 38.0340, 23.8300, 31),
    ("Penteli", 38.0480, 23.8650, 8), ("Nea Smyrni", 37.9450, 23.7140, 73),
    ("Ilioupoli", 37.9310, 23.7600, 78), ("Zografou", 37.9770, 23.7700, 71),
    ("Aigaleo", 37.9920, 23.6820, 70), ("Acharnes", 38.0830, 23.7340, 100),
    ("Elefsina", 38.0410, 23.5420, 30), ("Pallini", 38.0050, 23.8830, 22),
    ("Rafina", 38.0180, 24.0060, 13), ("Lavrio", 37.7140, 24.0560, 7),
    ("Megara", 37.9960, 23.3440, 23),
    # Thessaloniki and Central Macedonia.
    ("Thessaloniki", 40.6401, 22.9444, 320), ("Kalamaria", 40.5820, 22.9500, 90),
    ("Evosmos", 40.6700, 22.9100, 75), ("Thermi", 40.5470, 23.0200, 25),
    ("Panorama", 40.5880, 23.0310, 17), ("Katerini", 40.2720, 22.5020, 58),
    ("Veria", 40.5240, 22.2020, 44), ("Giannitsa", 40.7920, 22.4070, 30),
    ("Edessa", 40.8020, 22.0440, 18), ("Kilkis", 40.9940, 22.8740, 22),
    ("Serres", 41.0860, 23.5480, 58), ("Polygyros", 40.3770, 23.4410, 6),
    ("Nea Moudania", 40.2400, 23.2830, 9),
    # Eastern Macedonia and Thrace.
    ("Kavala", 40.9370, 24.4120, 55), ("Drama", 41.1500, 24.1470, 44),
    ("Xanthi", 41.1350, 24.8880, 56), ("Komotini", 41.1220, 25.4060, 54),
    ("Alexandroupoli", 40.8490, 25.8740, 58), ("Orestiada", 41.5030, 26.5290, 18),
    # Western Macedonia and Epirus.
    ("Kozani", 40.3000, 21.7890, 42), ("Ptolemaida", 40.5120, 21.6790, 30),
    ("Kastoria", 40.5190, 21.2680, 14), ("Florina", 40.7820, 21.4090, 17),
    ("Grevena", 40.0850, 21.4270, 13), ("Ioannina", 39.6650, 20.8537, 110),
    ("Arta", 39.1600, 20.9850, 24), ("Preveza", 38.9590, 20.7510, 20),
    ("Igoumenitsa", 39.5030, 20.2680, 10),
    # Thessaly and Central Greece.
    ("Larissa", 39.6390, 22.4191, 145), ("Volos", 39.3666, 22.9426, 140),
    ("Trikala", 39.5550, 21.7680, 62), ("Karditsa", 39.3640, 21.9210, 40),
    ("Lamia", 38.9000, 22.4340, 52), ("Chalkida", 38.4640, 23.6020, 60),
    ("Livadeia", 38.4360, 22.8760, 22), ("Thebes", 38.3250, 23.3190, 22),
    ("Amfissa", 38.5280, 22.3760, 7), ("Karpenisi", 38.9130, 21.7960, 7),
    ("Agrinio", 38.6210, 21.4080, 46), ("Messolonghi", 38.3690, 21.4300, 13),
    # Peloponnese.
    ("Patras", 38.2466, 21.7346, 170), ("Rio", 38.2960, 21.7850, 15),
    ("Aigio", 38.2510, 22.0810, 20), ("Pyrgos", 37.6750, 21.4410, 24),
    ("Kalamata", 37.0390, 22.1140, 58), ("Tripoli", 37.5100, 22.3790, 30),
    ("Sparta", 37.0740, 22.4300, 17), ("Corinth", 37.9400, 22.9320, 38),
    ("Argos", 37.6330, 22.7290, 22), ("Nafplio", 37.5670, 22.8060, 14),
    # Crete.
    ("Heraklion", 35.3387, 25.1442, 175), ("Chania", 35.5138, 24.0180, 110),
    ("Rethymno", 35.3660, 24.4820, 55), ("Agios Nikolaos", 35.1900, 25.7160, 20),
    ("Ierapetra", 35.0120, 25.7400, 23), ("Sitia", 35.2060, 26.1040, 10),
    # Islands.
    ("Rhodes", 36.4341, 28.2176, 50), ("Kos", 36.8930, 27.2880, 20),
    ("Kalymnos", 36.9510, 26.9830, 12), ("Karpathos", 35.5070, 27.2130, 3),
    ("Mytilene", 39.1040, 26.5540, 30), ("Chios", 38.3680, 26.1360, 26),
    ("Samos", 37.7540, 26.9770, 7), ("Myrina", 39.8760, 25.0640, 6),
    ("Corfu", 39.6240, 19.9220, 32), ("Lefkada", 38.8330, 20.7060, 9),
    ("Argostoli", 38.1750, 20.4890, 10), ("Zakynthos", 37.7880, 20.8990, 14),
    ("Ermoupoli", 37.4440, 24.9420, 11), ("Mykonos", 37.4450, 25.3290, 10),
    ("Naxos", 37.1040, 25.3760, 8), ("Parikia", 37.0850, 25.1500, 5),
    ("Fira", 36.4170, 25.4320, 9), ("Skiathos", 39.1620, 23.4900, 5),
)

#: Hour of the day (Athens time) -> relative share of the day's reports.
HOUR_WEIGHTS = (1, 1, 1, 1, 1, 2, 4, 8, 12, 12, 9, 7, 7, 6, 5, 5, 6, 8, 11, 12, 10, 7, 4, 2)


def spread_km(population: float) -> float:
    """How far around a place its reports fall (one standard deviation)."""
    return 0.5 + 0.13 * math.sqrt(population)


# ── Land ─────────────────────────────────────────────────────────────────────
def load_land():
    """Read the coastline the map itself uses.

    Returns:
        A list of ``(west, south, east, north, rings)`` polygons, or None
        when ``frontend/data/greece.geojson`` is not there (then no position
        is refused).
    """
    directory = frontend_dir()
    path = Path(directory) / "data" / "greece.geojson" if directory else None
    if path is None or not path.is_file():
        return None
    document = json.loads(path.read_text(encoding="utf-8"))
    polygons = []
    for feature in document.get("features", []):
        geometry = feature.get("geometry") or {}
        shapes = (geometry.get("coordinates") if geometry.get("type") == "MultiPolygon"
                  else [geometry.get("coordinates")])
        for rings in shapes or []:
            if not rings:
                continue
            xs = [x for x, _ in rings[0]]
            ys = [y for _, y in rings[0]]
            polygons.append((min(xs), min(ys), max(xs), max(ys), rings))
    return polygons or None


def _in_ring(lon: float, lat: float, ring) -> bool:
    inside = False
    previous_x, previous_y = ring[-1][0], ring[-1][1]
    for x, y in ring:
        if (y > lat) != (previous_y > lat):
            if lon < (previous_x - x) * (lat - y) / (previous_y - y) + x:
                inside = not inside
        previous_x, previous_y = x, y
    return inside


def on_land(lat: float, lon: float, land) -> bool:
    """Whether a position is on Greek land (always true without a coastline)."""
    if land is None:
        return True
    for west, south, east, north, rings in land:
        if not (west <= lon <= east and south <= lat <= north):
            continue
        if _in_ring(lon, lat, rings[0]) and not any(_in_ring(lon, lat, hole) for hole in rings[1:]):
            return True
    return False


# ── The field of "how bad things are" ───────────────────────────────────────
def make_field(rng: random.Random, days: int) -> list:
    """Draw the stronger areas of the simulated country.

    Returns:
        A list of ``{"lat", "lon", "radius_km", "peak", "onset_days"}``:
        where an area is, how wide, how much it adds at its centre today, and
        how many days ago it began to build up.
    """
    west, south, east, north = GREECE_BOX
    areas = []
    for _ in range(9):
        areas.append({
            "lat": rng.uniform(south + 0.4, north - 0.4),
            "lon": rng.uniform(west + 0.6, east - 0.6),
            "radius_km": rng.uniform(35.0, 110.0),
            "peak": rng.uniform(2.5, 6.5),
            "onset_days": rng.uniform(2.0, max(3.0, days * 0.8)),
        })
    # Two that are always on the map where most reports are, so that a look
    # at Attica or Thessaloniki shows differences between neighbourhoods.
    areas.append({"lat": 38.06, "lon": 23.84, "radius_km": 6.0, "peak": 4.5, "onset_days": 6.0})
    areas.append({"lat": 40.60, "lon": 22.98, "radius_km": 7.0, "peak": 3.5, "onset_days": 4.0})
    return areas


def field_level(areas, lat: float, lon: float, age_days: float) -> float:
    """The expected answer to "Symptoms today?" at a place, `age_days` ago."""
    level = 2.2
    for area in areas:
        d_lat = (lat - area["lat"]) * KM_PER_DEGREE
        d_lon = (lon - area["lon"]) * KM_PER_DEGREE * math.cos(math.radians(lat))
        distance_sq = d_lat * d_lat + d_lon * d_lon
        # Nothing before the onset, then rising to the full peak today.
        grown = max(0.0, min(1.0, (area["onset_days"] - age_days) / area["onset_days"]))
        level += area["peak"] * grown * math.exp(-distance_sq / (2 * area["radius_km"] ** 2))
    return level


# ── One report ───────────────────────────────────────────────────────────────
def _clamp(value: float) -> int:
    return max(0, min(VAS_MAX, round(value)))


def draw_position(rng: random.Random, land, cumulative: list, total: float) -> tuple:
    """Draw where one report is made.

    Returns:
        ``(lat, lon, place)``: a position on land and the index in `PLACES`
        of the place it was drawn around (None for a scattered report).
    """
    if rng.random() < RURAL_SHARE:
        west, south, east, north = GREECE_BOX
        for _ in range(LAND_TRIES * 4):
            lat, lon = rng.uniform(south, north), rng.uniform(west, east)
            if land is not None and on_land(lat, lon, land):
                return lat, lon, None
        # No coastline to test against, or no luck: fall through to a place.

    pick = rng.random() * total
    low, high = 0, len(cumulative) - 1
    while low < high:
        middle = (low + high) // 2
        if cumulative[middle] < pick:
            low = middle + 1
        else:
            high = middle
    _, place_lat, place_lon, population = PLACES[low]
    sigma = spread_km(population)
    for _ in range(LAND_TRIES):
        lat = place_lat + rng.gauss(0.0, sigma) / KM_PER_DEGREE
        lon = place_lon + rng.gauss(0.0, sigma) / (KM_PER_DEGREE * math.cos(math.radians(place_lat)))
        if on_land(lat, lon, land):
            return lat, lon, low
    return place_lat, place_lon, low


def draw_timestamp(rng: random.Random, now: datetime, days: int) -> datetime:
    """Draw when one report is made: within `days` days, never after `now`."""
    age_days = int(days * rng.random() ** 1.6)           # more of them recent
    local_hour = rng.choices(range(24), weights=HOUR_WEIGHTS)[0]
    local_day = (now + timedelta(hours=ATHENS_UTC_OFFSET_HOURS)).date() - timedelta(days=age_days)
    stamp = (datetime(local_day.year, local_day.month, local_day.day, local_hour,
                      rng.randint(0, 59), rng.randint(0, 59), tzinfo=timezone.utc)
             - timedelta(hours=ATHENS_UTC_OFFSET_HOURS))
    if stamp > now:
        stamp = now - timedelta(minutes=rng.randint(1, 180))
    return stamp


def make_report(rng: random.Random, areas, offsets, land, cumulative, total, draw_when) -> dict:
    """One simulated report, shaped like `app.models.report.build_report` output.

    Args:
        rng: The random generator the report is drawn from.
        areas, offsets: The field (`make_field`) and each place's own difference.
        land, cumulative, total: As for `draw_position`.
        draw_when: Called with `rng` once the position is drawn. Returns
            ``(timestamp, age_days)``: when the report is made, and how many
            days before the crowd's "today" that is, which sets how far the
            stronger areas have built up.
    """
    lat, lon, place = draw_position(rng, land, cumulative, total)
    stamp, age_days = draw_when(rng)

    expected = field_level(areas, lat, lon, age_days) + (offsets[place] if place is not None else 0.0)
    overall = _clamp(rng.gauss(expected, 1.8))
    rhinitis = _clamp(overall + rng.gauss(0.0, 1.4))
    conjunctivitis = _clamp(0.7 * overall + rng.gauss(0.0, 1.7))
    asthmatic = rng.random() < 0.25
    asthma = _clamp(0.65 * overall + rng.gauss(0.0, 1.8)) if asthmatic else _clamp(rng.gauss(0.3, 0.6))

    at_work = rng.random() < (0.72 if stamp.weekday() < 5 else 0.2)
    answers = {"rhinitis": rhinitis, "asthma": asthma, "conjunctivitis": conjunctivitis}
    if at_work:
        answers["work_impact"] = _clamp(0.6 * overall + rng.gauss(0.0, 1.5))

    return {
        "timestamp": stamp,
        "location": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
        "location_source": LOCATION_FROM_DEVICE,
        "city": nearest_city(lat, lon),
        "overall_severity": overall,
        "vas": answers,
        "at_work": at_work,
        "symptoms": {
            "sneezing": _clamp(rhinitis + rng.gauss(0.0, 1.2)),
            "runny_nose": _clamp(rhinitis + rng.gauss(-0.5, 1.5)),
            "itchy_eyes": _clamp(conjunctivitis + rng.gauss(0.0, 1.2)),
            "cough": _clamp(asthma + rng.gauss(0.0, 1.2)),
            "skin_rash": _clamp(rng.gauss(0.4, 0.9)),
            "wheezing": _clamp(asthma + rng.gauss(-0.8, 1.2)),
        },
        VAS_SCALE_FIELD: VAS_MAX,
        "notes": NOTE,
        "synthetic": True,
        SIMULATED_CROWD_FIELD: True,
    }


def simulate_crowd(count: int, days: int, seed: int, now: datetime = None, land="load") -> list:
    """Make the reports of a simulated crowd.

    Args:
        count: How many reports.
        days: Over how many days, counted back from `now`.
        seed: Seed of the random generator: the same seed and `now` give the
            same crowd.
        now: The latest moment a report may carry (default: this moment).
        land: Polygons from `load_land`, None for no coastline test, or
            ``"load"`` to read the map's own coastline.

    Returns:
        The report documents, oldest first.
    """
    rng = random.Random(seed)
    now = now or datetime.now(timezone.utc)
    if land == "load":
        land = load_land()
    areas, offsets = make_country(rng, days)
    cumulative, total = place_weights()

    def draw_when(rng):
        stamp = draw_timestamp(rng, now, days)
        return stamp, (now - stamp).total_seconds() / 86400

    reports = [make_report(rng, areas, offsets, land, cumulative, total, draw_when)
               for _ in range(count)]
    reports.sort(key=lambda report: report["timestamp"])
    return reports


def make_country(rng: random.Random, days: int) -> tuple:
    """Draw what a seed fixes about the simulated country.

    Returns:
        ``(areas, offsets)``: the stronger areas (`make_field`), and for each
        of `PLACES` how much better or worse off it is than the field around
        it, so that neighbouring suburbs differ when the map is zoomed in.
        Where the areas are and how strong does not depend on `days`; only
        when they began to build up does.
    """
    areas = make_field(rng, days)
    offsets = [rng.uniform(-1.2, 1.2) for _ in PLACES]
    return areas, offsets


def place_weights() -> tuple:
    """The running total of the places' populations, for drawing a place by its size."""
    cumulative, total = [], 0.0
    for _, _, _, population in PLACES:
        total += population
        cumulative.append(total)
    return cumulative, total


# ── Filling the stretches without reports ───────────────────────────────────
def _aware(stamp: datetime) -> datetime:
    """A timestamp as the database gives it (UTC, without its zone), with it."""
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _local(stamp: datetime) -> datetime:
    """An instant on the Athens clock the script counts days and hours by."""
    return stamp + timedelta(hours=ATHENS_UTC_OFFSET_HOURS)


def empty_stretches(stamps, since: datetime, now: datetime,
                    longer_than_hours: float = EMPTY_AFTER_HOURS) -> list:
    """Find where the simulated crowd has no reports.

    Args:
        stamps: The timestamps of the crowd's reports, in any order.
        since: Where to start looking.
        now: Where to stop.
        longer_than_hours: A stretch without a report is empty when it is
            longer than this.

    Returns:
        ``[(start, end), ...]``, oldest first: the stretches between `since`
        and `now` in which the crowd has no report.
    """
    inside = sorted(stamp for stamp in map(_aware, stamps) if since < stamp < now)
    marks = [since, *inside, now]
    limit = timedelta(hours=longer_than_hours)
    return [(start, end) for start, end in zip(marks, marks[1:]) if end - start > limit]


def day_pieces(start: datetime, end: datetime) -> list:
    """Cut a stretch of time at the midnights of the Athens clock.

    Returns:
        ``[(start, end), ...]``: the part of the stretch on each day, in order.
    """
    pieces = []
    while start < end:
        midnight = _local(start).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        stop = min(end, midnight - timedelta(hours=ATHENS_UTC_OFFSET_HOURS))
        pieces.append((start, stop))
        start = stop
    return pieces


def hour_slices(start: datetime, end: datetime) -> list:
    """The hours of the day a piece of time covers, each with its weight.

    Returns:
        ``[(start, seconds, weight), ...]``: the part of each clock hour
        inside the piece, and the hour's share of a day's reports
        (`HOUR_WEIGHTS`) times the part of the hour that is covered.
    """
    slices = []
    while start < end:
        local = _local(start)
        next_hour = start + timedelta(hours=1) - timedelta(minutes=local.minute, seconds=local.second,
                                                           microseconds=local.microsecond)
        stop = min(end, next_hour)
        seconds = (stop - start).total_seconds()
        slices.append((start, seconds, HOUR_WEIGHTS[local.hour] * seconds / 3600))
        start = stop
    return slices


def simulate_fill(stretches: list, per_day: float, seed: int, land="load") -> list:
    """Make reports for the stretches in which the crowd has none.

    Args:
        stretches: ``[(start, end), ...]`` from `empty_stretches`.
        per_day: How many reports a whole day gets, give or take
            `DAY_VARIATION`; a part of a day gets its share by the hours it
            covers.
        seed: The seed the crowd was made with: it gives the same places and
            stronger areas. The same seed and stretches give the same reports.
        land: As for `simulate_crowd`.

    Returns:
        The report documents, oldest first.
    """
    if land == "load":
        land = load_land()
    # The country of the crowd already there, with its areas fully built up:
    # every report here is later than the crowd's own "today".
    areas, offsets = make_country(random.Random(seed), DEFAULT_DAYS)
    cumulative, total = place_weights()
    reports = []
    for start, end in stretches:
        # A generator of its own: the next draws of the crowd's generator are
        # the positions of the reports that are already there.
        rng = random.Random(f"{seed}/{start.isoformat()}")
        for piece_start, piece_end in day_pieces(start, end):
            slices = hour_slices(piece_start, piece_end)
            weights = [weight for _, _, weight in slices]
            share_of_day = sum(weights) / sum(HOUR_WEIGHTS)
            wanted = round(per_day * share_of_day * rng.uniform(1 - DAY_VARIATION, 1 + DAY_VARIATION))

            def draw_when(rng):
                slice_start, seconds, _ = rng.choices(slices, weights=weights)[0]
                return slice_start + timedelta(seconds=rng.random() * seconds), 0.0

            reports += [make_report(rng, areas, offsets, land, cumulative, total, draw_when)
                        for _ in range(wanted)]
    reports.sort(key=lambda report: report["timestamp"])
    return reports


def crowd_days(stamps) -> int:
    """On how many days (Athens clock) the crowd has a report."""
    return len({_local(_aware(stamp)).date() for stamp in stamps})


def _insert(db, reports: list) -> None:
    for start in range(0, len(reports), BATCH):
        db.reports.insert_many(reports[start:start + BATCH], ordered=False)


def remove_crowd(db) -> int:
    """Delete the simulated crowd. Returns how many reports were deleted."""
    return db.reports.delete_many(CROWD_FILTER).deleted_count


def fill_crowd(db, days: int = DEFAULT_DAYS, per_day: float = None,
               seed: int = DEFAULT_SEED, now: datetime = None, land="load") -> dict:
    """Add simulated reports where the crowd has none, and delete nothing.

    Args:
        db: A pymongo (or mongomock) database.
        days: How many days back to look, today included (Athens clock).
        per_day: Reports for a whole empty day. Default: what the crowd has
            on an average day, or `DEFAULT_COUNT` over `DEFAULT_DAYS` when
            there is no crowd yet.
        seed: The seed the crowd was made with (see `simulate_fill`).
        now: The latest moment a report may carry (default: this moment).
        land: As for `simulate_crowd`.

    Returns:
        ``{"inserted", "stretches", "per_day", "seed", "crowd"}``:
        `stretches` are the ``(start, end)`` that were filled and `crowd`
        how many simulated reports there are afterwards.
    """
    now = now or datetime.now(timezone.utc)
    first_day = _local(now).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    since = first_day - timedelta(hours=ATHENS_UTC_OFFSET_HOURS)
    stamps = [report["timestamp"] for report in db.reports.find(CROWD_FILTER, {"_id": 0, "timestamp": 1})]
    if per_day is None:
        per_day = len(stamps) / crowd_days(stamps) if stamps else DEFAULT_COUNT / DEFAULT_DAYS
    stretches = empty_stretches(stamps, since, now)
    reports = simulate_fill(stretches, per_day, seed, land)
    _insert(db, reports)
    return {"inserted": len(reports), "stretches": stretches, "per_day": per_day, "seed": seed,
            "crowd": len(stamps) + len(reports)}


def seed_crowd(db, count: int = DEFAULT_COUNT, days: int = DEFAULT_DAYS,
               seed: int = DEFAULT_SEED, now: datetime = None, land="load") -> dict:
    """Replace the simulated crowd in a database.

    Args:
        db: A pymongo (or mongomock) database.
        count, days, seed, now, land: As for `simulate_crowd`.

    Returns:
        ``{"removed", "inserted", "days", "seed"}``.
    """
    reports = simulate_crowd(count, days, seed, now, land)
    removed = remove_crowd(db)
    _insert(db, reports)
    return {"removed": removed, "inserted": len(reports), "days": days, "seed": seed}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--count", type=int,
                        help=f"how many simulated reports in a new crowd (default {DEFAULT_COUNT})")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS,
                        help=f"over how many days back from now; with --fill, how many days back "
                             f"to look for empty ones (default {DEFAULT_DAYS})")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--fill", action="store_true",
                        help="keep the crowd and add reports only where it has none, up to now")
    parser.add_argument("--per-day", type=int,
                        help="with --fill: reports for a whole empty day "
                             "(default: what the crowd has on an average day)")
    parser.add_argument("--remove", action="store_true",
                        help="delete the simulated crowd and write nothing")
    parser.add_argument("--mongo-uri",
                        default=os.getenv("MONGO_URI", "mongodb://localhost:27017/allergymap"))
    args = parser.parse_args()
    if args.fill and args.remove:
        raise SystemExit("--fill and --remove do not go together.")
    if args.fill and args.count is not None:
        raise SystemExit("--count is for a new crowd; with --fill use --per-day.")
    if args.per_day is not None and not args.fill:
        raise SystemExit("--per-day goes with --fill.")
    count = DEFAULT_COUNT if args.count is None else args.count
    if count < 1 or args.days < 1 or (args.per_day is not None and args.per_day < 1):
        raise SystemExit("--count, --days and --per-day must be at least 1.")

    client = MongoClient(args.mongo_uri, serverSelectionTimeoutMS=5000)
    db = client[parse_uri(args.mongo_uri).get("database") or "allergymap"]

    if args.remove:
        print(f"Deleted {remove_crowd(db)} simulated report(s). Real reports were not touched.")
        return

    if load_land() is None:
        print("Note: frontend/data/greece.geojson was not found, so positions are not "
              "checked against the coastline.")

    if args.fill:
        summary = fill_crowd(db, args.days, args.per_day, args.seed)
        if not summary["stretches"]:
            print(f"The simulated crowd has no empty stretch in the last {args.days} days: nothing was added.")
            return
        print("=" * 72)
        print("SIMULATED CROWD FILLED -- these reports are NOT real (labelled on the map)")
        print("=" * 72)
        print(f"Added {summary['inserted']} simulated reports, about {round(summary['per_day'])} a day "
              f"(seed {summary['seed']}), where the crowd had none (Athens time):")
        for start, end in summary["stretches"]:
            print(f"  {_local(start):%d %b %Y %H:%M} to {_local(end):%d %b %Y %H:%M}")
        print(f"Nothing was deleted. The crowd now has {summary['crowd']} simulated reports.")
        print("The newest reports are from now: run this again later to fill the days in between.")
        return

    summary = seed_crowd(db, count, args.days, args.seed)
    print("=" * 72)
    print("SIMULATED CROWD READY -- these reports are NOT real (labelled on the map)")
    print("=" * 72)
    print(f"Wrote {summary['inserted']} simulated reports over the last {summary['days']} days "
          f"(seed {summary['seed']}); {summary['removed']} older simulated report(s) were replaced.")
    print('Open the map, choose "Symptom reports" and switch "Simulated reports" on.')
    print("The newest reports are from now: run this again later to refresh the last-24-hours view.")
    print("To delete them:  python scripts/seed_crowd_reports.py --remove")


if __name__ == "__main__":
    main()
