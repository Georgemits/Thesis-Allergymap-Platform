# AllergyMap Platform

A crowdsensing web platform for monitoring allergic diseases and their correlation
with environmental factors (pollen, air quality, weather) in Greece.

Built as part of a university thesis. Users report their allergy symptoms through
a simple form, which gets combined with real environmental data (pollen, humidity,
dust, temperature) to produce a live map of Greece, a daily health status per city
and dashboards.

---

## Quick Start for Reviewers

Everything runs in Docker. On a machine with Docker Desktop installed:

```bash
git clone https://github.com/AIoT-Group-UoP/th-allergymap.git
cd th-allergymap/docker
cp .env.example .env          # defaults are fine, no API key needed
docker compose up --build
```

| What | URL |
|------|-----|
| Frontend (map, report form, dashboard) | http://localhost:8080 |
| Backend API health check | http://localhost:5000/health |

**Loading the data.** The stack starts with an empty database and the `seeder`
service fills in the last 30 days automatically. To load the full historical
dataset this thesis reports on, run the backfill once after the stack is up:

```bash
docker compose run --rm collector python scheduler.py --backfill 92
```

It takes a few minutes and needs internet access. 92 days is the widest
retroactive window Open-Meteo serves for pollen and dust. From then on the
`collector` service keeps `env_snapshots` current on the schedule in
`data_collection/collector_config.json`.

The map's own data, the Greece-wide grid, needs no command: when the
`collector` starts on a new database it runs its first grid pass and its
first weather pass at once (about six minutes each; the second may wait for
the next clock hour, Open-Meteo allows 5,000 calls an hour), and the map
fills in as they finish. The same happens whenever the collector was not
running, or the machine was asleep, at a pass's scheduled time.

**API keys are optional.** With `GOOGLE_POLLEN_API_KEY` left empty, pollen comes
from Open-Meteo and the platform is fully functional. Supplying a Google Maps
Platform key with the Pollen API enabled promotes Google to the primary pollen
source, with Open-Meteo as the fallback and historical backfill provider.
With `OPENAQ_API_KEY` left empty the map simply has no measuring stations; a
free OpenAQ key (explore.openaq.org) adds the measured PM10/PM2.5 of the Greek
air-quality monitoring network next to the model field
(`data_collection/README.md`, "Station observations").

**Creating an account needs no email setup.** Locally the backend does not
send email: the 6-digit sign-up (or password-reset) code is printed in the
backend log instead. Keep this running in a second terminal while you sign up:

```bash
docker compose logs -f backend
```

---

## What's Inside

