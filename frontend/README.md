# frontend

Plain HTML/CSS/JS frontend for AllergyMap. No build step -- served as static
files, from the **same origin as the API**: nginx proxies `/api` in Docker
(http://localhost:8080), and Flask serves the pages itself when run directly
(http://localhost:5000) and when deployed. Same origin is required: sign-in is a
session cookie, which the browser only sends to the address that set it.

## Pages

| Page             | Purpose                                             |
|-------------------|------------------------------------------------------|
| `index.html`       | The allergen map: colour by allergen, click for values, city ranking, now / +24 h / +48 h |
| `report.html`       | Symptom report form (VAS 0-10 sliders; placed by the browser's location or by a chosen city). Needs sign-in |
| `dashboard.html`     | "Your forecast" (personal risk for today + 3 days), "Symptoms and environment" (the correlation results, the delays side by side, combinations with temperature or humidity), then the environmental charts (Chart.js) with a relative "Days" window or a custom date-range picker |
| `profile.html`       | Allergy profile, account (password change, sign out) and data deletion. Needs sign-in |
| `login.html`         | Sign in, create an account (emailed code), reset a forgotten password |

## JS (`js/`)

| File            | Purpose                                                    |
|------------------|--------------------------------------------------------------|
| `api.js`          | Thin `fetch` wrapper around the backend API (single source of truth for all endpoint URLs) |
| `session.js`       | Who is signed in: one `GET /api/auth/me` per page, shared; safe `next` redirects |
| `navbar.js`         | Shared mobile nav toggle, the account area ("Sign in", or the email + "Sign out"), and the banners under the navbar: "Demo account -- simulated reports", and the high-risk alert |
| `map.js`           | The allergen map (Leaflet + Leaflet.heat)                     |
| `auth.js`           | The sign-in page's views and flows                            |
| `profile.js`        | Allergy profile form (built from the API's allergen catalogue), password change, erasure |
| `report.js`         | Form sliders, where the report was made (browser location, or a city from the list), submission, sign-in gate |
| `forecast.js`       | The "Your forecast" card: risk per day, what drives it, and whether it comes from the declared profile or from what the participant's reports taught the model. Draws no chart, so it works even if Chart.js fails to load |
| `correlations.js`   | The "Symptoms and environment" card: how closely each environmental factor moves with one symptom, for all participants, one city or the signed-in participant's own reports, at a chosen exposure lag; the same coefficients at every lag side by side; and the average score per band of one factor and of temperature or humidity. Draws no chart either |
| `dashboard.js`      | Chart.js charts (pollen, air quality, temperature, humidity, report severity) and date-range picker wiring |

Load order on every page: `navbar.js`, `api.js`, `session.js`, then the page
script. `vendor/` holds Leaflet and Leaflet.heat (see `vendor/README.md`).

## Accounts (`js/session.js`, `js/auth.js`)

The server is the only authority on who is signed in. The session token lives
in an HttpOnly cookie that no script can read, so nothing about the account is
kept in `localStorage`; `Session.current()` asks `GET /api/auth/me` once per
page and every script shares the answer. See `backend/README.md` for the
server side.

**Sign-in page views.** `login.html` holds six views and shows one at a time:
the *Sign in* and *Create account* tabs (a WAI-ARIA tab list, arrow keys
included), *enter the code*, *forgot password*, *choose a new password*, and
*already signed in*. `#register` and `#forgot` in the URL open those views
directly.

- **Creating an account is two steps.** The password typed on *Create account*
  stays in the page's memory only and is sent again with the emailed code: the
  server creates the account from the password that arrives with the code. If
  the page is reloaded in between, the person enters their details again.
- **The code step does not say whether the address is new.** The server answers
  the same either way, so the text covers both cases ("if this email can be used
  for a new account, we have sent it a code").
- **Resend** has a visible 60-second countdown, matching the server's cooldown.
- **A copy without email.** When the server writes codes to its log instead of
  emailing them (`MAIL_BACKEND=console`, the default for a local copy), its
  answer says `delivery: "log"` and the page says that codes go to the server
  log, instead of promising an email that never arrives.
- **`next`.** Pages that need an account link to `login.html?next=<page>`.
  `Session.safeNext` accepts only this app's own pages (with an optional
  `#fragment`), so the parameter cannot send anyone to another site.
- **Forms**: `autocomplete` hints (`email`, `current-password`, `new-password`,
  `one-time-code`) for password managers and phones, show/hide password
  toggles, errors next to the field they concern (`aria-invalid`,
  `aria-describedby`), buttons disabled while a request runs, and one
  `aria-live` message area.

**Pages that need an account** (`report.html`, `profile.html`) show a
sign-in prompt to visitors instead of the form, and handle a 401 later on (an
expired session) the same way. `report.html` asks for the browser's location
only once someone is signed in.

**Where a report was made** (`report.js`). The form sends the browser's
position when it has one. When it has none (access refused, not supported, no
answer within ten seconds), the status line says so and the City list becomes
required: the participant picks one of the collected cities (the list comes
from `GET /api/profiles/allergens`), and the report is filed under it. If
their allergy profile names a city, that one is offered first and the status
line says where it came from. A city can also be picked while a position is
available, to correct a wrong detected location or to report without sending
an exact position; a picked city is sent alone, without coordinates. The
confirmation names the city the report was filed under. On a phone each
symptom's name sits above its slider, so the form fits the screen instead of
scrolling sideways.

**Profile page.** `profile.js` builds the allergen form from
`GET /api/profiles/allergens` instead of hard-coding the list, which the
backend already owns. Severity is a segmented control of real radio inputs --
visually replaced by chips, but still in the DOM, so keyboard and screen-reader
behaviour is the browser's own. Deleting the profile or the account arms the
button on a first click and runs on a second, instead of calling `confirm()` (a
native modal blocks the page and reads as a browser warning). Deleting the
account also asks for the password.

**Your forecast and alerts** (items #9, #10). `session.js` fetches
`GET /api/profiles/me/risk` once per page (`Session.risk()`), shared by the
dashboard card (`forecast.js`) and the alert banner (`navbar.js`). The banner
appears on every page when a coming day scores 50 or more, and can be
dismissed for the rest of the browser session. The profile page has a city
list (from `GET /api/profiles/allergens`), because the forecast is for the
participant's city.

**Symptoms and environment** (`correlations.js`). The dashboard shows the
correlation engine's results (`GET /api/correlations`, and
`GET /api/correlations/me` for "Only my reports", offered when signed in and
chosen by default then). The visitor picks the symptom, the reports (all
participants, the ones made in one city, or their own), the exposure lag (0, 3,
6, 12 or 24 hours) and the period. The table lists only the factors the engine
computed a coefficient for, strongest first: Spearman ρ with a small bar that
repeats the number (right of the centre line when positive, left when
negative), Pearson r, p, the strength in words and the number of matched
reports. Factors with fewer than 20 matched reports, or that did not vary in
the period, are named under the table instead of being shown as empty rows.
When fewer than 20 reports could be matched at all, the card says how many
there are and how many are needed, and shows no table. The fine print says how
many correlations were computed at once, since about 1 in 20 can reach
p < 0.05 by chance, and that a correlation does not show a cause.

When the table has something in it, two more parts follow, for the same
reports and period (`/lags` and `/combinations`, or `/me/lags` and
`/me/combinations` for "Only my reports"):

- **Does the delay matter?** Spearman ρ of every factor with the conditions
  at report time and 3, 6, 12 and 24 hours earlier, side by side, with the
  number of matched reports per delay. The column of the delay chosen under
  Conditions is shaded and the strongest value of each row is underlined. All
  delays are shown, because picking the best one after the fact would be
  choosing the result; the fine print says how many coefficients the table
  holds. Changing only the chosen delay redraws this table without asking the
  server again.
- **Together with temperature or humidity.** For one factor (those of the
  table above, except the weather itself) and either temperature or humidity:
  the average symptom score in each of the nine low / medium / high cells,
  with the number of reports behind it. Bands are thirds of the values in
  these reports, with their limits shown. Each cell has a bar that repeats the
  average on the full 0-10 scale, never stretched to the table's own range, so
  a small difference stays small. A cell with fewer than 5 reports shows a
  dash and its count.

While any part reloads, what it showed stays in place, dimmed.

**The demo account** (`backend/scripts/seed_demo_account.py`) is labelled on
every page it signs in to: `navbar.js` shows a banner saying its symptom
reports are simulated whenever `GET /api/auth/me` returns `demo: true`.

Until September 2026 the frontend kept an anonymous device id in
`localStorage` and offered it as a "transfer code" to copy to another device.
That model, `identity.js`, and the `env.local.js` API-address override are gone.

## The map (`index.html`, `js/map.js`)

One request, `GET /api/env/map?offset_hours=0|24|48`, returns every allergen
for every city at that hour (`backend/app/services/map_snapshot.py`). Switching
allergen redraws from that response; switching time fetches the other hour
once and keeps it. The URL records the view (`?allergen=ragweed_pollen&t=24`),
so a view can be shared.

**Reading a value.** Click a coloured area: the nearest city's values open in a
popup (anchored on the city, with a thin line back to where you clicked) and in
the side panel, which lists every allergen, the European AQI band,
temperature and humidity. A click counts only within the area a city's colour
covers at the current zoom (at most 80 km); further away the map says there is
no data point there. City markers are keyboard-focusable (Enter or Space opens
them, Escape closes), and the ranking list in the panel reaches every value
without the map at all -- it is the table view of the map.

**What the page will not do.**

- Present a city's value as a measurement at the clicked point. The popup says
  "nearest data point · 12 km away", and the panel notes that values are model
  estimates for the city coordinates.
- Scale colour to the day's highest value. The colour reaches full strength at
  the allergen's `reference` (the 95th percentile of its stored non-zero
  values), so a trivial amount never looks severe. The legend states the
  number.
- Invent levels. A category badge appears only when the Google Pollen API
  supplied one (pollen) or for the European AQI band; otherwise the number and
  its unit stand alone.
- Blur "no data" into "zero". Zero is a value; missing is "no data", and the
  legend says which one it is when nothing is coloured.

**Default view.** A signed-in participant with a profile starts on the allergen
that affects them most (and sees their allergens marked). Otherwise the map
opens on the pollen that is most pronounced right now relative to its scale,
or, out of pollen season, whichever allergen is. The map never waits more than
1.5 s for the account before drawing.

**Leaflet.heat details.** `maxZoom: 0` keeps intensity the same at every zoom
(the plugin otherwise dims points below its `maxZoom`). Cities with a zero or
missing value are left out of the layer, because the plugin paints every point
at least at `minOpacity`. The blob radius shrinks on narrow maps so neighbouring
cities do not merge into one misleading area.

**Basemap.** OpenStreetMap's standard tiles, shown in greyscale (CSS filter on
the tile layer only) so the blue scale is the only colour on the map. CARTO's
lighter basemaps were considered, but since late August 2026 they show an
"API key required" watermark without a key. OSM's tile policy requires a
Referer header, which is why the backend sets
`Referrer-Policy: strict-origin-when-cross-origin` and nothing stricter.

**Colour scale.** One hue, light to dark, ending in the brand blue
(`#8fb9e1 → #5a93cc → #2f73b5 → #145796 → #004380`), validated as an ordered
ramp: monotone lightness, visible steps, light end at 2.06:1 on white. The
legend repeats the same stops. The ranking bars use one colour (`#2f73b5`, 4.2:1
against its track) with the value in text ink beside it.

## Design system (`css/style.css`)

A light clinical theme in the visual language Greek diagnostic laboratories use.
The reference was **bioiatriki.gr**: its computed styles were measured and the
*language* adopted -- deep institutional blue for navigation and headings, white
cards on a faintly blue-grey page, warm grey body text rather than black, soft
shadows, 10px card corners, pill buttons, one geometric sans throughout. Nothing
of theirs is reproduced: no logo, no wordmark, no imagery, no copy. This is an
unaffiliated university project that should read as belonging to the same
profession, not to that company.

| Token | Value | Role |
|--------|--------|------|
| `--accent` | `#004380` | navbar, buttons, links, headings, focus rings |
| `--bg-canvas` / `--bg-surface` | `#f2f5f8` / `#ffffff` | page / cards |
| `--text-primary` / `--text-secondary` | `#545454` / `#5f6b76` | body / muted |
| `--radius` / `--radius-pill` | `10px` / `999px` | cards / buttons |

Typeface is **Montserrat** -- the closest freely licensed geometric sans to the
reference site's Gotham, and one of the few that ships a Greek subset, which
this project needs. **IBM Plex Mono** stays for anything that is a reading
rather than prose (symptom scores, codes, map values).

**Contrast:** every pairing used in the stylesheet was checked against WCAG 2.1
AA with the relative-luminance formula. Brand blue on white is 9.9:1, body text
7.6:1, muted text 5.5:1. One inherited value was deliberately *not* copied: the
reference site's own muted grey (`#777`) reaches 4.48:1 on white and would fail
AA for body text, so ours is darkened to `#5f6b76`. Pairs added with the
account pages and the map: muted text on `--bg-elevated` 4.7:1, on
`--accent-tint` 4.7:1; brand blue on `--accent-tint` 8.5:1.

**Status surfaces are pale washes with dark ink** (`--success-tint` behind
`--success`, and so on): success 4.8:1, warning 5.8:1, danger 5.6:1. The map's
category badges use the same pairs and always carry a text label, so a level is
never shown by colour alone.

**Chart.js:** `dashboard.js` reads `--text-secondary` and `--border` from the
custom properties at load time and applies them as `Chart.defaults.color` /
`Chart.defaults.borderColor`, so the chart theme cannot drift from the CSS
theme. Series colors live in one `CHART_COLORS` map keyed by **what is being
drawn** -- never by position in a list, so filtering one pollen out cannot
repaint the others. The six categorical hues were validated for a light surface:
lightness band, chroma floor, colour-vision separation (worst adjacent pair
ΔE 8.2 for deuteranopia) and at least 3:1 against white.

**One measure per chart.** Temperature and humidity each have their own chart
with one y-axis. Until October 2026 they shared a plot with an axis each;
there the place where the two lines cross is set by the axis ranges rather
than the data, so the picture suggested a relation the numbers did not show.
Humidity is drawn on the whole 0-100 range, its natural frame, so the same
value sits at the same height for every city and period. With a single series
the card's heading names it and there is no legend box.

**Charts and their canvases.** `dashboard.js` keeps every chart in one
registry keyed by canvas id and destroys a chart before drawing on its canvas
again. That covers the empty placeholders drawn when the data cannot be
loaded, which earlier stayed on their canvases and made the next "Load" fail.

**Dates on offer.** The date pickers are limited to the days the collection
holds (`collected` in `GET /api/env/capabilities`), because the charts read
what the collector stored and not the providers. The line under the controls
says where the numbers come from (hourly model estimates from Open-Meteo:
CAMS for pollen and air quality, plus the weather), which days are stored,
that the days after today are forecasts, and that Google's daily pollen index
is on the map and not in these charts. It comes back after "Clear range" and
after a corrected range.

**Reports Severity.** The chart averages the reports of the chosen city per
day over the last 30 days (`GET /api/reports?city=&days=30`). A report belongs
to the city nearest to its coordinates, so reports sent before the form had a
city list are counted too.

## Navbar

Single shared markup block (`<nav class="navbar">`, copied identically across
the pages -- there is no templating layer) and a single style block in
`css/style.css`. `.navbar a.active` marks the current page. `navbar.js`
replaces "Sign in" with the account's email (linking to the account section of
the profile page) and adds a "Sign out" button once the server confirms a
session.
