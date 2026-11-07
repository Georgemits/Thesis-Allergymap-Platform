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
    │   ├── reports.py        ← POST/GET /api/reports, GET /api/reports/heatmap
    │   ├── env_data.py       ← GET /api/env/latest, /city/<city>, /capabilities, /map
    │   ├── grid.py           ← GET /api/env/grid[/times|/hourly|/daily|/point] (the Greece-wide heatmap frames)
    │   └── site.py           ← serves frontend/ from the same origin
    ├── services/             ← no Flask, no MongoDB, directly testable
    │   ├── statistics.py      ← Pearson, Spearman, p-values (no SciPy at runtime)
    │   ├── correlation.py     ← report↔snapshot pairing, lags, combination tables
    │   ├── timeseries.py      ← hourly snapshots → local days; lag / 3-day / weekly-change features
    │   ├── risk.py            ← risk score: published pollen / air-quality scales × declared severity
    │   ├── personal_model.py  ← per-participant logistic regression learned from their reports, blended with the risk score
    │   ├── map_snapshot.py    ← what the landing map shows for a given hour (the ten cities)
    │   ├── grid_frames.py     ← the grid frames: decoding, the colour scales, cell lookup, payloads
    │   ├── otp.py             ← 6-digit email codes: generation, keyed hashing, expiry rules
    │   ├── sessions.py        ← session tokens and their stored form
    │   └── mailer.py          ← email texts + console / SMTP / Resend / memory backends
    └── utils/
        ├── auth.py            ← sessions on requests, @login_required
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
view require one; the map, the dashboard and every public data route do not.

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
positions to two decimals (about a kilometre).