```
th-allergymap/
│
├── backend/                   ← Flask REST API (Python)
│   ├── run.py                 ← Start the server with: python run.py
│   ├── requirements.txt       ← Python packages needed
│   ├── .env.example           ← Copy this to .env before running (incl. GOOGLE_POLLEN_API_KEY, OPENAQ_API_KEY)
│   ├── requirements-dev.txt   ← Adds mongomock for the route-level tests
│   ├── README.md               ← Backend-specific notes
│   ├── scripts/
│   │   ├── cleanup_device_identity.py ← One-off removal of pre-account leftovers
│   │   ├── evaluate_personal_model.py ← Evaluation of the personal model (simulated participants)
│   │   ├── seed_demo_account.py       ← The labelled demo account for presentations
│   │   └── simulated_participants.py  ← Shared by the two scripts above
│   └── app/
│       ├── __init__.py        ← App setup (registers all routes)
│       ├── config.py          ← Dev / Production settings
│       ├── extensions.py      ← MongoDB connection
│       ├── models/            ← Data structure definitions
│       │   ├── user.py        ← Account (email + password hash)
│       │   ├── allergy_profile.py ← Declarable allergens + severity
│       │   ├── report.py      ← Symptom report (what users submit)
│       │   └── env_snapshot.py← Environmental data (pollen, weather)
│       ├── db_indexes.py      ← MongoDB indexes, created on startup
│       ├── routes/
│       │   ├── health.py      ← GET /health  (just checks the server is alive)
│       │   ├── auth.py        ← /api/auth/... (sign up with an emailed code, sign in, reset password)
│       │   ├── users.py       ← DELETE /api/users/me (erase your account)
│       │   ├── profiles.py    ← /api/profiles/... (allergy profile)
│       │   ├── correlations.py ← GET /api/correlations   (symptoms vs environment)
│       │   ├── reports.py     ← POST/GET /api/reports  (user symptom reports)
│       │   ├── env_data.py    ← GET /api/env/...       (environmental data, landing map)
│       │   ├── grid.py        ← GET /api/env/grid/...  (the Greece-wide map frames, per cell and per prefecture)
│       │   ├── stations.py    ← GET /api/env/stations/... (measured values at the monitoring stations)
│       │   └── status.py      ← GET /api/status        (a city's environmental health status today)
│       ├── data/greece_regions.json ← Which grid cells make up each prefecture (from make_regions.py)
│       ├── services/          ← Pure logic: correlation, statistics, time series, risk score,
│       │                        personal model (ML), map readings, grid frames, prefectures,
│       │                        health status, symptom summary, station observations,
│       │                        email codes, sessions, mailer
│       └── utils/
│           ├── auth.py        ← Sessions and @login_required
│           ├── language.py    ← The language a request asks for, for the emails
│           ├── throttle.py    ← Limits on sign-in attempts and emailed codes
│           └── geo.py         ← Location helper functions
│
├── frontend/                  ← The website (plain HTML + JavaScript)
│   ├── index.html             ← Main page: the map of Greece by prefecture, grid cell or contours; allergens,
│   │                            humidity and temperature, dust and particles; hour by hour or day by day
│   ├── myhealth.html          ← myHealth, a participant's own page (a visitor sees only the way to sign up),
│   │                            five sections under tabs: Today (health status of a city as a lab report,
│   │                            plus your own risk), My symptoms (every report at its own score over time:
│   │                            when they started, peaked and dropped, and a map of where), Symptoms and
│   │                            environment (personal forecast, correlations), Environment (charts,
│   │                            date-range picker), My allergy data (allergy profile and account settings)
│   ├── report.html            ← Form where signed-in users submit their symptoms (VAS tool, 0-12) at an exact position
│   ├── login.html             ← Sign in, create an account, reset a password
│   ├── news.html              ← News: the posts of Copernicus (CAMS) and the journal Allergy (EAACI) on Bluesky, as one scrolling feed
│   ├── health.html, dashboard.html, profile.html ← Old addresses; each sends on to its section of myHealth
│   ├── css/style.css          ← Light clinical theme (WCAG AA contrast-checked, see frontend/README.md)
│   ├── data/                  ← The prefecture layer the map draws (regions, borders, outline, land;
│   │                            from make_regions.py) and greece.geojson, the land the grid was cut from
│   ├── vendor/                ← MapLibre GL JS, d3-contour and the map's fonts, copied in (see vendor/README.md)
│   ├── README.md               ← Frontend-specific notes (design system, contrast notes)
│   └── js/
│       ├── i18n.js            ← The two languages (English, Greek): which one, and how a text gets its Greek
│       ├── lang/              ← The Greek texts: el.js (what every page shares) and one file per translated page
│       ├── api.js             ← Handles all communication with the backend
│       ├── session.js         ← Who is signed in (asks the server once per page)
│       ├── scales.js          ← The colour classes: one flat colour per published level or value class
│       ├── mapstyle.js        ← The basemap: the MapLibre style (vector tiles, or coastlines when offline)
│       ├── maplayers.js       ← The data layers: a frame by prefecture, by grid cell or as contours
│       ├── map.js             ← The map page: views, time, legend, details, ranking
│       ├── mapbar.js          ← The bar over the map: where, what, when (with the calendar)
│       ├── mapfold.js         ← The arrow that hides the panel and the controls, for a wider map
│       ├── mixedframe.js      ← Several allergens on one map: the highest level any of them has
│       ├── myhealth.js        ← The sections (tabs) of myHealth, for a signed-in participant; a section loads when first opened
│       ├── moved.js           ← Sends the three old addresses on to myhealth.html
│       ├── news.js            ← The News page: reads the posts from Bluesky and writes them into the page
│       ├── health.js          ← myHealth, "Today" (the health status)
│       ├── symptoms.js        ← myHealth, "My symptoms": your reports over time, with the episodes
│       ├── ownmap.js          ← myHealth, "My symptoms": the map of where you had them (your own reports only)
│       ├── heatsurface.js     ← The heat surface both report maps are drawn with
│       ├── auth.js            ← The sign-in page
│       ├── profile.js         ← myHealth, "My allergy data": allergy profile, password change, account deletion
│       ├── navbar.js           ← The site header (one script draws it on every page), with the language
│       │                        switch (EN | GR) + alert / demo banners
│       ├── report.js          ← Handles form submission + where the report was made (GPS, or a chosen city)
│       ├── forecast.js        ← "Your forecast": personal risk for the next 3 days
│       ├── correlations.js    ← "Symptoms and environment": the correlation results, the delays
│       │                        side by side, combinations with temperature / humidity
│       └── dashboard.js       ← myHealth, "Environment": draws the charts
│
├── docker/                    ← Run everything with one command
│   ├── docker-compose.yml     ← Starts Flask + MongoDB + nginx together
│   ├── Dockerfile.backend     ← How to build the backend container
│   ├── README.md               ← Docker-specific notes (env vars, ports)
│   └── mongo-init/init.js     ← Sets up the database on first run
│
└── data_collection/           ← Fetches real environmental data
    ├── open_meteo_fetcher.py   ← Weather + air quality + pollen (grains/m3) from Open-Meteo
    ├── google_pollen_fetcher.py ← Daily pollen UPI (0-5) from the Google Pollen API (primary source)
    ├── pollen_source.py         ← Normalizes both providers; Google primary, Open-Meteo fallback
    ├── mongo_importer.py        ← Imports combined CSVs into MongoDB
    ├── scheduler.py             ← The scheduled collector: city passes, the two Greece-wide grid passes
    │                              (air quality, weather), the hourly stations pass
    ├── grid_fetcher.py          ← Open-Meteo for every cell of the Greece grid (the map)
    ├── grid_store.py            ← Stores the grid as hourly / daily frames in MongoDB
    ├── greece_grid.json         ← The 0.1° grid over Greece (2,955 cells, generated, committed)
    ├── make_grid.py             ← Builds the grid and frontend/data/greece.geojson from Natural Earth
    ├── make_regions.py          ← Builds the prefecture layer (map files + which cells make up each prefecture)
    │                              from Eurostat/GISCO boundaries
    ├── station_fetcher.py       ← Measured PM10/PM2.5 at the Greek monitoring stations (OpenAQ; adapter slot for NOA)
    ├── station_store.py         ← Stores stations and their hourly observations in MongoDB
    ├── probe_stations.py        ← Diagnostic: what the station provider returns for Greece (no database)
    ├── collector_config.json    ← Schedule, scope, grid and station settings (no secrets)
    ├── tests/                    ← Unit tests (HTTP mocked)
    ├── README.md                 ← Data-collection-specific notes (hybrid pollen source, grid, scale mapping)
    ├── requirements.txt
    ├── requirements-dev.txt      ← pytest, mongomock, shapely
    └── output/                ← CSVs and JSON saved here after each fetch
```

