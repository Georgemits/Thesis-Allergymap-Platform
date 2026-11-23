# data_collection

Fetches environmental data (weather, pollen, air quality) for the AllergyMap
platform and imports it into MongoDB: one document per city and hour
(`env_snapshots`); for the Greece-wide heatmap, one frame per variable and
hour over a 0.1-degree grid of the whole country (`env_grid_hourly`,
`env_grid_daily`; see *Greece-wide grid* below); and the measured PM10/PM2.5
of the national monitoring stations, one document per station and hour
(`env_stations`, `env_station_obs`; see *Station observations* below).

## Files

| File                        | Purpose                                                              |
|------------------------------|-----------------------------------------------------------------------|
| `open_meteo_fetcher.py`      | Weather + air quality (pollen grains/m3, dust, PM10/PM2.5, AQI) from Open-Meteo. No API key required. Forecast, past-days, and historical (archive) modes. |
| `google_pollen_fetcher.py`   | Daily pollen **Universal Pollen Index (UPI, 0-5)** from the Google Maps Platform Pollen API. Forecast only, capped at 5 days. Requires `GOOGLE_POLLEN_API_KEY`. |
| `pollen_source.py`           | Source-agnostic abstraction: normalizes both providers into the `env_snapshots` pollen schema, with Google as primary and automatic Open-Meteo fallback. |
| `mongo_importer.py`          | Imports combined Open-Meteo CSVs into MongoDB, attaching pollen fields via `pollen_source.py` (`--pollen-source google\|open_meteo`, default `google`). |
| `scheduler.py`               | **Scheduled collector.** Runs the fetch -> normalise -> upsert pipeline on a daily schedule (`collector_config.json`): the city passes, the grid pass, the weather grid pass, the stations gap fill, plus the hourly stations pass. A grid pass whose time went by (the machine was off or asleep) is caught up when the collector starts or wakes. Also does one-off backfills (`--backfill N`, `--grid-backfill START END`, `--stations-backfill START END`) and single cron-style runs (`--once`, `--grid-only`, `--weather-grid-only`, `--stations-only`). |
| `grid_fetcher.py`            | Open-Meteo fetcher for the Greece-wide grid: for every cell of `greece_grid.json`, the allergen and particle variables (six pollen species, dust, PM10, PM2.5) from the air-quality API, or air temperature and relative humidity from the weather forecast API; 100 coordinates per request, paced for the free tier, a batch that failed asked once more at the end. No API key required. |
| `grid_store.py`              | Writes the grid as frames in MongoDB (`env_grids`, `env_grid_hourly`, `env_grid_daily`): compressed float32 arrays, NaN-preserving merges, Europe/Athens daily aggregates, retention. |
| `greece_grid.json`           | The grid itself (committed, generated): 2,955 cells of 0.1 degrees covering Greek land and a one-cell coastal ring. Never edited by hand. |
| `make_grid.py`               | Generates `greece_grid.json` and `frontend/data/greece.geojson` from Natural Earth (public domain). Development-time tool; needs shapely (`requirements-dev.txt`). |
| `make_regions.py`            | Generates the prefecture layer of the map from Eurostat/GISCO boundaries and the grid: four GeoJSON files in `frontend/data/` (polygons, borders, outline, land) and `backend/app/data/greece_regions.json` (which cells make up each prefecture). Development-time tool; needs shapely. |
| `station_fetcher.py`         | Measured PM10/PM2.5 at the Greek monitoring stations: the `StationProvider` interface, the OpenAQ v3 provider (station list, latest values, hourly history, paced for the free tier) and the `NoaProvider` stub. Requires `OPENAQ_API_KEY`. |
| `station_store.py`           | Writes stations and their hourly observations to MongoDB (`env_stations`, `env_station_obs`): one document per station and hour, `$set` per variable, retention. |
| `probe_stations.py`          | Standalone check of the OpenAQ feed before relying on it: lists the stations, shows one `/latest` and one `/hours` answer raw and normalised, prints error bodies verbatim. No MongoDB. |
| `redaction.py`               | Removes secrets (Google API keys, `key=` query values, MongoDB passwords) from any text before it is logged or stored. |
| `redact_fallback_reasons.py` | One-off maintenance script: removes the Google API key from `pollen_source_fallback_reason` values stored before October 2026. Idempotent, has `--dry-run`. |
| `collector_config.json`      | Schedule, city scope, retention, per-pass pollen source, grid and stations settings for `scheduler.py`. Contains no secrets and is committed so the stack is clone-and-run. |
| `requirements.txt`           | The libraries this code imports (numpy is used directly by the grid modules), at exact versions. |
| `requirements-dev.txt`       | Test and tooling dependencies: pytest, mongomock, shapely. |
| `tests/`                     | Unit tests for the fetchers, the normalizer, the write rules, the redaction, the clean-up script, the grid modules, the prefecture builder and the station modules (HTTP calls and MongoDB mocked, no network/API key needed). |
| `output/`                    | Generated CSV/JSON files (gitignored, regeneratable). |

## Hybrid pollen source (Google primary, Open-Meteo fallback)

AllergyMap v2 uses **Google's Pollen API as the primary pollen source** and
**Open-Meteo as fallback + historical/archive**. The selection is automatic and
happens per date, not per run:

1. `mongo_importer.py` (default `--pollen-source google`) groups the rows being
   imported by city and makes one Google Pollen API call per city.
2. Any row whose date falls inside Google's forecast window (today .. today+4)
   gets Google's daily UPI attached (`pollen_source: "google"`).
3. Any row outside that window — or every row for a city whose Google call
   fails (missing key, HTTP error, quota) — falls back automatically to
   Open-Meteo-only fields (`pollen_source: "open_meteo"`,
   `pollen_source_fallback_reason` explains why).
