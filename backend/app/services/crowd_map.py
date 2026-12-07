"""The crowdsensing map: where symptoms were reported, how many, how strong.

Mobile crowdsensing is the subjective half of the platform: participants say
how they feel, from where they are, and the map shows the result. It is built
the way the Allergymap papers describe their allergens map (Kalogiros et al.,
2018, section IV.A; "A Complementary Sensing Platform...", section V.B.1):
"there are two factors that yield the colors of the heatmap. The first one is
the level of the allergen affection scale that each user inserted into the
database. The second one is the dense of location traces located in a
specific area", and "the intensity of the allergic symptoms in a region is
calculated as the average of VAS counts intensity combined with the density of
the users' inputs in a specific spatial region and time interval".

So the reports of a time window are put into small cells, and every cell
carries two separate numbers:

* **intensity**: the mean of the reported scores (0-12), which the page turns
  into the cell's colour;
* **density**: how many reports the cell has, which the page turns into how
  opaque the colour is.

Keeping the two apart is deliberate. One strong report in an empty area and a
hundred mild ones in a city are different facts, and a single blended number
would draw them the same.

Reports are stored at the exact position the device gave. The map never shows
that position: a cell is at least `MIN_CELL_DEG` of latitude across (about
440 m, the papers' "inside a 400-meter radius of the initial user position"),
and what leaves this module is the cell, never a report.

Cells follow the zoom of the map: each level halves the cell, from about
14 km for the whole country down to the 440 m floor, so a cell is roughly
the same size on screen at every zoom.

Like the rest of `app.services`, nothing here touches Flask or MongoDB.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from ..models.report import (
    DISEASE_FIELDS,
    SIMULATED_CROWD_FIELD,
    VAS_MAX,
    WORK_FIELD,
)

#: What the map can be coloured by: the overall answer, or one disease.
MEASURES = ("overall",) + DISEASE_FIELDS
MEASURE_LABELS = {
    "overall": "All symptoms",
    "rhinitis": "Rhinitis",
    "asthma": "Asthma",
    "conjunctivitis": "Conjunctivitis (eyes)",
}

#: The time window, in hours: default, and the longest that can be asked for
#: (the papers' map offers "1 hour to the maximum of 1 year").
DEFAULT_HOURS = 7 * 24
MAX_HOURS = 366 * 24

#: A range of days is counted in this time zone: "Monday to Wednesday" means
#: the participants' Monday, not UTC's.
DAYS_TIMEZONE = "Europe/Athens"
#: The longest range of days that can be asked for.
MAX_RANGE_DAYS = 366

#: Zoom levels the cells follow. Below the first the cells stay as they are;
#: above the last they stay at the privacy floor.
MIN_ZOOM = 6
MAX_ZOOM = 11
#: Cell height in degrees of latitude at `MIN_ZOOM` (about 14 km), halved per
#: zoom level, and never smaller than `MIN_CELL_DEG` (about 440 m).
BASE_CELL_DEG = 0.128
MIN_CELL_DEG = 0.004
#: Cell width in degrees of longitude per degree of height: 1 / cos(38.6°),
#: which makes a cell about square on the ground in the middle of Greece.
LON_FACTOR = 1.28
KM_PER_DEGREE_LAT = 111.2

#: Lower edges of the classes the mean score is coloured in: quarters of the
#: 0-12 scale. No classification is published for this scale, so the classes
#: carry their ranges and no names.
INTENSITY_EDGES = (3, 6, 9)
INTENSITY_SCALE_NAME = "vas_12"

#: The density at which a cell is drawn fully opaque is this percentile of
#: the counts of the cells that have reports, and at least `MIN_REFERENCE`.
REFERENCE_PERCENTILE = 90
MIN_REFERENCE = 5

SCORE_DECIMALS = 1
COORDINATE_DECIMALS = 5


def parse_period(raw_hours, raw_from, raw_to, now: datetime) -> dict:
    """Work out which reports a request is about.

    Two forms. A window of hours back from now (``hours``), or a range of
    whole days (``from`` and ``to``, both included, in `DAYS_TIMEZONE`):
    "from Monday to Wednesday" is every report from Monday 00:00 until
    Wednesday midnight, Athens time. A range wins when both are sent.

    Args:
        raw_hours: The ``hours`` query value, or None.
        raw_from: The ``from`` query value (``YYYY-MM-DD``), or None.
        raw_to: The ``to`` query value, or None; a range with only one of
            the two is that single day.
        now: Current instant (aware, UTC).

    Returns:
        ``{"kind": "hours" | "range", "hours", "from_date", "to_date",
        "since", "until", "key"}``. `since` (included) and `until`
        (excluded; None for "up to now") bound the reports' timestamps;
        `key` identifies the period for a cache.

    Raises:
        ValueError: With a message for the client.
    """
    raw_from = (raw_from or "").strip()
    raw_to = (raw_to or "").strip()
    if raw_from or raw_to:
        try:
            first = date.fromisoformat(raw_from or raw_to)
            last = date.fromisoformat(raw_to or raw_from)
        except ValueError:
            raise ValueError("from and to must be dates, YYYY-MM-DD.")
        zone = ZoneInfo(DAYS_TIMEZONE)
        if last < first:
            raise ValueError("to must not be before from.")
        if first > now.astimezone(zone).date():
            raise ValueError("from must not be after today.")
        if (last - first).days + 1 > MAX_RANGE_DAYS:
            raise ValueError(f"A range may cover at most {MAX_RANGE_DAYS} days.")
        since = datetime.combine(first, time.min, tzinfo=zone).astimezone(timezone.utc)
        until = datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone).astimezone(timezone.utc)
        return {"kind": "range", "hours": None, "from_date": first.isoformat(),
                "to_date": last.isoformat(), "since": since, "until": until,
                "key": ("range", first.isoformat(), last.isoformat())}

    if raw_hours in (None, ""):
        hours = DEFAULT_HOURS
    else:
        try:
            hours = int(raw_hours)
        except (TypeError, ValueError):
            raise ValueError("hours must be a positive whole number.")
        if hours < 1:
            raise ValueError("hours must be a positive whole number.")
        hours = min(hours, MAX_HOURS)
    return {"kind": "hours", "hours": hours, "from_date": None, "to_date": None,
            "since": now - timedelta(hours=hours), "until": None, "key": ("hours", hours)}


def cell_zoom(zoom, max_zoom: int = MAX_ZOOM) -> int:
    """The zoom level whose cells are used for a map zoom.

    Args:
        zoom: The map's zoom, any number.
        max_zoom: The last level the cells follow: this map's by default. A
            participant's own map follows the zoom further
            (`app.services.own_map`).

    Returns:
        A whole level between `MIN_ZOOM` and `max_zoom`.
    """
    try:
        level = math.floor(float(zoom))
    except (TypeError, ValueError):
        level = MIN_ZOOM
    if not math.isfinite(level):
        level = MIN_ZOOM
    return max(MIN_ZOOM, min(max_zoom, level))


def cell_size(zoom, max_zoom: int = MAX_ZOOM, min_cell_deg: float = MIN_CELL_DEG) -> tuple:
    """Height and width of a cell, in degrees, at a zoom.

    Args:
        zoom: The map's zoom.
        max_zoom: The last level the cells follow (see `cell_zoom`).
        min_cell_deg: The smallest height a cell may have: this map's
            privacy floor by default.

    Returns:
        ``(lat_size, lon_size)``.
    """
    lat_size = max(min_cell_deg, BASE_CELL_DEG / 2 ** (cell_zoom(zoom, max_zoom) - MIN_ZOOM))
    return lat_size, lat_size * LON_FACTOR


def cell_of(lat: float, lon: float, size: tuple) -> tuple:
    """The cell a position falls in, as ``(row, column)``."""
    return math.floor(lat / size[0]), math.floor(lon / size[1])


def cell_bounds(cell: tuple, size: tuple) -> dict:
    """The edges of a cell: ``{"south", "west", "north", "east"}``."""
    row, column = cell
    return {
        "south": round(row * size[0], COORDINATE_DECIMALS),
        "west": round(column * size[1], COORDINATE_DECIMALS),
        "north": round((row + 1) * size[0], COORDINATE_DECIMALS),
        "east": round((column + 1) * size[1], COORDINATE_DECIMALS),
    }


def _score(value):
    """A stored score as a number within the scale, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return max(0.0, min(float(VAS_MAX), float(value)))


