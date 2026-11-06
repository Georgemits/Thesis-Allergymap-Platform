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
docker compose run --rm collector python scheduler.py --grid-backfill 2026-05-01 2026-10-31
docker compose stop collector             # pause collection
```

Run the 92-day backfill once when the stack is first brought up: it is the
widest retroactive window Open-Meteo serves for pollen and dust, and it gives
the correlation and evaluation work a real dataset immediately.

The Greece-wide heatmap has its own history load, `--grid-backfill START END`
(daily frames for every cell, see `data_collection/README.md`, *Greece-wide
grid*). It loads 13 days per run (one chunk, about an hour and a quarter
including a pause for Open-Meteo's hourly limit), exits with code 3 and
prints the command to continue with the next day; six months take about
fifteen evenings. The regular cycles keep the grid current from then on.

`--grid-only` runs a single grid pass (about six minutes) and is the way to
check the pass after a change, or to fill today's frames without waiting for
the next scheduled cycle. Open-Meteo allows 5,000 calls per clock hour and
10,000 a day; a pass is ~3,000 and a backfill chunk ~5,900, so on a day with
a backfill run nothing else should be started, and a `--grid-only` belongs
in a different clock hour from the 18:00 cycle. A run that collides waits
for the next hour by itself, or stops for the day with exit code 3.

The collector image copies `data_collection/` in at build time
(`Dockerfile.collector`), so after any change there run
`docker compose build collector` first, or the old code keeps running.