**Where a report was made.** The body carries either `lat` and `lon` (the
browser's position) or, when the browser gives none (location access refused,
or not supported), a `city` that is one of the ten collected cities. A report
of the second kind is stored at that city's reference point, which is all the
analysis needs: it matches every report with its nearest city anyway. The
stored `city` is always a collected city -- the one nearest to the
coordinates, whatever the body says, or the one picked -- and
`location_source` records which case it was (`device` or `city`). Coordinates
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
not the 0-10 VAS used for symptoms: an allergy is a stable property of the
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
Both coefficients are reported because a bounded 0-10 symptom scale flattens at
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
  reported that day reached 5/10 (a VAS of 50/100 marks moderate-to-severe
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

## Greece-wide grid (heatmap frames)

The heatmap reads what the collector's grid pass stores
(`data_collection/grid_store.py`): for every cell of a 0.1° grid over Greece
(2,955 cells, `env_grids`), one *frame* per variable and hour
(`env_grid_hourly`) and one per variable and Europe/Athens day
(`env_grid_daily`), each a zlib-compressed float32 array in the order of the
grid's cells. `app/routes/grid.py` serves them; everything that turns a stored
frame into what the page draws is `app/services/grid_frames.py`, which holds
no Flask and no MongoDB code. Three decisions there:

- **The colour scales are the risk score's.** A cell is coloured on the same
  published thresholds the risk score reads a day on (`app/services/risk.py`:
  the AAAAI National Allergy Bureau bands for pollen, the European Air Quality
  Index bands for dust and particulates), so the map and a participant's score
  can never disagree about what "high" means. Every response carries the band
  edges and names (`scale`); the page paints the gradient between them.
- **A frame is served as it was stored.** Values are rounded to one decimal
  (the providers' own precision) and a cell without a value is `null`, never
  zero. Nothing is interpolated here: smoothing between cell centres is the
  page's doing, and the page labels it as such.
- **The hour served is the hour asked for**, taken from the latest stored
  frame at or before it and never from more than 3 hours earlier -- the same
  rule as the city map. The response says which hour was stored
  (`timestamp`) and which was asked for (`requested_at`).

| Endpoint | Purpose |
|---|---|
| `GET /api/env/grid` | The grid (`cells` as `[row, col, land]`, origin and cell size), the nine variables with their labels, units and scales, and `availability`: per variable, the first and last stored hour and day and how many frames there are. The page loads this once. |
| `GET /api/env/grid/times` | The hours or days stored for one variable, oldest first. `?variable=` (required) and `?kind=hourly` (default) or `daily`. Hourly items carry `timestamp` and `is_forecast`; daily items `date`, `is_forecast` and `hours`. |
| `GET /api/env/grid/hourly` | One hourly frame. `?variable=` and `?at=` (ISO-8601 date-time, e.g. `2026-11-06T17:00:00Z`; minutes are dropped; default now). Returns `values` (one number or null per cell, in cell order), `timestamp`, `requested_at`, `is_forecast` (the hour is after now), `coverage`, `fetched_at`, `unit` and `scale`. 404 when nothing is stored within 3 hours before that hour. |
| `GET /api/env/grid/daily` | One daily frame. `?variable=`, `?date=YYYY-MM-DD` (a Europe/Athens calendar day; default today) and `?stat=mean` (default; the pollen scales are defined on daily values) or `max`. Same shape as the hourly frame plus `date`, `day_start`, `hours` and `timezone`. 404 when that day is not stored. |
| `GET /api/env/grid/point` | Every variable at one point, for the details panel. `?lat=&lon=` and `?at=` as above. Returns the `cell` the point falls in (`index`, `row`, `col`, `land`, `centre`; `null` off the grid), the `nearest_city` of the ten with its distance, and `readings[variable]`: `value`, `unit`, `level` (`index` 0-4 and name on the variable's scale), `timestamp` and `is_forecast`, all null where nothing is stored. |

Bad parameters are a 400 with a message. Before the collector's first grid
pass there is no grid definition, and every one of these answers 503.

**Caching.** Frames do not change once stored (the next pass replaces a
forecast hour with an analysed one), so each worker keeps a served frame for
five minutes and the grid definition with it, and sends a matching
`Cache-Control: public, max-age=300`. The lists that grow with every pass --
the stored times and the frames behind a point -- are kept for one minute
(`max-age=60`). A miss (no grid yet, no frame for that hour or day, nothing at
a point) is never remembered, so a pass that lands is seen by the next
request. `clear_grid_cache()` empties the cache; the tests call it through
`make_app()`.

**Indexes.** The backend creates the same four indexes the collector does
(`env_grid_hourly`: unique on `grid_id, variable, timestamp`, and
`timestamp`; `env_grid_daily`: unique on `grid_id, variable, date`, and
`day_start`), with the same key order and directions, so the two sides never
build two indexes for one job.

## Custom date ranges

`GET /api/env/city/<city>` accepts
either a relative `?days=N` window (default) or an explicit
`?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD` range. Both ends are validated
(`app/utils/validation.py`) and return HTTP 400 with a message on malformed
or inverted ranges.

`GET /api/env/capabilities` says which dates are worth asking for. Its
`collected: {"from", "to"}` is the first and the last hour stored in
`env_snapshots` (the last one is a forecast hour; both are null while the
collection is empty), and that is the range the dashboard's date pickers
offer. The response also carries each provider's own limits (Google Pollen:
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
`public_user` whitelist, email codes, session tokens, the mailer (texts, the
Resend request and the SMTP exchange, no network), the map readings, the grid
frames (`test_grid_frames.py`: decoding, the scales and band edges, the cell
lookup on the synthetic and the real grid, `at=` parsing, the payloads), the
allergy-profile validation, the correlation statistics (against reference
values from SciPy) and the correlation engine's joining, lagging and banding.

Route-level tests (`test_auth_routes.py`, `test_app_routes.py`,
`test_correlation_routes.py`, `test_grid_routes.py`, `test_throttle.py`) run
the real app against **mongomock**, an in-memory MongoDB stand-in: the whole
sign-up / sign-in / reset / erase cycle, the enumeration and limit rules, the
cross-site check, the public report fields, the map endpoint, the grid
endpoints (frames seeded as the collector writes them, the 3-hour rule, the
cache and the 503 before the first pass), the correlation routes' city scope
(judged from the coordinates) and the cleanup script. Install it with
`pip install -r requirements-dev.txt`; without it those tests are skipped.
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