4. `--pollen-source open_meteo` skips Google entirely (explicit opt-out, or
   for `--mode past`/`--mode historical` batches where every date is
   guaranteed out of Google's window anyway).

`pollen_source` describes the stored document, not the pass that wrote last:
it is `"google"` exactly when the document holds a Google index
(`pollen_upi`). A pass that brings no index (the reanalysis, a backfill, a
Google call that failed) labels a new document `"open_meteo"` but never
relabels one that already holds an index. See *Why partial sources can be
layered safely* below.

### Scale mapping — grains/m3 vs UPI (kept side by side, not converted)

| | Open-Meteo `pollen` | Google `pollen_upi` |
|---|---|---|
| Unit | grains/m3 (continuous concentration) | Universal Pollen Index, 0-5 (discrete daily category) |
| Cadence | hourly | daily |
| Source model | CAMS European pollen forecast | Google's own undisclosed model |
| Coverage | forecast (7d) + past (92d) + full archive (1940-present, weather only) | forecast only, 5 days |

Google publishes no official formula mapping UPI buckets to grains/m3, and the
two are on different cadences and (likely) different underlying models.
Converting one into the other would fabricate precision that doesn't exist, so
every `env_snapshots` document stores **both** values instead — itself a
thesis-relevant comparison point. See `pollen_source.py`'s module docstring
for the exact field shapes.

### African / Saharan dust

`dust` (μg/m3) is sourced exclusively from Open-Meteo's air-quality endpoint,
which is itself powered by the **CAMS (Copernicus Atmosphere Monitoring
Service) global atmospheric composition model** — Open-Meteo re-serves CAMS
output rather than running its own dust model. Google's Pollen API does not
cover dust.

> **TODO (future work):** an optional *direct* CAMS/Copernicus Atmosphere Data
> Store (ADS) integration, bypassing Open-Meteo, would give access to CAMS's
> full spatial/temporal resolution and additional species (e.g. desert dust
> optical depth) at the cost of requiring a free Copernicus ADS API key and
> handling NetCDF/GRIB output directly instead of Open-Meteo's simplified
> hourly JSON. Not needed for v2 — Open-Meteo's CAMS passthrough is sufficient.

## Environment variables

`GOOGLE_POLLEN_API_KEY` is read from (in order, first match wins):

1. The process environment (e.g. set by Docker Compose).
2. `data_collection/.env` (optional — copy `.env.example`).
3. `backend/.env` (fallback — the key usually only needs to live here).

`MONGO_URI` follows the same fallback chain (`mongo_importer.get_mongo_uri()`),
and so does `OPENAQ_API_KEY` (`station_fetcher.load_api_key()`; optional, see
*Station observations*). Never hard-code any of them; the `.env` files are
gitignored.

The key is sent to Google in the `X-Goog-Api-Key` request header, never as
`?key=` in the URL, so it cannot appear in an error message, a log line or a
stored `pollen_source_fallback_reason`. Every error text that is printed or
stored also passes through `redaction.redact_secrets()`, and a MongoDB URI is
printed only with its password masked (`redaction.mask_mongo_uri()`).

## When Google answers with an error

A failed call is stored as, for example,
`Google Pollen API error: HTTP 403 PERMISSION_DENIED SERVICE_DISABLED: ...`.
The third word is Google's reason, and it names the setting to fix in the
Google Cloud Console (project that owns the key):

| Reason | What to do |
|---|---|
| `SERVICE_DISABLED` | APIs & Services -> Library -> **Pollen API** -> Enable. |
| `BILLING_DISABLED` | Link a billing account to the project (Maps Platform APIs require one). |
| `API_KEY_SERVICE_BLOCKED` | Credentials -> the key -> API restrictions: add **Pollen API**. |
| `API_KEY_HTTP_REFERRER_BLOCKED` | The key is limited to websites; the collector is a server. Use *None* or *IP addresses* under Application restrictions. |
| `API_KEY_INVALID` (HTTP 400) | The key in `docker/.env` is wrong or was deleted. |

Quick check of the key, one city, nothing written to MongoDB:

```bash
cd docker
docker compose build collector
docker compose run --rm collector python google_pollen_fetcher.py --city Patras --days 1
```

## Removing a leaked key from stored data

Before October 2026 a failed Google call stored the full request URL, key
included, in `pollen_source_fallback_reason`. Rebuild the image, then run the
clean-up once per database (it only rewrites that field and is safe to re-run):

```bash
cd docker
docker compose build collector
docker compose run --rm collector python redact_fallback_reasons.py --dry-run
docker compose run --rm collector python redact_fallback_reasons.py

# The same for MongoDB Atlas, if the collector has also written there
docker compose run --rm -e MONGO_URI="<atlas connection string>" collector python redact_fallback_reasons.py
```

Exports made before the clean-up (e.g. `env_snapshots.json`) still contain the
key and must be re-exported or deleted. Treat the old key as compromised:
create a new one, restrict it to the Pollen API, put it in `docker/.env`, and
delete the old key in the Cloud Console.

## Usage

```bash
pip install -r requirements.txt

# Weather + air quality + Open-Meteo pollen, all Greek cities
python open_meteo_fetcher.py --mode forecast

# Google Pollen UPI forecast (5-day cap), all Greek cities
python google_pollen_fetcher.py

# Import Open-Meteo CSVs into MongoDB, Google pollen primary (default)
python mongo_importer.py

# Import using only Open-Meteo pollen (e.g. for a historical backfill)
python mongo_importer.py --pollen-source open_meteo

# Or fetch + push in one step (uses --pollen-source google by default)
python open_meteo_fetcher.py --mode forecast --push-to-mongo
```

Run all data_collection scripts from this directory (they resolve `output/`
and `.env` relative to `Path(__file__)`, and import each other with flat,
un-packaged imports).

## Testing

```bash
python -m unittest discover -s tests -v
```

All HTTP calls are mocked (`unittest.mock`) — no network access or API key
is required to run the tests. The tests that apply the write rules to a
database use mongomock, an in-memory stand-in for MongoDB, and the grid
generator's tests use shapely; both come from `requirements-dev.txt`
(`pip install -r requirements-dev.txt`). Without them those tests are skipped
and the rest still run. Inside the `collector` image, which holds `data_collection/`
only and none of the two, about 130 tests are skipped: those, and the check
that the committed region files of the backend and the frontend agree with
the grid, which needs a checkout of the whole repository.

## The two past windows are not the same length

`--mode past --days 92` sends `past_days=92` to both endpoints, but they honour
it differently:

| Endpoint | Actual past coverage | Fields |
|---|---|---|
| air-quality | the full **92 days** | pollen, dust, PM10, PM2.5, AQI |
| forecast (weather) | roughly **70 days** | temperature, humidity, wind, pressure, precipitation, cloud, UV |

Because the two frames are merged on the hour, the earlier rows still exist —
they simply carry `null` weather. Measured on 2026-08-26, a 92-day backfill
produced pollen and dust from 25 May but temperature and humidity only from
18 June: 23 days of the olive season with no temperature, which is one half of
the allergen-versus-weather correlation.

The archive API (weather back to 1940) closes the gap:

```bash
python scheduler.py --backfill 92                          # everything, 92 days
python scheduler.py --fill-weather 2026-05-26 2026-06-19   # weather for the gap
```

### Why partial sources can be layered safely

Two rules in `mongo_importer` make this work:

1. **Dotted paths.** Updates write `weather.temperature_2m`, never a whole
   `weather` sub-document, so one group cannot replace another.
2. **Nulls are written only on insert.** Real values go in `$set`, nulls in
   `$setOnInsert`. A brand-new hour still gets the full field shape, but no
   pass can ever blank a value another pass supplied.

3. **The source label follows the index.** A row that brings a Google index
   sets `pollen_source: "google"` and removes any earlier
   `pollen_source_fallback_reason`. A row that brings none writes its label
   on insert only; when Google was asked and gave nothing, the reason is also
   recorded on a stored document, but only if that document holds no index
   (a second, conditional update).

Rule 1 alone is not enough, and finding that out cost 6000 hours of olive
pollen on 2026-08-26: `pollen_source.normalize_open_meteo` returns all six
plant keys explicitly set to None when the frame has no pollen columns, so a
weather-only import carries a full sub-document *of nulls* and dotted paths
wrote them faithfully. Rule 2 closes it.

Rule 3 was missing until 2026-10-06. The label is never null, so rule 2 did
not cover it, and every cycle runs the Open-Meteo-only reanalysis pass right
after the forecast pass. The reanalysis request (`past_days=3`) also returns
the coming days, so its `"open_meteo"` replaced the `"google"` label on every
document the forecast pass had just written. The index itself was never lost:
the check that found it counted 1458 documents with a `pollen_upi` and none
labelled `"google"`, and the map said "Pollen index: not available" for cities
whose index it was showing.

A useful consequence is that the passes are **order-independent** -- re-running
`--backfill 92` after a weather fill no longer re-nulls the weather it filled.

`uv_index` is absent from the archive, so it stays null over the filled range.

Pick the range from the data rather than from the calendar — query the first
non-null `weather.temperature_2m` and fill from the window start up to it.

## Correcting the source label written before 6 October 2026

A database the collector wrote to between 4 and 6 October 2026 (after the
Google key was fixed, before rule 3 above) holds documents with a Google index
labelled `"open_meteo"`. Rebuild the collector first, so the next cycle does
not undo the correction, then run it once per database. It changes only the
two label fields and is safe to repeat:

```bash
cd docker
docker compose up -d --build collector
docker compose exec mongo mongosh allergymap --quiet --eval '
  printjson(db.env_snapshots.updateMany(
    { pollen_upi: { $ne: null }, pollen_source: { $ne: "google" } },
    { $set: { pollen_source: "google" }, $unset: { pollen_source_fallback_reason: "" } }
  ))'
```

Afterwards the two counts agree:

```bash
docker compose exec mongo mongosh allergymap --quiet --eval '
  print(db.env_snapshots.countDocuments({ pollen_source: "google" }),
        db.env_snapshots.countDocuments({ pollen_upi: { $ne: null } }))'
```

## Timestamps: everything is UTC

Open-Meteo is queried with `timezone=auto`, so it answers in **local** time
(`2026-08-03T00:00` meaning 00:00 Europe/Athens) and reports the offset
separately in `utc_offset_seconds`. Taking those strings at face value and
labelling them UTC shifts every record by two hours in winter and three in
summer -- enough to misalign environmental data against user symptom reports
and to corrupt any hour-of-day analysis, without ever raising an error.

The pipeline therefore normalises on the way in:

| Column / field | Meaning |
|---|---|
| `datetime` (CSV) / `timestamp` (Mongo) | naive **UTC** -- the canonical key used for merges, upserts, and every query |
| `datetime_local` (CSV only) | the original local time, kept for human inspection and for matching sources that publish per-local-day values, such as Google's daily UPI |

The API mirrors the same rule: `backend/app/utils/serialization.py` renders
every datetime with an explicit `+00:00` offset, because a browser parses an
offset-less date-time string as local time.

> Found on 2026-08-26, after the first 92-day backfill had already been
> imported with shifted timestamps. If a database predates the fix, clear
> `env_snapshots` and re-run the backfill -- the upsert key is
> `(city, timestamp)`, so corrected rows would otherwise land beside the old
> ones instead of replacing them.

## Scheduled collection (`scheduler.py`)

`scheduler.py` turns the pipeline from a manual command into a continuously
running service, so the platform accumulates an unbroken observational record.

### What one cycle does

Each cycle runs up to five passes, all idempotent (the city passes upsert on
`(city, timestamp)`, the grid passes on `(variable, timestamp)`, the stations
passes on `(station, timestamp)`):

1. **Forecast pass** — Open-Meteo forecast window with Google's daily UPI
   attached. Google's Pollen API is forecast-only and has **no historical
   endpoint**, so a UPI value not captured on the day is lost permanently.
   This is the pass that must not be missed.
2. **Reanalysis pass** — re-fetches the last `reanalysis_pass.days` days from
   Open-Meteo. Hours first stored as *forecasts* are progressively overwritten
   by Open-Meteo's *analysed* values for the same hours, so the collection
   converges towards observed conditions with no manual correction step. This
   is why the two passes use different pollen sources by default.
3. **Grid pass** — the allergen and particle variables for every cell of the
   Greece-wide grid, two past days and five forecast days, stored as hourly
   and daily frames. See *Greece-wide grid* below. It runs after the city
   passes, so a failure in it never costs the city data; by default only in
   the 18:00 cycle (`grid_pass.run_at`), because the CAMS forecast is issued
   once a day and the morning cycle would only repeat the previous run.
   `--once` always runs it, `--no-grid` never does. If 18:00 went by without
   it, it is caught up (see *A pass that was missed* below).
4. **Weather grid pass** — air temperature and relative humidity for the
   same cells, from Open-Meteo's weather forecast API, stored as frames
   beside the grid pass's (the map's *Humidity and temperature* category).
   It costs as many calls as the grid pass, so by default it runs in the
   other cycle of the day, 06:00 (`weather_grid_pass.run_at`). `--once`
   always runs it, `--no-weather-grid` never does. It is caught up like the
   grid pass, which on a laptop that sleeps at 06:00 is how it runs at all.
   See *The weather layer* below.
