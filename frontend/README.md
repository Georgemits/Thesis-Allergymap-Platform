# frontend

Plain HTML/CSS/JS frontend for AllergyMap. No build step -- served as static
files, from the **same origin as the API**: nginx proxies `/api` in Docker
(http://localhost:8080), and Flask serves the pages itself when run directly
(http://localhost:5000) and when deployed. Same origin is required: sign-in is a
session cookie, which the browser only sends to the address that set it.

## Pages

| Page             | Purpose                                             |
|-------------------|------------------------------------------------------|
| `index.html`       | The map: the whole of Greece coloured by one variable of three categories (allergens, humidity and temperature, dust and particles), by prefecture, by 0.1° grid cell or as filled contours, hour by hour for the stored days and the forecast, or day by day for the past months; hover for values, click a prefecture, a cell or a city for every factor there; ranking; measured values from the monitoring stations on request |
| `myhealth.html`    | myHealth: a participant's own page, with five sections under tabs. A visitor sees none of them, only what the page is and the way to an account (*Sign up*, *Sign in*). *Today*: the health status of one city as a lab report (the level of the day, the next three days, every factor with its reference bands and level, and the participant's own risk). *My symptoms*: the participant's own reports over time, each at its own score, with when the symptoms started, peaked and dropped. *Symptoms and environment*: "Your forecast" (personal risk for today + 3 days) and the correlation results (the delays side by side, combinations with temperature or humidity). *Environment*: one city's charts (Chart.js) with a relative "Days" window or a custom date range. *My allergy data*: allergy profile, account (password change, sign out) and data deletion |
| `report.html`       | Symptom report form: the daily questions of the Allergymap VAS tool and six single symptoms, all on 0-12 sliders, placed at an exact position (the browser's, shown as a pin that can be moved). Needs sign-in |
| `health.html`, `dashboard.html`, `profile.html` | The addresses of the three pages that became myHealth (1 December 2026). Each only sends an old link on to its section (`js/moved.js`) |
| `login.html`         | Sign in, create an account (emailed code), reset a forgotten password |
| `news.html`          | News: the posts of two organisations on Bluesky in one feed, a box for each, older ones as one scrolls: Copernicus (CAMS and the climate service) and the journal *Allergy* of EAACI; and a link to meteo.gr on X |

## JS (`js/`)

| File            | Purpose                                                    |
|------------------|--------------------------------------------------------------|
| `i18n.js`         | The two languages, English and Greek (global `I18n`): which language the participant gets, and how a text of a page or of a script gets its Greek. See *Languages* below |
| `lang/el.js`, `lang/el-login.js`, `lang/el-report.js`, `lang/el-map.js`, `lang/el-myhealth.js`, `lang/el-news.js` | The Greek texts, English on the left and Greek on the right: what every page shares (header, banners, cities, factors, levels, the words more than one page says, the map engine's buttons, the backend's messages), and one file per page |
| `api.js`          | Thin `fetch` wrapper around the backend API (single source of truth for all endpoint URLs). Puts the backend's error messages into the page's language (`I18n.message`), and names the participant's language in every request (`Accept-Language`), which is how the backend knows in which language to write an email |
| `session.js`       | Who is signed in: one `GET /api/auth/me` per page, shared; safe `next` redirects |
| `navbar.js`         | The site header, written into the placeholder every page carries: the strip, the brand, the menu, "Report symptoms", the account area ("Sign in", or "Sign out"); and the banners under it: "Demo account -- simulated reports", and the high-risk alert. Also the small helpers the pages share (`formatForecastDay`, `driverLabel`, `riskBandName` for the name of a risk band in the page's language, and `midSentence`, which writes a factor's name inside a sentence: "olive pollen", but "PM2.5" and "Saharan dust") |
| `scales.js`         | The colour classes: one flat colour per published level (allergens, particles) or per value class (temperature, humidity), from the scale the backend sends with each variable. Shared by the map and the health status page |
| `mapstyle.js`       | The basemap (ES module): the MapLibre style around the data layers, for vector tiles and for the fallback without them; the fonts of the labels; the check that the tile server answers |
| `maplayers.js`      | The data layers (ES module): one frame drawn by prefecture, by grid cell or as filled contours, the grid lines, hover and selection outlines, and reading the value at a point |
| `map.js`           | The map page (ES module; MapLibre GL JS + the modules it imports): variables, views, time, legend, readout under the pointer, details of a prefecture, cell, city or station, ranking, markers, URL state |
| `mapbar.js`        | The bar over the map (ES module): *Where*, *What*, *When*, each with its panel; the list of places with its search and the calendar. Says what was chosen; `map.js` decides what it means |
| `mapfold.js`       | The arrow on the panel's edge (ES module): slides the panel and the controls on the map away and back, keeping the map still, and calls the controls back while the pointer is where they stand |
| `mixedframe.js`    | Several variables on one map (ES module, pure functions): the highest published level any of them has in each place, and which one has it |
| `myhealth.js`       | The sections (tabs) of myHealth: asking who is signed in and showing a visitor the way to an account instead of the sections; then switching, the arrow keys, the open section in the page's #fragment, and starting a section's script the first time the section is opened |
| `news.js`           | The News page: asks Bluesky's public service for the accounts' posts, puts them in one feed, newest first, and writes them into the page as text, links and pictures that are checked first. See *News* below |
| `moved.js`          | Sends the old addresses (`health.html`, `dashboard.html`, `profile.html`) on to `myhealth.html`, keeping the query string and the #fragment |
| `health.js`         | myHealth, *Today*: level of the day, outlook, the panel of factors, the participant's own risk, precautions. Draws its bars itself (no Chart.js) |
| `symptoms.js`       | myHealth, *My symptoms*: the participant's own reports over a chosen period: figures, a chart of every report at its own score with the episodes marked (when symptoms started, peaked and dropped), the same reports as a table, the map of where they were made (`ownmap.js`), and a bar per question and symptom. Draws the chart itself as inline SVG (no Chart.js) |
| `ownmap.js`         | myHealth, *My symptoms*, the participant's own map (ES module): their reports of the chart's period per area from `/api/reports/me/map`, drawn as the heat surface of the reports map, with the details of a clicked area under the map and the areas as a table |
| `heatsurface.js`    | The heat surface of symptom reports (ES module, no imports): areas with a number of reports and a mean score, drawn as one picture whose colour is the mean around a place and whose opacity is the number of reports around it. Shared by `crowdmap.js` and `ownmap.js` |
| `auth.js`           | The sign-in page's views and flows                            |
| `profile.js`        | myHealth, *My allergy data*: allergy profile form (built from the API's allergen catalogue), password change, erasure |
| `report.js`         | The VAS sliders, where the report is made (the browser's position as a movable pin on a small map, or a pin placed by hand), submission, sign-in gate |
| `crowdmap.js`       | The symptom reports view of the map (ES module): reports per cell from `/api/reports/crowd`, drawn with colour for the mean score and opacity for the number of reports, as heat (`heatsurface.js`) or as cells; its legend, readout, popup and controls |
| `forecast.js`       | The "Your forecast" card: risk per day, what drives it, and whether it comes from the declared profile or from what the participant's reports taught the model. Draws no chart, so it works even if Chart.js fails to load |
| `correlations.js`   | The "Symptoms and environment" card: how closely each environmental factor moves with one symptom, for all participants, one city or the signed-in participant's own reports, at a chosen exposure lag; the same coefficients at every lag side by side; and the average score per band of one factor and of temperature or humidity. Draws no chart either |
| `dashboard.js`      | myHealth, *Environment*: Chart.js charts (pollen, air quality, temperature, humidity, report severity) and date-range picker wiring |

Load order on every page: `i18n.js` and the Greek texts (`lang/el.js`, then
the page's own file) in the `<head>`; `navbar.js` straight after the header's
placeholder at the top of the body (so the header is there before the page is
drawn); then, at the end, on a translated page the one line
`<script>I18n.apply();</script>`, and `api.js`, `session.js` and the page
script. The map loads
`scales.js` and then `map.js` as an ES module (`<script type="module">`),
which imports `mapstyle.js`, `maplayers.js` and MapLibre; myHealth loads
`scales.js`, `myhealth.js` and then its sections' scripts (`health.js`,
`symptoms.js`, `forecast.js`, `correlations.js`, `dashboard.js`,
`profile.js`); `symptoms.js` imports `ownmap.js` (and with it MapLibre,
`mapstyle.js` and `heatsurface.js`) only once a signed-in participant has
reports to place. Module
scripts run after the classic ones,
so `API`, `Session` and `Scales` exist by then. There is still no build step.

`vendor/` holds MapLibre GL JS, the two d3 modules that compute the contours,
and the map labels' font files (see `vendor/README.md`). `data/` holds the
prefecture layer the map draws (`regions.geojson`, `region-borders.geojson`,
`greece-outline.geojson`, `land.geojson`, written by
`data_collection/make_regions.py`) and `greece.geojson`, the land boundary
the grid's cells were chosen from (`data_collection/make_grid.py`; the map no
longer draws it).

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

**What needs an account** (`report.html`, and myHealth as a whole) shows
visitors the way to an account instead of its content, and handles a 401
later on (an expired session) with a sign-in prompt. `report.html` asks for the browser's location
only once someone is signed in.

**What a report asks** (`report.html`). The form follows the VAS tool of the
Allergymap papers (Kalogiros et al. 2018, Fig. 2; "A Complementary Sensing
Platform for a holistic approach to Allergic Rhinitis monitoring", Fig. 4):
"Symptoms today?", "Rhinitis symptoms today?", "Asthma symptoms today?",
"Conjunctivitis (eyes) symptoms today?", "Work/School today?" (yes or no)
and, for those who were there, "Allergy symptoms affect your work today?".
Every slider runs from Low to High on the papers' scale, 0 to 12 ("zero
corresponds to the absence of symptoms and twelve to a severe allergic
outbreak"). The six single symptoms the form asked before are kept under
them as optional detail, on the same scale. The answers are sent as `vas`
(and `at_work`), the six symptoms as `symptoms`. The sliders are drawn by the
page, not left to the browser (`.symptom-row input[type=range]` in
`css/style.css`): a thick track with an edge, filled in the brand blue up to
the chosen score (`report.js` sets `--fill`), and a large round handle, so
that the bar is plain to see on the white card and easy to take hold of.

**Where a report is made** (`report.js`). A report carries an exact position:
the symptom reports map is built from where reports were made, not from
which city they belong to. The form asks the browser for the position and
shows it as a pin on a small map (MapLibre, loaded on demand; the same
basemap as the main map), with the coordinates under it. The participant
checks it and, if it is wrong, drags the pin or clicks the map (the papers'
"Is this your location?" step); "Use my location" goes back to the browser's
answer. When the browser gives no position (access refused, not supported,
no answer within ten seconds) the status line says so and the participant
places the pin; the map then opens on the city of their allergy profile, if
it names one. A moved or hand-placed pin is sent with
`location_source: "pin"`. Only when the small map itself cannot be drawn (no
WebGL 2) does the form fall back to the list of collected cities. The note
under the map says what happens to the position: it is stored exactly, and
the public map never shows single reports, only areas of about 450 m and
larger. On a phone each question sits above its slider, so the form fits the
screen instead of scrolling sideways, and the words at the two ends of a
slider ("Low", "High") sit under it instead of beside it: beside it they
left the slider 60 to 80 px on a 360 px screen, and half of that with the
longer Greek words.

**My allergy data** (a section of myHealth). `profile.js` builds the allergen form from
`GET /api/profiles/allergens` instead of hard-coding the list, which the
backend already owns. Severity is a segmented control of real radio inputs --
visually replaced by chips, but still in the DOM, so keyboard and screen-reader
behaviour is the browser's own. Deleting the profile or the account arms the
button on a first click and runs on a second, instead of calling `confirm()` (a
native modal blocks the page and reads as a browser warning). Deleting the
account also asks for the password.

**Your forecast and alerts** (items #9, #10). `session.js` fetches
`GET /api/profiles/me/risk` once per page (`Session.risk()`), shared by the
"Your forecast" card (`forecast.js`), the risk under *Today* (`health.js`)
and the alert banner (`navbar.js`). The banner
appears on every page when a coming day scores 50 or more, and can be
dismissed for the rest of the browser session. *My allergy data* has a city
list (from `GET /api/profiles/allergens`), because the forecast is for the
participant's city.

**Symptoms and environment** (`correlations.js`). The section shows the
correlation engine's results (`GET /api/correlations`, and
`GET /api/correlations/me` for "Only my reports", which the section opens
on). The participant picks the symptom, the reports (all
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
  average on the full 0-12 scale, never stretched to the table's own range, so
  a small difference stays small. A cell with fewer than 5 reports shows a
  dash and its count.

While any part reloads, what it showed stays in place, dimmed.

**The demo account** (`backend/scripts/seed_demo_account.py`) is labelled on
every page it signs in to: `navbar.js` shows a banner saying its symptom
reports are simulated whenever `GET /api/auth/me` returns `demo: true`.

Until September 2026 the frontend kept an anonymous device id in
`localStorage` and offered it as a "transfer code" to copy to another device.
That model, `identity.js`, and the `env.local.js` API-address override are gone.

## The map (`index.html`, `js/map.js`, `js/mapbar.js`, `js/mapfold.js`, `js/mixedframe.js`, `js/maplayers.js`, `js/mapstyle.js`, `js/scales.js`)

The landing page shows the environment across the whole of Greece. Its data
is one value per cell of a 0.1° grid (about 11 × 9 km; 2,955 cells, 2,039 of
them on land) and one per prefecture, written by the collector
(`data_collection/README.md`, "Greece-wide grid") and read through
`GET /api/env/grid*` (`backend/README.md`, "Greece-wide grid"):

| Request | When |
|---|---|
| `GET /api/env/grid` | Once: the cells, the variables with the scale each is read on, the three categories, the prefectures, and what is stored |
| `GET /api/env/grid/times?variable=&kind=hourly|daily` | Per variable: the stored hours (slider range) or days (the days open on the calendar) |
| `GET /api/env/grid/hourly?variable=&at=` | One frame per slider position: a value per cell (`values`) and per prefecture (`region_values`); frames are kept in memory (up to 240) and the next hours are prefetched |
| `GET /api/env/grid/daily?variable=&date=&stat=mean|max` (and `&to=` for a range of days) | One frame per day, or one for a whole range of days |
| `GET /api/env/grid/region?id=&at=` or `&date=` (and `&to=`) | On selecting a prefecture: every variable's mean over it and its highest cell |
| `GET /api/env/grid/point?lat=&lon=&at=` | On selecting a cell: every variable in it, with its level, its prefecture, the nearest collected city and the nearest station |
| `GET /api/env/map?offset_hours=` | The ten cities' own snapshots (the bar's *Where*, the ranking, Google's pollen index in the details) |
| `GET /api/env/stations?variable=&at=` | With "Measuring stations" on: every station measuring the variable, its hourly mean at the slider's hour and the model's value for its cell |
| `GET /api/env/stations/<id>?variable=&hours=48` | On selecting a station: its last 48 h, summarised in one line of the details |

**One bar: where, what, when (`mapbar.js`).** The advisor asked (10 December
2026) for one bar in the middle, like the search bar of a travel site, in
place of the tabs and the *Time* box of the panel. It serves both maps
(environment and symptom reports). Every choice takes effect at once, so the
map behind an open panel already shows it.

- *Where*: all of Greece, which is how the map opens; one of the collected
  cities; or a prefecture. A search field finds them by either name, with or
  without accents. The map goes there and the details of the place open (on
  the reports map it only goes there). Selecting a place on the map or in the
  ranking writes it in the bar too. `p=` in the URL.
- *What*: *All allergens* or any of the six pollens, any of *Dust and
  particles* (Saharan dust, PM₁₀, PM₂.₅), or temperature or humidity. The
  first two groups can be chosen together; the weather is shown alone. With
  all the allergens on, pressing one leaves only that one. What the page opened
  on by itself is replaced by the first choice, not added to. Something always
  stays chosen. On the reports map: the question the reports are read by.
- *When*: a calendar of two months (one on a phone) where only the stored
  days can be pressed. One click is one day; a second click makes it a range,
  in either direction. The arrow keys move between the days. On the reports
  map the last 24 hours, 7 or 30 days stand above it.

Days chosen on one map are shown on the other too when the visitor switches,
so that what was in the air and how people felt can be compared.

**Several allergens together (`mixedframe.js`).** The concentrations of
different pollens cannot be added: 100 grains/m³ are "moderate" for olive and
"high" for grass. What they share is the published level, so each prefecture
or cell takes the highest level any of the chosen has there, and the readout
and the popup say which one that is ("because of: Olive"). Each value is
turned into its level plus how far it is towards the next one; the whole part
is exactly the published level, and the fraction only settles which of two
equal levels leads, the order of the ranking and the contours of the smooth
view. The page builds this from each variable's own frame, so the backend has
no endpoint for it. If a variable has no frame at that time the status line
says so and the map is of the others. A prefecture's level is the highest
among the levels of its variables' means.

**Three ways to see a frame** (the switch on the map, `view=` in the URL):

- *Prefectures*: each of the 51 prefectures (νομοί) and Mount Athos is filled
  with the colour of its own value, the average of the grid cells over its
  land, which the backend computes (`app/services/regions.py`). The default
  view. The name of each prefecture is drawn on it.
- *Grid cells*: every cell is a square in the colour of its value: the data
  exactly as stored.
- *Smooth*: filled contours. Where the value crosses a class edge is found by
  interpolating between the centres of neighbouring cells (marching squares,
  `vendor/d3`), so the field looks continuous while every colour still ends
  at a threshold. This is drawing, not data: its readouts give the cell's own
  stored value, as in the cell view.

"Grid lines" draws the outline of every cell over any view, to show the
resolution the values really have. Prefecture borders are drawn in every
view.

**Colour classes (`scales.js`).** One flat colour per class, with a hard edge
at every threshold, in all three views; there is no gradient inside a class,
so wherever a colour changes a threshold was crossed. The number is always
beside the colour (legend, readout, tables), so nothing depends on telling
two shades apart.

- Allergens and particles have five published levels — none, low, moderate,
  high, very high — on thresholds shared with the risk model: AAAAI National
  Allergy Bureau for pollen (trees 1/15/90/1500, grasses 1/5/20/200, weeds
  1/10/50/500 grains/m³), the European Air Quality Index bands for PM₁₀
  (15/45/120/195 µg/m³) and PM₂.₅ (5/15/50/90), and the PM₁₀ bands for
  Saharan dust. A pale tint for "none", then green, yellow, orange, red
  (`#dfe9e2`, `#52b256`, `#f7d44a`, `#f29a2e`, `#d93b2b`). The same five
  colours mean the same five words on the health status page.
- Temperature and humidity have no published allergy scale, so they are
  never given a level: temperature is shown in classes of 5 °C (blue to red)
  and humidity in classes of 10 percentage points (sand to blue), labelled
  with their ranges only.

The backend sends each variable's edges and level names; this file only adds
the colours. Until 21 November 2026 the map drew a continuous green-to-red
field; the class colours replaced it so that the cut-offs are visible.

**The legend** is a ladder of the classes, highest on top, each with its
name, its range and how much of the country is in it at this moment: the
number of prefectures in the prefecture view, the share of the land cells in
the other two. It collapses into one strip; on a phone it is a bar under the
map and starts collapsed.

**Time.** The dock under the map shows the chosen days, with arrows that move
the day, or the whole range keeping its length. For one day that has stored
hours (the recent days and the forecast, up to five days ahead) *Hours* gives
a slider over the hours of that day, with a play button (one frame every
0.9 s) and "Now"; moving to another day keeps the hour. *Mean* and *Maximum*
show the day as a whole. Older days have only these two, and so has a range,
which is one frame: the mean of the daily means, or the highest daily maximum.
A range may hold days that are not stored; the status line then says how
many, and the frame is of the others. In the page's address: `t` for an hour,
`d` for a day and `d2` for the end of a range.

**The whole width for the map (`mapfold.js`).** The arrow on the right edge
of the panel, half way down, slides the panel out to the left and the two
rows of controls (the bar, and the switches under it) out to the top; the
same arrow, then on the left edge of the window, brings all of it back. The
site's header stays. While they are away the two rows come down when the
pointer goes where the bar stands (a short line marks the place; on a touch
screen it is tapped), or when the Tab key enters them. They stay while a
panel of the bar is open and leave shortly after the pointer does.
A map somebody has moved stays exactly still on the screen; one that still shows the whole country is fitted to its new box. What is said only in
the panel opens it again: the details asked for from a popup, and errors. The
page always opens with everything in place. At 900 pixels or less the panel is
under the map and there is no arrow.

**Reading a value.** A one-line hint says how, until the first click: beside
the map's controls on a wide screen, as a line between the map and the legend
on a phone, where it speaks of tapping. Moving over the map shows a readout
beside the pointer:
in the prefecture view the prefecture's name (English and Greek), its value,
its class and its highest cell; in the other views the cell's value, its
class, the cell centre and the prefecture it lies in. Nothing is read over
the sea. A click selects what was under it: the prefecture is outlined and
the panel lists every factor's mean and highest cell there
(`/api/env/grid/region`); a cell is outlined and the panel lists every factor
in it (`/api/env/grid/point`); a city, chosen in the bar or in the
ranking, does the same for its cell and adds Google's pollen index where there
is one. (The cities had dots on the map until 24 December 2026; they kept one
size at every zoom and hid what was under them, and the basemap names the
cities already.) A popup on the map
repeats the value on the map. When days are shown as a whole, a prefecture's panel
gives every factor's daily mean, or its mean over the chosen range of days
(with the maximum, only the chosen variables, from the frame itself) and a cell's panel only the chosen variables. Escape, the close button or a click on the sea deselects. The stations' markers are real
buttons (Tab reaches them, Enter or Space opens them), and the ranking list
("Highest first", by prefecture or by city) reaches every value without the
map at all.

**The prefecture layer** is four static files in `data/`, written by
`data_collection/make_regions.py` together with the backend's membership
file: `regions.geojson` (the 52 polygons, grown about 3 km into the sea so
that the basemap's more detailed coastline never leaves a strip of land
uncoloured), `region-borders.geojson` (each shared border once, so it is
drawn once), `greece-outline.geojson` (what is Greece, to hide what a square
cell colours across a border) and `land.geojson` (the land of the region, for
the fallback basemap). They are the prefectures as they stood until 2010
(NUTS 2010 level 3, from Eurostat/GISCO at 1:3 million). Their licence asks
for the notice "© EuroGeographics for the administrative boundaries", which
the map's credits and the page's footer carry.

**Measuring stations.** The field is a model; the squares are measurements.
With the "Measuring stations" box ticked (`&st=1` in the URL), the page asks
`GET /api/env/stations?variable=&at=` for the slider's hour, every time the
hour or the variable changes (debounced, and guarded by a request id like
the frames), and draws one 12 px square per station that reported a value
within 3 hours of that hour — the hourly means of the Greek national
air-quality network (ΕΔΠΑΡ, Ministry of Environment), as redistributed by
OpenAQ from the EEA feed. A square is filled with the class colour of the
*measured* value, with a dark border and a white halo, so it reads on any
colour; where squares overlap at the national zoom the higher
value is on top. A click, or Enter on a focused square, opens a popup —
"Measured 31.0 µg/m³ at 14:00 · Model (cell) 24.0 µg/m³ · Difference +7.0"
— and the details panel (measured, model and difference rows, the network,
the observed hour, the station id, and one line summarising its last 48 h).
The box is enabled only by the hour and only for one particle variable
alone; when the API answers 400 for a variable (Saharan dust) the box
goes off with a note. In the forecast hours the squares disappear and the
note says so, because a station has no future.

**Map engine and basemap (`mapstyle.js`).** The map is drawn by MapLibre GL
JS 6 (WebGL 2; vendored, see `vendor/README.md`), which replaced Leaflet on
21 November 2026: vector rendering keeps labels and lines sharp at every
zoom, and the data layers are part of the map's own layer stack instead of a
canvas on top of it. The stack is what makes the coast exact:

    land colour
    data fills (prefectures | cells | contours), grid lines
    mask over everything that is not Greece
    sea                      <- drawn ON TOP of the data
    rivers, roads, country borders
    prefecture borders, outline of the selection
    place names, prefecture names

The background is OpenStreetMap data as vector tiles in the OpenMapTiles
schema from OpenFreeMap's public server (no key, no account; credits on the
map). Only the tiles come from there: the style is this project's own, a
quiet almost colourless base, so the only colour on the map is the data.
Labels are drawn with the style's `font-faces` from the font files in
`vendor/fonts` (the site's own faces), so no glyph server is involved.
Before creating the map the page asks the tile server for its description
with a 4-second limit; if there is no answer (offline, blocked, down) the
map is drawn from `data/land.geojson` instead — coastlines and prefecture
borders, no roads or towns — and a note on the map says so. Rotation and
tilt are off; zoom runs from the country to about a city.

The page's markers are HTML buttons above the map, which MapLibre's label
placement cannot see; an invisible symbol at each marker reserves its place
(`maplayers.js`, "obstacles"), so no name is drawn under a marker.

**When the backend is a step behind.** The frontend is served straight from
the folder, while the backend and the collector are images that have to be
rebuilt, so the page also has to work for a while against the previous
backend: without a value per prefecture the prefecture view and ranking are
switched off (the borders stay) and the map opens on the cell view; without
the weather variables the bar does not list them; and a variable whose frames have
not been collected yet says so in the status line instead of showing an
empty map without a reason.

**When the data are old or incomplete.** The collector may not have run for
a while (a laptop that was off), and a pass can lose part of its requests.
The page does not hide either. If the stored hours of the variable on screen
end before the present hour, the status line under the time controls says
"Not up to date", names the newest hour that is stored (the hour the map
then opens on) and that the collector's next pass brings it up to date. If
fewer than three quarters of the grid cells have a value in the frame on
screen (the last hours of a forecast, a pass that lost requests), the line
says what share has one; prefectures and cells without a value stay
uncoloured, and the legend says so.

**What the page will not do.**

- Present drawing as finer data. The smooth view's readouts are the cell's
  stored value; the legend says what one colour stands for in each view, and
  the footer that a value is a model estimate for a cell.
- Give a prefecture a number without saying what it is: the mean of its
  cells, with the highest cell beside it.
- Pass a measurement off as the model or the other way round: a square is a
  different shape, its popup says "measured" and "model (cell)" side by
  side, and squares exist only where and when a monitor reported.
- Invent levels: the bands are the published ones, temperature and humidity
  get none, and a missing value is "no data", never "none".
- Colour the sea, or anywhere outside Greece.
- Guess at the time range: slider and calendar are bounded by what the
  backend says is stored, so a fresh installation simply shows fewer hours.

**Default view and URL.** A signed-in participant with a profile starts on
the allergen that affects them most. Otherwise the map opens on all the
allergens together or, when there is hardly any pollen in the cities, on the
allergen or particle that is most pronounced right now relative to its scale.
It opens on the present hour and on the whole of Greece. The map never waits more than
1.5 s for the account before drawing. It opens fitted to the country and
stays fitted when its box changes size (a window resized, a phone turned)
until the camera is moved by a gesture, a control or a selection; after
that a resize leaves the camera alone. The URL records the whole view, so it
can be shared: `?v=olive_pollen&mode=hourly&view=regions&t=2026-11-06T15:00:00Z`,
`?v=temperature_2m&mode=daily&view=smooth&d=2026-10-20&stat=max&grid=1`,
`?v=olive_pollen.birch_pollen&p=city:Athens`.

## Symptom reports on the map (`js/crowdmap.js`)

The map has two sources, switched with **Environment / Symptom reports** in
its toolbar (`src=crowd` in the URL; `setSource` in `map.js`). The first is
everything above: what models and stations say is in the air. The second is
mobile crowdsensing, the subjective half of the platform: what participants
say they feel, from where they are. While it is on, the environmental layers,
markers, controls and legend are out of the page (elements carry `data-for`),
and the map may be zoomed further in (16 instead of 12).

**Colour is intensity, opacity is density.** The view follows the allergens
map of the Allergymap paper (Kalogiros et al. 2018, IV.A): "there are two
factors that yield the colors of the heatmap. The first one is the level of
the allergen affection scale that each user inserted into the database. The
second one is the dense of location traces located in a specific area. The
more the traces the lower the transparency of the color layer is." So an
area's colour is the mean of its reports' scores, in four flat classes of
three points on the 0-12 scale (the level colours of `scales.js`, `vas_12`),
and its opacity is the number of reports in it: one report is faint, a busy
area is solid. The two are never blended into one number, because one strong
report in an empty area and a hundred mild ones in a city are different
facts. The count at which an area is solid (`density_reference`, the 90th
percentile of the counts) comes with the data, so the same count looks the
same wherever the map is panned; the legend shows both scales.

**Data.** `GET /api/reports/crowd?hours=&measure=&zoom=&bbox=&simulated=`
(or `from=&to=` in place of `hours`, for a range of whole days) returns, per cell, its centre, the number of reports and their mean and
highest score. Reports are stored at their exact position, but the page never
receives one. Cells follow the zoom: each level halves them, from about 14 km
for the whole country down to about 445 m from zoom 11 on, which is the floor
(the papers present a position "inside a 400-meter radius"). The page asks
again when the map stops moving, unless the last answer still covers the
screen. A click asks `/api/reports/crowd/cell` for the cell's popup: every
question's count, mean and highest score.

**Controls.** What the mean is taken of (all symptoms, rhinitis, asthma,
conjunctivitis); the period (24 hours, 7 days, 30 days, or *Dates*: a range
of whole days, *From* and *To*, in Athens time, opening on the last three
days and at most 366 days long); and how the cells are drawn, *Heat* or
*Cells*. `ch` (or `cf` and `ct` for a range of days), `cm`, `cv` and `sim`
in the URL.

**Heat is one continuous surface.** Drawing every cell as its own disc or
square gives a speckled picture, because neighbouring cells with a few
reports each have different means. In the heat view every cell is instead
spread over its neighbourhood with a bell-shaped weight (a Gaussian 1.15
cell widths wide, times the cell's number of reports), and at each point the
page takes the weighted mean of the scores around it and the weighted number
of reports around it. The mean gives the colour, on a continuous
green-yellow-orange-red ramp that passes through the class colours at the
middle of each class; the number of reports gives the opacity, on the same
reference count as the cells. The surface is computed in the page on a small
canvas (`drawSurface` in `js/heatsurface.js`, which the participant's own
map in myHealth draws with too), handed to the map as an image laid over the
screen's area and its margin, under the sea like every other fill, and
drawn again whenever the map stops moving. It is drawing, not data: the
readout and the popup always give a cell's own count and mean, and *Cells*
shows the squares exactly as counted, one flat colour per class. The legend
follows the view: the ramp with the class edges as ticks, or the classes
with the number of areas in each.

**Simulated reports.** `backend/scripts/seed_crowd_reports.py` writes a
simulated crowd so that the map can be judged before there are participants.
The switch "Simulated reports" appears only when such reports are stored;
while it is on, the toolbar and the legend carry a notice, and every count says how many
of its reports are simulated. With it off the map shows real reports only.

## myHealth (`myhealth.html`, `js/myhealth.js`)

Health status, Dashboard and My profile were three pages until 1 December
2026. They are one page now, named as the Allergymap papers name theirs (the
"myHealth platform": the participant's health status, their own symptoms and
footprints, and their allergy data in one place). The menu is Map, myHealth,
News.

**Only for a signed-in participant.** `myhealth.js` asks who is signed in
(`Session.current()`) before it opens anything. A visitor gets one card in
place of the sections: what myHealth is, a *Sign up* button and a *Sign in*
button (both come back to the section that was asked for), and a link to the
map, which stays open to everyone. No section is started for a visitor, so
the page asks the server for no data at all, the public status and charts
included. Until 10 December 2026 a visitor could read the public parts
(*Today*, *Environment*, the correlations over all participants) and met a
sign-in prompt in the others; the advisor asked for the page to show nothing
without an account and to lead to signing up. A session that ends while the
page is open is still handled by each section (a 401 becomes a sign-in
prompt).

The page has five sections under a strip of tabs, one shown at a time:

| Section | From | Script |
|---------|------|--------|
| Today | the Health status page, without the symptom summary | `health.js` |
| My symptoms | new: the participant's reports over time (it replaced the 30-day summary of the Health status page) | `symptoms.js` |
| Symptoms and environment | the Dashboard's "Your forecast" and correlations | `forecast.js`, `correlations.js` |
| Environment | the Dashboard's charts | `dashboard.js` |
| My allergy data | the My profile page | `profile.js` |

**A section loads when it is first opened.** Each section's script hands
`myhealth.js` a function (`MyHealth.onFirstShow("today", start)`), and
`myhealth.js` runs it the first time the section is shown. A section nobody
opens asks the server for nothing, and no chart is drawn into a hidden box
(Chart.js sizes a chart from its box). One section failing to start does not
stop the others.

**The open section is the page's #fragment** (`myhealth.html#symptoms`:
`today`, `symptoms`, `causes`, `environment`, `profile`), so a section can be
linked to and survives a reload. A fragment that names an element inside a
section opens that section and scrolls to the element (`#forecast`,
`#account`), which is also how links between sections are written
("Set up your profile" is a link to `#profile`). The section names are not
element ids, so the browser does not jump on its own.

**Tabs.** The strip follows the WAI-ARIA tabs pattern: a `tablist` of
buttons with `aria-selected`, the arrow keys, Home and End moving between
them, and each `tabpanel` labelled by its button. On a narrow screen the
strip scrolls sideways.

**Old addresses.** `health.html`, `dashboard.html` and `profile.html` remain
as pages of a few lines that load `js/moved.js`, which goes on to
`myhealth.html` with the same query string and fragment
(`health.html?city=Patras` opens *Today* for Patras,
`dashboard.html#forecast` the forecast card).

**The city** of *Today* is written into `?city=`; *Environment* opens on the
same city and keeps its own selector after that.

## My symptoms (a section of myHealth, `js/symptoms.js`)

What the Allergymap papers call the "myHealth status line graph": the
signed-in participant's own symptom reports over time. Its data is one
request, `GET /api/reports/me/summary` (`backend/README.md`, "My symptoms"),
which also finds the episodes; the script only draws.

**Filters.** One row above everything it scopes: the period (the last 30
days, 90 days or year, or *Dates*: a from-to range of whole days in Athens
time, at most 366) and the question (all symptoms, rhinitis, asthma,
conjunctivitis). Changing the period asks the server again, with the old
answer left on screen, dimmed, until the new one arrives; changing the
question only redraws, because the answer holds every question. `sp` (or
`sf` and `st`) and `sm` in the page's address.

**What is shown**, top to bottom: four figures (reports, highest score, days
at 6 or more, episodes); the chart; its legend; the episodes in words
("Started Mon 9 Nov, peaked Sat 14 Nov at 11 / 12, dropped Sat 21 Nov");
the same reports as a table, folded; the map of where the reports were made
(below, "Where"); and a bar per question and symptom for the same period.

**Scores as they were reported.** The figures, the chart and the table show
each report's own score and no mean of several (asked for by the advisor on
10 December 2026; before, a day was one dot at the mean of its reports and
the second figure was the mean score). Where a day needs one score, for the
episodes and the count of days at 6 or more, it is the highest score
reported on that day. The bars per question and the map under the chart
still summarise many reports each, as means.

**The chart** is inline SVG drawn by the script at the width of its box, and
drawn again when the box changes width, so its text is the same size on a
phone (no Chart.js). Its rules:

- One dot per report, at the time it was made and at the score it gave, on
  the 0-12 scale: two reports of one day are two dots. The time axis runs
  from the first midnight of the period to the last, so a day is a stretch
  of it and a report sits in its day at its hour. A 2px line joins the
  reports; it breaks where more than three days passed without a report, so
  that it never suggests days nobody reported.
- The scale is plain: a hairline and a number every three points, with no
  coloured classes behind the scores. (Until 10 December 2026 the four
  classes of the symptom reports map were drawn here as a wash; the advisor
  asked for them to go. The Allergymap papers name mild, moderate and severe
  symptoms on this scale without giving limits.)
- The dashed line is the score from which a day counts as a day with
  symptoms (6). It is the only dashed line: the grid is solid hairlines.
- Each episode is a faint span over its days and a bar on the time axis; a
  ring marks its highest report, with the score written above it. No other
  point is labelled.
- Dots shrink as the period grows (a year is 365 day slots), and lose their
  white ring when they get small.
- Date labels are every few days, or the first of each month from 100 days
  up; a label near an edge is anchored to it so that it is not cut.

**Reading a report.** Moving the pointer over the chart puts a hairline on
the nearest report and a note beside it: the score, the day and time, and
what the report is to an episode (its start, its peak, the first report of
the day the symptoms had dropped on). The same works from the keyboard: the
chart takes the focus, the left and right arrows (Home, End) move between
reports, and the note is also spoken (`role="status"`). Nothing is only in
the note: the table under the chart has every report.

An episode that begins on the first day of the period reads "Started on or
before", since the period does not show what came earlier.

### Where: the participant's own map (`js/ownmap.js`)

Under the chart, "Where you had your symptoms": what the Allergymap papers
call "myAllergymap". The chart says when the symptoms started, peaked and
dropped; the map says where the reports were made. Its data is
`GET /api/reports/me/map` (`backend/README.md`, "Where: the participant's
own map").

**It is the public reports map, of one's own reports.** One continuous
surface whose colour is the mean score around a place (the same
green-yellow-orange-red ramp through the four classes) and whose opacity is
how many reports are around it. Both maps draw it with the same code,
`js/heatsurface.js`. One thing differs in the drawing: the public map
spreads an area's reports over its neighbourhood, which suits a crowd where
every area has neighbours; one person's places are few and far apart and
would hardly show, so here an area counts whole at its centre (`whole` in
`drawSurface`): a place with a single report is visible, and a place is
solid from the number of reports the legend gives.

**The period and the question are the ones of the filter row.**
`symptoms.js` tells the module what to show (`OwnMap.show`) each time it
draws, with the period it asked the summary for, so chart and map are always
about the same reports. The map has no controls of its own for them, and
nothing of its own in the page's address.

**Framing.** The map opens on the box around the reports of the period, and
is framed again only when the period changes; changing the question leaves
it where the participant put it. All reports at one place open the map at
zoom 13. While another section of myHealth is open the map's box has no
size: a period that arrives then is framed when the section is back.

**Areas follow the zoom**, halving at every level like the public map's
cells, but past its 445 m and down to about 56 m, because the reader is the
person who made the reports. Every zoom level is one request; answers are
kept by period, question and level, so zooming back asks for nothing.

**Reading an area.** The pointer over the surface reads the area under it
(reports, days, mean score and its class, highest score). A click marks the
area with an outline and writes its figures under the map: mean score,
highest score and its day, the days with a report from the first to the
last, the days at 6 or more, the nearest collected city, and whether its
reports were placed by picking a city (they then sit at the city's
reference point). The details are under the map and not in a popup over it,
because the map is small and a popup would cover it on a phone. The surface
of an area reaches past the area itself, so a click up to two area widths
from an area's centre still means it.

**The areas as a table**, folded under the map, is the map's accessible
twin: the same areas with the same figures, the one with the most reports
first, following the map's zoom. When the browser cannot draw a map (no
WebGL 2) the section says so and opens the table, filled with areas of
445 m.

The module is an ES module with the map engine behind it, and it is fetched
only when a signed-in participant has reports in the period. The map moves
with two fingers or Ctrl + scroll (`cooperativeGestures`), like the small
map of the report form, so that the page scrolls past it.

## Health status ("Today" in myHealth, `js/health.js`)

A section that reads like a lab report about the air of one city today. Its
data is one public request, `GET /api/status?city=` (`backend/README.md`,
"Health status"): for each of the eleven factors the mean of today's hourly
values, the published scale it is read against, the band it falls in,
yesterday's value, the current hour and the next three days.

- **The level of the day** is the highest band any allergen or pollutant
  reaches, with the factor behind it named, on a ladder of the five levels
  where today's step is marked with a pointer, a frame and heavier type (not
  by colour alone); the same is given separately for pollen and for dust and
  particles.
- **Next three days**: the same, per day.
- **Environmental panel**: one line per factor — the result, its reference
  bands as a bar of equally wide blocks with a marker where the result
  falls and the edges written under the boundaries, the level, the value
  this hour, the change since yesterday and the next three days. The factor
  that sets the level of the day is tagged in words. Temperature and
  humidity are listed without bands or a level. On a phone each line
  becomes a card.
- **Your own day**: the personal risk score for today and the next days
  (`Session.risk()`, the same request the alert banner uses).
- **What you can do today**: the general precautions of the "Your forecast"
  card, listed for a group (pollen, particles) that is at moderate
  or above today or tomorrow, and the statement that none of it is medical
  advice.
- **How to read this page**: how the figures are worked out, and the sources.

The city comes from `?city=`, else the participant's profile, else Athens,
and can be changed on the page. "Print this report" prints the page without
its navigation; colour blocks are kept in print and every one has its word
or number beside it. The status describes the environment and is the same
for everyone; what a day means for one participant is the risk score, shown
apart and labelled as theirs.

## News (`news.html`, `js/news.js`)

The advisor asked (1 December 2026) for a feed of news in the menu: the
updates of an organisation from Twitter, shown like a blog; and then (10
December 2026) for it to look like the feed of Instagram: boxes, with more of
them as one scrolls down. The page shows the posts of two accounts in one
column, newest first, as the page itself writes them out:

| Account | Who | What it posts |
|---|---|---|
| [Copernicus ECMWF](https://bsky.app/profile/copernicusecmwf.bsky.social) on Bluesky | The Copernicus Atmosphere Monitoring Service (CAMS), whose model gives AllergyMap its pollen, dust and particle estimates, and the Copernicus Climate Change Service, both run by ECMWF for the European Union | Pollen seasons, Saharan dust, air quality, climate. In English |
| [Allergy EAACI](https://bsky.app/profile/allergy-eaaci.bsky.social) on Bluesky | *Allergy*, the scientific journal of the European Academy of Allergy and Clinical Immunology | New research on allergy, asthma and immunology, for researchers and doctors. In English |

The box *Who posts here* names the accounts and says what each is. Its third
entry only links to [@meteogr](https://x.com/meteogr) on X: meteo.gr,
the weather service of the National Observatory of Athens whose stations are
on the map, posts there and has no posts on Bluesky.

**Why Bluesky and not X.** X was tried first (8 December 2026) and given up
the next day:

| Way | What happened |
|---|---|
| X's embedded timeline | Written and tried with `@meteogr` and `@CopernicusECMWF`. X hands an account's posts to another site only for some visitors who are signed in to X and whose browser lets X see that sign-in inside other sites. Without a sign-in X's service answered HTTP 429, "Rate limit exceeded", and its script left the frame hidden; in the author's own browser no post came either. A page that shows nothing to most visitors is not a feed, so this was taken out |
| X's API, read by the backend | Would show the posts to everyone, but has no free reading: it is paid per post read (0.005 USD in December 2026) and needs a developer account with a payment card. Not taken |
| The organisations' own sites | meteo.gr's RSS feed carries only the day's forecast, and the news page of CAMS offers no feed. Not taken |
| Bluesky's public service (taken) | Gives the posts of a public account to anyone who asks: no sign-in, no key, no charge, and it allows a page of another site to ask (`getAuthorFeed`, https://docs.bsky.app/docs/api/app-bsky-feed-get-author-feed). Tried from `localhost:8090` on 9 December 2026 |

**How it works.** `js/news.js` reads the accounts from the page
(`data-account`) and asks `public.api.bsky.app` for 30 posts of each, without
replies. It leaves out what an account reposted from others and posts with
nothing to show, and adds 10 boxes to the feed: each time the newest of the
posts that wait, whoever wrote it. When the visitor comes within 800 pixels of
the end the next 10 are added, and Bluesky is asked again (from its `cursor`)
only when an account has no post waiting. A button, *Show older posts*, does
the same for whoever does not scroll.

A box has the account's picture and name, the time (Athens, in the page's
language), up to 4 pictures (a video is its still picture, with a note that it
plays on Bluesky), the text with its links, cut after 4 lines with *Show the
whole text*, the web page the post points to with its picture, and a link to
the post on Bluesky.

If an account does not answer within 12 seconds or answers with an error when
the page opens, the feed goes on with the other, the page says whose posts are
missing, and *Try again* starts the feed over so that they come in at their
own place. If Bluesky stops answering later, the feed stops where it is and
*Try again* goes on from there. The plain links to the accounts are always
there. The backend is not involved and no post is stored.

**The posts are other people's writing**, so the page treats them as text
and never as markup:

- Every text goes into the page as text (`textContent`, `append` of a
  string). The script uses no `innerHTML` at all.
- Bluesky marks the links inside a text by position, counted in bytes of
  UTF-8. `stretches()` cuts the text as bytes; a mark that is out of range,
  overlaps an earlier one or leads nowhere the page accepts is dropped and
  its words stay plain text.
- A link is kept only when it is a web address (`http:` or `https:`,
  `webAddress()`); a mention and a hashtag always lead to bsky.app. Every
  link opens in a tab of its own with `rel="noopener noreferrer"`.
- A picture is kept only when it comes from Bluesky's own servers
  (`cdn.bsky.app`, `video.bsky.app`, `mediaAddress()`).
- The language of a post's text is set from the account's entry (`data-language`), not
  from the post: the accounts' own language marks were wrong in the trial.

**What the visitor's browser sends.** The request to Bluesky carries no
cookie and no referrer (`credentials: "omit"`, `referrerPolicy:
"no-referrer"`), and the pictures are asked for without a referrer. Bluesky
still sees the visitor's network address, as any site a browser asks does;
the page says in one line that the posts and pictures come from Bluesky.
There is no question to the visitor before the posts load: unlike X's
widget, nothing of Bluesky's runs in the page and nothing is stored.

**What is not done.** The posts are not translated. Posts are read afresh on
every visit and not kept, so the page shows nothing when Bluesky cannot be
reached. A quoted post inside a post is not shown.

The page is in both languages like the others (`lang/el-news.js`); the names
of the organisations are set aside from translation (`data-i18n-skip`).

`backend/tests/test_frontend_news.py` keeps what the files themselves can
show of this: no page brings in a script, frame or picture from X or Bluesky
by itself, Bluesky's service is named only in `js/news.js`, the script has
no way of turning text into markup, addresses and pictures are checked
where they are used, each account keeps its plain link, the page has one
feed with a button for older posts, every link that leaves
the site opens beside it and tells the other site nothing, and the menu
leads to pages that exist. How the page deals with real and with hostile
posts can be seen only in a browser.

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
| `--accent` | `#004380` | header, buttons, links, headings, focus rings |
| `--bg-canvas` / `--bg-surface` | `#f2f5f8` / `#ffffff` | page / cards |
| `--text-primary` / `--text-secondary` | `#545454` / `#5f6b76` | body / muted |
| `--radius` / `--radius-pill` | `10px` / `999px` | cards / buttons |

Typeface is **Montserrat** -- the closest freely licensed geometric sans to the
reference site's Gotham. Montserrat has no Greek letters (an earlier version
of this file said it did), so **Manrope**, a geometric sans of similar
proportions that has them, follows it in the font stack: the browser takes
every Greek character (a station's or a prefecture's name) from Manrope and
everything else from Montserrat, instead of from whatever the system offers.
The map's labels use the same pair, from files in `vendor/fonts`. **IBM Plex
Mono** stays for anything that is a reading rather than prose (symptom scores,
codes, map values).

**Contrast:** every pairing used in the stylesheet was checked against WCAG 2.1
AA with the relative-luminance formula. Brand blue on white is 9.9:1, body text
7.6:1, muted text 5.5:1. One inherited value was deliberately *not* copied: the
reference site's own muted grey (`#777`) reaches 4.48:1 on white and would fail
AA for body text, so ours is darkened to `#5f6b76`. Pairs added with the
account pages and the map: muted text on `--bg-elevated` 4.7:1, on
`--accent-tint` 4.7:1; brand blue on `--accent-tint` 8.5:1.

Pair added with the header: the strip's text on `--accent-dark` 10.0:1.

**Status surfaces are pale washes with dark ink** (`--success-tint` behind
`--success`, and so on): success 4.8:1, warning 5.8:1, danger 5.6:1.

**Levels and classes.** The class of a value is shown as a chip: the map's own
class colour as a dot, beside the published level or the value range in words
(`.level-chip`). The word carries the meaning and the dot only ties it to the
map, so a level is never shown by colour alone. The five level colours are not
text colours: on the map and the health page they are fills, and whatever
marks a position on them (the selected step, the marker on a band bar, a
station's border) is dark ink `#1f2a33`, 14.6:1 on white and at least 3.2:1
on every level colour.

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

## Languages (`js/i18n.js`, `js/lang/`)

The site is in English and in Greek (the meeting of 1 December 2026 asked
for the switch). The pages and the scripts are written in English, and the
Greek of a text is looked up **by the English text itself**:

    I18n.t("Sign out")                                // "Αποσύνδεση"
    I18n.t("Use at least {n} characters.", { n: 8 })   // "Χρησιμοποιήστε τουλάχιστον 8 χαρακτήρες."

so the code reads as it did, there are no invented keys to keep in step, and
a text without Greek stays English instead of showing a key. There is no
library and no build step.

**Which language.** The participant's own choice when they made one: the
switch **EN | GR** at the right end of the header's strip, kept in this
browser (`localStorage`, `allergymap_lang`). Otherwise the browser's first
language: Greek for a Greek browser, English for every other. `?lang=el` or
`?lang=en` in an address sets the choice (for a link that should open in one
language). Changing the language loads the page again, so every script draws
in the new language and there is no second code path; a report half filled
in is lost by it, like by any reload.

**In a page**, a text is marked where it is written:

| Mark | For | Example |
|---|---|---|
| `data-i18n` | an element whose content is text only | `<h1 data-i18n>Report Your Symptoms</h1>` |
| `data-i18n="context"` | the same, for a word whose Greek depends on where it stands | "Low" at the end of a symptom slider is "Ήπια", at the end of the work slider "Λίγο" |
| `data-i18n-attr="aria-label placeholder"` | attributes a person reads | the pin map's description, the notes' placeholder |
| `data-i18n-html="name"` | an element with markup inside (a link, a `<strong>` a script fills in). Its Greek is the entry `"@name"` and carries the same markup | "If **name@…** can be used for a new account…" |

`I18n.apply()` translates what is marked. The page calls it once, after its
markup and before its scripts, so no script ever reads or keeps an
untranslated element. It also sets `<html lang>`, which is what makes the
browser write Greek capitals without accents where the design uses capitals
(the legends, the header's strip).

**In a script**: `I18n.t(text, values)`; `I18n.tn(one, many, n)` for a
singular and a plural; `I18n.tc(context, text)` for a word with a context
("Low" as a level is "Χαμηλό", as an end of a symptom slider "Ήπια");
`I18n.key(text)` marks a text that is kept in a table and translated later,
where it is shown (the titles of the sign-in page's views, the menu). A
sentence is always one whole text with `{values}` in it, never pieces joined
in the script: Greek puts the pieces in another order. Dates and numbers are
written with `I18n.locale` (`en-GB` or `el-GR`), the clock on 24 hours in
both. A number with a set count of decimals goes through
`I18n.fixed(value, digits)`, which rounds as `toFixed` does and writes the
Greek decimal comma ("0,42", "3,6 km"). A count that English writes as
"report(s)" stands after a colon in Greek ("Αναφορές που διαγράφηκαν: 3"),
so that no word has to agree with the number.

**The site's frame and a page's own text.** `I18n.t` and the rest translate
once the page has called `I18n.apply()`. On a page whose own text has no
Greek yet they answer in English, so that a script two pages share (the
colour scales, the API wrapper) never puts a Greek word into an English
page. The header and the banners under it are the same on every page and
use `I18n.site.t`, which translates always.

**What the backend names.** The names of the variables, the notes, the
sources and the names of the questions arrive in English with the data. The
page puts them into Greek once, as they arrive (`translateDefinition` in
`js/map.js`, `translateMeasures` in `js/crowdmap.js`; on myHealth
`translateStatus` in `js/health.js`, `named` in `js/correlations.js`, the
allergen catalogue in `js/profile.js` and the questions in `js/symptoms.js`
and `js/ownmap.js`), and every place that shows them finds them translated. Keys, groups and the names of the levels
("very high") stay as sent, because the scripts decide by them; a level is
translated where it is shown (`Scales.levelTitle`). A prefecture has its
Greek name in the data (`name_el`): an English page shows the English name
with the Greek one beside it, a Greek page the Greek one alone
(`regionNames` in `js/map.js`); the labels on the map are in capitals
without the accent, as Greek writes capitals (`labelOf` in
`js/maplayers.js`). The names of the places on the background map come from
the tiles: `name:en` on an English page, `name:el` (or the local name) on a
Greek one (`js/mapstyle.js`).

**What the backend says.** Its error messages are English sentences
(`{"error": "Wrong email or password."}`). `js/api.js` puts each through
`I18n.message()`, which knows the messages listed with `I18n.addMessages` in
`lang/el.js`, those with a value in them as a pattern ("…try again in
{minutes} minutes."). A message the tables do not know is shown as it came:
the validation errors of the API that no form of the site can cause stay
English.

**The emails** (verification code, password reset code, "you already have
an account") are written by the backend, in both languages. `js/api.js`
sends the choice of the switch with every request (`Accept-Language:
I18n.lang`), and the backend writes the email of that request in that
language (`backend/app/utils/language.py`, `mailer.TEXTS`). The choice is
not stored with the account.

**The Greek texts** are plain tables in `js/lang/`, English on the left:
`el.js` for what every page shares, and one file per page. An entry is
written once: a word that a second page starts to say ("Reports", "Mean
score", "{n} days") moves from the first page's file to `el.js`. How the Greek is
written is noted at the top of `el.js`: the polite plural, "κωδικός
πρόσβασης" for a password (so that it is not taken for the emailed code),
two sentences where English has a ";". The names of the cities are there
twice, alone ("Βόλος") and with "in" ("στον Βόλο"), because Greek changes
the name and its article.

**What is translated so far**: the header with the switch and the banners on
every page, the Sign in page and the Report symptoms page with the messages
of the backend those two can show (step 1, 7 December 2026), the map page,
both of its maps, with what the backend sends for them (step 2, 8 December
2026), and myHealth, its five sections, with the status's note and sources,
the allergen catalogue and the names in the correlations (step 3, 8 December
2026), the three emails (step 4, 8 December 2026), and the News page. So every page a
participant opens and every email they get is in both languages. English
only, on purpose: the validation errors of the API that no form of the site
can cause, the licence notice of the administrative boundaries and the names
of the data sources.

**Greek is longer than English.** Where a Greek text did not fit, the Greek
was shortened (the panel of *Today* says "Αποτέλεσμα" for "Result today") or
the layout was given room: on a phone the four periods of *My symptoms*
stand two by two in Greek (`:lang(el)` in `css/style.css`), and a select of
the correlations is never wider than its card.

**Nothing fails in the browser when a text has no Greek**, so a test does the
noticing: `backend/tests/test_frontend_i18n.py` reads the pages, the scripts
and the tables and fails when a marked text or a text a script writes has no
Greek, when the Greek lost a `{value}` or a tag, when a translated page has
text left unmarked, when an account message of the backend, a city or a
factor has no Greek, when a text the backend sends with the grid or to
myHealth has none,
when a Greek entry is left over from a text that changed, or when a page
runs `navbar.js` or `api.js` before `i18n.js`. What it cannot see is a text
a script writes without `I18n.t`: that is caught by looking at the page in
Greek.

To translate another page: load its `lang/el-<page>.js` in the `<head>`, mark
its texts, add `<script>I18n.apply();</script>` before its scripts, put the
scripts' texts through `I18n.t`, and run the test: it lists what is missing.

## Header (`js/navbar.js`)

Every page carries only a placeholder that says which page it is, and the
script that fills it, straight after it:

    <header class="site-header" id="siteHeader" data-page="map"></header>
    <script src="js/navbar.js"></script>

`navbar.js` writes the header's markup there, so the menu exists in one place
(until 21 November 2026 the same block was copied into every page). It has
two tiers, as clinical sites do: a slim strip ("Research platform ·
University of Patras · Information only, not medical advice", and at its
right end the language switch, EN | GR, see *Languages*), and the main
bar with the brand, the
pages (Map, myHealth, News; the current one marked with
`aria-current="page"`), the one action the platform asks of a participant
("Report symptoms") as a button, and the account: "Sign in", replaced by a
"Sign out" button once the server confirms a session (the account's email is
shown in myHealth, under *My allergy data*, not here). The header sticks to the top with the
strip scrolled away. Under 900 px the pages fold under a toggle (Escape
closes it). The banners (demo account, high-risk day) are inserted under the
header by the same script.