def point_of(report: dict):
    """Reduce a report to what the map needs of it.

    Args:
        report: A report document (``location``, ``overall_severity``,
            ``vas``, ``at_work``, ``timestamp`` and the simulated-crowd flag).

    Returns:
        ``{"lat", "lon", "simulated", "timestamp", "scores"}``, where
        `scores` maps every measure the report answers, and the work
        question, to its score. None for a report without a usable position.
    """
    coordinates = (report.get("location") or {}).get("coordinates") or []
    if len(coordinates) != 2:
        return None
    try:
        lon, lat = float(coordinates[0]), float(coordinates[1])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        return None

    answers = report.get("vas") or {}
    scores = {"overall": _score(report.get("overall_severity"))}
    for field in DISEASE_FIELDS + (WORK_FIELD,):
        scores[field] = _score(answers.get(field))
    return {
        "lat": lat,
        "lon": lon,
        "simulated": bool(report.get(SIMULATED_CROWD_FIELD)),
        "timestamp": report.get("timestamp"),
        "scores": {key: value for key, value in scores.items() if value is not None},
    }


def aggregate(points, zoom, measure: str = "overall") -> dict:
    """Put the reports that answer a measure into cells.

    Args:
        points: `point_of` results.
        zoom: The map's zoom, which decides the cell size.
        measure: One of `MEASURES`.

    Returns:
        ``{(row, column): {"n", "sum", "max", "simulated"}}`` for every cell
        with at least one report that answers `measure`.
    """
    size = cell_size(zoom)
    cells: dict = {}
    for point in points:
        score = point["scores"].get(measure)
        if score is None:
            continue
        cell = cells.setdefault(cell_of(point["lat"], point["lon"], size),
                                {"n": 0, "sum": 0.0, "max": 0.0, "simulated": 0})
        cell["n"] += 1
        cell["sum"] += score
        cell["max"] = max(cell["max"], score)
        cell["simulated"] += 1 if point["simulated"] else 0
    return cells


