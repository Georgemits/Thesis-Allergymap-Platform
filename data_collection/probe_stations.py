"""
probe_stations.py -- check the OpenAQ station feed before the collector relies on it.

Standalone diagnostic, no MongoDB: it needs only `OPENAQ_API_KEY` (from the
environment, `data_collection/.env` or `backend/.env`). It prints

1. the Greek monitoring stations OpenAQ lists for PM10/PM2.5 (id, name,
   coordinates, sensors, last value time, grid cell),
2. the `/latest` answer for one station, raw and normalised,
3. a `/hours` sample for that station's first sensor, raw and normalised,
   and whether the `/latest` timestamp lines up with the hours' period
   *end* (what `station_fetcher.LATEST_IS_PERIOD_END` assumes),

and, when a request fails, the HTTP status and the response body verbatim,
which is what tells a rejected query parameter (`datetime_from` /
`datetime_to` against `date_from` / `date_to`) from a bad key.

Usage (George, on the Mac):
    docker compose run --rm -e OPENAQ_API_KEY=... collector python probe_stations.py
    docker compose run --rm -e OPENAQ_API_KEY=... collector python probe_stations.py --station 2162 --hours 12

Exit codes:
    0: every request answered.
    1: the key is missing or a request failed (details printed).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone

import station_fetcher
from grid_fetcher import DEFAULT_GRID_PATH, load_grid


def _fmt_time(value) -> str:
    """A compact UTC time for the tables ("" for None)."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%MZ")
    return str(value)


def _print_error(exc: station_fetcher.OpenAQError) -> None:
    """Print a failed request with its body verbatim."""
    print(f"\nREQUEST FAILED: {exc}", file=sys.stderr)
    if exc.status_code == 422:
        print("  A 422 means OpenAQ rejected a query parameter. If the body below names "
              f"'{station_fetcher.DATETIME_FROM_PARAM}' or '{station_fetcher.DATETIME_TO_PARAM}', "
              "change DATETIME_FROM_PARAM / DATETIME_TO_PARAM in station_fetcher.py "
              "(the documented alternatives are date_from / date_to).", file=sys.stderr)
    elif exc.auth_failed:
        print("  A 401/403 means the key is missing, wrong or revoked: check OPENAQ_API_KEY "
              "(free key from https://explore.openaq.org, account settings).", file=sys.stderr)
    elif exc.rate_limited:
        print("  A 429 means the free tier's limit (60 requests a minute, 2,000 an hour) "
              "was hit; wait a minute and try again.", file=sys.stderr)
    if exc.body:
        print("  Response body:", file=sys.stderr)
        print("  " + exc.body.replace("\n", "\n  "), file=sys.stderr)


def _pick_station(stations: list, wanted: int | None) -> dict | None:
    """The station with OpenAQ id `wanted`, or the first one."""
    if wanted is None:
        return stations[0] if stations else None
    for station in stations:
        if station["provider_id"] == wanted:
            return station
    return None