---

## How to Run It (Step by Step)

There are two ways. **Docker is the easiest** — it handles everything automatically.
The manual method is better if you want to develop and see code changes instantly.

---

### Option A — Docker (Recommended, easiest)

Docker runs all three services (database, backend, frontend) together with a single command.

**Step 1 — Install Docker Desktop**

Download and install Docker Desktop from https://www.docker.com/products/docker-desktop/

After installation, open Docker Desktop and make sure it's running (you'll see the
whale icon in your taskbar). You don't need to create an account.

**Step 2 — Open a terminal in the right folder**

Open PowerShell (or Windows Terminal) and navigate to the `docker` folder:

```powershell
cd path\to\th-allergymap\docker
```

For example, if your project is on the Desktop:
```powershell
cd C:\Users\YourName\Desktop\th-allergymap\docker
```

**Step 3 — Start everything**

```powershell
docker compose up --build
```

The first time you run this, it will download the necessary images and build the
backend. This can take 2–5 minutes. You'll see logs scrolling — that's normal.

When you see a line like `Listening at: http://0.0.0.0:5000`, it's ready.

**Step 4 — Open the app**

| What              | URL                           |
|-------------------|-------------------------------|
| The website       | http://localhost:8080         |
| Backend API       | http://localhost:5000/health  |
| MongoDB           | localhost:27017               |