def density_reference(counts, minimum: int = MIN_REFERENCE) -> int:
    """The number of reports at which a cell counts as dense.

    The page draws a cell with this many reports, or more, fully opaque, and
    the ones below it more transparent the fewer they have. A percentile of
    the counts is used and not their maximum, so that one very busy cell (a
    city centre) does not turn every other cell faint.

    Args:
        counts: Reports per cell, for the cells that have any.
        minimum: The least the reference may be.

    Returns:
        The reference count, at least `minimum`.
    """
    ordered = sorted(counts)
    if not ordered:
        return minimum
    rank = math.ceil(len(ordered) * REFERENCE_PERCENTILE / 100) - 1
    return max(minimum, ordered[max(0, min(rank, len(ordered) - 1))])


def parse_bbox(text):
    """Read a ``west,south,east,north`` box.

    Args:
        text: The query value, or None.

    Returns:
        ``(west, south, east, north)``, or None when `text` is empty.

    Raises:
        ValueError: When it is not four finite numbers in a sensible order.
    """
    if text is None or text == "":
        return None
    try:
        west, south, east, north = (float(part) for part in str(text).split(","))
    except ValueError:
        raise ValueError("bbox must be west,south,east,north in degrees.")
    if not all(math.isfinite(v) for v in (west, south, east, north)) or west >= east or south >= north:
        raise ValueError("bbox must be west,south,east,north in degrees.")
    return west, south, east, north


def scale_definition() -> dict:
    """The classes the mean score is coloured in, as the page's scales read them."""
    return {"kind": "classes", "name": INTENSITY_SCALE_NAME, "edges": list(INTENSITY_EDGES),
            "levels": None, "min": 0, "max": VAS_MAX}