5. **Stations gap fill** — the last `stations_pass.gap_fill_hours` (48) of
   measured PM10/PM2.5 for every monitoring station, from OpenAQ's hourly
   endpoint, so hours the hourly pass missed and values the provider has
   since revised are filled in. See *Station observations* below. Runs
   last, by default only in the 18:00 cycle (`stations_pass.gap_fill_run_at`);
   `--once` always runs it, `--no-stations` never does. Skipped with one log
   line when `OPENAQ_API_KEY` is not set.

Independently of the cycles, the **stations pass** runs every hour at minute
`stations_pass.every_hour_at_minute` (:20) and stores the latest measured
value of every station, so the map shows measurements next to the model
field within the hour. The loop wakes for whichever comes first, a cycle
time or the next hourly mark (`next_event`); when both fall on the same
minute the cycle runs first.

**A pass that was missed.** The loop only wakes for its next event, so on a
machine that is suspended (a laptop with its lid closed) or with the
collector stopped, a cycle time simply goes by. For the two grid passes,
which are what keeps the map current, two rules make up for that and keep
each of them to one run a day:

- **Catching up.** When the collector starts, and when the loop wakes and
  finds that a cycle time went by while it slept, each grid pass is asked
  whether its own latest scheduled time (the grid pass's 18:00, the weather
  pass's 06:00) has gone by without it. If so it runs at once; if not it is
  left alone, so restarting the collector costs no calls. After a sleep the
  whole cycle is run in place of the missed one, the city passes included.
  A new database therefore gets its first frames a few minutes after the
  collector starts, not at the next 18:00.
- **Not twice a day.** A scheduled cycle leaves a grid pass out when it ran
  less than `min_interval_hours` (16) ago: a pass caught up at 10:00 is not
  repeated at 18:00, and the next day it is back at 18:00.

"When the pass last ran" is read from what it stored: the time the frames
for the coming hours were fetched (`grid_store.latest_forecast_fetch`). A
history backfill only writes past hours and does not count; a pass run by
hand or by another process does. A pass started by hand (`--grid-only`,
`--weather-grid-only`, `--once`) always runs. The hourly stations pass is not
caught up: the gap fill of the next cycle covers the hours it missed.

Intermediate CSV/JSON artefacts older than `retention_days` are pruned at the
end of every cycle. MongoDB is the system of record; those files are
regenerable.

### Configuration

`collector_config.json` (committed, no secrets). Any key may be omitted — the
built-in defaults in `scheduler.DEFAULT_CONFIG` fill the gaps.

| Key | Meaning |
|-----|---------|
| `timezone` | IANA name used to interpret `run_at` (default `Europe/Athens`). |
| `run_at` | Daily run times as `HH:MM` strings. |
| `cities` | List of city names, or `null` for every city in `GREEK_LOCATIONS`. |
| `output_dir` | Where intermediate artefacts are written (relative to this directory). |
| `retention_days` | Age limit for those artefacts; `0` disables pruning. |
| `forecast_pass` | `{enabled, pollen_source}` — defaults to `google`. |
| `reanalysis_pass` | `{enabled, days, pollen_source}` — defaults to 3 days of `open_meteo`. |
| `backfill` | `{days, pollen_source}` — defaults used by `--backfill`. |
| `grid_pass` | The Greece-wide grid pass; every key is explained under *Greece-wide grid*. |
| `weather_grid_pass` | The same pass for temperature and humidity: the keys of `grid_pass` (without `backfill_chunk_days`) plus `api`; see *The weather layer*. |
| `stations_pass` | The measuring stations (hourly pass and gap fill); every key is explained under *Station observations*. |

`MONGO_URI`, `GOOGLE_POLLEN_API_KEY` and `OPENAQ_API_KEY` are **never** read
from this file; they come from the environment or `.env` (see above).

### Usage

```bash
# One-off historical load — the widest retroactive window Open-Meteo serves
# for pollen and dust is 92 days. Run this once, first.
python scheduler.py --backfill 92

# Run forever on the configured schedule (this is what the Docker service does)
python scheduler.py

# A single cycle, then exit — for cron, launchd, or CI
python scheduler.py --once

# Fetch and report without touching MongoDB
python scheduler.py --once --dry-run

# Override the schedule or scope for one run
python scheduler.py --run-at 06:00,14:00,22:00 --cities Athens,Patras

# One pass over the Greece-wide grid only (about six minutes), then exit
python scheduler.py --grid-only

# The same for the map's weather layer (temperature and humidity)
python scheduler.py --weather-grid-only

# Daily grid history for a range of past days, in chunks (see below)
python scheduler.py --grid-backfill 2026-05-01 2026-10-31

# The measuring stations: one pass with their latest values (needs OPENAQ_API_KEY)
python scheduler.py --stations-only

# Hourly station history for a range of UTC days (see Station observations)
python scheduler.py --stations-backfill 2026-01-01 2026-10-31
```

Every parameter is overridable from the command line; run
`python scheduler.py --help` for the full list.

## Greece-wide grid (the map)

The landing map colours the whole of Greece, not ten cities. Its data is the
same CAMS European air-quality model that `env_snapshots` holds for the
cities, sampled by Open-Meteo at every cell of a regular grid; temperature
and humidity for the same cells come from Open-Meteo's weather models (*The
weather layer* below). The map shows a frame cell by cell or averaged over
each prefecture (*The prefecture layer* below).