def probe(api_key: str, station_id: int | None, hours: int, grid) -> int:
    """Run the three checks; returns the exit code."""
    provider = station_fetcher.OpenAQProvider(api_key, grid=grid)
    now = datetime.now(timezone.utc)

    # 1. Stations
    print(f"GET {provider.base_url}/locations?iso=GR&parameters_id=1,2&monitor=true ...")
    try:
        stations = provider.list_stations()
    except station_fetcher.OpenAQError as exc:
        _print_error(exc)
        return 1
    print(f"\n{len(stations)} station(s) with PM10/PM2.5 in Greece:\n")
    header = f"{'id':>7}  {'name':<34} {'lat':>8} {'lon':>8}  {'sensors':<28} {'last value':<17} cell"
    print(header)
    print("-" * len(header))
    for station in stations:
        sensors = ", ".join(f"{item['variable']}:{item['sensor_id']}" for item in station["sensors"])
        cell = station["grid"]["cell_index"] if station.get("grid") else "-"
        print(f"{station['provider_id']:>7}  {station['name'][:34]:<34} {station['lat']:>8.4f} "
              f"{station['lon']:>8.4f}  {sensors:<28} {_fmt_time(station['last_seen']):<17} {cell}")
    inside = sum(1 for station in stations if station.get("grid"))
    print(f"\n{inside} of {len(stations)} station(s) fall inside the grid"
          + (f" ({grid['grid_id']})" if grid else " (no grid file loaded)"))
    if not stations:
        print("No stations: nothing more to probe.")
        return 0

    station = _pick_station(stations, station_id)
    if station is None:
        print(f"\nStation {station_id} is not in the list above.", file=sys.stderr)
        return 1

    # 2. Latest
    print(f"\nGET /locations/{station['provider_id']}/latest  ({station['name']})")
    try:
        body = provider.get(f"/locations/{station['provider_id']}/latest")
    except station_fetcher.OpenAQError as exc:
        _print_error(exc)
        return 1
    raw_latest = body.get("results") or []
    print("raw results:")
    print(json.dumps(raw_latest, indent=2, ensure_ascii=False)[:3000])
    latest = list(station_fetcher.normalise_latest(raw_latest, station))
    print("normalised (hour the value describes, variable, value):")
    for hour, variable, value in latest:
        print(f"  {_fmt_time(hour)}  {variable:<6} {value:8.2f}")
    if not latest:
        print("  (nothing valid)")

    # 3. Hours
    sensor = station["sensors"][0]
    start = station_fetcher.floor_hour(now) - timedelta(hours=hours)
    params = {station_fetcher.DATETIME_FROM_PARAM: station_fetcher.iso_utc(start),
              station_fetcher.DATETIME_TO_PARAM: station_fetcher.iso_utc(now), "limit": 100, "page": 1}
    print(f"\nGET /sensors/{sensor['sensor_id']}/hours  ({sensor['variable']}, last {hours} h)")
    print("params:", json.dumps(params))
    try:
        body = provider.get(f"/sensors/{sensor['sensor_id']}/hours", params)
    except station_fetcher.OpenAQError as exc:
        _print_error(exc)
        return 1
    raw_hours = body.get("results") or []
    print(f"raw results ({len(raw_hours)}; first two shown):")
    print(json.dumps(raw_hours[:2], indent=2, ensure_ascii=False))
    rows = list(station_fetcher.normalise_hours(raw_hours, sensor["variable"]))
    print("normalised (hour start, variable, value):")
    for hour, variable, value in rows:
        print(f"  {_fmt_time(hour)}  {variable:<6} {value:8.2f}")
    if not rows:
        print("  (nothing valid)")

    # The convention check: does /latest label the hour by its end?
    latest_for_sensor = [item for item in raw_latest if item.get("sensorsId") == sensor["sensor_id"]]
    if latest_for_sensor and raw_hours:
        label = station_fetcher.parse_time(latest_for_sensor[0]["datetime"]["utc"])
        ends = {station_fetcher.parse_time(item["period"]["datetimeTo"]["utc"]) for item in raw_hours
                if (item.get("period") or {}).get("datetimeTo")}
        starts = {station_fetcher.parse_time(item["period"]["datetimeFrom"]["utc"]) for item in raw_hours
                  if (item.get("period") or {}).get("datetimeFrom")}
        print(f"\n/latest datetime for sensor {sensor['sensor_id']}: {_fmt_time(label)}")
        if label in ends:
            print("  = a period END of /hours: LATEST_IS_PERIOD_END = True is right.")
        elif label in starts:
            print("  = a period START of /hours: set LATEST_IS_PERIOD_END = False in station_fetcher.py.")
        else:
            print("  matches neither end of the hours fetched (the latest value may be older than "
                  f"{hours} h); rerun with a larger --hours to check the convention.")

    print(f"\n{provider.requests_made} request(s) made. All answered.")
    return 0


def main() -> None:
    """Entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--station", type=int, metavar="OPENAQ_ID",
                        help="OpenAQ location id to sample (default: the first listed)")
    parser.add_argument("--hours", type=int, default=6, metavar="N",
                        help="Hours of history to sample from /hours (default: 6)")
    parser.add_argument("--debug", action="store_true",
                        help="Log every request's rate-limit headers")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(levelname)-7s %(name)s | %(message)s", stream=sys.stderr)

    api_key = station_fetcher.load_api_key()
    if not api_key:
        print(f"Error: {station_fetcher.API_KEY_VAR} is not set. Get a free key at "
              "https://explore.openaq.org (account settings) and put it in docker/.env, "
              "or pass it with: docker compose run --rm -e OPENAQ_API_KEY=... collector "
              "python probe_stations.py", file=sys.stderr)
        sys.exit(1)

    grid = None
    if DEFAULT_GRID_PATH.exists():
        grid = load_grid(DEFAULT_GRID_PATH)
    else:
        print(f"(no grid file at {DEFAULT_GRID_PATH}; cells will not be shown)", file=sys.stderr)

    try:
        sys.exit(probe(api_key, args.station, max(1, args.hours), grid))
    except KeyboardInterrupt:
        sys.exit(1)


if __name__ == "__main__":
    main()
