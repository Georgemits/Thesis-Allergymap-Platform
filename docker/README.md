# docker

`docker-compose.yml` runs the full AllergyMap stack: MongoDB, the Flask
backend, a one-shot data seeder, a continuously running data collector, and
an nginx-served frontend.

## Services

| Service    | Image / build              | Port         | Purpose |
|------------|------------------------------|--------------|---------|
| `mongo`     | `mongo:7`                    | 27017        | Database; runs `mongo-init/init.js` on first start (creates collections + indexes). |
| `backend`    | `Dockerfile.backend`         | 5000         | Flask API (gunicorn). Creates or updates the MongoDB indexes every time it starts. |
| `seeder`     | `Dockerfile.seeder`          | —            | One-shot: `open_meteo_fetcher.py --mode past --days 30 --push-to-mongo` (`restart: "no"`). |
| `collector`  | `Dockerfile.collector`       | —            | Long-running: `scheduler.py` on the schedule in `data_collection/collector_config.json` (`restart: unless-stopped`). Writes to the `collector_output` volume. |
| `frontend`    | `nginx:alpine`               | 8080         | Serves `../frontend` as static files **and proxies `/api` to the backend** (`nginx.conf`), so the browser sees a single origin — the same shape as the deployed service. |

### Indexes on an existing volume

`mongo-init/init.js` runs once, when the `mongo_data` volume is created. The
backend does not rely on it: `backend/app/db_indexes.py` creates the indexes
(and drops the ones of the old anonymous-device model) each time the backend
starts, so an existing volume is brought up to date with no manual step.

A volume used before email accounts (September 2026) still holds unreachable
device-era documents. They are harmless; to remove them (dry run first):

```bash
docker compose run --rm backend python scripts/cleanup_device_identity.py
docker compose run --rm backend python scripts/cleanup_device_identity.py --apply
```


### One origin, locally too

`nginx.conf` proxies `/api/` and `/health` to `backend:5000`. The frontend
therefore calls relative URLs and never makes a cross-origin request, which is
exactly what happens in the deployed single-service setup (see the deployment
section of the root README). This is required, not just tidy: sign-in is a
session cookie, which the browser only sends to the origin that set it. Open
the app at http://localhost:8080 (or your remapped frontend port), never at the
backend's own port from a page served elsewhere.

nginx forwards the browser's `Host` header unchanged (`$http_host`, port
included) and the backend runs with `TRUSTED_PROXY_COUNT=1`, so it sees the
real client address for its sign-in limits. `nginx.conf` is mounted, not built
in: after changing it, run `docker compose restart frontend`.

nginx also compresses what it sends (`gzip`): the map engine in
`frontend/vendor` is 1.7 MB of JavaScript, 0.46 MB on the wire. The frontend
folder itself is a bind mount, so a changed page, script or style is live on
the next reload; only the backend and the collector have to be rebuilt after
a change (`docker compose up -d --build backend`, and the same for
`collector`).

## Environment

Copy the committed template — Docker Compose automatically loads `.env` for
`${VAR}` substitution, and `.env` itself is gitignored:

```bash
cp .env.example .env
```

The defaults work as-is; no API key is required to bring the stack up. Set
`SECRET_KEY` to a long random value (the template shows how); the backend logs a
warning while it is a placeholder.

`GOOGLE_POLLEN_API_KEY` is passed through to the `backend`, `seeder`, and
`collector` containers (`${GOOGLE_POLLEN_API_KEY:-}` — empty by default, which
makes them fall back to Open-Meteo-only pollen automatically; see
`data_collection/README.md`).