**Resolution.** The CAMS European model has a native resolution of 0.1
degrees, about 11 km north-south and 9 km east-west over Greece. That is the
finest information any pollen source offers for the country: a point sampled
more densely only repeats the value of its cell, so the grid is 0.1 degrees
and the map interpolates between cell centres for display only. Two places 3
km apart (Melissia and Penteli, say) fall in the same cell and share one
value. Google's Pollen API is nominally 1 km but is a daily 0-5 index per
plant family, and its billing (5,000 free requests a month, then paid) rules
it out as a grid source; it stays the per-city index.

**The grid** (`greece_grid.json`, made by `make_grid.py`): a 72 x 105 lattice
over 34.65-41.85 N, 19.25-29.75 E, keeping the 2,039 cells that touch Greek
land and a ring of 916 sea cells around the coast so that the on-screen
interpolation has a value on every side of a shoreline. The extent is offset
by half a cell on purpose: CAMS grid points lie on multiples of 0.1 degrees,
so every cell centre (34.7, 34.8, ... N; 19.3, 19.4, ... E) is one of them
and each cell of ours is one cell of the model. (The first version, with
centres at x.x5, came back with every model point 7 km, the half diagonal
of a cell, from where it was asked: a systematic shift.) The land polygon is
Natural Earth 1:10m admin-0 Greece plus the Greek entries of Natural Earth's
minor-islands layer (Kastellorizo, Agathonisi, Farmakonisi, Othonoi and the
like are missing from the admin polygon). The same polygon is written to
`frontend/data/greece.geojson` (the first map clipped its colours to it; the
current one draws the sea from its basemap instead, and the file remains as
the record of the land the cells were chosen from, which `--boundary` reads
back).

Regenerating (development only, needs shapely):

