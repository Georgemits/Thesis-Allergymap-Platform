# backend

Flask REST API for AllergyMap (symptom reports, environmental data, allergy profiles, the personal risk forecast).

## Structure

```
backend/
├── run.py                 ← python run.py  (dev server, port 5000; also serves the pages)
├── requirements.txt
├── requirements-dev.txt   ← + mongomock, for the route-level tests
├── .env.example            ← copy to .env before running
├── scripts/
│   ├── cleanup_device_identity.py ← removes leftovers of the pre-account model (dry run by default)
│   ├── evaluate_personal_model.py ← simulated participants on the real env data: personal model vs profile rule
│   ├── seed_demo_account.py       ← creates / resets the labelled demo account (simulated reports)
│   ├── simulated_participants.py  ← the simulated-participant model both scripts share
│   └── send_test_email.py         ← sends one email with the current settings and prints the server's answer
└── app/
    ├── __init__.py         ← app factory: config check, ProxyFix, cross-site check, security headers, blueprints
    ├── config.py            ← env-var driven config (loads backend/.env via python-dotenv) + check_config()
    ├── extensions.py        ← MongoDB (flask-pymongo) connection
    ├── db_indexes.py        ← every MongoDB index, created on startup (drops the obsolete device-model ones)
    ├── models/               ← document schema docstrings (not ORM models)
    │   ├── report.py         ← symptom report + build_report()
    │   ├── user.py           ← account (email + password hash) + validation + public_user()
    │   ├── allergy_profile.py ← allergen catalogue + severity validation
    │   └── env_snapshot.py    ← weather/pollen/air_quality snapshot schema
    ├── routes/
    │   ├── health.py         ← GET /health
    │   ├── auth.py           ← /api/auth/register, verify-email, login, logout, me, forgot-password, reset-password, change-password
    │   ├── users.py          ← DELETE /api/users/me (erase the account)
    │   ├── profiles.py       ← GET/PUT/DELETE /api/profiles/me, GET /api/profiles/me/risk, GET /api/profiles/allergens
    │   ├── correlations.py   ← GET /api/correlations[/lags|/combinations|/me|/me/lags|/me/combinations]
    │   ├── reports.py        ← POST/GET /api/reports, GET /api/reports/me/summary and /me/map (a participant's own reports), /heatmap, /crowd and /crowd/cell (the symptom reports map)
    │   ├── env_data.py       ← GET /api/env/latest, /city/<city>, /capabilities, /map
    │   ├── grid.py           ← GET /api/env/grid[/times|/hourly|/daily|/point|/region] (the Greece-wide map frames)
    │   ├── stations.py       ← GET /api/env/stations[/<id>|/evaluation] (measured values at the monitoring stations)
    │   ├── status.py         ← GET /api/status (a city's environmental health status today)
    │   └── site.py           ← serves frontend/ from the same origin
    ├── data/
    │   └── greece_regions.json ← which grid cells make up each prefecture (written by data_collection/make_regions.py)
    ├── services/             ← no Flask, no MongoDB, directly testable
    │   ├── statistics.py      ← Pearson, Spearman, p-values (no SciPy at runtime)
    │   ├── correlation.py     ← report↔snapshot pairing, lags, combination tables
    │   ├── timeseries.py      ← hourly snapshots → local days; lag / 3-day / weekly-change features
    │   ├── risk.py            ← risk score: published pollen / air-quality scales × declared severity
    │   ├── personal_model.py  ← per-participant logistic regression learned from their reports, blended with the risk score
    │   ├── map_snapshot.py    ← what the landing map shows for a given hour (the ten cities)
    │   ├── crowd_map.py       ← the symptom reports map: reports into cells, mean score and count per cell
    │   ├── grid_frames.py     ← the grid frames: decoding, the scales and categories, cell lookup, payloads
    │   ├── regions.py         ← one value per prefecture from a frame: area-weighted mean and highest cell
    │   ├── health_status.py   ← a city's day read against the published scales: level of the day, per-factor lines, outlook
    │   ├── symptom_summary.py ← a participant's own reports over a period: counts, means, one figure per day, and the episodes
    │   ├── own_map.py         ← a participant's own map: their reports of a period per area, down to about 56 m
    │   ├── station_frames.py  ← station observations: the hour's measurement, the model value of the station's cell, agreement statistics
    │   ├── otp.py             ← 6-digit email codes: generation, keyed hashing, expiry rules
    │   ├── sessions.py        ← session tokens and their stored form
    │   └── mailer.py          ← email texts in English and Greek + console / SMTP / Resend / memory backends
    └── utils/
        ├── auth.py            ← sessions on requests, @login_required
        ├── language.py        ← the language a request asks for (Accept-Language), for the emails
        ├── throttle.py        ← MongoDB-backed attempt counters
        ├── geo.py             ← haversine distance, nearest_city(), the 10 cities
        ├── serialization.py   ← explicit-UTC timestamps in responses
        └── validation.py       ← parse_date_range() -- start_date/end_date validation for env_data.py
```

## Configuration

All config comes from environment variables (never hard-coded), loaded from
`backend/.env` via `python-dotenv` in `config.py`:

| Variable                | Default                                    | Notes |
|--------------------------|---------------------------------------------|-------|
| `FLASK_ENV`               | `development`                               | selects `DevelopmentConfig` / `ProductionConfig` (`testing` is for the test suite) |
| `SECRET_KEY`               | `dev-secret-key`                            | keys the stored email-code hashes. **Must** be a long random value on an HTTPS deployment: the app refuses to start with a placeholder when `SESSION_COOKIE_SECURE` is on |
| `MONGO_URI`                | `mongodb://localhost:27017/allergymap`      | |
| `GOOGLE_POLLEN_API_KEY`    | `""` (empty)                                | primary pollen source; empty = Open-Meteo-only fallback everywhere. See `data_collection/README.md` for the full hybrid-source explanation. |
| `SESSION_COOKIE_SECURE`    | `false`                                     | `true` on the deployed (HTTPS) site; `false` for plain `http://localhost` |
| `SESSION_LIFETIME_DAYS`    | `14`                                        | how long a sign-in lasts |
| `TRUSTED_PROXY_COUNT`      | `0`                                         | reverse proxies in front of Flask (1 behind nginx or Render). Used for the client address the limits count |
| `MAIL_BACKEND`             | `console`                                   | `console` prints emails to the log; `smtp` sends them through a mail server (e.g. Gmail, locally); `resend` through Resend's API (deployment) |
| `SMTP_USERNAME`            | `""`                                        | required for `smtp`: the login, e.g. the Gmail address |
| `SMTP_PASSWORD`            | `""`                                        | required for `smtp`: for Gmail an app password (https://myaccount.google.com/apppasswords), never the account password; the spaces Google shows are ignored |
| `SMTP_HOST`                | `smtp.gmail.com`                            | |
| `SMTP_PORT`                | `587`                                       | |
| `SMTP_SECURITY`            | `starttls` (`ssl` when the port is 465)     | `starttls` or `ssl`; plain-text SMTP is refused |
| `RESEND_API_KEY`           | `""`                                        | required for `resend` |
| `MAIL_FROM`                | `""`                                        | required for `resend`, e.g. `AllergyMap <no-reply@your-domain.gr>` (domain verified in Resend); with `smtp` it defaults to `AllergyMap <SMTP_USERNAME>` |
| `MAIL_ASYNC`               | `true`                                      | send on a background thread (see "Not revealing who has an account") |
| `APP_BASE_URL`             | `""`                                        | public site address, for links in emails |
| `ENSURE_INDEXES`           | `true`                                      | create MongoDB indexes on startup |

```bash
cp .env.example .env   # then fill in real values; .env is gitignored
```

## Running

```bash
pip install -r requirements.txt
python run.py                 # http://localhost:5000 -- pages and API
```

Open the pages from the same address as the API (http://localhost:5000 here,
http://localhost:8080 through the Docker nginx). The session cookie is only sent
to the origin that set it, so a frontend served from a different port cannot
sign in.

## Accounts and sessions

Until September 2026 a participant was an anonymous *device*: a random UUID in
the browser's `localStorage`, sent in an `X-Device-Id` header, with optional
username accounts on top and a "transfer code" (the UUID itself) to move to
another device. That model had a structural weakness: the device id was the
only credential, and `GET /api/reports` returned it in every report, so anyone
could read another participant's credential and act as them. It was replaced by
ordinary accounts.

**An account is an email address and a password** (`app/models/user.py`).
Reporting symptoms, keeping an allergy profile and the personal correlation
view require one; the map and every public data route do not. The myHealth
page opens only for a signed-in participant (`frontend/README.md`,
"myHealth"); the public routes it also reads (a city's status, the
environment series, the correlations over all participants) stay public,
because they hold nobody's own data.

### Signing up

1. `POST /api/auth/register {email, password}` validates both and emails a
   6-digit code. **No account is created yet.**
2. `POST /api/auth/verify-email {email, code, password}` creates the account
   from the password that arrives *with the code*, and signs the person in.

Storing the password at step 1 would let someone register another person's
address with a password of their choosing and wait for the owner to type in
the code they receive -- the owner would be confirming an account the attacker
can sign in to. Because a `users` document exists only for a confirmed address,
there is also no "unverified account" state to manage.

### Sessions

Signing in creates a session (`app/services/sessions.py`,
`app/utils/auth.py`): a 256-bit random token goes to the browser in the
`allergymap_session` cookie (`HttpOnly`, `SameSite=Lax`, `Secure` on HTTPS);
the `sessions` collection stores only its SHA-256 and expires it through a TTL
index. Chosen over a signed token (JWT) because a stored session can be
revoked: signing out deletes it, a password reset deletes all of the account's
sessions, a password change deletes all the others, and deleting the account
deletes every one. Each sign-in issues a fresh token, so a value planted in the
browser beforehand never becomes a session.

Every per-participant route uses `@login_required`, which puts the account on
`g.user` and its id (the string form of `users._id`) on `g.user_id`. **Any new
per-participant route (risk score, alerts) must do the same, identify the
participant only by `g.user_id`, and add its collection to the erasure handler
in `routes/users.py`.**

### Email codes

`app/services/otp.py`: six digits from `secrets`, valid for 10 minutes, dead
after 5 wrong tries, one active code per address and purpose (a new code
replaces the old). The database keeps an HMAC of the code keyed with
`SECRET_KEY` and bound to the address and the purpose, so a leaked database
does not reveal codes and a sign-up code cannot reset a password. Codes go out
through `app/services/mailer.py`: printed to the log with
`MAIL_BACKEND=console`, sent through a mail server with `smtp` (e.g. Gmail and
an app password, for the stack on one's own machine), sent through Resend's
HTTPS API with `resend` (the deployed site: Render's free tier blocks SMTP).
The 202 answer carries `delivery: "log"` under `console`, so the sign-in page
can say where codes go instead of promising an email.
`python scripts/send_test_email.py you@example.com` sends one message in the
foreground and prints the server's answer: sign-up sends on a background
thread, so a refused message otherwise shows up only in the log.

**The emails are in English or in Greek.** The site has both languages, and
its pages translate their own texts and this backend's error messages in the
browser (see *Languages* in `frontend/README.md`). An email is the one text
the backend writes that no page can translate afterwards, so the three
messages (verification code, password reset code, "you already have an
account") exist in both languages in `mailer.TEXTS`. Which one is sent is
decided by the request that causes it: `frontend/js/api.js` sends the
participant's choice of language with every request in the standard
`Accept-Language` header, and `app/utils/language.py` reads it
(`request_language()`: Greek when the header prefers Greek to English,
English otherwise, also for a client that sends no header). Nothing about
the language is stored with the account. The English messages are, to the
byte, what was sent before; the Greek ones follow the site's wording
("κωδικός πρόσβασης" for a password, "κωδικός" for the emailed code) and
carry `lang="el"` in their HTML. The status and the body of the answer are
the same in both languages.

### Not revealing who has an account

- `register` and `forgot-password` answer identically for any valid address.
  A registered address receives a "you already have an account" email instead
  of a code, which only its owner can read.
- Emails are sent on a background thread (`MAIL_ASYNC`), so a request that sends
  one takes as long as a request that does not.
- `login` gives one message for "no such account" and "wrong password", and
  spends the same scrypt work on both (a dummy hash for unknown addresses).

### Limits (`app/utils/throttle.py`)

Counters live in MongoDB (`rate_limits`, TTL-expired) because gunicorn runs two
worker processes; in-memory counters would give an attacker two budgets.
Addresses and IPs are stored hashed.

| What | Limit | Answer |
|---|---|---|
| Wrong passwords per address | 5 per 15 min | 429 + `Retry-After` |
| Wrong passwords per client | 30 per 15 min | 429 |
| Codes per address | 1 per minute (silently), 5 per hour | 202 / 429 |
| Codes per client | 30 per hour | 429 |
| Wrong codes per client | 30 per 15 min (plus 5 per code) | 429 |
| Wrong current password (change password, delete account) | 5 per 15 min per account | 429 |

### Request checks

- **Cross-site requests.** Besides `SameSite=Lax`, every `POST`/`PUT`/`PATCH`/
  `DELETE` to `/api/` must come from this site: its `Origin` (or `Referer`) host
  must match the request's host. Requests with neither header are not from a
  web page and are allowed (curl, tests). There is no CORS configuration at all:
  the pages and the API share one origin.
- **Security headers** on every response: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`
  (stricter would stop OpenStreetMap serving the map tiles, which requires a
  Referer). Account and `/me` responses are `Cache-Control: no-store`.
- `password_hash` never leaves the API: responses go through
  `app.models.user.public_user`, a whitelist.

### Endpoints

| Endpoint | Purpose |
|---|---|
| `POST /api/auth/register` | Check email + password, email a code. 202 for any valid address; 400 invalid; 429 limit; 503 when email sending is not configured. |
| `POST /api/auth/verify-email` | Email + code + password → account created, signed in (201). 400 wrong/expired code; 409 address already registered. |
| `POST /api/auth/login` | Email + password → signed in (200). 401 on any failure; 429 limit. |
| `POST /api/auth/logout` | End this browser's session. |
| `GET /api/auth/me` | `{"user": {...}}`, or `{"user": null}` when signed out (not a 401: every public page asks). |
| `POST /api/auth/forgot-password` | Email a reset code if the address has an account. 202 either way. |
| `POST /api/auth/reset-password` | Email + code + new password → password changed, all sessions ended, signed in. |
| `POST /api/auth/change-password` | Current + new password (signed in). Other sessions ended. |
| `DELETE /api/users/me` | Erase the account (password in the body): account, allergy profile, sessions and pending codes are deleted; symptom reports are **anonymised** (`user_id` unset) so the observations stay in the dataset. `?delete_reports=true` deletes them instead. |

`POST /api/reports` attributes the report to the signed-in account. A
`user_id` in the request body is ignored -- otherwise any client could submit
reports as another participant. `GET /api/reports` returns only `timestamp`,
`city`, `overall_severity` and `symptoms`; `/api/reports/heatmap` rounds
positions to two decimals (about a kilometre). `GET /api/reports/me/summary`
(signed in, `?days=30`, at most 365, or `?from=&to=`, `Cache-Control:
no-store`) summarises the participant's own reports for myHealth, and
`GET /api/reports/me/map` (signed in, the same period, `&measure=&zoom=`)
places them on the participant's own map; see "My symptoms" below.

**Where a report was made.** The body carries `lat` and `lon`: the browser's
position or, with `location_source: "pin"`, a pin the participant put on the
form's map. A client may still send a `city` (one of the ten collected
cities) instead; such a report is stored at that city's reference point. The
stored `city` is always a collected city -- the one nearest to the
coordinates, whatever the body says, or the one picked -- and
`location_source` records which case it was (`device`, `pin` or `city`). The
correlation analysis matches every report with its nearest city either way;
the symptom reports map uses the coordinates themselves. Coordinates
that are not numbers, not finite or off the globe, half a position, and a
missing or unknown city are a 400. Reports stored before October 2026 have no
`location_source`, and their `city` is whatever was typed in the old form.

`GET /api/reports` therefore does not filter on the stored `city`. With
`?city=` (one of the ten cities, anything else is a 400) it keeps the reports
whose coordinates are nearest to that city, the same rule as the correlation
views, and the `city` it returns is that collected city, never the typed text.
`?days=` (default 30, at most 400) is the window and `?limit=` (default 100,
at most 500) counts the reports that passed the city filter, newest first. The
dashboard's "Reports Severity" chart reads this with `days=30`.

### What a report holds: the VAS tool, 0 to 12

A report follows the VAS tool of the Allergymap papers (Kalogiros et al.
2018, Fig. 2; "A Complementary Sensing Platform for a holistic approach to
Allergic Rhinitis monitoring", Fig. 4 and section IV.A: "The scale ranges
from zero to twelve (0-12), where zero corresponds to the absence of
symptoms and twelve to a severe allergic outbreak"). `app/models/report.py`
holds the scale (`VAS_MAX = 12`) and the questions (`VAS_QUESTIONS`):

| Body | Stored as | Question |
|------|-----------|----------|
| `vas.overall` | `overall_severity` | Symptoms today? |
| `vas.rhinitis`, `vas.asthma`, `vas.conjunctivitis` | `vas.<same>` | Rhinitis / Asthma / Conjunctivitis (eyes) symptoms today? |
| `at_work` | `at_work` | Work/School today? |
| `vas.work_impact` | `vas.work_impact` | Allergy symptoms affect your work today? (kept only with `at_work: true`) |
| `symptoms.<six>` | `symptoms.<same>` | The six single symptoms, as detail |

Every score is a whole number cut to 0-12. A question the client did not
answer is absent, not zero. Without `vas.overall` (an older client),
`overall_severity` is the rounded mean of the six symptoms, as before. The
three disease questions are symptoms the correlation engine can be asked
for (`?symptom=rhinitis`), and the participant's summary gives their means.

**Reports stored on the old 0-10 scale** are converted when the backend
starts (`app/db_upgrades.py`, next to the indexes and for the same reason:
no command to remember). A report without `vas_max` is on the old scale;
each score moves to the same share of the new one (5 of 10 becomes 6 of 12,
10 becomes 12) and `vas_max: 12` is written, which is what keeps a report
from being converted twice, also when two gunicorn workers start together.
`RUN_DATA_UPGRADES=false` turns the step off. The bad-day threshold of the
personal model moved with the scale: the middle of it, 6 of 12.

### The symptom reports map (crowdsensing)

`GET /api/reports/crowd` and `app/services/crowd_map.py` serve the second
source of the map: where symptoms were reported, how many reports, how
strong. The reports of a window are put into cells, and a cell carries two
separate numbers, as the Allergymap paper describes its allergens map (the
colour from "the level of the allergen affection scale", the transparency
from "the dense of location traces"): the **mean score** of its reports,
which the page colours, and their **number**, which the page turns into
opacity.

| Parameter | Meaning |
|-----------|---------|
| `hours` | The window, back from now (default 168; at most 8784) |
| `from`, `to` | Instead of `hours`, a range of whole days, `YYYY-MM-DD`, both included, counted in Europe/Athens ("from Monday to Wednesday" is Monday 00:00 until Wednesday midnight); at most 366 days; one of the two alone is that single day. A range wins when `hours` is sent too. 400 when `to` is before `from` or `from` is after today |
| `measure` | `overall` (default), `rhinitis`, `asthma` or `conjunctivitis`; a cell counts the reports that answered it |
| `zoom` | The map's zoom, which decides the cell size (default 6) |
| `bbox` | `west,south,east,north`: only the cells touching it |
| `simulated` | `1` to include the simulated crowd |

The answer holds `cells` (`[lat, lon, n, mean, max]`, the position being the
cell's centre), the cell size, the classes of the mean (`scale`: edges 3, 6,
9 on the 0-12 scale; no classification is published for it, so the classes
carry ranges and no names), `reports` (all, real, simulated), `max_count`
and `density_reference` (the count at which the page draws a cell solid:
the 90th percentile of the counts, at least 5; a percentile, so that one
very busy cell does not turn every other one faint). The last three
describe the whole map, not only the box. The answer also says which period
it is of: `window_hours` (null for a range of days), `period` (`kind`:
`hours` or `range`, with `from_date` and `to_date`) and the instants `from`
and `to`. `GET /api/reports/crowd/cell
?lat=&lon=` (with the same period parameters) gives one cell in full: every measure's count, mean and highest
score, the work question, and the time of the last report to the hour.

**Exact positions in, cells out.** Reports are stored at the position the
device gave (or the pin). Nothing of that leaves these routes: a cell is
`0.128°` of latitude at zoom 6 and halves with every level down to `0.004°`
(about 445 m) from zoom 11 on, the papers' "inside a 400-meter radius of
the initial user position". `user_id` and `notes` are never read. The
reports of a window are kept in each worker for up to two minutes, and their
cells per measure and zoom level, so panning and zooming do not read the
collection or walk the reports again. The copy is dropped as soon as the
collection changes: every request compares two cheap numbers, the count of
reports and the id of the newest one, so a report sent through another
worker, or a crowd written by the seeding script, is on the map at the next
request. The browser is told not to keep the answer.

**The simulated crowd.** With the handful of reports a project in
development has, the map cannot be judged. `scripts/seed_crowd_reports.py`
writes a simulated crowd (100 000 reports over 30 days by default, each at an
exact position: around a hundred Greek cities, towns and suburbs in
proportion to their population, some scattered over the country, on land;
stronger in some areas that build up towards today) and labels it:
`synthetic: true` keeps the reports out of every view of real participants
(`PUBLIC_REPORT_FILTER`), and `simulated_crowd: true` is what lets this map,
and only this map, draw them when asked with `simulated=1`. No report is
linked to an account. Running it again replaces the crowd; `--remove`
deletes it.

A crowd stops at the moment it was made, and the days after it are empty on
the map. `--fill` keeps the crowd and adds reports only where it has none:
it looks at the last `--days` days, takes every stretch of more than six
hours without a report of the crowd (the days since it was made, a day that
stops early, a day missing in between) and writes reports into those
stretches, up to now. A day gets about as many as the crowd has on an
average day (`--per-day` for another number), spread over the hours like the
rest. The places and the stronger areas are the crowd's own, at the strength
they had reached when it was made, as long as `--seed` is the one the crowd
was made with. Nothing is deleted, and running it again at once adds nothing.

```bash
python scripts/seed_crowd_reports.py                        # 100 000 reports, 30 days
python scripts/seed_crowd_reports.py --count 300000 --days 60
python scripts/seed_crowd_reports.py --fill                 # add reports where the crowd has none
python scripts/seed_crowd_reports.py --fill --per-day 5000 --days 60
python scripts/seed_crowd_reports.py --remove
```

### Indexes and the old data

`app/db_indexes.py` creates every index when the app starts, so a fresh
volume, an existing one and MongoDB Atlas all end up alike (`mongo-init/init.js`
only runs for a brand-new Docker volume). It also **drops** the device-model
indexes: a unique, non-sparse index on `users.device_id` would let only one
document lack that field, so the second new account would fail. The unique
indexes on `users.email` and `allergy_profiles.user_id` are *partial* (only
documents that have the field), so leftover device-era documents cannot block
them either.

Those leftovers (device `users` documents, device-keyed profiles, device ids in
`reports.user_id`) are unreachable and harmless. To remove them:

```bash
python scripts/cleanup_device_identity.py            # counts only
python scripts/cleanup_device_identity.py --apply    # deletes / unlinks
# with Docker, from docker/:
docker compose run --rm backend python scripts/cleanup_device_identity.py --apply
```

Reports are never deleted by the script; their device id is unset, as when a
participant erases their account.

### Known limitations

- The per-client limits trust the address the proxy reports. On Render the
  number of proxy hops is not documented reliably; if the address seen is a
  proxy's, all clients share one budget. The per-address limits do not depend
  on it.
- Resend's free plan sends 100 emails a day, and a personal Gmail account 500.
  Someone requesting codes for many addresses can use that up (the per-client
  limit slows this down); sign-up would then wait for the next day.
- Anyone who knows an address can lock it out of password sign-in for 15
  minutes by typing five wrong passwords. That is the price of the per-address
  limit; sessions already open are not affected, and resetting the password
  with an emailed code clears the lock at once.
- Sessions last `SESSION_LIFETIME_DAYS` from sign-in and are not extended by
  activity.


## Allergy profile

`app/models/allergy_profile.py` holds the catalogue of allergens a participant
can declare, and every entry carries the **exact dotted path into an
`env_snapshots` document** that it is scored against
(`pollen.olive_pollen`, `air_quality.dust`, …). That coupling is the point: an
allergen the platform cannot measure could never produce a risk score or an
alert, so the participant would tick a box and nothing would ever come of it.
House dust mite, pet dander and mould are the notable omissions -- clinically
important, but indoor allergens that no environmental feed here reports.

Severity is an ordinal 0-3 (`not affected` / `mild` / `moderate` / `severe`),
not the 0-12 VAS used for symptoms: an allergy is a stable property of the
person rather than a measurement of a moment, four levels are about as fine as
anyone answers consistently, and the values double as weights in the risk
score. Severity 0 is stored as *absence from the document*, so the correlation
engine can iterate the map directly.

| Endpoint                     | Purpose |
|-------------------------------|---------|
| `GET /api/profiles/allergens` | The catalogue + severity scale + the cities a profile can name. Public — it describes what the platform measures, not a participant. |
| `GET /api/profiles/me`        | This participant's profile, or `{"profile": null}` before one is saved (signed in). |
| `PUT /api/profiles/me`        | Create or replace it: `{allergens, city}`. Both are replaced wholesale, because that is the only way un-ticking an allergen (or clearing the city) can work. |
| `DELETE /api/profiles/me`     | Delete the profile, keeping the account and its reports. |
| `GET /api/profiles/me/risk`   | Risk for today and the next 3 days in the profile's city (`?city=` overrides), and the first future day that needs an alert. `method` is `profile` until the participant has reported enough, then `personal`. See *Risk score* and *Personal model* below. |

Profiles live in their own collection (`allergy_profiles`, unique index on
`user_id`) rather than embedded in the user document, so one can be replaced
or erased without touching the account. The collection name is defined
once, in `app/models/allergy_profile.py`, and imported by both the routes that
write profiles and the erasure handler that deletes them.


## Correlation engine

The thesis' central analysis (supervisor TODO #2): do reported symptoms move
with the measured environment? `app/services/` holds it, and holds no Flask and
no MongoDB code -- the routes fetch documents and pass them in, so every claim
the thesis makes about this can be tested without a database.

**The join.** A report carries coordinates and a timestamp; snapshots are
per-city and hourly. Each report is matched to the snapshot for its city
closest in time, and only within `DEFAULT_MATCH_WINDOW_HOURS` (3) -- a report
with nothing near it is dropped rather than paired with whatever exists. The
city comes from the coordinates via `nearest_city`, not from the stored `city`
field, which in older reports is free text a participant may have mistyped or
left blank. (A report sent without a position sits at the reference point of
the city its participant picked, so it joins that city.)

**Exposure lag.** Symptoms follow exposure rather than accompanying it, so
every analysis takes a `lag_hours` and matches against conditions that many
hours *earlier*. `GET /api/correlations/lags` runs the same analysis at 0, 3,
6, 12 and 24 hours and returns all of them: reporting only the strongest lag,
picked after seeing the results, would be selecting the finding.

**The statistics are computed here, from first principles** -- Pearson,
Spearman with tie-averaged ranks, and two-sided p-values through a
hand-written regularized incomplete beta. SciPy is not a runtime dependency;
it is used during development to *check* this code, and
`tests/test_statistics.py` pins the reference values that comparison produced.
Both coefficients are reported because a bounded 0-12 symptom scale flattens at
the top: a real dose-response can be strongly monotonic and only moderately
linear.

**What it refuses to do.** No coefficient is reported from fewer than
`MIN_SAMPLES` (20) pairs -- the result comes back with `insufficient_data: true`
and the sample size, because "r = 0.87 (n = 4)" reads as a finding when it is
noise. Each response also carries `tests_run`: correlating eleven variables
against seven symptoms is dozens of hypotheses, and a p below 0.05 among them
is expected by chance.

**Combinations** (`/combinations`) answer the part of the brief a coefficient
cannot: a 3×3 table of mean severity per allergen band × temperature or
humidity band, which can show that high pollen matters mainly when it is also
hot. Bands are the data's own terciles, with the cut points reported --
inventing a clinical threshold for "high olive pollen in grains/m³" would
decide the result in advance.

| Endpoint | Purpose |
|-----------|---------|
| `GET /api/correlations` | Every variable against one symptom. `?symptom=&days=&city=&lag_hours=` (`city`: one of the ten cities; keeps the reports made there, judged from their coordinates like the join, not from the optional typed city; an unknown name is a 400) |
| `GET /api/correlations/lags` | The same analysis at each candidate lag. `?variable=` to focus on one; `?city=` as above |
| `GET /api/correlations/combinations` | Allergen band × modifier band mean severity. `?variable=&modifier=`; `?city=` as above |
| `GET /api/correlations/me` | Restricted to this participant's declared allergens, returning both their **personal** result and the **population** one — the personal view is empty until they have reported enough, and the population view is what a risk score falls back on |
| `GET /api/correlations/me/lags` | The lag comparison over this participant's own reports, for the variables their profile points at plus temperature and humidity (`?variable=` to focus on one). Signed in; `Cache-Control: no-store` |
| `GET /api/correlations/me/combinations` | The band table over this participant's own reports. `?variable=&modifier=`. Signed in; `Cache-Control: no-store` |


## Risk score

Item #6: how bad a day is likely to be *for one participant*. It needs only the
declared allergy profile and the environmental series, so it works from a
participant's first visit, and it is the baseline the personal model corrects
once they have reported enough.

**Time-series processing** (`app/services/timeseries.py`, supervisor TODO #4).
Hourly snapshots become one value per *local* day (Europe/Athens) and
variable -- the day's mean, kept only if at least 18 of its hours were
measured, because pollen peaks by day and a mean over the edge of a forecast
would describe part of a day as all of it. From the daily series come the
features the scores are built on: the previous day's value (`lag1`), the mean
of the last three days (`mean3`) and the change from the week before
(`change7`). Missing days are never interpolated.

**Levels on published scales** (`app/services/risk.py`). A day's value is
placed on a scale this thesis did not invent: the AAAAI National Allergy
Bureau bands for pollen (separate for trees, grasses and weeds, in grains/m³)
and the European Air Quality Index bands for PM10 / PM2.5 as the Open-Meteo
air-quality API documents them (Saharan dust is read on the PM10 bands). The
five bands become levels 0, 0.25, 0.5, 0.75 and 1.

**Score** = 100 × max over declared allergens (severity / 3 × level), banded
low (<25), moderate, high (≥50) and very high (≥75). The maximum names the
allergen behind the score; how allergens combine *for one person* is left to
the personal model, which learns it from their reports. A future day scoring
50 or more is an alert; today is left out, because the point is warning early
enough to prepare.

Nothing is stored: `GET /api/profiles/me/risk` recomputes the answer from the
latest snapshots on every request, and says what is missing instead of
guessing (`no_profile`, `no_city`, `no_data`; `coverage` per day when only some
declared allergens were measured).


## Personal model

Item #8 (supervisor TODO #3, AI/ML). The risk score reads what a participant
*says* affects them; their reports show what *does*.
`app/services/personal_model.py` learns that difference, per participant:

- **One example per report day.** The target is a *bad day*: the worst symptom
  reported that day reached 6/12 (a VAS of 50/100 marks moderate-to-severe
  allergic rhinitis, Klimek et al., Allergo J Int 2017). The features are the
  day's concentration of each declared allergen (log scale) plus temperature
  and humidity, in the city the report came from.
- **Logistic regression** (scikit-learn, L2, standardised features): one
  weight per factor, readable as "how much this affects you", and unable to
  memorise the few tens of days one person reports.
- **Only allergens that have been in season are learned** (at least the "low"
  band on 5 report days). In June the reports say nothing about ragweed, so a
  declared ragweed allergy keeps its profile score until August has been seen.
- **Fitted from 10 report days** with at least 3 bad and 3 good ones; before
  that the profile score stands alone.
- **Blended by credibility**: `w = n / (n + 20)` for n report days, so the
  model and the profile weigh the same after 20 days.
- **Nothing stored**: refitted on every request in milliseconds.

`GET /api/profiles/me/risk` then reports `method: "personal"`, the model's
weight, what it learned (`effects`: each factor raises, lowers or has no clear
effect on the risk) and, per day, both `profile_score` and
`model_probability` beside the blended `score`.

**Evaluation.** Whether the model finds what affects a person can only be
checked against a known answer, so `scripts/evaluate_personal_model.py`
simulates participants with hidden triggers and personal thresholds, living
through the *real* collected conditions of their city, declaring their
allergies imperfectly and reporting on 70 % of days. Every day after a 30-day
warm-up is predicted two days ahead by a model fitted only on earlier reports.
Its output is labelled as synthetic and validates the method; it is not a
finding about real people.

```bash
python scripts/evaluate_personal_model.py --export ../../data/env_snapshots.json
docker compose run --rm backend python scripts/evaluate_personal_model.py \
    --mongo-uri mongodb://mongo:27017/allergymap
```

**Demo account.** A new participant needs ten report days before the model
has anything to learn, so a presentation could only show the profile-based
forecast. `scripts/seed_demo_account.py` creates one account whose reports are
**simulated** (same generator as the evaluation, on the real collected data of
its city) and labels it everywhere: the user document has `demo: true`, which
every page turns into a "Demo account -- simulated reports" banner; its
reports have `synthetic: true`, and `app.models.report.PUBLIC_REPORT_FILTER`
keeps them out of the report listing, the heatmap and the population and city
correlations. Re-running it resets the account; it refuses to touch an account
that is not a demo one. The password is given on the command line and never
stored in the repository.

```bash
docker compose run --rm backend python scripts/seed_demo_account.py --password "..."
```

## Landing map

`GET /api/env/map?offset_hours=N` (N = 0..96) returns, for each of the ten
cities, the value of every allergen at one hour, plus what the page needs to
draw and explain it. The logic is `app/services/map_snapshot.py`:

- **The hour is the one asked for.** The reading comes from the latest hour at
  or before *now + N* (within 3 hours). `env_snapshots` also stores the coming
  days' forecast, and the previous map took each city's latest document, which
  was days ahead, and called it "most recent".
- **A fixed colour scale per allergen**: the 95th percentile of all non-zero
  stored values (`reference`, cached for an hour). The same colour means the
  same amount every day, instead of the day's highest value always looking
  "severe".
- **Units and categories are the providers'.** Pollen in grains/m³, dust and
  particulates in µg/m³. Qualitative words come only from published scales: the
  Google Pollen API's index categories and the European AQI bands as documented
  by Open-Meteo. No clinical thresholds are invented.
- Values are model estimates at each city's coordinates, and the response says
  so (`note`, `sources`).

## Greece-wide grid

The map reads what the collector's two grid passes store
(`data_collection/grid_store.py`): for every cell of a 0.1° grid over Greece
(2,955 cells, `env_grids`), one *frame* per variable and hour
(`env_grid_hourly`) and one per variable and Europe/Athens day
(`env_grid_daily`), each a zlib-compressed float32 array in the order of the
grid's cells. `app/routes/grid.py` serves them; everything that turns a stored
frame into what the page draws is `app/services/grid_frames.py` and
`app/services/regions.py`, which hold no Flask and no MongoDB code. The
decisions there:

- **Eleven variables in three categories**, which are the map's three tabs
  (`CATEGORIES`): *allergens* (the six pollen species), *humidity and
  temperature* (air temperature and relative humidity at 2 m), and *dust and
  particles* (Saharan dust, PM10, PM2.5).
- **The levels are the risk score's.** An allergen or a particle is read on
  the same published thresholds the risk score reads a day on
  (`app/services/risk.py`: the AAAAI National Allergy Bureau bands for pollen,
  the European Air Quality Index bands for dust and particulates), so the map
  and a participant's score can never disagree about what "high" means.
- **The weather has classes, not levels.** No allergy threshold is published
  for air temperature or relative humidity, so they are served with plain
  classes of equal width (`CLASS_SCALES`: 5 °C, 10 percentage points) and
  `levels: null`: the page shows the numbers and never calls a temperature
  "high". Every variable's `scale` says which kind it is (`kind`: `levels`
  or `classes`) and carries its `edges`; the colours are the page's.
- **A frame is served as it was stored.** Values are rounded to one decimal
  (the providers' own precision) and a cell without a value is `null`, never
  zero. Nothing is interpolated here: the contours of the page's "Smooth"
  view are the page's doing, and the page labels them as such.
- **The hour served is the hour asked for**, taken from the latest stored
  frame at or before it and never from more than 3 hours earlier -- the same
  rule as the city map. The response says which hour was stored
  (`timestamp`) and which was asked for (`requested_at`).

**One value per prefecture (`app/services/regions.py`).** Every frame is
also served reduced to the 51 prefectures (νομοί, as they stood until 2010:
NUTS 2010 level 3) and Mount Athos. Which cells make up a prefecture is read
from `app/data/greece_regions.json`, written by
`data_collection/make_regions.py` from the Eurostat/GISCO boundaries: for
each prefecture, the cells it reaches into and the share of each cell that is
that prefecture's land. Two figures are computed from a frame:

- `mean`: the average over the prefecture's land. A cell counts by the area
  of it that lies in the prefecture: its share times the cell's own area
  (cells are equal in degrees, so narrower towards the north: the cosine of
  the latitude). A cell without a value is left out of the sum and of the
  weights, so missing data never reads as zero. This is what a prefecture is
  coloured by.
- `max`: the highest cell among those that lie in the prefecture by at least
  a tenth of their area (`PEAK_MIN_SHARE`), so that a cell which only brushes
  the border does not speak for the neighbour's peak.

A regional mean hides what the cells show, which is why both figures are
served and why the page offers the cell view beside the prefecture view. The
membership file is built for one grid (`grid_id`); with another grid in the
database the prefecture fields are simply absent and the page falls back to
the cells. The boundaries' licence asks for the notice "© EuroGeographics for
the administrative boundaries"; the definition carries it
(`regions.attribution`) and the page shows it.

| Endpoint | Purpose |
|---|---|
| `GET /api/env/grid` | The grid (`cells` as `[row, col, land]`, origin and cell size), the eleven `variables` with their labels, units, category and scale, the three `categories`, `regions` (the prefectures in the order of every `region_values` array: `index`, `code`, names in English and Greek, the administrative region, the label point, the area and the number of cells; with `attribution`, `source` and `note`), and `availability`: per variable, the first and last stored hour and day and how many frames there are. The page loads this once. |
| `GET /api/env/grid/times` | The hours or days stored for one variable, oldest first. `?variable=` (required) and `?kind=hourly` (default) or `daily`. Hourly items carry `timestamp` and `is_forecast`; daily items `date`, `is_forecast` and `hours`. |
| `GET /api/env/grid/hourly` | One hourly frame. `?variable=` and `?at=` (ISO-8601 date-time, e.g. `2026-11-06T17:00:00Z`; minutes are dropped; default now). Returns `values` (one number or null per cell, in cell order), `region_values` (`mean` and `max`, one number or null per prefecture), `timestamp`, `requested_at`, `is_forecast` (the hour is after now), `coverage`, `fetched_at`, `unit` and `scale`. 404 when nothing is stored within 3 hours before that hour. |
| `GET /api/env/grid/daily` | One daily frame. `?variable=`, `?date=YYYY-MM-DD` (a Europe/Athens calendar day; default today) and `?stat=mean` (default; the pollen scales are defined on daily values) or `max`. Same shape as the hourly frame plus `date`, `day_start`, `hours` and `timezone`. 404 when that day is not stored. With `?to=YYYY-MM-DD` (not before `date`, at most 186 days in all) the frame is of the whole range `date`..`to`: `stat=mean` is each cell's mean of its daily means, `stat=max` its highest daily maximum, over the days that are stored. The answer then carries `to` and `days` (`asked`, `stored`, `missing`, `first_stored`, `last_stored`), `hours` is the sum of the days' hours and `is_forecast` is true when any of the days is a forecast. 404 when no day of the range is stored. |
| `GET /api/env/grid/point` | Every variable at one point, for the details panel. `?lat=&lon=` and `?at=` as above. Returns the `cell` the point falls in (`index`, `row`, `col`, `land`, `centre`; `null` off the grid), the `region` (prefecture) that holds most of that cell, the `nearest_city` of the ten with its distance, the `nearest_station`, and `readings[variable]`: `value`, `unit`, `level` (`index` 0-4 and name on the variable's scale; null for the weather), `timestamp` and `is_forecast`, all null where nothing is stored. |
| `GET /api/env/grid/region` | Every variable over one prefecture. `?id=` is its code (`EL300`) or its index; `?at=` as above gives one hour, `?date=YYYY-MM-DD` gives the daily means of that day. Returns the `region` and `readings[variable]`: `mean`, `max`, `cells`, `unit`, `level` (of the mean), `timestamp` or `date`, and `is_forecast`. In the daily form `max` is the highest daily mean among the cells, not the day's peak hour. `?date=` with `?to=` gives the range form: every variable's mean over the days `date`..`to`, with `to` and `days` (how many of the days are stored) in the answer and in each reading. 404 for an unknown prefecture, or when the grid has no prefecture layer. |

Bad parameters are a 400 with a message. Before the collector's first grid
pass (it runs when the collector first starts, and takes about six minutes)
there is no grid definition, and every one of these answers 503. A
variable whose frames have not been collected yet (the weather, until the
weather pass has run once) is listed with `availability` of `null` for
`hourly` and `daily`, and its `/times` list is empty.

**Caching.** Frames do not change once stored (the next pass replaces a
forecast hour with an analysed one), so each worker keeps a served frame for
five minutes and the grid definition with it, and sends a matching
`Cache-Control: public, max-age=300`. The lists that grow with every pass --
the stored times and the frames behind a point or a prefecture -- are kept
for one minute (`max-age=60`). A miss (no grid yet, no frame for that hour or
day, nothing at a point) is never remembered, so a pass that lands is seen by
the next request. `clear_grid_cache()` empties the cache and the loaded
prefecture file; the tests call it through `make_app()`.

**Indexes.** The backend creates the same four indexes the collector does
(`env_grid_hourly`: unique on `grid_id, variable, timestamp`, and
`timestamp`; `env_grid_daily`: unique on `grid_id, variable, date`, and
`day_start`), with the same key order and directions, so the two sides never
build two indexes for one job.

## Health status

`GET /api/status?city=Athens` (public) is the data of the health status page:
one collected city, today, read the way a lab report reads a sample. The
logic is `app/services/health_status.py`; the route (`app/routes/status.py`)
reads the city's snapshots from the start of yesterday to the end of the
last outlook day and keeps the answer for five minutes per worker.

For each of the eleven factors (six pollen species, Saharan dust, PM10,
PM2.5, temperature, humidity) the answer gives:

- `value`: the mean of today's hourly values for the city's local day
  (`timeseries.daily_means`, which refuses a day with fewer than 18 hours).
  The published pollen thresholds are defined on daily values, so this is
  the number the level is read from. Forecast hours of the rest of today are
  part of the stored day, so the figure exists from the morning on.
- `level`: the band the value falls in on the factor's published scale
  (`scale`: name, source, edges, level names) -- the risk score's scales.
  Temperature and humidity have no scale and no level.
- `previous` and `change`: yesterday's value and today's minus yesterday's.
- `current`: the latest hourly value at or before now, at most 3 hours old.
- `outlook`: value and level for each of the next three days.

`overall` is the level of the day: the highest level any scaled factor
reaches, with the factor behind it (`driver`, `label`, `value`); on a tie the
factor further up its own scale is named. The same is given per group
(`groups.pollen`, `groups.particles`), and `outlook` gives it for each of the
next three days. `coverage` is `complete`, `partial` (some scaled factors
have no value today) or `none` (nothing collected for today: `level` is null;
this is a 200, and is not cached). A missing or unknown `city` is a 400 that
lists the cities.

The status describes a place and is the same for everyone. What a day means
for one participant is the risk score (`GET /api/profiles/me/risk`); the page
shows both, apart.

## My symptoms (a participant's own reports over time)

`GET /api/reports/me/summary` (`app/services/symptom_summary.py`) is the data
of "My symptoms" in myHealth, the papers' "myHealth status line graph". It is
arithmetic on that participant's reports only; days are Europe/Athens days.

| Parameter | Meaning |
|-----------|---------|
| `days` | The period: so many days back from today, today included (default 30, at most 365) |
| `from`, `to` | Instead of `days`, a range of whole days, `YYYY-MM-DD`, both included; at most 366 days, not after today; one of the two alone is that single day |

The answer gives the number of reports and report days in the period, each
symptom's and each question's mean and highest score, the symptom with the
highest mean, and `readings`: one entry per report, oldest first, holding
the local day and time it was made at (`date`, `time`) and the score that
report gave each of the four questions of the reports map (`measures`: the
overall score, rhinitis, asthma, conjunctivitis), null where it does not
answer one. The chart of "My symptoms" draws these scores as they were
reported: two reports of one day are two readings, not their mean.

**Episodes** (`episodes`, per question) say when symptoms started, peaked and
dropped:

- A day's score is the highest score reported on it. A day is a day with
  symptoms when that score is at or above `threshold` (6 of 12, the score
  from which the personal model counts a bad day).
- An episode is a run of such days. `start` is its first day, `peak` its
  highest day (the first, when several tie), `last` its last day at or above
  the threshold, and `dropped` the first later day with a report below it.
- A participant does not report every day. Days without a report neither
  start nor end an episode. When more than `episode_gap_days` (3) of them
  pass in a row, the episode is closed at its last day with `dropped` null:
  it is not known when the symptoms went.
- `ongoing` is true when no drop is on record and the reports have not
  stopped for longer than that by the last day of the period.
- Episodes are found among the reports of the period asked for. One that the
  edge of the period cuts shows only its part inside.

`symptom_days` counts the days at or above the threshold per question. The
threshold and the three-day rule are choices of this project, not published
cut-offs: the Allergymap papers name mild, moderate and severe symptoms on
their 0-12 scale without giving limits, which is also why the chart draws
the scores on a plain 0-12 scale, with no coloured classes behind them.

### Where: the participant's own map

`GET /api/reports/me/map` (`app/services/own_map.py`) is the data of the map
under that chart, the papers' "myAllergymap": where the participant had
their symptoms. The chart says when, the map says where.

| Parameter | Meaning |
|-----------|---------|
| `days`, or `from` and `to` | The period, exactly as for `/me/summary`. Both routes read it through the same code (`_own_period` in the route, `symptom_summary.period_days` in the services), so chart and map are about the same reports |
| `measure` | What the mean is taken of: `overall` (default), `rhinitis`, `asthma` or `conjunctivitis` |
| `zoom` | The map's zoom, which decides how large an area is (default 6) |

It is built on the cells of the public reports map (`crowd_map`), with the
same two separate numbers per area: the mean score (the colour) and the
number of reports (the opacity). What differs:

- **Whose reports.** Only the signed-in participant's (`user_id`), served
  only to them, never cached (`Cache-Control: no-store`). A demo account's
  simulated reports are its own and are on its map.
- **How small an area gets.** The public map stops at cells of about 445 m
  so that nobody can tell where a report was made. Here the reader is the
  person who made the reports, so the cells go on halving with the zoom for
  three more levels, down to 0.0005° of latitude, about 56 m (`cell.zoom`
  6 to 14; `smallest_cell_m`). `crowd_map.cell_size` takes the last level
  and the floor as parameters; the public routes use its defaults.
- **What an area says.** Each entry of `areas` gives the centre (`lat`,
  `lon`), `n`, `mean`, `max` and the day of that highest score (`max_day`),
  the number of days with a report (`days`) and the first and last of them,
  `symptom_days` (the days whose mean in that area is at or above
  `threshold`, the chart's dashed line), the nearest collected city, and
  `by_city`: how many of its reports were placed by picking a city and so
  sit at the city's reference point, not where the participant was. The
  area with the most reports comes first.

`reports` counts the reports of the period (`period`), those with a usable
position (`placed`), those on the map, which also answer the question
(`total`), and those of them placed by city (`by_city`). `bounds` is the box
around every placed report of the period, whatever the question, which the
page frames; it does not move when the question changes. `density_reference`
is the number of reports from which an area is drawn solid: the 90th
percentile of the areas' counts as on the public map, but at least 3 instead
of 5, because one person's places hold few reports each.

## Station observations (measured PM at the monitoring stations)

The heatmap is a model field. The 2018 Allergymap paper set crowd inputs
beside *objective inputs* from fixed stations, and this subsystem does the
same for the grid: the measured hourly means of the Greek national
air-quality monitoring network (ΕΔΠΑΡ, Ministry of Environment and Energy;
~30-40 reference-grade stations reporting PM10 and PM2.5 to the European
Environment Agency, redistributed by OpenAQ under CC BY 4.0). The collector's
stations pass (`data_collection/station_fetcher.py`, `station_store.py`) keeps
one document per station in `env_stations` -- provider, name, position as a
GeoJSON point, the variables it measures and the cell of the Greece grid that
contains it (`grid.cell_index`, null outside the grid) -- and one per station
and UTC hour in `env_station_obs` (`values.pm10`, `values.pm2_5`: the hour's
mean; a re-fetched hour overwrites the stored value, a missing variable never
deletes one). The provider interface is generic; OpenAQ is the first
implementation and an adapter for the National Observatory of Athens network
(humidity, wind, the paper's own station source) is the documented next slot.
`app/routes/stations.py` serves the documents; everything that turns them into
what the map shows is `app/services/station_frames.py`, which holds no Flask
and no MongoDB code. Variable names are the grid's (`pm10`, `pm2_5`), so a
station and the cell under it are coloured on the same published scale
(`grid_frames.scale_for`).

Three decisions there:

- **A measurement stands for an hour the way a frame does.** The value shown
  for a requested hour is each station's latest measurement at or before it,
  and never from more than 3 hours earlier -- the rule of the grid and of the
  city map. Stations publish an hour's mean one or two hours after it ends,
  so the newest value usually carries the previous hour's stamp; the stamp is
  sent with it (`observed_at`).
- **The model value is the cell containing the station**, read from the
  hourly frame nearest to the measurement's hour within the same 3-hour
  window (the earlier frame when two are equally near). The frame's own
  timestamp goes out beside the value (`model.frame_at`), so a borrowed hour
  is visible, not silent. A station outside the grid, or whose cell was
  computed on another grid than the stored one, has measurements but no
  model value.
- **A correlation coefficient needs ten pairs.** The evaluation's means,
  bias, MAE and RMSE are descriptive and are reported from the first pair,
  always with `n` beside them; Pearson's *r* from a handful of points reads as
  a finding, so it is `null` below `MIN_PAIRS` (10) pairs or when either side
  has no variance -- the same stance the correlation engine takes with
  `MIN_SAMPLES`.

| Endpoint | Purpose |
|---|---|
| `GET /api/env/stations` | Every station measuring one variable, with its measurement standing for one hour and the model value of its cell. `?variable=` (required; one some station measures) and `?at=` (ISO-8601 date-time, minutes dropped; default now). Returns `variable`, `at`, `window_hours` (3), `units`, `scale`, `count`, `source` and `stations`: `id`, `name`, `network`, `lat`, `lon`, `value`, `units`, `observed_at`, `level` (`index` 0-4 and name on the variable's scale), `model` (`value`, `level`, `frame_at`; `null` without a frame or a cell) and `cell_index`. Stations that measured nothing in the window are left out; `stations` is `[]` when none did. |
| `GET /api/env/stations/<id>` | One station (`openaq:2162`): its metadata (`id`, `provider`, `name`, `network`, `lat`, `lon`, `elevation_m`, `variables`, `is_monitor`, `grid_id`, `cell_index`, `first_seen`, `last_seen`) and `series`: exactly `hours` entries ending at the current hour, oldest first, each `{t, obs, model}` -- `obs` the hour's own measurement, `model` the cell's value in the frame nearest to the hour, either `null` where nothing is stored. `?variable=` (required; one this station measures) and `?hours=` (24-720, default 168). Also `units`, `scale`, `from`, `to`, `count` (hours with a measurement), `source`. 404 for an unknown id. |
| `GET /api/env/stations/evaluation` | Measured against modelled over the last days, per station and overall, hour by hour or on daily means. `?variable=` (required), `?resolution=` (`hourly`, the default, or `daily`), `?days=` (default 30; 1-180 for hourly, 1-200 for daily) and `?include_empty=1` (also list the stations without a pair; left out by default). **Hourly:** a pair is a station and an hour where both the measurement and its cell's frame value exist; the window is the last `days` × 24 hours ending at the current hour. **Daily:** a pair is a station and a Europe/Athens calendar day where the station has a daily mean (at least 18 hourly values that day) and its cell has a value in the day's `env_grid_daily` mean; the window is the last `days` complete local days, ending yesterday. Returns `variable`, `resolution`, `days`, `from`, `to` (instants for hourly, local dates `YYYY-MM-DD` for daily), `min_pairs`, `pairs`, `stations_listed` (stations measuring the variable), `stations_with_pairs`, `source`, `note` and, for the stations with a pair (`stations`: `id`, `name`) and over all pairs (`overall`): `n`, `mean_obs`, `mean_model`, `bias` (mean of model − measured, positive when the model reads high), `mae`, `rmse` and `r`. Hourly adds `window_hours` (3); daily adds `timezone` (`Europe/Athens`), `min_hours_per_day` (18) and `series`: `[{date, n, mean_obs, mean_model}]`, the across-stations mean of both sides per day with at least one pair, oldest first. |

**The daily comparison.** The collector keeps hourly grid frames for 30 days
and daily ones for 400 (`hourly_retention_days`, `daily_retention_days`), and
six months of daily frames are backfilled. An hourly evaluation can therefore
never reach further back than a month; its first live run (9 November 2026,
PM10, 1,686 hourly pairs at 18 stations) gave a bias of −6.8 µg/m³ and
*r* = 0.12 overall. `resolution=daily` makes the same comparison on daily
means, over the months the thesis needs:

- A **day** is a Europe/Athens calendar day (`zoneinfo`), the one the
  collector's daily frames are means of, so a measurement stamped 22:00 UTC
  in winter (21:00 in summer) opens the next day. The days the clocks change
  are 23 and 25 hours long and are taken as they are.
- A station's **daily mean** is the mean of its hourly values within the
  day, and counts only with `MIN_HOURS_PER_DAY` (18) of them -- the mirror of
  the collector's `MIN_VALID_HOURS_PER_DAY`, which holds a cell's daily mean
  to the same rule. A missing or NaN value is not an hour.
- The **model value** is the station's cell in the `mean` array of the
  `env_grid_daily` document of the same `date` and variable, with the same
  guards as the hourly path: only a cell computed on the stored grid is
  read, and a cell without a value that day makes no pair.
- The **window** is the last `days` complete local days and ends yesterday;
  today is still being measured. Pairs are station-days, the statistics are
  the same `evaluation_stats`, and *r* still needs ten of them.
- `series` gives the mean over the paired stations of the measured and the
  modelled daily values, one entry per day, so the figure of measured
  against modelled over time is drawn from the one call.

`GET /api/env/stations/evaluation?variable=pm10&resolution=daily&days=180`
is the thesis comparison; without `resolution` the answer is the hourly one
as before, plus `resolution`, `stations_listed` and `stations_with_pairs`.

**Stations without a pair.** The provider still lists stations that stopped
reporting (26 of the 44 rows of the first live answer were all nulls).
Both resolutions leave those rows out of `stations` unless `include_empty=1`
is sent; `stations_listed` and `stations_with_pairs` are always in the
answer, so the page can say "18 of 44 stations" and nothing is hidden
silently.

`GET /api/env/grid/point` also carries `nearest_station`: the station within
30 km of the point with its measurement standing for the hour (`id`, `name`,
`network`, `distance_km`, `observed_at`, `values` per variable; `observed_at`
null and `values` empty when it measured nothing in the window), or `null`
when no station is that near.

Bad parameters are a 400 with a message; a variable no station measures is a
400 too, and the answer lists the variables that have stations
(`variables`), so the page can tell "pollen is not measured hourly anywhere
in Greece" from a typo. Before the collector's first stations pass there is
no station document, and every one of these answers 503; the grid's absence
does not make the measurements unavailable, it only leaves `model` null.

**Caching.** The collector's hourly pass lands at :20, so each worker keeps a
listing and a series for one minute (`Cache-Control: public, max-age=60`) and
an evaluation, which reads every observation of its window, for ten
(`max-age=600`). A miss -- no station yet, nothing measured in the window, no
pair to evaluate -- is never remembered, so a pass that lands is seen by the
next request. `clear_station_cache()` empties the cache; the tests call it
through `make_app()`. The evaluation is bounded by design: frames are read
once for the whole window and each is decoded once, for all stations; `days`
is capped at 180 for hourly and 200 for daily. The daily one reads the
observations only when a daily frame exists in the window, only for the
stations with a cell on the grid, with a projection of the one variable, and
reduces them to a sum and a count per station and day as they stream (200
days of 44 stations are at most 211,200 small documents). The two resolutions
are cached separately; `include_empty` is applied to the cached answer, so
both spellings share one entry.

**Indexes.** `env_stations`: `location` (2dsphere), `provider`, `variables`.
`env_station_obs`: unique on `station_id, timestamp` (one document per
station and hour, which the series query walks) and `timestamp` (the listing,
the evaluation and the retention deletes). The collector creates the same
ones, with the same key order and directions.

## Custom date ranges

`GET /api/env/city/<city>` accepts
either a relative `?days=N` window (default) or an explicit
`?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD` range. Both ends are validated
(`app/utils/validation.py`) and return HTTP 400 with a message on malformed
or inverted ranges.

`GET /api/env/capabilities` says which dates are worth asking for. Its
`collected: {"from", "to"}` is the first and the last hour stored in
`env_snapshots` (the last one is a forecast hour; both are null while the
collection is empty), and that is the range the date pickers of myHealth's
"Environment" section offer. The response also carries each provider's own limits (Google Pollen:
~5-day forecast only; Open-Meteo: 7-day forecast / 92-day past / full weather
archive). Those describe one request to a provider, not the collection: the
collector has been adding to it since the first backfill, so it reaches
further back than 92 days, and a picker limited to the provider figure could
not select days that are stored.

## Testing

```bash
python -m unittest discover -s tests -v
```

Pure-function tests cover `parse_date_range()`, the timestamp serialisation helpers, email/password validation, the
`public_user` whitelist, email codes, session tokens, the mailer (texts in
both languages, with the same messages and the same values in each; the
Resend request and the SMTP exchange, no network), the map readings, the grid
frames (`test_grid_frames.py`: decoding, the scales and band edges, the
weather's class scales and the categories, the cell lookup on the synthetic
and the real grid, `at=` parsing, the payloads), the prefecture values
(`test_regions.py`: the weighted mean and the highest cell on hand-computed
frames, cells without a value, the border rule and its fallback, a
membership file that is missing, broken or built for another grid, and the
shipped file: 52 units, the boundary notice, the collector's grid), the
health status (`test_health_status.py`: levels at the band edges, the weather
without a level, a day with too few hours, the latest hourly value and its
window, the level of the day and its tie rule, coverage, the outlook, the
local day) and the symptom summary (`test_symptom_summary.py`: the window in
local days, a report just after midnight in Athens, the two weeks compared
and no change claimed without both, the heaviest symptom, reports without a
timestamp or a score, a period given as two days, every question's mean of
the day, and the episodes: start, peak and drop, the threshold itself, two
episodes with a good day between, days without a report, a longer silence,
an episode still running at the end of the period), the 0-12 scale (`test_report_scale.py`: clamping, the
VAS questions in a report, the work question without work, the conversion of
old reports and that it happens once), the symptom reports map
(`test_crowd_map.py`: cell sizes and the privacy floor, intensity and density
kept apart, the mean of the chosen measure, the box, the density reference,
that nothing identifying leaves the routes, the simulated crowd only on
request and never in a view of real participants, seeding and removing it),
a participant's own map (`test_own_map.py`: areas halving past the public
floor down to about 56 m while the public map keeps its own, two addresses
that are one area publicly and two on one's own map, what an area says of
its days, the highest day and its tie rule, the reports placed by city, the
question, the period in local days and that it is the summary's, the
counts, the bounds, the density reference; and the route: signed out, only
one's own reports, a demo account's, the question and the zoom, the same
period as the summary route for every form of it, bad parameters, never
cached and nothing identifying, a report sent through the form),
the
station observations (`test_station_frames.py`: the hour's measurement and
the window edges, the nearest frame and its tie rule, one decode per frame,
the agreement statistics on hand-computed pairs and their edge cases, the
daily evaluation's calendar -- the Athens day of an instant in winter and
summer, the 23- and 25-hour days, the window ending yesterday, the 18-hour
rule, one decode of the `mean` per daily frame, the station-day pairs and
the per-day series -- the nearest station, the payload shapes, plus the
module's doctests), the
allergy-profile validation, the correlation statistics (against reference
values from SciPy) and the correlation engine's joining, lagging and banding.

Route-level tests (`test_auth_routes.py`, `test_app_routes.py`,
`test_correlation_routes.py`, `test_grid_routes.py`, `test_station_routes.py`,
`test_status_routes.py`, `test_throttle.py`) run the real app against
**mongomock**, an in-memory MongoDB stand-in: the whole sign-up / sign-in /
reset / erase cycle, the enumeration and limit rules, the cross-site check,
the public report fields, the map endpoint, the grid endpoints (frames seeded
as the collector writes them, the 3-hour rule, the cache and the 503 before
the first pass, the prefectures in the definition and in every frame, the
`/region` endpoint in both forms, a grid without a prefecture layer, the
weather variables), the status endpoint and the symptom summary
(`test_status_routes.py`: the city rule, the five-minute cache and the empty
city that is not remembered, sign-in required, only the participant's own
reports, the capped window, no caching and no free text in the answer), the
station endpoints (stations and observations seeded as the collector writes
them, the window and matching rules including a frame two hours away and none
within three, the series' bounds and order, the evaluation's numbers on a
hand-computed example at both resolutions -- for the daily one seventeen
hours that make no day, the hours either side of local midnight, an empty
cell, a cell on another grid, today left out, the per-day series -- the
empty rows left out unless `include_empty=1`, the caches and their clearing,
the Cache-Control headers, the 503/400/404 rules and the nearest station in
`/point`; a station
on the real grid reads its own cell), the correlation routes' city scope
(judged from the coordinates) and the cleanup script. Install it with
`pip install -r requirements-dev.txt`; without it those tests are skipped.

Three test files are about the frontend. `test_frontend_mapbar.py` keeps the
bar over the map whole and checks that the variables it combines share the
same five levels. `test_frontend_news.py` keeps the
News page from turning other people's posts into markup, and its links and
pictures checked (see *News* in `frontend/README.md`). `test_frontend_i18n.py` reads the pages,
their scripts and the Greek texts (`frontend/js/lang/`) as text, without a
browser, and fails when a text has no Greek, when the Greek lost a value or
a tag of the English, when a translated page has text left unmarked, or when
an account message written here (`app/routes/auth.py`, `app/models/user.py`,
`app/utils/auth.py`) has no Greek, or when a text sent with the grid and the
reports map has none (the names of the variables and of the categories, the
notes, the sources, the scales' sources, the names of the questions), or one
sent to myHealth (the health status's note and sources, the names the
correlations give the factors, each allergen's name and season, the four
words of the severity scale). So
changing the wording of such a text means changing its entry in
`frontend/js/lang/` too; the test names it.
It is skipped where the frontend is not beside the backend.
mongomock does not apply `partialFilterExpression` while building an index, so
that one MongoDB behaviour is documented rather than tested.

## Why v1's pollen forecast was removed

v1 shipped a RandomForest that forecast pollen for each city from its own past
values (`data_collection/predictor.py`, `POST /api/predictions/run`). v2
removed it: the providers the platform already reads forecast pollen and dust
four to five days ahead from atmospheric models (CAMS via Open-Meteo, Google),
which a model trained on one season of one city's lags cannot match; it read
CSV files that the Docker image does not contain, so it failed there; and
anyone could start a training run without signing in. The machine learning in
v2 is where the providers cannot help: learning how *one participant* reacts
(see *Personal model*).

## Timestamps

All datetimes leaving the API carry an explicit `+00:00` offset, rendered by
`app/utils/serialization.py` (`iso_utc`, `serialize_doc`). MongoDB stores BSON
dates as UTC and pymongo returns them naive; emitting `.isoformat()` directly
would produce an offset-less string, which browsers parse as **local** time --
a silent two to three hour error for a Greek deployment. Use `serialize_doc`
for any new route that returns documents.