`OPENAQ_API_KEY` is passed to the `collector` only (`${OPENAQ_API_KEY:-}`). It
unlocks the measured PM10/PM2.5 of the Greek monitoring stations (ΕΔΠΑΡ via
EEA / OpenAQ, CC BY 4.0) that the map draws next to the model heatmap: an
hourly pass at :20 and a 48-hour gap fill in the 18:00 cycle. The key is free
(https://explore.openaq.org, account settings). Empty by default: the
collector then logs `stations pass skipped: OPENAQ_API_KEY not set` once and
everything else runs as before. See `data_collection/README.md`, *Station
observations*, and the commands under [The collector](#the-collector).

**Email.** Unless `.env` says otherwise, `MAIL_BACKEND` is `console`: sign-up
and password-reset codes are printed in the backend log instead of being sent.

```bash
docker compose logs -f backend      # the 6-digit code appears here
```

To send real email from this stack, set `MAIL_BACKEND=smtp` with a Gmail
address (`SMTP_USERNAME`) and an app password (`SMTP_PASSWORD`) in `.env`, then
rebuild and check it:

```bash
docker compose up -d --build backend
docker compose exec backend python scripts/send_test_email.py you@example.com
```

The root README's *Accounts and sign-in* section has the steps; `resend` (see
its deployment section) works too. `SESSION_COOKIE_SECURE` stays `false` here
because the stack is served over plain `http://localhost`.

## Usage

```bash
cd docker
cp .env.example .env
docker compose up --build
```

Then load the historical dataset once (see [The collector](#the-collector)):

```bash
docker compose run --rm collector python scheduler.py --backfill 92
```

| What        | URL                          |
|-------------|-------------------------------|
| Frontend    | http://localhost:8080         |
| Backend API | http://localhost:5000/health  |
| MongoDB     | localhost:27017               |

### The collector

`collector` starts with the stack and then sleeps until its next scheduled run,
so nothing appears in its log between cycles. Useful commands:

```bash
docker compose logs -f collector          # watch it work
docker compose run --rm collector python scheduler.py --backfill 92
docker compose run --rm collector python scheduler.py --once
docker compose run --rm collector python scheduler.py --grid-only
docker compose run --rm collector python scheduler.py --weather-grid-only     # temperature and humidity for the map
docker compose run --rm collector python scheduler.py --grid-backfill 2026-05-01 2026-10-31
docker compose run --rm collector python probe_stations.py                    # check the OpenAQ feed
docker compose run --rm collector python scheduler.py --stations-only         # latest station values
docker compose run --rm collector python scheduler.py --stations-backfill 2026-01-01 2026-11-08
docker compose stop collector             # pause collection
```

Run the 92-day backfill once when the stack is first brought up: it is the
widest retroactive window Open-Meteo serves for pollen and dust, and it gives
the correlation and evaluation work a real dataset immediately.

### The simulated crowd (symptom reports map)

The map's "Symptom reports" view counts symptom reports in small areas. To see
it working before there are participants, write a simulated crowd: 100 000
reports over the last 30 days by default, each at an exact position, labelled
as simulated on the map and kept out of every analysis of real reports
(`backend/README.md`, *The symptom reports map*). Running it again replaces
the crowd, with the newest reports dated now.

A crowd stops at the moment it was made, so some days later the map's last
24 hours and last days are empty. `--fill` keeps the crowd and adds reports
only where it has none: the days since it was made, up to now, with about as
many reports a day as the crowd has on an average day (`--per-day` for
another number). It looks at the last 30 days (`--days` for more) and
deletes nothing; run again at once, it adds nothing.

```bash
docker compose run --rm backend python scripts/seed_crowd_reports.py
docker compose run --rm backend python scripts/seed_crowd_reports.py --count 300000 --days 60
docker compose run --rm backend python scripts/seed_crowd_reports.py --fill
docker compose run --rm backend python scripts/seed_crowd_reports.py --fill --per-day 5000 --days 60
docker compose run --rm backend python scripts/seed_crowd_reports.py --remove
```

After an update that changes the backend, rebuild it first
(`docker compose up -d --build backend`). The first start after December 2026
also converts stored symptom reports from the old 0-10 scale to 0-12, once
(`backend/app/db_upgrades.py`); the backend's log says how many.

The Greece-wide heatmap has its own history load, `--grid-backfill START END`
(daily frames for every cell, see `data_collection/README.md`, *Greece-wide
grid*). One run loads one chunk, exits with code 3 and prints the command to
continue with the next day. The chunk is what Open-Meteo's daily allowance
(10,000 calls) leaves after the two daily grid passes: 7 days (about seven
minutes) with the shipped configuration, 13 days (about an hour and a
quarter, with a pause for the hourly limit) if the weather pass is switched
off for the duration. Six months take about 27 evenings, or about 15. The
regular cycles keep the grid current from then on.

`--grid-only` runs a single grid pass (about six minutes) and is the way to
check the pass after a change. Open-Meteo allows 5,000 calls per clock hour
and 10,000 a day; a pass is ~3,000, so a pass by hand is an extra on that
day's allowance and belongs in a different clock hour from another pass or
a backfill. A run that collides waits for the next hour by itself, or stops
for the day with exit code 3.

The map's weather layer has a pass of its own, in the 06:00 cycle
(`weather_grid_pass`, another ~3,000 calls; `--weather-grid-only` runs it
once, also about six minutes).

**The grid passes look after themselves.** There is normally nothing to run
by hand: when the `collector` container starts, and when the machine wakes
after sleeping through 06:00 or 18:00, a grid pass whose time went by
without it runs at once, and a pass that is not behind is left alone
(`data_collection/README.md`, *A pass that was missed*). On a laptop that
means: open Docker, and a few minutes later the map is up to date. On a new
database the first two passes run at start; the weather pass may wait for
the next clock hour for the part that does not fit the hourly limit.
`docker compose logs -f collector` shows what it decided, for example
`[grid] left out: its pass of 2026-11-21T18:00+02:00 is done`.

The measuring stations need `OPENAQ_API_KEY` in `.env` (or `-e
OPENAQ_API_KEY=...` on a `run`). Run `probe_stations.py` first: it lists the
Greek stations OpenAQ knows, shows one `/latest` and one `/hours` answer and
prints any error body verbatim, with exit code 1 on failure and no MongoDB
involved. `--stations-only` then stores one round of latest values (what the
hourly schedule does at :20), and `--stations-backfill START END` loads the
hourly history for a range of UTC days, paced under OpenAQ's free tier (60
requests a minute, 2,000 an hour): a year for ~40 stations (~80 sensors, one
request per sensor and 30-day window) is ~1,000 requests, about twenty
minutes. Both exit with code 0 when the key is missing, after one log line.

The collector image copies `data_collection/` in at build time
(`Dockerfile.collector`), so after any change there run
`docker compose build collector` first, or the old code keeps running.