```bash
pip install -r requirements-dev.txt
# From the two Natural Earth files
# (https://github.com/nvkelso/natural-earth-vector/tree/master/geojson):
python make_grid.py --countries ne_10m_admin_0_countries.geojson \
    --minor-islands ne_10m_minor_islands.geojson
# Or from the committed boundary alone
python make_grid.py --boundary ../frontend/data/greece.geojson
```

The grid is identified by `grid_id` (`greece_0.1deg_v2`), stored with every
frame. Change the cells and bump the id; frames of different grids never mix.

**The pass.** `grid_fetcher.fetch_grid` asks Open-Meteo's air-quality API for
100 coordinates per request (`latitude=a,b,...&longitude=...`), the nine
variables (`alder_pollen`, `birch_pollen`, `grass_pollen`, `mugwort_pollen`,
`olive_pollen`, `ragweed_pollen`, `dust`, `pm10`, `pm2_5`), two past days and
five forecast days. The free tier counts every coordinate as one call, with
three limits in clock windows: **10,000 a day, 5,000 an hour, 600 a minute**.
A request of more than 7 days, or more than 10 variables, counts as several
calls (`request_weight`: one call per 7 days and per 10 variables, measured
rather than documented: a 14-day backfill request at the pace of the 7-day
pass was refused as if it cost twice as much). A pass is therefore ~2,955
calls, a 14-day backfill chunk ~5,910, so:

- requests are spaced by their cost (`request_interval`, never below
  `min_request_interval_s`): 100 cells every 10.5 s for the 7-day pass, every
  21 s for 14-day chunks, which keeps either under 600 a minute. A pass takes
  about six minutes, once a day, ~30 % of the daily allowance;
- the run counts what it has spent in the current clock hour and, when the
  next request would pass `hourly_call_limit` (4,800), sleeps until the next
  hour begins. Two passes never fit in one hour, so a backfill's second chunk
  waits, and **a pass started by hand in the same hour as the scheduled one
  will wait too**;
- a 429 that names the *minute* limit is waited out for a minute and the
  rest of the run is paced 1.5 times slower; one that names the *hourly*
  limit (a pass run by hand after another one in the same hour: the run
  cannot see calls made by another process) is waited out until the next
  clock hour; neither counts as an attempt. One that names the *daily* limit
  ends the run (exit code 3 for a backfill, with the command to continue
  tomorrow). Any other failure is retried three times with a pause;
- a batch that failed all three attempts is asked **once more after all the
  others**. What failed it has usually passed by then: on 15 November 2026
  a pass that started late, at 19:11, as the laptop woke, lost its first
  three batches (cells 0-299, all of Crete, which stayed blank on the map),
  presumably to a network that was not back yet. The second request is
  charged like the first, is left out when
  the call budget has no room for it, and never costs the pass what it
  already holds. A batch that fails that too leaves its cells NaN and the
  pass continues, and a later pass fills them (NaN never overwrites a stored
  value, see below). The log line of the pass counts both kinds.

Timestamps are UTC throughout (the requests leave Open-Meteo's `timezone` at
its GMT default).

**Storage** (`grid_store.py`). One document per variable and hour in
`env_grid_hourly`: the 2,955 values as a zlib-compressed little-endian
float32 array (`values`, `encoding: "float32le+zlib"`, a few KB), plus
`coverage`, `is_forecast`, `fetched_at`. One document per variable and
Europe/Athens calendar day in `env_grid_daily`: the per-cell `mean` and `max`
over the day's hours, written only for complete days (23-25 hours, allowing
for DST changes) and only for cells with at least 18 valid hours. The daily
collection is what lets the map look back months at a small cost: a year of
daily frames is ~75 MB, a month of hourly frames ~25 MB. `env_grids` holds
the grid definition, so the backend never reads `greece_grid.json`.

Writes **merge** and never blank: a NaN in a new frame leaves the stored
value of that cell alone, so a failed batch, or the pollen series ending two
days before the particulate series, cannot destroy what an earlier pass
stored. Passes are therefore order-independent, exactly like the city
importer's `$setOnInsert` rule.

**Configuration** (`collector_config.json`, `grid_pass`):

| Key | Meaning |
|-----|---------|
| `enabled` | Run the pass at all (default `true`). |
| `run_at` | Cycle times (`HH:MM`, from `run_at` above) whose cycle includes the grid pass; `["18:00"]`. `null` means every cycle. |
| `grid_file` | The grid, relative to this directory. |
| `variables` | Hourly Open-Meteo variables to store (keep at most 10: more weighs each request as several calls). |
| `past_days`, `forecast_days` | The rolling window: 2 and 5. Two past days make yesterday a complete local day. |
| `batch_size` | Coordinates per request (100). |
| `min_request_interval_s` | Floor for the seconds between request starts; the actual spacing grows with the request's cost (10.5 for the 7-day pass, 21 for 14-day chunks). |
| `hourly_call_limit` | Calls the run allows itself per clock hour (4,800, under Open-Meteo's 5,000); it sleeps until the next hour rather than exceed it. |
| `hourly_retention_days` | Hourly frames older than this are deleted after each pass (30). |
| `daily_retention_days` | The same for daily frames (400). |
| `call_budget` | Calls one run may spend (6,000: one 14-day backfill chunk of ~5,910, which with the daily grid pass stays under 10,000); a run stops before the chunk that would exceed it. |
| `backfill_chunk_days` | Local days per `--grid-backfill` request, at most (13; with the lead-in day a 14-day request, weight 2). A backfill shortens its chunks to what the day's allowance leaves, see `daily_call_limit`. |
| `min_interval_hours` | A scheduled cycle leaves the pass out when it ran less than this many hours ago (16), so a pass that was caught up late is not followed by the regular one the same day; `0` runs it in every one of its cycles. See *A pass that was missed*. |
| `daily_call_limit`, `daily_call_reserve` | Open-Meteo's free allowance per day (10,000) and what of it is kept back for the city passes and for retries (500). `--grid-backfill` may spend what is left after the enabled grid passes, each counted once a day; `daily_call_limit: null` switches the check off. |

**History.** The map's "months back" view needs daily frames from before the
collector started. `--grid-backfill START END` loads them for a range of past
local days, chunk by chunk: each chunk is requested from the day before its
first day (so every local day is complete), aggregated to daily frames, and
written; hourly frames are stored only inside the hourly retention window.
Six months are ~84,000 calls at the 14-day weight, so a run stops cleanly
after one chunk, exits with code 3 and logs the command to rerun the next
day:

```bash
python scheduler.py --grid-backfill 2026-05-01 2026-10-31
# ... WARNING Stopping for today: ... rerun tomorrow with --grid-backfill 2026-05-14 2026-10-31
```

Every chunk is idempotent, so overlapping reruns are harmless.

How long a chunk is depends on what else the collector spends that day. A
backfill run may spend Open-Meteo's daily allowance (`daily_call_limit`,
10,000) less a reserve (`daily_call_reserve`, 500) and less the enabled grid
passes, each ~2,955 calls and counted once a day; within that it takes the
longest chunk up to `backfill_chunk_days`, and its call budget is capped at
the same figure:

| Enabled each day | Left for the backfill | Chunk | Calls | Day's total | Six months |
|---|---|---|---|---|---|
| grid pass | 6,545 | 13 days (14-day request) | 5,910 | 8,865 | ~15 evenings |
| grid pass + weather pass (the default) | 3,590 | 7 days (8-day request) | 3,377 | 9,287 | ~27 evenings |

The log says so when the chunk is shorter than configured. A 13-day chunk
is more than the hourly allowance, so that run pauses once until the next
clock hour and takes about an hour and a quarter; a 7-day chunk takes about
seven minutes. To load a long history faster, leave the weather pass out
for those days (`"weather_grid_pass": {"enabled": false}`): the same command
then takes 13 days a run. If nothing at all is left (more passes, a lower
limit) the run refuses to start and says why. Do not start a backfill in the
same clock hour as a grid pass: a different process cannot see the other's
calls, so the later one meets Open-Meteo's hourly refusal and waits for the
next hour. Open-Meteo's European air-quality archive starts in October 2023.

Cells that a chunk lost to failed batches can be filled later by running the
same range again: writes merge, so only the gaps change.

**First run checklist.** After `--grid-only`, read the log: the coverage per
variable (pollen is 0 % outside its season and ends a day or two earlier
than the particulates, both expected), the number of failed batches (should
be 0), and "model grid point at most N km from a cell centre": Open-Meteo
answers with the centre of the model cell it used, and since the grid is
aligned with the model's this should be about 0 km. Several km means the
model grid moved and the grid needs realigning (`make_grid.py`). Then count
the frames:

```bash
docker compose exec mongo mongosh allergymap --quiet --eval '
print("grids:", db.env_grids.countDocuments());
print("hourly frames:", db.env_grid_hourly.countDocuments());
print("daily frames:", db.env_grid_daily.countDocuments());
printjson(db.env_grid_hourly.aggregate([
  {$group: {_id: "$variable", frames: {$sum: 1}, coverage: {$avg: "$coverage"},
            first: {$min: "$timestamp"}, last: {$max: "$timestamp"}}}, {$sort: {_id: 1}}]).toArray());'
```

### The weather layer (`weather_grid_pass`)

The map's *Humidity and temperature* category needs the same kind of frames
for two more variables: `temperature_2m` and `relative_humidity_2m`. They are
not in the air-quality API, so a second pass asks Open-Meteo's **weather
forecast API** (`api.open-meteo.com/v1/forecast`) for the same cells, the
same window (two past days, five forecast days) and with the same pacing,
and stores the result in the same two collections under those variable
names. Everything that reads a frame treats them like any other variable.

Differences from the grid pass, all in `grid_fetcher.GRID_APIS`:

- **Which model point answers.** For the air-quality model the grid is
  aligned with the model's own, and the nearest point is asked for
  (`cell_selection=nearest`). The weather models have their own, finer
  grids, and for a coastal cell the nearest point may be at sea, where the
  air is milder and damper than over the land the map colours; the weather
  pass asks for the nearest *land* point (`cell_selection=land`, Open-Meteo's
  default for weather), and Open-Meteo corrects the temperature to the
  elevation of the coordinate asked for.
- **When it runs.** 2,955 calls again, so by default in the 06:00 cycle
  (`run_at`), leaving the 18:00 clock hour to the grid pass. On a machine
  that is off or asleep at 06:00 it runs when the collector next starts or
  wakes (*A pass that was missed*), which may be in the same clock hour as
  the grid pass. Open-Meteo gives its free-tier limits (10,000 calls a day,
  5,000 an hour) for its API as a whole and does not say that its services
  are counted apart, so the two are treated here as one allowance: the
  passes of one process share one hourly counter (`shared_hourly_pacer`),
  and when both fall in one clock hour (a catch-up of both, a cycle run by
  hand) the second waits for the next hour for what does not fit.
- **The daily allowance.** Grid pass + weather pass are ~5,900 calls a day,
  which leaves ~3,600 of the 10,000 for a `--grid-backfill` run on the same
  day. The backfill works that out for itself and takes 7-day chunks instead
  of 13-day ones (the table under *History*); nothing has to be switched
  off, a long history just takes about twice as many evenings.
- **No history.** There is no weather backfill: the daily frames start on
  the day the pass first runs (the stored window reaches two days back).
  The dashboard's temperature and humidity history is the cities' own
  (`env_snapshots`), which is not affected.

The configuration block has the keys of `grid_pass` except
`backfill_chunk_days`, plus `api` (`"weather"`). Keep its two retention
windows equal to `grid_pass`'s: pruning is by age over the whole grid, so
either pass prunes the frames of both. The grid definition in `env_grids`
lists the variables of both passes (each pass adds its own to the list).

### The prefecture layer (`make_regions.py`)

The map's default view colours each prefecture (νομός) with the average of
the grid cells over it. `make_regions.py` prepares what that needs, once:

```bash
pip install -r requirements-dev.txt        # shapely
python make_regions.py --download          # fetch the two boundary files (pinned commit) and write everything
python make_regions.py --regions nutsrg_3.json --countries cntrg.json   # or from files on disk
```

- **The units** are the 51 prefectures as they stood until 2010, which is
  what "νομός" still means in everyday use, plus Mount Athos, which belonged
  to none. They are level 3 of the NUTS 2010 classification (EL111 to EL434);
  later NUTS versions merge some prefectures and split Attica. Mount Athos is
  not a NUTS region: its polygon is what the country outline has and the 51
  regions do not.
- **The source** is Eurostat/GISCO, NUTS 2010 and Countries 2010 generalised
  to 1:3 million, as published in the `eurostat/Nuts2json` repository; the
  script downloads from one pinned commit, so a rerun gives the same files.
  Conditions of use: non-commercial use with the source acknowledged, and
  the notice **"© EuroGeographics for the administrative boundaries"**
  wherever the boundaries are shown. Every file written carries it, the
  backend serves it and the map shows it.
