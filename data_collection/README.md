# data_collection

Fetches environmental data (weather, pollen, air quality) for the AllergyMap
platform and imports it into MongoDB (`env_snapshots` collection).

## Files

| File                        | Purpose                                                              |
|------------------------------|-----------------------------------------------------------------------|
| `open_meteo_fetcher.py`      | Weather + air quality (pollen grains/m3, dust, PM10/PM2.5, AQI) from Open-Meteo. No API key required. Forecast, past-days, and historical (archive) modes. |
| `google_pollen_fetcher.py`   | Daily pollen **Universal Pollen Index (UPI, 0-5)** from the Google Maps Platform Pollen API. Forecast only, capped at 5 days. Requires `GOOGLE_POLLEN_API_KEY`. |
| `pollen_source.py`           | Source-agnostic abstraction: normalizes both providers into the `env_snapshots` pollen schema, with Google as primary and automatic Open-Meteo fallback. |
| `mongo_importer.py`          | Imports combined Open-Meteo CSVs into MongoDB, attaching pollen fields via `pollen_source.py` (`--pollen-source google\|open_meteo`, default `google`). |
| `scheduler.py`               | **Scheduled collector.** Runs the fetch -> normalise -> upsert pipeline on a daily schedule (`collector_config.json`). Also does one-off backfills (`--backfill N`) and single cron-style runs (`--once`). |
| `redaction.py`               | Removes secrets (Google API keys, `key=` query values, MongoDB passwords) from any text before it is logged or stored. |
| `redact_fallback_reasons.py` | One-off maintenance script: removes the Google API key from `pollen_source_fallback_reason` values stored before October 2026. Idempotent, has `--dry-run`. |
| `collector_config.json`      | Schedule, city scope, retention, and per-pass pollen source for `scheduler.py`. Contains no secrets and is committed so the stack is clone-and-run. |
| `requirements.txt`           | The five libraries this code imports, plus numpy under pandas, at exact versions. |
| `tests/`                     | Unit tests for the fetchers, the normalizer, the write rules, the redaction and the clean-up script (HTTP calls and MongoDB mocked, no network/API key needed). |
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
database use mongomock, an in-memory stand-in for MongoDB
(`pip install mongomock`); without it they are skipped and the rest still run.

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

Each cycle runs two passes, both idempotent (upsert on `(city, timestamp)`):

1. **Forecast pass** — Open-Meteo forecast window with Google's daily UPI
   attached. Google's Pollen API is forecast-only and has **no historical
   endpoint**, so a UPI value not captured on the day is lost permanently.
   This is the pass that must not be missed.
2. **Reanalysis pass** — re-fetches the last `reanalysis_pass.days` days from
   Open-Meteo. Hours first stored as *forecasts* are progressively overwritten
   by Open-Meteo's *analysed* values for the same hours, so the collection
   converges towards observed conditions with no manual correction step. This
   is why the two passes use different pollen sources by default.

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
```

Every parameter is overridable from the command line; run
`python scheduler.py --help` for the full list.

### In Docker

The `collector` service (see `docker/README.md`) runs `scheduler.py` with
`restart: unless-stopped`, writing its artefacts to the `collector_output`
named volume. The older `seeder` service remains as a one-shot bootstrap.