**Step 5 — Stop everything**

Press `Ctrl + C` in the terminal, then run:
```powershell
docker compose down
```

> Your data in MongoDB is preserved between restarts because it's stored in a Docker volume.

---

### Option B — Run Locally (for development)

Use this if you want to edit code and see changes without rebuilding Docker.

**Requirements:**
- Python 3.11 or 3.12 — download from https://www.python.org/downloads/
  (check "Add Python to PATH" during installation)
- MongoDB Community Server — download from https://www.mongodb.com/try/download/community
  Install it and make sure the MongoDB service is running (it starts automatically on Windows)

**Step 1 — Set up the backend**

Open PowerShell and run these commands one by one:

```powershell
# Go to the backend folder
cd path\to\th-allergymap\backend

# Create a virtual environment (an isolated Python workspace)
python -m venv .venv

# Activate it (you need to do this every time you open a new terminal)
.venv\Scripts\activate

# Install the required packages
pip install -r requirements.txt

# Create your local config file (copy the example)
copy .env.example .env
# Then edit .env and set GOOGLE_POLLEN_API_KEY (get one at
# https://console.cloud.google.com/apis/library/pollen.googleapis.com).
# Leave it blank to run on Open-Meteo pollen data only.
```

**Step 2 — Start the backend server**

```powershell
python run.py
```

You should see:
```
 * Running on http://0.0.0.0:5000
 * Debug mode: on
```

**Step 3 — Open the app**

The Flask server also serves the pages, so open http://localhost:5000 in your
browser. Use this address rather than a separate static server (for example
`python -m http.server`): sign-in relies on a cookie that the browser only
sends when the pages and the API share one address.

Sign-up codes are printed in this terminal (`MAIL_BACKEND=console`). To have
them emailed instead, see **Where the codes go** under *Accounts and sign-in*.

---

---

## Deploying it publicly

The stack runs as **one web service plus a hosted database**. Flask serves the
frontend and the API from the same origin (`backend/app/routes/site.py`), so a
deployment is a single container — and the browser never makes a cross-origin
request, which takes CORS out of the deployed system entirely. Locally, nginx
reproduces that shape by proxying `/api` to the backend container, so
development and production behave the same instead of differing in a way that
only shows up after deploying.