- **What is written.** For the page (`frontend/data/`): `regions.geojson`,
  the polygons, each grown about 3 km into the sea (never into another
  prefecture or country), because the boundaries are generalised and the map
  draws the real coastline's sea over the fills; `region-borders.geojson`,
  every shared border once, marked as a border between two prefectures of one
  administrative region or between two regions; `greece-outline.geojson`, the
  union, whose inverse hides what a square cell colours across a land
  border; `land.geojson`, the land of the region, for the map's fallback
  background. For the backend (`backend/app/data/greece_regions.json`): for
  every prefecture, the cells it reaches into and the share of each cell
  that is that prefecture's land, and for every cell the prefecture holding
  most of it. The backend averages a frame over these shares
  (`backend/README.md`, "Greece-wide grid").
- **It is tied to the grid.** The membership file names the `grid_id` it was
  built for; after `make_grid.py` changes the cells, run `make_regions.py`
  again, or the backend serves no prefecture values (and the map falls back
  to the cells).

A check of the result: the areas add up to 132,151 km² against the official
131,957 km² (the boundaries are generalised). `tests/test_make_regions.py`
covers each step on small hand-made shapes (the growth into the sea and what
it must never enter, the borders and their level, the label points, the cell
shares, Mount Athos) and then the shipped files themselves: 52 units numbered
alike for the page and the backend, the grid they were built for, the cell
of Athens in Attica and of Patras in Achaea, the total area, the notice in
every file.

### In Docker

The `collector` service (see `docker/README.md`) runs `scheduler.py` with
`restart: unless-stopped`, writing its artefacts to the `collector_output`
named volume. The older `seeder` service remains as a one-shot bootstrap.
When the service starts it first catches up the grid passes that are behind
(*A pass that was missed*): on a new database that is the first grid pass
and the first weather pass, about six minutes each, the second one waiting
for the next clock hour for the part that does not fit Open-Meteo's hourly
limit. The map fills in as they finish.

## Station observations (measured PM10/PM2.5)