def map_payload(points, zoom, measure: str = "overall", bbox=None, cells: dict = None) -> dict:
    """The cells of the map for one measure.

    Args:
        points: `point_of` results for the time window (real reports and,
            when the caller included them, the simulated crowd's).
        zoom: The map's zoom.
        measure: One of `MEASURES`.
        bbox: ``(west, south, east, north)`` to keep only the cells that
            touch it, or None for all of them.
        cells: The result of `aggregate` for these points, zoom and measure,
            when the caller already has it; made here otherwise.

    Returns:
        ``{"measure", "cell", "scale", "scale_max", "reports", "cells",
        "max_count", "density_reference"}``. `cells` is a list of
        ``[lat, lon, n, mean, max]`` rows, the position being the cell's
        centre. `reports` counts the reports behind the whole map (not only
        the box): all, real and simulated. `max_count` and
        `density_reference` describe the whole map too, so a cell looks the
        same wherever the map is panned.
    """
    size = cell_size(zoom)
    if cells is None:
        cells = aggregate(points, zoom, measure)
    counts = [cell["n"] for cell in cells.values()]
    simulated = sum(cell["simulated"] for cell in cells.values())

    rows = []
    for (row, column), cell in cells.items():
        south, west = row * size[0], column * size[1]
        if bbox is not None:
            if west > bbox[2] or west + size[1] < bbox[0] or south > bbox[3] or south + size[0] < bbox[1]:
                continue
        rows.append([
            round(south + size[0] / 2, COORDINATE_DECIMALS),
            round(west + size[1] / 2, COORDINATE_DECIMALS),
            cell["n"],
            round(cell["sum"] / cell["n"], SCORE_DECIMALS),
            round(cell["max"], SCORE_DECIMALS),
        ])
    rows.sort(key=lambda item: (item[2], item[3]))   # the densest are drawn last, on top

    total = sum(counts)
    return {
        "measure": measure,
        "measure_label": MEASURE_LABELS[measure],
        "cell": {
            "zoom": cell_zoom(zoom),
            "lat_deg": size[0],
            "lon_deg": round(size[1], 6),
            "approx_m": round(size[0] * KM_PER_DEGREE_LAT * 1000),
        },
        "scale": scale_definition(),
        "scale_max": VAS_MAX,
        "reports": {"total": total, "real": total - simulated, "simulated": simulated},
        "mean": (round(sum(cell["sum"] for cell in cells.values()) / total, SCORE_DECIMALS)
                 if total else None),
        "cells_total": len(cells),
        "max_count": max(counts, default=0),
        "density_reference": density_reference(counts),
        "cells": rows,
    }


def cell_details(points, zoom, lat: float, lon: float) -> dict:
    """Everything known about the cell a position falls in.

    Args:
        points: `point_of` results for the time window.
        zoom: The map's zoom.
        lat: Latitude of the position.
        lon: Longitude of the position.

    Returns:
        ``{"cell", "bounds", "centre", "reports", "measures", "work",
        "last_report_at"}``. `measures` lists, per measure and in the order
        of `MEASURES`, how many reports answered it and their mean and
        highest score; `work` gives the same for the work question. With no report in the cell, the counts are zero
        and the means None.
    """
    size = cell_size(zoom)
    wanted = cell_of(lat, lon, size)
    inside = [point for point in points if cell_of(point["lat"], point["lon"], size) == wanted]

    def stats(key: str) -> dict:
        scores = [point["scores"][key] for point in inside if key in point["scores"]]
        return {
            "n": len(scores),
            "mean": round(sum(scores) / len(scores), SCORE_DECIMALS) if scores else None,
            "max": round(max(scores), SCORE_DECIMALS) if scores else None,
        }

    bounds = cell_bounds(wanted, size)
    simulated = sum(1 for point in inside if point["simulated"])
    stamps = [point["timestamp"] for point in inside if point["timestamp"] is not None]
    return {
        "cell": {
            "zoom": cell_zoom(zoom),
            "lat_deg": size[0],
            "lon_deg": round(size[1], 6),
            "approx_m": round(size[0] * KM_PER_DEGREE_LAT * 1000),
        },
        "bounds": bounds,
        "centre": {
            "lat": round((bounds["south"] + bounds["north"]) / 2, COORDINATE_DECIMALS),
            "lon": round((bounds["west"] + bounds["east"]) / 2, COORDINATE_DECIMALS),
        },
        "reports": {"total": len(inside), "real": len(inside) - simulated, "simulated": simulated},
        "measures": [{"key": measure, "label": MEASURE_LABELS[measure], **stats(measure)}
                     for measure in MEASURES],
        "work": stats(WORK_FIELD),
        "last_report_at": max(stamps) if stamps else None,
        "scale_max": VAS_MAX,
    }
