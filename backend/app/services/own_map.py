"""A participant's own map: where they had their symptoms (myHealth, "My symptoms").

Beside the public map of everyone's reports, the Allergymap papers give each
participant a map of their own, "myAllergymap" (Kalogiros et al., 2018,
section V.A): the places where that participant reported symptoms, drawn
like the public map from the density of the traces and the scale of the
symptoms. This module is that map. It answers the second half of what
"My symptoms" is for: the chart says when the symptoms started, peaked and
dropped (`app.services.symptom_summary`), the map says where they were.

It is built on the public map's cells (`app.services.crowd_map`) and keeps
its two separate numbers per area: the mean of the scores, which the page
turns into the colour, and the number of reports, which it turns into how
solid the colour is. Three things differ:

* **Whose reports.** Only the reports the caller passes, which are one
  participant's own. Nothing here reads anyone else's.
* **The period.** The one of the chart: whole local days
  (`symptom_summary.period_days`), so that chart and map are about the same
  reports.
* **How small an area gets.** The public map stops at cells of about 440 m,
  so that nobody can tell where a report was made. Here the only reader is
  the participant, who knows where they were, so the cells go on halving
  with the zoom down to `OWN_MIN_CELL_DEG`, about 56 m. Finer than that
  would be finer than a phone's position.

An area also says more than a public cell may: on how many days it has
reports, the first and the last of them, the day of its highest score and
on how many of its days the score was at or above the threshold from which
the chart counts a day as a day with symptoms.

A report made by picking a city sits at that city's reference point, not
where the participant was (`location_source: "city"`); each area says how
many of its reports are such.

Like the rest of `app.services`, nothing here touches Flask or MongoDB.
"""

from __future__ import annotations

from datetime import date, datetime

from ..models.report import LOCATION_FROM_CITY, VAS_MAX
from ..utils.geo import nearest_city
from .correlation import as_utc
from .crowd_map import (
    BASE_CELL_DEG,
    COORDINATE_DECIMALS,
    KM_PER_DEGREE_LAT,
    MEASURE_LABELS,
    MEASURES,
    MIN_ZOOM,
    SCORE_DECIMALS,
    cell_of,
    cell_size,
    cell_zoom,
    density_reference,
    point_of,
    scale_definition,
)
from .symptom_summary import DEFAULT_DAYS, EPISODE_THRESHOLD, period_days
from .timeseries import LOCAL_TIMEZONE, local_date

#: The last zoom level the cells follow, and the cell height it gives: about
#: 56 m. The public map stops three levels earlier (`crowd_map.MAX_ZOOM`).
OWN_MAX_ZOOM = 14
OWN_MIN_CELL_DEG = BASE_CELL_DEG / 2 ** (OWN_MAX_ZOOM - MIN_ZOOM)

#: The least number of reports at which an area is drawn solid. Lower than
#: the public map's: one person's places hold few reports each.
OWN_MIN_REFERENCE = 3


def own_cell_size(zoom) -> tuple:
    """Height and width of an area of this map, in degrees, at a zoom."""
    return cell_size(zoom, OWN_MAX_ZOOM, OWN_MIN_CELL_DEG)


def own_point(report: dict, tz=LOCAL_TIMEZONE):
    """Reduce one of the participant's reports to what the map needs of it.

    Args:
        report: A report document (``timestamp``, ``location``,
            ``location_source``, ``overall_severity``, ``vas``).
        tz: The time zone whose days are used.

    Returns:
        `crowd_map.point_of` of the report, with the local ``day`` it was
        made on and ``by_city`` (whether it sits at a city's reference
        point). None for a report without a timestamp or a usable position.
    """
    stamp = report.get("timestamp")
    point = point_of(report)
    if stamp is None or point is None:
        return None
    point["day"] = local_date(as_utc(stamp), tz)
    point["by_city"] = report.get("location_source") == LOCATION_FROM_CITY
    return point


def find_areas(points, zoom, measure: str = "overall", threshold: float = EPISODE_THRESHOLD) -> list:
    """Put the reports that answer a question into the areas of a zoom.

    Args:
        points: `own_point` results.
        zoom: The map's zoom, which decides how large an area is.
        measure: One of `crowd_map.MEASURES`.
        threshold: A day at or above it is a day with symptoms.

    Returns:
        One dict per area with at least one report that answers `measure`,
        the area with the most reports first: ``{"lat", "lon", "n", "mean",
        "max", "max_day", "days", "symptom_days", "first_day", "last_day",
        "city", "by_city"}``. `lat` and `lon` are the area's centre. `days`
        is the number of local days the area has such a report on and
        `symptom_days` how many of them have a mean at or above
        `threshold`; `max_day` is the day of the highest score (the first,
        when several days share it). `city` is the collected city nearest
        to the centre and `by_city` how many of the reports were placed by
        picking a city. Days are ISO strings.
    """
    size = own_cell_size(zoom)
    cells: dict = {}
    for point in points:
        score = point["scores"].get(measure)
        if score is None:
            continue
        cell = cells.setdefault(cell_of(point["lat"], point["lon"], size),
                                {"n": 0, "sum": 0.0, "max": -1.0, "max_day": None, "by_city": 0, "days": {}})
        cell["n"] += 1
        cell["sum"] += score
        if score > cell["max"] or (score == cell["max"] and point["day"] < cell["max_day"]):
            cell["max"], cell["max_day"] = score, point["day"]
        cell["by_city"] += 1 if point["by_city"] else 0
        cell["days"].setdefault(point["day"], []).append(score)

    areas = []
    for (row, column), cell in cells.items():
        lat = round((row + 0.5) * size[0], COORDINATE_DECIMALS)
        lon = round((column + 0.5) * size[1], COORDINATE_DECIMALS)
        day_means = [round(sum(scores) / len(scores), SCORE_DECIMALS) for scores in cell["days"].values()]
        areas.append({
            "lat": lat,
            "lon": lon,
            "n": cell["n"],
            "mean": round(cell["sum"] / cell["n"], SCORE_DECIMALS),
            "max": round(cell["max"], SCORE_DECIMALS),
            "max_day": cell["max_day"].isoformat(),
            "days": len(cell["days"]),
            "symptom_days": sum(1 for mean in day_means if mean >= threshold),
            "first_day": min(cell["days"]).isoformat(),
            "last_day": max(cell["days"]).isoformat(),
            "city": nearest_city(lat, lon),
            "by_city": cell["by_city"],
        })
    areas.sort(key=lambda area: (-area["n"], -area["mean"], area["lat"], area["lon"]))
    return areas