The heatmap is a model field: CAMS, sampled through Open-Meteo. The 2018
Allergymap paper (Kalogiros, Lagouvardos, Nikoletseas, Papadopoulos,
Tzamalis, CASPer'18) combined the crowd's reports with **objective inputs
from fixed stations** of the National Observatory of Athens (NOA): humidity
from the meteo.gr network and dust from NOA's WRF-Chem forecasts. The
station subsystem brings that back in a generic form, a provider interface,
a normalised schema, API endpoints and a map layer, so that measured values
appear on the map next to the model value of the same cell and the heatmap
gets its first quantitative evaluation (model cell against station, per
variable; `backend`, *Station observations*). NOA's feed has no public API
(access is being requested through the advisor), so the first provider is
the **national air-quality monitoring network**: hourly PM10 and PM2.5 from
some 30-40 reference-grade stations. Pollen is measured hourly nowhere in
Greece, so the stations cover the particulates only; the pollen layers stay
model-only.

**Source chain and data policy.** ΕΔΠΑΡ (Εθνικό Δίκτυο Παρακολούθησης
Ατμοσφαιρικής Ρύπανσης, Ministry of Environment and Energy) measures the
hourly values and reports them to the **European Environment Agency** (air
quality e-Reporting, the up-to-date feed), which **OpenAQ** ingests and
redistributes through its v3 API with a free key. The data are **CC BY 4.0**
(EEA as the source); credit them as **"ΕΔΠΑΡ / EEA via OpenAQ"**, which is
what every station document carries in `network` and what the map footer
says. Only reference-grade monitors are asked for (`monitor=true`), no
low-cost sensors.

**Provider interface** (`station_fetcher.py`). A `StationProvider` answers
three questions: `list_stations()` (the stations as `env_stations`
documents), `fetch_latest(station)` (the latest value of each sensor) and
`fetch_hours(station, start, end)` (hourly means over a period), the last
two as rows `(hour, variable, value)` with `hour` the aware UTC start of the
hour. `OpenAQProvider` implements it; `NoaProvider` is the documented slot
for NOA (below). Variable names are the grid's: OpenAQ's `pm10` is `pm10`,
its `pm25` is `pm2_5`, so the colour scale and the model frame of the same
variable apply unchanged; the names reserved for a weather provider are the
Open-Meteo names already in `env_snapshots.weather` (`temperature_2m`,
`relative_humidity_2m`, `wind_speed_10m`, `wind_direction_10m`,
`precipitation`, `surface_pressure`).

**The OpenAQ requests** (`https://api.openaq.org/v3`, key in the `X-API-Key`
header, never in a URL):

- `GET /locations?iso=GR&parameters_id=1,2&monitor=true&limit=1000&page=N`
  (parameter ids: 1 = pm10, 2 = pm25) lists the stations with their
  coordinates and sensors. Each station is placed in the grid cell that
  contains it (`cell_for`, the same arithmetic as `grid_fetcher.cell_index`),
  stored as `grid.cell_index`, so the backend can read the model value of
  its cell straight out of a frame; a station outside the grid has
  `grid: null`.
- `GET /locations/{id}/latest` gives the latest value of each sensor, used by
  the hourly pass. OpenAQ labels an hourly mean with the **end** of its hour,
  so the value labelled 13:00Z describes 12:00-13:00 and is stored under
  12:00 (`LATEST_IS_PERIOD_END`); `probe_stations.py` checks this against
  the hours endpoint on live data.
- `GET /sensors/{sensor_id}/hours?datetime_from=...&datetime_to=...&limit=1000&page=N`
  gives hourly means with both ends of their period and a coverage figure,
  used by the gap fill and the backfill; the hour stored is
  `period.datetimeFrom`. The two parameter names are module constants
  (`DATETIME_FROM_PARAM`, `DATETIME_TO_PARAM`); should OpenAQ reject them
  with a 422 the probe prints the body and the documented alternatives are
  `date_from`/`date_to`.
- Values below 0 or at or above 2,000 µg/m³ are sentinels or faults and are
  dropped, as is an hour whose `coverage.percentComplete` is stated and
  below 50.

**Limits and pacing.** The free tier allows **60 requests a minute and 2,000
an hour** (no daily cap is documented). Requests are spaced 1.2 s apart (50
a minute, `max_requests_per_minute`), a run that reaches
`max_requests_per_hour` (1,800) in one clock hour sleeps until the next, a
429 is waited out for a minute and a 5xx or a transport failure for ten
seconds, three attempts in all; any other 4xx is raised at once. In a pass
a station that fails is logged and skipped, the others are stored; a
refused key (401/403) stops the pass, since every station would fail the
same way. The `x-ratelimit-*` headers OpenAQ returns are logged at DEBUG
(`--log-level DEBUG`). The hourly pass is ~40 requests (one per station,
plus one page of the station list once a day), the gap fill ~80 (one per
sensor): about 1,100 requests a day, never more than ~120 in any hour.

**Schedule.** The hourly pass runs at minute `every_hour_at_minute` (:20,
EEA data reach OpenAQ some minutes after the hour), independently of the
06:00/18:00 cycles: the scheduler's loop wakes for whichever is sooner. The
48-hour gap fill runs inside the cycles listed in `gap_fill_run_at` (18:00),
after the grid pass. The station list is fetched again when the stored one
is older than `station_list_refresh_hours` (24; `updated_at` on every
station document), otherwise it is read from the database. Without
`OPENAQ_API_KEY` both passes log `stations pass skipped: OPENAQ_API_KEY not
set` once and return 0; the cycles and the exit code are unaffected.

**Configuration** (`collector_config.json`, `stations_pass`):

| Key | Meaning |
|-----|---------|
| `enabled` | Run the stations passes at all (default `true`). |
| `provider` | `openaq` (implemented) or `noa` (the stub: logged as not available and skipped). |
| `country` | ISO code of the stations wanted (`GR`). |
| `variables` | Our variable names to collect; the OpenAQ provider knows `pm10` and `pm2_5`. |
| `every_hour_at_minute` | Minute of every hour for the "latest" pass (20). |
| `gap_fill_hours` | Hours the gap fill re-fetches from `/hours` (48). |
| `gap_fill_run_at` | Cycle times (from `run_at`) whose cycle includes the gap fill; `["18:00"]`. `null` means every cycle. |
| `max_requests_per_minute` | Pacing: requests per minute (50, under the free tier's 60). |
| `max_requests_per_hour` | Requests the run allows itself per clock hour (1,800, under 2,000); it sleeps until the next hour rather than exceed it. |
| `retention_days` | Observations older than this are deleted after each pass (400). |
| `station_list_refresh_hours` | Age at which the stored station list is fetched again (24). |
| `active_within_days` | A listed station is asked for values only if its last value at the provider is this recent (30). OpenAQ lists retired monitors and superseded ids of the same site (44 listed for Greece in November 2026, about 25 of them live); the others stay in `env_stations` but cost no requests. The backfill asks every station whose last value is not older than the window. |
| `backfill_chunk_days` | UTC days per `--stations-backfill` request and sensor (30; 1,000 hours, 41 days, is one page). |
| `grid_file` | The grid the stations are placed in, relative to this directory. |

**The key.** `OPENAQ_API_KEY`, free: sign up at https://explore.openaq.org
and copy the key from the account settings. Put it in `docker/.env`
(Compose passes it to the collector; see `docker/.env.example`) or, for
standalone runs, in `data_collection/.env` or `backend/.env`. Optional: the
stack runs without it, only the stations are missing.

**Commands.**

```bash
# 1. Check the feed first: stations, one /latest, one /hours, raw error bodies.
#    No MongoDB needed. Exit code 1 and the body verbatim on any failure.
docker compose run --rm -e OPENAQ_API_KEY=... collector python probe_stations.py
docker compose run --rm collector python probe_stations.py --station 2162 --hours 12

# 2. One pass with the latest values (what the hourly schedule does)
docker compose run --rm collector python scheduler.py --stations-only

# 3. Hourly history for a range of UTC days, in 30-day windows per sensor
docker compose run --rm collector python scheduler.py --stations-backfill 2026-01-01 2026-11-08

# Cycles and loop without the stations
docker compose run --rm collector python scheduler.py --once --no-stations
```

Then count what arrived:

```bash
docker compose exec mongo mongosh allergymap --quiet --eval '
print("stations:", db.env_stations.countDocuments(), "in grid:", db.env_stations.countDocuments({grid: {$ne: null}}));
print("observations:", db.env_station_obs.countDocuments());
printjson(db.env_station_obs.aggregate([
  {$group: {_id: "$station_id", hours: {$sum: 1}, first: {$min: "$timestamp"}, last: {$max: "$timestamp"}}},
  {$sort: {_id: 1}}]).toArray());'
```

**First run checklist.** The probe's table should list some 30-40 stations,
all inside the grid (a station with `-` in the cell column is abroad or at
sea: check its coordinates), with a `last value` within the last few
hours for most of them (a station silent for weeks is offline, not an
error). The line after the `/hours` sample says whether the `/latest`
timestamp is a period *end*, as `LATEST_IS_PERIOD_END` assumes; if it says
*start*, flip the constant, or the live layer is one hour early until the
evening gap fill corrects it. A 422 on `/hours` means the datetime parameter
names changed: the body says which, and `DATETIME_FROM_PARAM` /
`DATETIME_TO_PARAM` are the place to fix them.

**Storage** (`station_store.py`). `env_stations` holds one document per
station, `_id` = `"<provider>:<provider_id>"` (`"openaq:2162"`), with
`provider`, `provider_id`, `name`, `network`, `country`, `lat`/`lon` and a
GeoJSON `location` (indexed 2dsphere), `sensors` (`sensor_id`, `variable`,
`units`), `variables`, `grid` (`grid_id`, `cell_index`, or `null`),
`is_monitor`, `first_seen`/`last_seen` from the provider and `updated_at`.
`env_station_obs` holds one document per station and UTC hour:
`{station_id, timestamp, values: {pm10, pm2_5}, provider, fetched_at}`,
unique on `(station_id, timestamp)`. The write rule is the grid's in
spirit: a new value for an hour **overwrites** the stored one (providers
revise unverified data), but a missing variable never deletes a stored one,
because every write is a `$set` on `values.<variable>` for the variables
present and nothing else; NaN and nulls are never stored. The hourly pass
and the gap fill can therefore write the same hour in either order.
Observations older than `retention_days` are pruned after every pass; a
backfill skips the windows that would be pruned.

**The NOA adapter** (`station_fetcher.NoaProvider`). The class exists so
the configuration can already name the provider, and raises
`NotImplementedError` with the reason until the feed is available. For the
adapter to be written, NOA would need to provide: a **station list** with
an id that stays the same over time, a name and WGS84 coordinates
(elevation if known); **hourly values** per station of temperature,
relative humidity, wind speed and direction and precipitation (surface
pressure if measured), with units and with the hour in UTC or with an
explicit offset, stating whether the label is the start or the end of the
hour; delivered as **CSV or JSON over HTTPS** (pulled on the hour, as for
OpenAQ) or **pushed over SFTP**, either works, plus a way to request a past
range once for the backfill. The values would be stored under the
`env_snapshots.weather` names listed above, so the correlation engine and
the map need no new vocabulary.