`render.yaml` describes the service for [Render](https://render.com); any host
that runs a Dockerfile will do. The database is **MongoDB Atlas** rather than a
Mongo container, for one reason: a free web service has no persistent disk, so
a database inside the container would be wiped on every deploy, taking the
collected environmental series with it.

**Steps**

1. Create a free MongoDB Atlas cluster (M0, 512 MB — the current dataset is
   about 25 MB). Add a database user, and allow network access from the
   service. A free Render service has no fixed outbound IP, so that means
   `0.0.0.0/0`; the connection string is then the only credential, which is why
   it must never be committed and should be rotated if it leaks.
2. Create a Blueprint on Render pointing at this repository. It reads
   `render.yaml` and builds `docker/Dockerfile.backend`.
3. Set the secrets in the Render dashboard, not in the repo:
   `MONGO_URI` (the Atlas connection string), `GOOGLE_POLLEN_API_KEY`,
   `RESEND_API_KEY` and `MAIL_FROM` (see **Email** below). `SECRET_KEY` is
   generated by Render; `SESSION_COOKIE_SECURE=true` and
   `MAIL_BACKEND=resend` are already set in `render.yaml`.
4. Indexes need no manual step: the backend creates them when it starts
   (`backend/app/db_indexes.py`), on Atlas as on a local container.
5. Load the environmental history into Atlas by pointing the collector's
   `MONGO_URI` at it and running the backfill described above.
6. If the database was used before accounts existed (September 2026), remove
   the leftovers of the old anonymous-device model once. The script only counts
   until you add `--apply`:
   ```bash
   cd backend
   python scripts/cleanup_device_identity.py --mongo-uri "<your Atlas connection string>"
   python scripts/cleanup_device_identity.py --mongo-uri "<your Atlas connection string>" --apply
   ```

**Email.** Sign-up and password reset email a 6-digit code. The deployed site
sends it through [Resend](https://resend.com)'s HTTPS API, because Render's free
tier blocks outbound SMTP (ports 25, 465 and 587). Resend only delivers to
other people's inboxes from a domain you have verified with it, so:

1. Buy or use a domain, add it in the Resend dashboard, and create the DNS
   records Resend lists.
2. Create an API key and set `RESEND_API_KEY` on Render.
3. Set `MAIL_FROM`, for example `AllergyMap <no-reply@your-domain.gr>`.
4. Optionally set `APP_BASE_URL` (the site's public address) so emails link back
   to it.

Until the key and sender are set, the map and dashboard work, and sign-up and
password reset answer "email sending is not set up". The free Resend plan
allows 100 emails a day. (On your own machine, Gmail needs no domain: see
**Where the codes go** under *Accounts and sign-in*.)

**What the free tier costs you.** A free Render service sleeps after roughly
15 minutes of inactivity, so the first visit after a quiet period waits half a
minute for the container to wake. That is fine for collecting reports and
awkward during a live demonstration — worth keeping a browser tab warm before
presenting, or moving to a paid instance for the day.

**The collector does not run on the free tier** (scheduled jobs are a paid
feature there). Until that is arranged it keeps running wherever it runs today
— a laptop with `docker compose up collector` and `MONGO_URI` pointed at Atlas
does the job, and a scheduled GitHub Actions workflow is the free alternative.


## Loading Real Environmental Data

The `data_collection` folder fetches weather, air quality, and pollen data for
10 Greek cities and imports it into MongoDB. Pollen uses a **hybrid source**:
[Google's Pollen API](https://developers.google.com/maps/documentation/pollen)
is primary (daily 0-5 Universal Pollen Index per plant), and
[Open-Meteo](https://open-meteo.com/) is the fallback + historical/archive
source (hourly grains/m3, no API key needed) — see
`data_collection/README.md` for the full selection rule and why both values
are kept side by side instead of converted.

**Run it:**

```powershell
cd path\to\th-allergymap\data_collection

# Install dependencies (only needed once)
pip install -r requirements.txt

# Weather + air quality + Open-Meteo pollen, forecast, all Greek cities
python open_meteo_fetcher.py --mode forecast

# Or fetch the last 30 days of data
python open_meteo_fetcher.py --mode past --days 30

# Or fetch a specific city
python open_meteo_fetcher.py --city Athens --mode forecast

# Google Pollen UPI forecast (needs GOOGLE_POLLEN_API_KEY; 5-day cap)
python google_pollen_fetcher.py

# Import into MongoDB (Google pollen primary by default, auto-falls back to
# Open-Meteo for out-of-window/historical dates or if the key is unset)
python mongo_importer.py
# Or fetch + import in one step:
python open_meteo_fetcher.py --mode forecast --push-to-mongo
```

Output files (CSV + JSON) are saved to `data_collection/output/`.

### Keeping it collecting automatically

The commands above are one-off fetches. For a continuous record, use the
scheduled collector instead:

```bash
cd data_collection

# One-off historical load: 92 days is Open-Meteo's retroactive limit for
# pollen and dust. Run this once, before anything else.
python scheduler.py --backfill 92

# The weather endpoint only reaches back ~70 days, so the oldest weeks come
# back with null temperature and humidity. Close that gap from the archive:
python scheduler.py --fill-weather 2026-05-26 2026-06-19

# Then let it run on a schedule (twice daily by default)
python scheduler.py
```

Under Docker this is the `collector` service and starts with the stack —
nothing extra to run. Google's Pollen API is forecast-only with no historical
endpoint, so its daily UPI values exist only if something captured them on the
day; that is the collector's main job. Configuration lives in
`data_collection/collector_config.json`; see `data_collection/README.md`.

Once a day the collector also runs the **grid pass**: the map's allergen and
particle variables (six pollen species, dust, PM10, PM2.5) for all 2,955
cells of a 0.1° grid over Greece, stored as one frame per variable and hour
(`env_grid_hourly`) and per Europe/Athens day (`env_grid_daily`). Once a day
the **weather grid pass** does the same for air temperature and relative
humidity. A pass whose time went by while the collector was off or the
machine asleep is caught up when it starts or wakes. The map's months-back
view needs daily frames from before the collector started:

```bash
# Daily grid history for a range of past days: one chunk per run (7 days
# beside the two daily passes, 13 with the weather pass off), sized to stay
# within the daily Open-Meteo allowance. Exits with code 3 and prints the
# command for the next day.
python scheduler.py --grid-backfill 2026-05-01 2026-10-31
```

The grid data is the CAMS European model at its native 0.1° (~10 km); see
`data_collection/README.md`, *Greece-wide grid*, for what that means for the
map.

---

## API Endpoints

Once the backend is running, you can test these in your browser or with a tool like Postman:

| Method | URL                              | What it does                                  |
|--------|----------------------------------|-----------------------------------------------|
| GET    | `/health`                        | Check if the server is running                |
| POST   | `/api/auth/register`             | Start sign-up: emails a 6-digit code          |
| POST   | `/api/auth/verify-email`         | Finish sign-up with the code and the password; signs in |
| POST   | `/api/auth/login`                | Sign in with email and password               |
| POST   | `/api/auth/logout`               | Sign out on this browser                      |
| GET    | `/api/auth/me`                   | The signed-in account, or `null`              |
| POST   | `/api/auth/forgot-password`      | Email a password-reset code                   |
| POST   | `/api/auth/reset-password`       | Set a new password with the code; signs in    |
| POST   | `/api/auth/change-password`      | Change the password (signed in)               |
| GET    | `/api/profiles/allergens`        | The allergens a participant can declare + the severity scale |
| GET    | `/api/profiles/me`               | Your allergy profile (signed in)              |
| PUT    | `/api/profiles/me`               | Create or replace it                          |
| DELETE | `/api/profiles/me`               | Delete it, keeping the account                |
| GET    | `/api/profiles/me/risk`          | Your risk for today and the next 3 days, with the first alert day; personalised by your reports once you have 10 days of them (signed in; `?city=`) |
| DELETE | `/api/users/me`                  | Delete your account (password required; `?delete_reports=true` to drop the reports too) |
| POST   | `/api/reports/`                  | Submit a symptom report (signed in): `lat` + `lon` (exact position), the VAS answers `vas` (0-12), `at_work`, and the six `symptoms` |
| GET    | `/api/reports`                   | Recent reports without personal fields (`?city=Athens&days=30&limit=50`); a report belongs to the city nearest to its coordinates |
| GET    | `/api/reports/me/summary`        | Your own symptom reports over a period: how many, mean and highest severity, the last 7 days against the 7 before, each symptom's mean, one figure per report day for every question, and the episodes (when symptoms started, peaked and dropped) (signed in; `?days=30`, up to 365, or `?from=2026-11-01&to=2026-11-30`) |
| GET    | `/api/reports/me/map`            | Where you had your symptoms: your own reports of the same period per area, with their number and mean score, down to areas of about 56 m (signed in; the period of `/me/summary`, and `&measure=overall&zoom=6`) |
| GET    | `/api/reports/heatmap`           | GeoJSON of report positions (rounded to ~1 km) and severity |
| GET    | `/api/reports/crowd`             | The symptom reports map (crowdsensing): reports per cell with their number (density) and mean score (intensity). `?hours=168&measure=overall&zoom=6&bbox=&simulated=1`; `?from=2026-11-23&to=2026-11-25` in place of `hours` for a range of whole days |
| GET    | `/api/reports/crowd/cell`        | Every VAS question for the cell of one position (`?lat=&lon=&zoom=`, and the same period as `/crowd`) |
| GET    | `/api/env/map`                   | One value per city and allergen for the landing map (`?offset_hours=0`, `24`, `48`) |
| GET    | `/api/env/latest`                | Latest environmental data for each city       |
| GET    | `/api/env/city/Athens`           | Time series for Athens (`?days=7`, or `?start_date=&end_date=YYYY-MM-DD`) |
| GET    | `/api/env/capabilities`          | The range of hours the collection holds (for the dashboard's date pickers), plus the providers' own limits |
| GET    | `/api/env/grid`                  | The Greece-wide grid behind the map: its cells, the eleven variables with the scale each is read on, the three map categories, the 52 prefectures, and which hours and days are stored for each variable |
| GET    | `/api/env/grid/times`            | The hours (or days) stored for one variable (`?variable=olive_pollen&kind=hourly`, or `daily`) |
| GET    | `/api/env/grid/hourly`           | One hourly frame: a value per grid cell and per prefecture (`?variable=olive_pollen&at=2026-11-06T17:00:00Z`; default now) |
| GET    | `/api/env/grid/daily`            | One daily frame, the day's mean or maximum per cell and per prefecture (`?variable=dust&date=2026-11-05&stat=mean`, or `max`); with `&to=2026-11-11`, one frame for the whole range of days |
| GET    | `/api/env/grid/point`            | Every variable at one point, with its level on the published scale, its prefecture, the nearest city and the nearest measuring station within 30 km (`?lat=38.05&lon=23.83&at=...`) |
| GET    | `/api/env/grid/region`           | Every variable over one prefecture: its mean and its highest cell, at one hour (`?id=EL300&at=...`; default now) or on one day (`?id=EL300&date=2026-11-05`), or over a range of days (`&to=2026-11-11`) |
| GET    | `/api/status`                    | The environmental health status of one city today: every factor's daily mean against its published scale, the highest level reached and what drives it, yesterday and the next three days (`?city=Athens`) |
| GET    | `/api/env/stations`              | The monitoring stations measuring one variable, each with its measured hourly mean for one hour and the model value of its grid cell (`?variable=pm10&at=2026-11-09T12:00:00Z`; default now; 3-hour window) |
| GET    | `/api/env/stations/<id>`         | One station's metadata and an hourly series of measured and modelled values, oldest first (`/api/env/stations/openaq:2162?variable=pm10&hours=168`; 24-720) |
| GET    | `/api/env/stations/evaluation`   | Measured against modelled over the last days, per station and overall: n, means, bias, MAE, RMSE, Pearson r. Hour by hour (`?variable=pm10&days=30`; 1-180) or on daily means over Europe/Athens days with a per-day series (`?variable=pm10&resolution=daily&days=180`; 1-200); stations without a pair are left out unless `&include_empty=1` |
| GET    | `/api/correlations`              | Symptoms vs environment: every variable against one symptom (`?city=` keeps the reports made in that city, judged from their coordinates) |
| GET    | `/api/correlations/lags`         | The same analysis at 0/3/6/12/24-hour exposure lags |
| GET    | `/api/correlations/combinations` | Mean severity per allergen band × temperature or humidity band |
| GET    | `/api/correlations/me`           | Restricted to the allergens this participant declared |
| GET    | `/api/correlations/me/lags`      | The lag comparison over your own reports (signed in) |
| GET    | `/api/correlations/me/combinations` | The band table over your own reports (signed in) |

Routes marked "signed in" need the session cookie that sign-in sets. See
**Accounts and sign-in** below.

**Example — sign in and submit a test report** (the cookie jar keeps the session):
```bash
curl -c cookies.txt -H "Content-Type: application/json" \
  -d '{"email":"you@example.com","password":"your password"}' \
  http://localhost:5000/api/auth/login
curl -b cookies.txt -H "Content-Type: application/json" \
  -d '{"lat":37.98,"lon":23.73,"vas":{"overall":8,"rhinitis":9,"asthma":0,"conjunctivitis":5},"symptoms":{"sneezing":7,"cough":3}}' \
  http://localhost:5000/api/reports/
```

Scores run from 0 to 12, the scale of the Allergymap VAS tool. Without a
position, a client may send a city instead of `lat` and `lon`
(`{"city":"Athens","symptoms":{...}}`): it must be one of the ten collected
cities, and the report is placed at that city's reference point.

**The symptom reports map.** The map's toolbar switches between
*Environment* and *Symptom reports*: where participants reported symptoms,
coloured by the mean score and more opaque where there are more reports. To
see it working before there are participants, write a simulated crowd
(labelled as simulated on the map, and kept out of every analysis):

```bash
cd docker
docker compose run --rm backend python scripts/seed_crowd_reports.py            # 100 000 simulated reports
docker compose run --rm backend python scripts/seed_crowd_reports.py --fill     # later: add reports to the days since, keep the rest
docker compose run --rm backend python scripts/seed_crowd_reports.py --remove   # delete them
```

---

## Accounts and sign-in

The map and the news are open to everyone. myHealth is a participant's own
page: without an account it shows no data, only what the page is and a
*Sign up* button. Reporting symptoms needs an account too. An **account is
an email address and a password.**

- **Sign-up** checks the address and the password, then emails a 6-digit code.
  The account is created only when the code comes back, together with the
  password, so nobody can open an account on someone else's address.
- **Sign-in** creates a session. The browser holds a random token in an
  HttpOnly cookie that scripts cannot read, and the database stores only a
  hash of it. Signing out, resetting the password or deleting the account ends
  the session immediately.
- **Forgot password** emails a code that sets a new password and signs out
  every other device.
- **Privacy.** Sign-up and password reset answer the same way whether or not
  an address is registered, and public report listings never contain who
  reported, their notes or their exact position. Deleting the account keeps
  the reports in the dataset without any link to the person, unless they ask
  for the reports to be deleted as well.
- **Limits.** Sign-in pauses after 5 wrong passwords for an address, and codes
  are limited to one a minute and five an hour per address.

**Where the codes go.** `MAIL_BACKEND` decides:

| `MAIL_BACKEND` | What happens to a code | Meant for |
|---|---|---|
| `console` (default) | printed in the backend log, not emailed; the sign-up page says so | reviewing the project, with no email account |
| `smtp` | emailed through a mail server, e.g. a Gmail address with an app password | running the stack on your own machine |
| `resend` | emailed through Resend's HTTPS API, from a domain you own | the deployed site (see *Deploying it publicly*) |

To have the codes emailed from a Gmail address:

1. Turn on 2-Step Verification for the Google account, then create an app
   password at https://myaccount.google.com/apppasswords. It is 16 letters,
   works only for sending through this app, and can be revoked there.
2. Add to `docker/.env` (or `backend/.env` when running without Docker):
   ```bash
   MAIL_BACKEND=smtp
   SMTP_USERNAME=your.address@gmail.com
   SMTP_PASSWORD=abcdefghijklmnop   # the app password, not the Gmail password
   ```
3. Rebuild the backend and send yourself a test email. The script sends in the
   foreground and prints the mail server's answer, so a mistake (a rejected
   password, say) shows up at once instead of only in the log:
   ```bash
   cd docker
   docker compose up -d --build backend
   docker compose exec backend python scripts/send_test_email.py your.address@gmail.com
   ```

Other mail servers work through `SMTP_HOST`, `SMTP_PORT` and `SMTP_SECURITY`
(`starttls` on port 587, `ssl` on 465). A personal Gmail account sends at most
500 emails a day. SMTP does not work on Render's free tier, which blocks
outbound SMTP ports; that is why the deployed site uses Resend.

Until September 2026 a participant was an anonymous browser identified by a
random device id (with an optional username account and a "transfer code" to
move between devices). That model was replaced by email accounts;
`backend/scripts/cleanup_device_identity.py` removes what it left behind.

`backend/README.md` documents the endpoints, the rules and the erasure
semantics; `frontend/README.md` documents the browser side.

---

## Tech Stack

| Layer        | Technology                                      |
|--------------|-------------------------------------------------|
| Backend      | Python 3.12, Flask 3, Flask-PyMongo             |
| Database     | MongoDB 7 (with 2dsphere geo indexes)           |
| Frontend     | Vanilla JS, MapLibre GL JS, Chart.js            |
| Container    | Docker Compose (Flask + MongoDB + nginx)        |
| Data source  | Google Pollen API (primary pollen) + Open-Meteo (weather + air quality + fallback/historical pollen) |

---

## Troubleshooting

**"Docker is not recognized"** → Docker Desktop is not running. Open it from the Start menu first.

**"Port 5000 is already in use"** → Something else is using that port. In `docker-compose.yml`,
change `"5000:5000"` to `"5001:5000"` and access the backend at http://localhost:5001.

**"ModuleNotFoundError"** → Your virtual environment isn't activated. Run `.venv\Scripts\activate` again.

**The sign-up code never arrives by email** → With the default
`MAIL_BACKEND=console` nothing is emailed: the code is in
`docker compose logs backend`. To receive it by email, set up Gmail as described
in *Accounts and sign-in*, then run
`docker compose exec backend python scripts/send_test_email.py you@example.com`:
it prints the mail server's reason if the message is refused. Also check the spam folder.

**MongoDB won't connect** → If running locally, make sure the MongoDB service is running.
Open Services (Win+R → `services.msc`) and check that "MongoDB" is started.