def bounds_of(points):
    """The smallest box that holds every position: ``{"south", "west", "north", "east"}``, or None."""
    if not points:
        return None
    lats = [point["lat"] for point in points]
    lons = [point["lon"] for point in points]
    return {
        "south": round(min(lats), COORDINATE_DECIMALS),
        "west": round(min(lons), COORDINATE_DECIMALS),
        "north": round(max(lats), COORDINATE_DECIMALS),
        "east": round(max(lons), COORDINATE_DECIMALS),
    }


def map_payload(reports, now: datetime, days: int = DEFAULT_DAYS, zoom=MIN_ZOOM,
                measure: str = "overall", tz=LOCAL_TIMEZONE,
                first_day: date = None, last_day: date = None) -> dict:
    """One participant's reports of a period, as the areas of their own map.

    Args:
        reports: The participant's report documents, in any order. Reports
            outside the period are ignored.
        now: The current instant.
        days: Length of the period in local days, today included; used when
            `first_day` and `last_day` are not given.
        zoom: The map's zoom.
        measure: One of `crowd_map.MEASURES`: the question the map is of.
        tz: The time zone whose days are used.
        first_day, last_day: The period as two local days, both included,
            in place of `days`.

    Returns:
        ``{"days", "from", "to", "measure", "measure_label", "measures",
        "cell", "smallest_cell_m", "scale", "scale_max", "threshold",
        "reports", "mean", "max_count", "density_reference", "areas",
        "bounds"}``. `areas` is `find_areas` for the period, zoom and
        question. `reports` counts the reports of the period (``period``),
        those of them with a usable position (``placed``), those on the map,
        which also answer the question (``total``), and how many of the
        ones on the map were placed by picking a city (``by_city``). `mean`
        is the mean score of the reports on the map, None without any.
        `max_count` and `density_reference` are the most reports an area
        has and the number from which an area is drawn solid. `bounds` is
        the box around every placed report of the period, whatever the
        question, for the page to frame; None without any. `cell` describes
        the areas of this zoom as the public map does and `smallest_cell_m`
        how small they get. `scale` is the classes the scores are coloured
        in, the public map's.
    """
    first_day, last_day, days = period_days(now, days, tz, first_day, last_day)
    in_period = 0
    points = []
    for report in reports:
        stamp = report.get("timestamp")
        if stamp is None or not first_day <= local_date(as_utc(stamp), tz) <= last_day:
            continue
        in_period += 1
        point = own_point(report, tz)
        if point is not None:
            points.append(point)

    areas = find_areas(points, zoom, measure)
    size = own_cell_size(zoom)
    counts = [area["n"] for area in areas]
    total = sum(counts)
    on_map = [point["scores"][measure] for point in points if measure in point["scores"]]
    return {
        "days": days,
        "from": first_day.isoformat(),
        "to": last_day.isoformat(),
        "measure": measure,
        "measure_label": MEASURE_LABELS[measure],
        "measures": [{"key": key, "label": MEASURE_LABELS[key]} for key in MEASURES],
        "cell": {
            "zoom": cell_zoom(zoom, OWN_MAX_ZOOM),
            "lat_deg": size[0],
            "lon_deg": round(size[1], 6),
            "approx_m": round(size[0] * KM_PER_DEGREE_LAT * 1000),
        },
        "smallest_cell_m": round(OWN_MIN_CELL_DEG * KM_PER_DEGREE_LAT * 1000),
        "scale": scale_definition(),
        "scale_max": VAS_MAX,
        "threshold": EPISODE_THRESHOLD,
        "reports": {
            "period": in_period,
            "placed": len(points),
            "total": total,
            "by_city": sum(area["by_city"] for area in areas),
        },
        "mean": round(sum(on_map) / len(on_map), SCORE_DECIMALS) if on_map else None,
        "max_count": max(counts, default=0),
        "density_reference": density_reference(counts, OWN_MIN_REFERENCE),
        "areas": areas,
        "bounds": bounds_of(points),
    }
