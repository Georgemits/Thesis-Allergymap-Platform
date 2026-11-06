# data_collection

Fetches environmental data (weather, pollen, air quality) for the AllergyMap
platform and imports it into MongoDB: one document per city and hour
(`env_snapshots`), and, for the Greece-wide heatmap, one frame per variable
and hour over a 0.1-degree grid of the whole country (`env_grid_hourly`,
`env_grid_daily`; see *Greece-wide grid* below).

## Files

| File                        | Purpose                                                              |
|------------------------------|-----------------------------------------------------------------------|
| `open_meteo_fetcher.py`      | Weather + air quality (pollen grains/m3, dust, PM10/PM2.5, AQI) from Open-Meteo. No API key required. Forecast, past-days, and historical (archive) modes. |
| `google_pollen_fetcher.py`   | Daily pollen **Universal Pollen Index (UPI, 0-5)** from the Google Maps Platform Pollen API. Forecast only, capped at 5 days. Requires `GOOGLE_POLLEN_API_KEY`. |
| `pollen_source.py`           | Source-agnostic abstraction: normalizes both providers into the `env_snapshots` pollen schema, with Google as primary and automatic Open-Meteo fallback. |
| `mongo_importer.py`          | Imports combined Open-Meteo CSVs into MongoDB, attaching pollen fields via `pollen_source.py` (`--pollen-source google\|open_meteo`, default `google`). |
| `scheduler.py`               | **Scheduled collector.** Runs the fetch -> normalise -> upsert pipeline on a daily schedule (`collector_config.json`): the city passes and the grid pass. Also does one-off backfills (`--backfill N`, `--grid-backfill START END`) and single cron-style runs (`--once`, `--grid-only`). |
| `grid_fetcher.py`            | Open-Meteo fetcher for the Greece-wide grid: the heatmap variables (six pollen species, dust, PM10, PM2.5) for every cell of `greece_grid.json`, 100 coordinates per request, paced for the free tier. No API key required. |
| `grid_store.py`              | Writes the grid as frames in MongoDB (`env_grids`, `env_grid_hourly`, `env_grid_daily`): compressed float32 arrays, NaN-preserving merges, Europe/Athens daily aggregates, retention. |
| `greece_grid.json`           | The grid itself (committed, generated): 2,955 cells of 0.1 degrees covering Greek land and a one-cell coastal ring. Never edited by hand. |
| `make_grid.py`               | Generates `greece_grid.json` and `frontend/data/greece.geojson` from Natural Earth (public domain). Development-time tool; needs shapely (`requirements-dev.txt`). |
| `redaction.py`               | Removes secrets (Google API keys, `key=` query values, MongoDB passwords) from any text before it is logged or stored. |
| `redact_fallback_reasons.py` | One-off maintenance script: removes the Google API key from `pollen_source_fallback_reason` values stored before October 2026. Idempotent, has `--dry-run`. |
| `collector_config.json`      | Schedule, city scope, retention, and per-pass pollen source for `scheduler.py`. Contains no secrets and is committed so the stack is clone-and-run. |
| `requirements.txt`           | The libraries this code imports (numpy is used directly by the grid modules), at exact versions. |
| `requirements-dev.txt`       | Test and tooling dependencies: pytest, mongomock, shapely. |
| `tests/`                     | Unit tests for the fetchers, the normalizer, the write rules, the redaction, the clean-up script and the grid modules (HTTP calls and MongoDB mocked, no network/API key needed). |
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

`MONGO_URI` follows the same fallback chain (`mongo_importer.get_mongo_uri()`).
Never hard-code either value; both are gitignored.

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
and the rest still run.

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

Each cycle runs three passes, all idempotent (the city passes upsert on
`(city, timestamp)`, the grid pass on `(variable, timestamp)`):

1. **Forecast pass** — Open-Meteo forecast window with Google's daily UPI
   attached. Google's Pollen API is forecast-only and has **no historical
   endpoint**, so a UPI value not captured on the day is lost permanently.
   This is the pass that must not be missed.
2. **Reanalysis pass** — re-fetches the last `reanalysis_pass.days` days from
   Open-Meteo. Hours first stored as *forecasts* are progressively overwritten
   by Open-Meteo's *analysed* values for the same hours, so the collection
   converges towards observed conditions with no manual correction step. This
   is why the two passes use different pollen sources by default.
3. **Grid pass** — the heatmap variables for every cell of the Greece-wide
   grid, two past days and five forecast days, stored as hourly and daily
   frames. See *Greece-wide grid* below. It runs last, so a failure in it
   never costs the city data; by default only in the 18:00 cycle
   (`grid_pass.run_at`), because the CAMS forecast is issued once a day and
   the morning cycle would only repeat the previous run. `--once` always
   runs it, `--no-grid` never does.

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

`MONGO_URI` and `GOOGLE_POLLEN_API_KEY` are **never** read from this file; they
come from the environment or `.env` (see above).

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

# Daily grid history for a range of past days, in chunks (see below)
python scheduler.py --grid-backfill 2026-05-01 2026-10-31
```

Every parameter is overridable from the command line; run
`python scheduler.py --help` for the full list.

## Greece-wide grid (the allergen heatmap)

The landing map colours the whole of Greece, not ten cities. Its data is the
same CAMS European air-quality model that `env_snapshots` holds for the
cities, sampled by Open-Meteo at every cell of a regular grid.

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
`frontend/data/greece.geojson`, which the map clips the heatmap to.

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
  tomorrow). Any other failure is retried three times with a pause. A batch
  that fails for good leaves its cells NaN and the pass continues, and a
  later pass fills them (NaN never overwrites a stored value, see below).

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
| `backfill_chunk_days` | Local days per `--grid-backfill` request (13; with the lead-in day a 14-day request, weight 2). |

**History.** The map's "months back" view needs daily frames from before the
collector started. `--grid-backfill START END` loads them for a range of past
local days, chunk by chunk: each chunk is requested from the day before its
first day (so every local day is complete), aggregated to daily frames, and
written; hourly frames are stored only inside the hourly retention window.
Six months are ~84,000 calls at the 14-day weight, so a run stops cleanly
at `call_budget` after one chunk (13 days), exits with code 3 and logs the
command to rerun the next day:

```bash
python scheduler.py --grid-backfill 2026-05-01 2026-10-31
# ... WARNING Stopping for today: ... rerun tomorrow with --grid-backfill 2026-05-14 2026-10-31
```

Every chunk is idempotent, so overlapping reruns are harmless. A chunk is
more than the hourly allowance, so the run pauses once until the next clock
hour and takes about an hour and a quarter in all; six months take about
fifteen evenings next to the daily grid pass. Do not start it in the same
clock hour as a `--grid-only` pass or the 18:00 cycle: it would only wait,
and the daily allowance is shared, so one chunk a day is the ceiling anyway.
Open-Meteo's European air-quality archive starts in October 2023.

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

### In Docker

The `collector` service (see `docker/README.md`) runs `scheduler.py` with
`restart: unless-stopped`, writing its artefacts to the `collector_output`
named volume. The older `seeder` service remains as a one-shot bootstrap.
