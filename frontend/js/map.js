/**
 * map.js — the landing map (index.html): the whole of Greece as a heatmap.
 *
 * Data: the Greece-wide grid (backend/app/routes/grid.py). One request gives
 * the grid and the variables (GET /api/env/grid), one the hours or days
 * stored for a variable (/times), and one per frame (/hourly, /daily): a
 * value for every 0.1° cell. js/heatlayer.js paints a frame; this file is
 * the page around it: the allergen and time controls, the legend, the
 * readout under the pointer, the details for a clicked point (/point), and
 * the ten collected cities as markers (GET /api/env/map, for their Google
 * pollen index), and, on request, the measuring stations (GET
 * /api/env/stations): the hourly means measured by the national air-quality
 * network, drawn as squares on the same colour scale next to the model
 * field, each with the model's value for its own cell.
 *
 * Honesty rules the page keeps:
 * - Every value shown belongs to a grid cell (about 11 × 9 km), never to
 *   the pixel under the pointer; the colour between cell centres is
 *   interpolation and the legend says so.
 * - Colours follow published thresholds (the backend sends each variable's
 *   scale: AAAAI/NAB bands for pollen, European AQI bands for particulates),
 *   so the same colour means the same level every day, and "high" is only
 *   ever a published word.
 * - "0" (estimated, none in the air) and "no data" are different things and
 *   are shown differently; forecast hours are labelled as forecasts.
 * - A measured value is a measurement and the field is a model estimate:
 *   a station square is a different shape from the field, its popup says
 *   "measured" and "model (cell)" side by side, and the squares are offered
 *   only for the variables a station measures and only hour by hour.
 */
(() => {
  const TIME_ZONE = "Europe/Athens";
  const GREECE_BOUNDS = [[34.6, 19.2], [41.9, 29.8]];
  const BOUNDARY_URL = "data/greece.geojson";
  const PLAY_INTERVAL_MS = 900;
  const PREFETCH_FRAMES = 3;
  const FRAME_CACHE_LIMIT = 240;
  //: Stations: wait this long after the slider stops before asking for the hour.
  const STATIONS_DEBOUNCE_MS = 250;
  const STATIONS_CACHE_LIMIT = 120;
  const STATIONS_SERIES_HOURS = 48;
  const STATIONS_ATTRIBUTION = "Stations: ΕΔΠΑΡ / EEA via OpenAQ";
  const NO_STATIONS_NOTE = "No stations measure this allergen in real time; pollen is not measured hourly anywhere in Greece.";
  const NO_STATIONS_NOTE_PARTICLES = "No stations measure this variable in real time.";

  const GROUP_LABELS = { pollen: "Pollen", particles: "Dust and particles" };
  const LEVEL_TONES = { none: "neutral", low: "good", moderate: "warn", high: "bad", "very high": "bad" };
  const UPI_TONES = {
    "None": "neutral", "Very Low": "good", "Low": "good",
    "Moderate": "warn", "High": "bad", "Very High": "bad",
  };
  //: Allergy-profile keys -> the grid variable that measures them.
  const PROFILE_TO_VARIABLE = {
    olive_pollen: "olive_pollen", grass_pollen: "grass_pollen", birch_pollen: "birch_pollen",
    alder_pollen: "alder_pollen", ragweed_pollen: "ragweed_pollen", mugwort_pollen: "mugwort_pollen",
    saharan_dust: "dust", particulates: "pm10",
  };

  const $ = (id) => document.getElementById(id);
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const state = {
    def: null,
    scales: {},             // variable -> GridHeat.scale(...)
    variable: null,
    mode: "hourly",         // "hourly" | "daily"
    stat: "mean",
    times: { hourly: {}, daily: {} },   // kind -> variable -> items
    hourIndex: 0,
    date: null,
    frames: new Map(),      // key -> frame payload
    frame: null,            // the frame on screen
    cities: {},             // offset hours -> /api/env/map payload
    cityPayload: null,
    profile: {},
    point: null,            // {latlng, city?, station?, payload?, series?}
    popup: null,
    playing: false,
    timer: null,
    requestId: 0,           // frame loads
    pointRequestId: 0,      // point-details loads
    stations: {
      wanted: false,        // the checkbox (and &st=1 in the URL)
      loading: false,
      items: [],            // the stations of the frame on screen, from /api/env/stations
      payload: null,
      variable: null,       // what `items` were fetched for
      at: null,
      supported: {},        // variable -> false once the API answered 400 for it
      error: null,
      cache: new Map(),     // "variable|at" -> payload
      requestId: 0,
    },
  };

  // ── Formatting ───────────────────────────────────────────────────────────
  const timeFormat = new Intl.DateTimeFormat("en-GB", {
    timeZone: TIME_ZONE, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  });
  const shortDateFormat = new Intl.DateTimeFormat("en-GB", { timeZone: TIME_ZONE, day: "numeric", month: "short" });
  const dayFormat = new Intl.DateTimeFormat("en-GB", {
    timeZone: TIME_ZONE, weekday: "short", day: "numeric", month: "short", year: "numeric",
  });

  const fixSept = (text) => text.replace("Sept", "Sep");
  const formatTime = (iso) => { const d = new Date(iso); return isNaN(d) ? "" : fixSept(timeFormat.format(d)); };
  const formatShortDate = (iso) => { const d = new Date(iso); return isNaN(d) ? "" : fixSept(shortDateFormat.format(d)); };
  function formatDay(dateText) {
    // Noon UTC of that date is the same calendar day in Athens.
    const d = new Date(`${dateText}T12:00:00Z`);
    return isNaN(d) ? dateText : fixSept(dayFormat.format(d));
  }
  function formatValue(value) {
    if (value === null || value === undefined) return "—";
    const digits = Math.abs(value) < 10 ? 1 : 0;
    return new Intl.NumberFormat("en-GB", { maximumFractionDigits: digits, minimumFractionDigits: 0 }).format(value);
  }
  // Measurements keep one decimal, the monitors' own precision, so that a
  // measured and a model value can be compared digit for digit.
  const measuredFormat = new Intl.NumberFormat("en-GB", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const signedFormat = new Intl.NumberFormat("en-GB", { minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: "exceptZero" });
  const formatMeasured = (value) => (value === null || value === undefined ? "—" : measuredFormat.format(value));
  const formatSigned = (value) => (value === null || value === undefined ? "—" : signedFormat.format(value));
  const clockFormat = new Intl.DateTimeFormat("en-GB", { timeZone: TIME_ZONE, hour: "2-digit", minute: "2-digit" });
  /** "14:00", or "14:00, 8 Nov" when the instant is on another day than `sameDayAs`. */
  function formatClock(iso, sameDayAs = null) {
    const d = new Date(iso);
    if (isNaN(d)) return "";
    const text = clockFormat.format(d);
    if (sameDayAs && formatShortDate(iso) !== formatShortDate(sameDayAs)) return `${text}, ${formatShortDate(iso)}`;
    return text;
  }
  /** The scale's colour at a value, fully opaque (the field itself is drawn translucent). */
  const solidColour = (scale, value) => scale.css(value).replace(/, [\d.]+\)$/, ", 1)");
  function formatCoord(lat, lng) {
    return `${Math.abs(lat).toFixed(2)}°${lat >= 0 ? "N" : "S"} ${Math.abs(lng).toFixed(2)}°${lng >= 0 ? "E" : "W"}`;
  }
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  /**
   * Bring the details section into view: by scrolling the panel on a wide
   * screen (where it is the scroll container; `scrollIntoView` there also
   * nudges the window under the sticky navbar), the page on a phone.
   */
  function revealDetails() {
    const panel = $("mapPanel");
    const section = $("pointDetails");
    const behavior = reduceMotion ? "auto" : "smooth";
    if (panel.scrollHeight > panel.clientHeight + 1) {
      const top = section.getBoundingClientRect().top - panel.getBoundingClientRect().top + panel.scrollTop;
      panel.scrollTo({ top: Math.max(0, top - 8), behavior });
    } else {
      section.scrollIntoView({ behavior, block: "start" });
    }
    $("detailsClose").focus({ preventScroll: true });
  }
  const badge = (text, tone) => el("span", `badge badge-${tone || "neutral"}`, text);
  function todayInAthens() {
    const parts = new Intl.DateTimeFormat("en-CA", { timeZone: TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit" })
      .formatToParts(new Date());
    const get = (type) => parts.find((p) => p.type === type).value;
    return `${get("year")}-${get("month")}-${get("day")}`;
  }
  function shiftDay(dateText, days) {
    const d = new Date(`${dateText}T12:00:00Z`);
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
  }

  // ── Map ──────────────────────────────────────────────────────────────────
  const map = L.map("map", { zoomControl: false, minZoom: 5, maxZoom: 13, zoomSnap: 0.5 });
  map.fitBounds(GREECE_BOUNDS);
  L.control.zoom({ position: "topright" }).addTo(map);
  L.control.scale({ position: "bottomright", imperial: false }).addTo(map);
  // "My location" joins Leaflet's bottom-right stack, above the scale and the
  // attribution, so it never lands on them however many lines the
  // attribution takes (two on a phone once the stations' source is added).
  const LocateControl = L.Control.extend({
    options: { position: "bottomright" },
    onAdd() {
      const node = $("locateBtn");
      L.DomEvent.disableClickPropagation(node);
      L.DomEvent.disableScrollPropagation(node);
      return node;
    },
    onRemove() {},
  });
  new LocateControl().addTo(map);

  // OpenStreetMap's standard tiles, in greyscale (CSS on this layer only) so
  // the green-to-red scale is the only colour on the map. The heat canvas is
  // blended with "multiply", so place names, roads and coastlines stay
  // readable through the colour instead of being painted over. (CARTO's
  // label-free basemaps would be quieter, but their raster tiles need an API
  // key since September 2026; a free research key could switch to them later.)
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, className: "basemap-tiles",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);
  map.attributionControl.addAttribution("Data: CAMS via Open-Meteo");

  let heat = null;                                  // L.GridHeatLayer, once the grid is known
  const markerLayer = L.layerGroup().addTo(map);
  const pointerLayer = L.layerGroup().addTo(map);
  const markers = {};
  // The station squares get a pane of their own: above the heat canvas
  // (overlayPane, 400) and the city dots (markerPane, 600), below tooltips
  // (650) and popups (700). Leaflet names it "leaflet-stations-pane".
  map.createPane("stations").style.zIndex = "620";
  const stationLayer = L.layerGroup().addTo(map);
  const stationMarkers = {};                        // station id -> L.Marker
  let stationsAttributed = false;

  // ── Data helpers ─────────────────────────────────────────────────────────
  const variableMeta = (key = state.variable) => (state.def?.variables || []).find((v) => v.key === key);
  const scaleOf = (key = state.variable) => state.scales[key];
  const hourlyItems = () => state.times.hourly[state.variable] || [];
  const dailyItems = () => state.times.daily[state.variable] || [];
  const currentHour = () => hourlyItems()[state.hourIndex] || null;

  function levelOf(value, key = state.variable) {
    const scale = scaleOf(key);
    if (!scale || value === null || value === undefined) return null;
    const index = GridHeat.level(scale.edges, value);
    return { index, name: scale.levels[index] };
  }

  /** Index of the latest stored hour at or before now (or the first one). */
  function indexOfNow(items) {
    const now = Date.now();
    let best = 0;
    items.forEach((item, i) => { if (new Date(item.timestamp).getTime() <= now) best = i; });
    return best;
  }

  function frameKey(kind = state.mode) {
    if (kind === "hourly") {
      const item = currentHour();
      return item ? `h|${state.variable}|${item.timestamp}` : null;
    }
    return state.date ? `d|${state.variable}|${state.date}|${state.stat}` : null;
  }

  async function fetchFrame(key) {
    if (state.frames.has(key)) return state.frames.get(key);
    const [kind, variable, when, stat] = key.split("|");
    const payload = kind === "h"
      ? await API.getGridHourly(variable, when)
      : await API.getGridDaily(variable, when, stat);
    if (state.frames.size >= FRAME_CACHE_LIMIT) state.frames.delete(state.frames.keys().next().value);
    state.frames.set(key, payload);
    return payload;
  }

  /** Fetch the next few hourly frames quietly, so play and the slider feel instant. */
  function prefetch(count = PREFETCH_FRAMES) {
    if (state.mode !== "hourly") return;
    const items = hourlyItems();
    for (let step = 1; step <= count; step += 1) {
      const item = items[state.hourIndex + step];
      if (!item) break;
      const key = `h|${state.variable}|${item.timestamp}`;
      if (!state.frames.has(key)) fetchFrame(key).catch(() => {});
    }
  }

  /**
   * The variable to open the map on: the pollen that is most pronounced in
   * the cities right now, relative to its published scale, or, out of
   * pollen season, whichever variable is.
   */
  function mostPronouncedVariable(cityPayload) {
    const def = state.def;
    const best = (variables) => {
      let key = null;
      let score = 0;
      variables.forEach((v) => {
        const high = scaleOf(v.key).edges[2];
        (cityPayload?.cities || []).forEach((city) => {
          const value = city.readings?.[v.allergen]?.value;
          if (value === null || value === undefined) return;
          const s = value / high;
          if (s > score) { score = s; key = v.key; }
        });
      });
      return { key, score };
    };
    const pollen = best(def.variables.filter((v) => v.group === "pollen"));
    if (pollen.key && pollen.score >= 0.1) return pollen.key;
    return best(def.variables).key || "olive_pollen";
  }

  // ── Rendering: controls ──────────────────────────────────────────────────
  function renderSelect() {
    const select = $("allergenSelect");
    select.textContent = "";
    const groups = {};
    state.def.variables.forEach((v) => { (groups[v.group] = groups[v.group] || []).push(v); });
    Object.entries(groups).forEach(([group, items]) => {
      const optgroup = el("optgroup");
      optgroup.label = GROUP_LABELS[group] || group;
      items.forEach((v) => {
        const mine = state.profile[v.allergen] ? " · in your profile" : "";
        const option = el("option", null, `${v.label} (${v.unit})${mine}`);
        option.value = v.key;
        optgroup.appendChild(option);
      });
      select.appendChild(optgroup);
    });
    select.value = state.variable;
    select.disabled = false;
  }

  function renderModeControls() {
    $("modeControl").querySelectorAll("button").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.mode === state.mode));
    });
    $("hourlyControls").hidden = state.mode !== "hourly";
    $("dailyControls").hidden = state.mode !== "daily";
    $("statControl").querySelectorAll("button").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.stat === state.stat));
    });
  }

  function renderSlider() {
    const items = hourlyItems();
    const slider = $("hourSlider");
    slider.max = String(Math.max(0, items.length - 1));
    slider.value = String(state.hourIndex);
    slider.disabled = items.length < 2;
    $("playBtn").disabled = items.length < 2;
    $("nowBtn").disabled = items.length < 2;
    $("sliderStart").textContent = items.length ? formatShortDate(items[0].timestamp) : "";
    $("sliderEnd").textContent = items.length ? formatShortDate(items[items.length - 1].timestamp) : "";
    const item = currentHour();
    const readout = $("timeReadout");
    readout.textContent = "";
    if (item) {
      readout.append(formatTime(item.timestamp));
      if (item.is_forecast) readout.append(" ", badge("forecast", "neutral"));
    } else {
      readout.textContent = "no hours stored";
    }
  }

  function renderDayControls() {
    const items = dailyItems();
    const input = $("dayInput");
    if (items.length) {
      input.min = items[0].date;
      input.max = items[items.length - 1].date;
    }
    input.value = state.date || "";
    input.disabled = !items.length;
    $("dayPrev").disabled = !items.length || state.date <= input.min;
    $("dayNext").disabled = !items.length || state.date >= input.max;
  }

  function renderHeader() {
    const frame = state.frame;
    const target = $("dataAsOf");
    target.textContent = "";
    if (!frame) {
      target.textContent = state.mode === "hourly"
        ? "No estimates are stored for this hour." : "No estimates are stored for this day.";
      return;
    }
    if (state.mode === "hourly") {
      target.append(`${frame.is_forecast ? "Forecast" : "Estimates"} for ${formatTime(frame.timestamp)} (Athens time)`);
    } else {
      target.append(`Daily ${frame.stat === "max" ? "maximum" : "mean"} for ${formatDay(frame.date)}`);
      if (frame.is_forecast) target.append(" ", badge("forecast", "neutral"));
    }
  }

  function renderLegend() {
    const meta = variableMeta();
    const scale = scaleOf();
    const bands = $("legendBands");
    bands.textContent = "";
    if (!meta || !scale) return;
    const edges = scale.edges;
    const ranges = [
      [0, edges[0]], [edges[0], edges[1]], [edges[1], edges[2]], [edges[2], edges[3]], [edges[3], edges[3] * 2],
    ];
    ranges.forEach(([from, to], i) => {
      const band = el("div", "legend-band");
      const swatch = el("div", "legend-swatch");
      swatch.style.background = `linear-gradient(to right, ${scale.css(from)}, ${scale.css(Math.max(from, to - 1e-6))})`;
      band.appendChild(swatch);
      band.appendChild(el("span", "legend-level", scale.levels[i]));
      const tick = i === 0 ? `< ${formatValue(edges[0])}` : i === 4 ? `≥ ${formatValue(edges[3])}` : `${formatValue(from)} – ${formatValue(to)}`;
      band.appendChild(el("span", "legend-tick", tick));
      bands.appendChild(band);
    });
    bands.setAttribute("aria-label", `Colour scale for ${meta.label}: ${scale.levels.join(", ")}, in ${meta.unit}`);
    $("legendSource").textContent = `${meta.unit}. Bands: ${meta.scale.source}.`;
    $("legendNote").textContent = "Each cell of the grid is about 11 × 9 km (the model's resolution); the colour between cell centres is interpolated, not finer data.";
    // The station glyph shows the scale at the "moderate" edge: a sample, not a value.
    $("legendStations").querySelector(".legend-station-glyph").style.setProperty("--station-fill", solidColour(scale, edges[1]));
  }

  function renderStatus() {
    const status = $("mapStatus");
    const meta = variableMeta();
    let text = "";
    if (!state.frame) {
      text = "Nothing to colour: no frame is stored for this time. Move the slider or pick another day.";
    } else {
      const values = state.frame.values.filter((v) => v !== null);
      if (!values.length) {
        text = `No ${meta.label.toLowerCase()} estimates in this frame.`;
      } else if (values.every((v) => v === 0)) {
        text = `The model estimates 0 ${meta.unit} of ${meta.label.toLowerCase()} everywhere at this time, so the land is shown in the "none" wash.`;
      } else if (Math.max(...values) < scaleOf().edges[0]) {
        text = `${meta.label} is below the "low" threshold everywhere at this time.`;
      }
    }
    status.textContent = text;
    status.hidden = !text;
  }

  function renderMeta() {
    const def = state.def;
    $("estimateNote").textContent = def.note;
    const sources = $("sourceList");
    sources.textContent = "";
    def.sources.forEach((s) => sources.appendChild(el("li", null, s)));
  }

  // ── Rendering: cities ────────────────────────────────────────────────────
  /** Hours from now to the frame on screen, clamped to what /api/env/map serves. */
  function cityOffset() {
    if (state.mode !== "hourly" || !state.frame) return 0;
    const hours = Math.round((new Date(state.frame.timestamp).getTime() - Date.now()) / 3600e3);
    return Math.max(0, Math.min(96, hours));
  }

  async function loadCities() {
    const offset = cityOffset();
    if (!state.cities[offset]) {
      try {
        state.cities[offset] = await API.getMapReadings(offset);
      } catch (err) {
        state.cities[offset] = null;
      }
    }
    state.cityPayload = state.cities[offset];
  }

  function cityValue(city) {
    if (!heat || !state.frame) return null;
    const cell = heat.cellAt(city.lat, city.lon);
    return cell ? cell.value : null;
  }

  function renderCities() {
    const meta = variableMeta();
    const list = $("cityList");
    list.textContent = "";
    list.removeAttribute("aria-busy");
    const cities = state.cityPayload?.cities || [];
    const rows = cities.map((city) => ({ city, value: cityValue(city) }))
      .sort((a, b) => {
        if (a.value === null && b.value === null) return a.city.city.localeCompare(b.city.city);
        if (a.value === null) return 1;
        if (b.value === null) return -1;
        return b.value - a.value || a.city.city.localeCompare(b.city.city);
      });
    const top = scaleOf()?.edges[3] || 1;

    rows.forEach(({ city, value }) => {
      // Marker
      let marker = markers[city.city];
      if (!marker) {
        marker = L.marker([city.lat, city.lon], {
          keyboard: true,
          icon: L.divIcon({ className: "city-marker", html: '<span class="city-dot"></span>', iconSize: [26, 26], iconAnchor: [13, 13] }),
        });
        marker.on("click", () => openPoint(L.latLng(city.lat, city.lon), { city }));
        marker.on("keydown", (event) => {
          const key = event.originalEvent.key;
          if (key === "Enter" || key === " ") { event.originalEvent.preventDefault(); openPoint(L.latLng(city.lat, city.lon), { city }); }
        });
        marker.addTo(markerLayer);
        markers[city.city] = marker;
      }
      const label = `${city.city}: ${value === null ? "no data" : `${formatValue(value)} ${meta.unit}`}`;
      marker.unbindTooltip();
      marker.bindTooltip(el("span", null, label), { direction: "top", offset: [0, -12], className: "marker-tooltip" });
      marker.getElement()?.setAttribute("aria-label", `${label}. Show details.`);
      marker.getElement()?.classList.toggle("no-data", value === null);
      marker.getElement()?.classList.toggle("is-selected", state.point?.city?.city === city.city);

      // Ranking row
      const li = el("li");
      const button = el("button", "city-row");
      button.type = "button";
      button.setAttribute("aria-pressed", String(state.point?.city?.city === city.city));
      const bar = el("span", "city-bar");
      bar.setAttribute("aria-hidden", "true");
      const fill = el("span", "city-bar-fill");
      fill.style.width = `${Math.round(Math.max(0, Math.min(1, (value || 0) / top)) * 100)}%`;
      fill.style.background = value === null ? "transparent" : solidColour(scaleOf(), value);
      bar.appendChild(fill);
      const valueCell = el("span", "city-value");
      if (value === null) { valueCell.textContent = "no data"; valueCell.classList.add("is-missing"); }
      else valueCell.append(formatValue(value), " ", el("small", null, meta.unit));
      button.append(el("span", "city-name", city.city), bar, valueCell);
      button.addEventListener("click", () => openPoint(L.latLng(city.lat, city.lon), { city, fly: true }));
      li.appendChild(button);
      list.appendChild(li);
    });
  }

  // ── Measuring stations ───────────────────────────────────────────────────
  // Squares for the measured hourly means (GET /api/env/stations), shown
  // only hour by hour and only for a variable that stations measure; they
  // follow the slider, each fetch guarded by a request id like the frames.
  const stationsVisible = () => state.stations.wanted && state.mode === "hourly" && state.stations.supported[state.variable] !== false;
  const stationWindow = () => state.stations.payload?.window_hours || 3;
  const levelName = (level) => (typeof level === "string" ? level : level?.name) || null;
  const levelIndex = (level) => (typeof level === "object" && level && typeof level.index === "number" ? level.index : null);
  const hasValue = (station) => !!station && station.value !== null && station.value !== undefined;

  function noStationsNote() {
    return variableMeta()?.group === "pollen" ? NO_STATIONS_NOTE : NO_STATIONS_NOTE_PARTICLES;
  }

  /** The checkbox and the line under it: what is shown, or why nothing can be. */
  function renderStationsControl() {
    const box = $("stationsToggle");
    const note = $("stationsNote");
    const s = state.stations;
    note.classList.remove("is-error");
    if (!state.def || !state.variable) {
      box.disabled = true;
      box.checked = false;
      note.textContent = "";
      return;
    }
    if (state.mode !== "hourly") {
      box.disabled = true;
      box.checked = s.wanted;
      note.textContent = "Stations report hourly means: switch to \"Hour by hour\" to see them.";
      return;
    }
    if (s.supported[state.variable] === false) {
      box.disabled = true;
      box.checked = false;
      note.textContent = noStationsNote();
      return;
    }
    box.disabled = false;
    box.checked = s.wanted;
    if (!s.wanted) {
      note.textContent = "Hourly means measured by reference monitors, as squares beside the model field.";
    } else if (s.error) {
      note.textContent = s.error;
      note.classList.add("is-error");
    } else if (s.loading && (!s.items.length || s.variable !== state.variable)) {
      note.textContent = "Loading stations…";
    } else {
      const shown = s.items.filter(hasValue).length;
      note.textContent = shown
        ? `${shown} station${shown === 1 ? "" : "s"} with a value within ${stationWindow()} h of this hour; the model's value for each station's cell is in its popup.`
        : `No station value within ${stationWindow()} h of this hour (stations report past hours only, not the forecast).`;
    }
  }

  function applyStations(payload, variable, at) {
    const s = state.stations;
    s.payload = payload;
    s.items = payload?.stations || [];
    s.variable = variable;
    s.at = at;
    s.error = null;
    s.supported[variable] = true;
  }

  /** Fetch the stations for the frame on screen (or clear them when they are not wanted). */
  async function loadStations() {
    const s = state.stations;
    const requestId = ++s.requestId;
    if (!stationsVisible()) {
      s.loading = false;
      s.items = [];
      s.payload = null;
      renderStations();
      renderStationsControl();
      return;
    }
    const variable = state.variable;
    const at = currentHour()?.timestamp || null;
    const key = `${variable}|${at}`;
    if (s.cache.has(key)) {
      applyStations(s.cache.get(key), variable, at);
      s.loading = false;
      renderStations();
      renderStationsControl();
      return;
    }
    s.loading = true;
    renderStationsControl();
    try {
      const payload = await API.getStations(variable, at);
      if (requestId !== s.requestId) return;
      if (s.cache.size >= STATIONS_CACHE_LIMIT) s.cache.delete(s.cache.keys().next().value);
      s.cache.set(key, payload);
      applyStations(payload, variable, at);
    } catch (err) {
      if (requestId !== s.requestId) return;
      s.items = [];
      s.payload = null;
      s.variable = variable;
      s.at = at;
      if (err.status === 400) {
        // No station measures this variable: the control says so and goes off.
        s.supported[variable] = false;
        s.wanted = false;
        s.error = null;
        syncUrl();
      } else if (err.status === 503) {
        s.error = "No station measurements have been collected yet; the collector's hourly pass fills them.";
      } else {
        s.error = `Could not load the stations: ${err.message}`;
      }
    } finally {
      if (requestId === s.requestId) {
        s.loading = false;
        renderStations();
        renderStationsControl();
      }
    }
  }

  let stationsTimer = null;
  /** Ask for the frame's stations once the slider has rested for a moment. */
  function scheduleStations() {
    clearTimeout(stationsTimer);
    if (!stationsVisible()) { loadStations(); return; }
    stationsTimer = setTimeout(loadStations, STATIONS_DEBOUNCE_MS);
  }

  function markSelectedStation() {
    Object.entries(stationMarkers).forEach(([id, marker]) => {
      marker.getElement()?.classList.toggle("is-selected", state.point?.station?.id === id);
    });
  }

  function stationLabel(station) {
    const units = station.units || variableMeta().unit;
    const level = levelName(station.level) || levelOf(station.value)?.name;
    return `Station ${station.name}, measured ${formatMeasured(station.value)} ${units}${level ? `, ${level}` : ""}`;
  }

  /** Put the squares of the current items on the map, and take away the rest. */
  function renderStations() {
    const s = state.stations;
    const visible = stationsVisible();
    const scale = scaleOf();
    const items = visible && scale && s.variable === state.variable ? s.items.filter(hasValue) : [];
    const seen = new Set();

    items.forEach((station) => {
      seen.add(station.id);
      let marker = stationMarkers[station.id];
      if (!marker) {
        marker = L.marker([station.lat, station.lon], {
          pane: "stations",
          keyboard: true,
          icon: L.divIcon({ className: "station-marker", html: '<span class="station-square"></span>', iconSize: [12, 12], iconAnchor: [6, 6] }),
        });
        marker.on("click", () => openStation(station.id));
        marker.on("keydown", (event) => {
          const key = event.originalEvent.key;
          if (key === "Enter" || key === " ") { event.originalEvent.preventDefault(); openStation(station.id); }
        });
        marker.addTo(stationLayer);
        stationMarkers[station.id] = marker;
      }
      const level = levelIndex(station.level) !== null ? station.level : levelOf(station.value);
      const element = marker.getElement();
      element.style.setProperty("--station-fill", solidColour(scale, station.value));
      element.setAttribute("aria-label", `${stationLabel(station)}. Show details.`);
      element.classList.toggle("is-selected", state.point?.station?.id === station.id);
      // Where squares overlap (a city's cluster at the national zoom), the
      // higher level, and within it the higher value, is drawn on top, so
      // the cluster shows its worst value.
      marker.setZIndexOffset((levelIndex(level) || 0) * 100000 + Math.min(99000, Math.round(Math.max(0, station.value) * 100)));
      marker.unbindTooltip();
      marker.bindTooltip(el("span", null, stationLabel(station)), { direction: "top", offset: [0, -9], className: "marker-tooltip" });
    });
    Object.keys(stationMarkers).forEach((id) => {
      if (seen.has(id)) return;
      stationLayer.removeLayer(stationMarkers[id]);
      delete stationMarkers[id];
    });

    $("legendStations").hidden = !(visible && items.length);
    // While squares are on, the city dots recede (css: smaller), so the
    // measured values carry the map.
    map.getContainer().parentElement.classList.toggle("stations-on", visible && items.length > 0);
    if (visible && !stationsAttributed) { map.attributionControl.addAttribution(STATIONS_ATTRIBUTION); stationsAttributed = true; }
    if (!visible && stationsAttributed) { map.attributionControl.removeAttribution(STATIONS_ATTRIBUTION); stationsAttributed = false; }

    // The open station follows the frame: its square may have a new value,
    // or none within the window at this hour.
    const point = state.point;
    if (point?.station) {
      if (!visible) { closeDetails(); return; }
      if (s.variable !== state.variable || s.loading) return;
      const fresh = s.items.find((item) => item.id === point.station.id);
      point.station = fresh || { ...point.station, value: null, observed_at: null, level: null, model: null };
      if (state.popup && state.popup.isOpen()) state.popup.setContent(stationPopupContent(point.station));
      renderDetails();
    }
  }

  function stationPopupContent(station) {
    const meta = variableMeta();
    const units = station.units || meta.unit;
    const box = el("div", "map-popup station-popup");
    box.appendChild(el("p", "popup-kicker", "Measuring station"));
    box.appendChild(el("h3", "popup-city", station.name));
    if (station.network) box.appendChild(el("p", "popup-label", station.network));
    const value = el("p", "popup-value");
    const frameAt = currentHour()?.timestamp || null;
    if (!hasValue(station)) {
      value.textContent = `No value within ${stationWindow()} h of this hour`;
      value.classList.add("is-missing");
      box.appendChild(value);
      box.appendChild(el("p", "popup-label", `${meta.label} · stations report past hours only`));
    } else {
      value.append(el("span", "popup-number", formatMeasured(station.value)), " ", el("span", "popup-unit", units));
      box.appendChild(value);
      box.appendChild(el("p", "popup-label", `${meta.label} · hourly mean, measured`));
      const rows = el("dl", "popup-rows");
      const add = (term, text) => { rows.appendChild(el("dt", null, term)); rows.appendChild(el("dd", null, text)); };
      add("Measured", `${formatMeasured(station.value)} ${units} at ${formatClock(station.observed_at, frameAt)}`);
      const model = station.model;
      if (model && model.value !== null && model.value !== undefined) {
        add("Model (cell)", `${formatMeasured(model.value)} ${units}`);
        add("Difference", `${formatSigned(station.value - model.value)} ${units}`);
      } else {
        add("Model (cell)", "no frame for this hour");
      }
      box.appendChild(rows);
      const level = levelName(station.level) || levelOf(station.value)?.name;
      if (level) box.appendChild(badge(level, LEVEL_TONES[level]));
    }
    const more = el("button", "popup-more", "Station details");
    more.type = "button";
    more.addEventListener("click", revealDetails);
    box.appendChild(more);
    return box;
  }

  /** Open a station's popup and details. */
  function openStation(id, options = {}) {
    const station = state.stations.items.find((item) => item.id === id);
    if (!station) return;
    $("mapHint").hidden = true;
    const latlng = L.latLng(station.lat, station.lon);
    state.point = { latlng, city: null, station, payload: null, series: null };
    pointerLayer.clearLayers();
    if (options.fly) {
      const zoom = Math.max(map.getZoom(), 8);
      if (reduceMotion) map.setView(latlng, zoom); else map.flyTo(latlng, zoom, { duration: 0.6 });
    }
    state.popup = L.popup({ autoPanPadding: [24, 24], maxWidth: 300, className: "allergen-popup" })
      .setLatLng(latlng).setContent(stationPopupContent(station)).openOn(map);
    renderCities();
    markSelectedStation();
    renderDetails();
    loadStationSeries(station);
  }

  /** The station's last 48 h, summarised in one sentence of the details. */
  async function loadStationSeries(station) {
    const point = state.point;
    const requestId = ++state.pointRequestId;
    try {
      const body = await API.getStation(station.id, state.variable, STATIONS_SERIES_HOURS);
      if (requestId !== state.pointRequestId || state.point !== point) return;
      point.series = body.series || [];
    } catch (err) {
      if (requestId !== state.pointRequestId || state.point !== point) return;
      point.series = null;
    }
    renderDetails();
  }

  function seriesSentence(series, units) {
    const pairs = series.filter((row) => row.obs !== null && row.obs !== undefined && row.model !== null && row.model !== undefined);
    const measured = series.filter((row) => row.obs !== null && row.obs !== undefined).length;
    if (!measured) return `no measured hours in the last ${STATIONS_SERIES_HOURS} h.`;
    if (!pairs.length) return `${measured} measured hours, none with a stored model frame to compare with.`;
    const mean = (key) => pairs.reduce((sum, row) => sum + row[key], 0) / pairs.length;
    const gap = mean("obs") - mean("model");
    const verdict = Math.abs(gap) < 0.05 ? "the same on average"
      : `the model ${gap > 0 ? "lower" : "higher"} by ${formatMeasured(Math.abs(gap))} ${units} on average`;
    return `${pairs.length} hours with both values: measured ${formatMeasured(mean("obs"))} ${units} on average against ${formatMeasured(mean("model"))} from the model, ${verdict}.`;
  }

  function stationRow(label, value, units, level, note) {
    const row = el("tr");
    const th = el("th", null, label);
    th.scope = "row";
    const cell = el("td", "num");
    if (value === null || value === undefined) { cell.textContent = "no data"; cell.classList.add("muted"); }
    else cell.append(value, " ", el("small", null, units));
    const last = el("td");
    if (level) last.appendChild(badge(level, LEVEL_TONES[level]));
    else last.appendChild(el("span", "muted", note || "—"));
    row.append(th, cell, last);
    return row;
  }

  function renderStationDetails(point) {
    const station = point.station;
    const meta = variableMeta();
    const units = station.units || meta.unit;
    $("detailsKicker").textContent = "Measuring station";
    $("detailsTitle").textContent = station.name;
    const tbody = $("detailsRows");
    tbody.textContent = "";
    const context = $("detailsContext");
    context.textContent = "";
    const add = (term, ...content) => {
      context.appendChild(el("dt", null, term));
      const dd = el("dd");
      dd.append(...content);
      context.appendChild(dd);
    };

    const hour = currentHour();
    if (!hasValue(station)) {
      $("detailsTime").textContent = `No ${meta.label.toLowerCase()} value within ${stationWindow()} h of ${hour ? formatTime(hour.timestamp) : "this hour"} (Athens time): stations report past hours only, and a station can have gaps.`;
    } else {
      $("detailsTime").textContent = `${meta.label}: the hourly mean measured at ${formatTime(station.observed_at)} (Athens time), beside the model's estimate for the grid cell the station stands in.`;
      // No unit here: the row is set in capitals and "µ" has no capital form.
      const groupRow = el("tr", "group-row");
      const th = el("th", null, meta.label);
      th.colSpan = 3; th.scope = "colgroup";
      groupRow.appendChild(th);
      tbody.appendChild(groupRow);
      const measuredLevel = levelName(station.level) || levelOf(station.value)?.name;
      tbody.appendChild(stationRow("Measured", formatMeasured(station.value), units, measuredLevel));
      const model = station.model;
      if (model && model.value !== null && model.value !== undefined) {
        const modelLevel = levelName(model.level) || levelOf(model.value)?.name;
        tbody.appendChild(stationRow("Model (cell)", formatMeasured(model.value), units, modelLevel));
        tbody.appendChild(stationRow("Difference", formatSigned(station.value - model.value), units, null, "measured − model"));
      } else {
        tbody.appendChild(stationRow("Model (cell)", null, units, null, "no frame for this hour"));
      }
    }

    add("Network", station.network || "—");
    if (hasValue(station)) add("Observed", `${formatTime(station.observed_at)} (Athens time), the hour's mean`);
    add("Station", `${station.id}: a reference monitor; its value is a measurement, the hourly mean of that hour`);
    if (station.model?.frame_at) add("Model", `the estimate for the 0.1° cell containing the station, frame of ${formatTime(station.model.frame_at)}`);
    add("Position", formatCoord(station.lat, station.lon));
    if (point.series) add(`Last ${STATIONS_SERIES_HOURS} h`, seriesSentence(point.series, units));
    $("pointDetails").hidden = false;
  }

  // ── Hover readout ────────────────────────────────────────────────────────
  let hoverPending = false;
  let hoverLatLng = null;
  function updateHover() {
    hoverPending = false;
    const box = $("hoverReadout");
    if (!heat || !hoverLatLng) { box.hidden = true; return; }
    const cell = heat.cellAt(hoverLatLng.lat, hoverLatLng.lng);
    if (!cell || !state.frame) { box.hidden = true; return; }
    const meta = variableMeta();
    box.textContent = "";
    const value = el("span", "hover-value");
    if (cell.value === null) {
      value.textContent = "no data";
    } else {
      value.append(el("strong", null, formatValue(cell.value)), ` ${meta.unit}`);
      const level = levelOf(cell.value);
      if (level) value.append(" ", badge(level.name, LEVEL_TONES[level.name]));
    }
    box.append(el("span", "hover-label", meta.label), value,
      el("span", "hover-cell", `cell centre ${formatCoord(cell.centre.lat, cell.centre.lng)}`));
    box.hidden = false;
  }
  map.on("mousemove", (event) => {
    hoverLatLng = event.latlng;
    if (!hoverPending) { hoverPending = true; requestAnimationFrame(updateHover); }
  });
  map.on("mouseout", () => { hoverLatLng = null; $("hoverReadout").hidden = true; });

  // ── Details for a point ──────────────────────────────────────────────────
  function detailsAllergenRow(variable, reading) {
    const row = el("tr");
    if (variable.key === state.variable) row.classList.add("is-selected");
    const label = el("th", null, variable.label);
    label.scope = "row";
    if (state.profile[variable.allergen]) label.appendChild(el("span", "mine-tag", "yours"));
    const value = el("td", "num");
    if (!reading || reading.value === null) { value.textContent = "no data"; value.classList.add("muted"); }
    else value.append(formatValue(reading.value), " ", el("small", null, variable.unit));
    const level = el("td");
    if (reading?.level) level.appendChild(badge(reading.level.name, LEVEL_TONES[reading.level.name]));
    else { const dash = el("span", "muted", "—"); level.appendChild(dash); }
    row.append(label, value, level);
    return row;
  }

  function renderDetails() {
    const point = state.point;
    const section = $("pointDetails");
    if (!point) { section.hidden = true; return; }
    if (point.station) { renderStationDetails(point); return; }
    const meta = variableMeta();
    const cell = heat ? heat.cellAt(point.latlng.lat, point.latlng.lng) : null;

    $("detailsKicker").textContent = point.city
      ? "Collected city"
      : (cell ? `${cell.land ? "Grid cell" : "Coastal sea cell"} · centre ${formatCoord(cell.centre.lat, cell.centre.lng)}` : "Point");
    $("detailsTitle").textContent = point.city ? point.city.city : formatCoord(point.latlng.lat, point.latlng.lng);

    const tbody = $("detailsRows");
    tbody.textContent = "";
    const context = $("detailsContext");
    context.textContent = "";
    const add = (term, ...content) => {
      context.appendChild(el("dt", null, term));
      const dd = el("dd");
      dd.append(...content);
      context.appendChild(dd);
    };

    if (!cell) {
      $("detailsTime").textContent = "This point is outside the grid (open sea or outside Greece): no estimates.";
      section.hidden = false;
      return;
    }

    if (state.mode === "hourly") {
      const payload = point.payload;
      if (!payload) {
        $("detailsTime").textContent = "Loading…";
      } else {
        const stamps = Object.values(payload.readings).map((r) => r.timestamp).filter(Boolean);
        const when = stamps[0] ? formatTime(stamps[0]) : (currentHour() ? formatTime(currentHour().timestamp) : "");
        const forecast = Object.values(payload.readings).some((r) => r.is_forecast);
        $("detailsTime").textContent = `${forecast ? "Forecast" : "Model estimates"} for ${when} (Athens time), for the grid cell containing this point.`;
        let lastGroup = null;
        state.def.variables.forEach((variable) => {
          if (variable.group !== lastGroup) {
            const groupRow = el("tr", "group-row");
            const th = el("th", null, GROUP_LABELS[variable.group] || variable.group);
            th.colSpan = 3; th.scope = "colgroup";
            groupRow.appendChild(th);
            tbody.appendChild(groupRow);
            lastGroup = variable.group;
          }
          tbody.appendChild(detailsAllergenRow(variable, payload.readings[variable.key]));
        });
        if (payload.nearest_city && !point.city) {
          add("Nearest collected city", `${payload.nearest_city.name}, ${formatValue(payload.nearest_city.distance_km)} km`);
        }
      }
    } else {
      const frame = state.frame;
      $("detailsTime").textContent = frame
        ? `Daily ${frame.stat === "max" ? "maximum" : "mean"} for ${formatDay(frame.date)}, for the grid cell containing this point. Switch to "Hour by hour" for every allergen at one hour.`
        : "No frame is stored for this day.";
      tbody.appendChild(detailsAllergenRow(meta, cell.value === null ? null : { value: cell.value, level: levelOf(cell.value) }));
    }

    // Google's pollen index for a collected city (daily, per plant).
    if (point.city && meta.group === "pollen") {
      const reading = point.city.readings?.[meta.allergen];
      if (reading?.upi?.category) {
        add("Google pollen index", `${meta.label}: `, badge(reading.upi.category, UPI_TONES[reading.upi.category]));
      } else if (point.city.pollen_source) {
        add("Google pollen index", point.city.pollen_source === "google" ? "no index for this plant" : "not available");
      }
    }
    if (!cell.land) {
      add("Coastal cell", "the centre of this cell lies at sea; it is sampled so that coasts and small islands are covered, and the map colours only the land inside it");
    }
    add("Resolution", "one value per 0.1° cell (about 11 × 9 km), a model estimate, not a measurement");
    section.hidden = false;
  }

  function popupContent(latlng, cell) {
    const meta = variableMeta();
    const box = el("div", "map-popup");
    box.appendChild(el("p", "popup-kicker", state.point?.city ? "Collected city" : (cell && !cell.land ? "Coastal sea cell" : "Grid cell")));
    box.appendChild(el("h3", "popup-city", state.point?.city ? state.point.city.city : formatCoord(latlng.lat, latlng.lng)));
    const value = el("p", "popup-value");
    if (!cell || cell.value === null) {
      value.textContent = cell ? "No data" : "Outside the grid";
      value.classList.add("is-missing");
    } else {
      value.append(el("span", "popup-number", formatValue(cell.value)), " ", el("span", "popup-unit", meta.unit));
    }
    box.appendChild(value);
    const when = state.mode === "hourly"
      ? (state.frame ? `${formatTime(state.frame.timestamp)} · ${state.frame.is_forecast ? "forecast" : "estimate"}` : "")
      : (state.frame ? `${formatDay(state.frame.date)} · daily ${state.frame.stat}` : "");
    box.appendChild(el("p", "popup-label", `${meta.label} · ${when}`));
    const level = cell && cell.value !== null ? levelOf(cell.value) : null;
    if (level) box.appendChild(badge(level.name, LEVEL_TONES[level.name]));
    const more = el("button", "popup-more", "All readings here");
    more.type = "button";
    more.addEventListener("click", revealDetails);
    box.appendChild(more);
    return box;
  }

  /**
   * Bring the open point up to date with the frame on screen: the popup's
   * value, and (hour by hour) every variable's reading from the backend.
   */
  async function refreshPoint() {
    const point = state.point;
    if (!point) return;
    // A station is brought up to date by renderStations(), once the frame's
    // stations have arrived; here only the panel's text (the frame time).
    if (point.station) { renderDetails(); return; }
    const cell = heat ? heat.cellAt(point.latlng.lat, point.latlng.lng) : null;
    if (state.popup && state.popup.isOpen()) state.popup.setContent(popupContent(point.latlng, cell));
    renderDetails();
    if (state.mode !== "hourly" || !cell) return;
    const requestId = ++state.pointRequestId;
    try {
      const at = currentHour()?.timestamp || null;
      const payload = await API.getGridPoint(point.latlng.lat, point.latlng.lng, at);
      if (requestId !== state.pointRequestId || state.point !== point) return;
      point.payload = payload;
    } catch (err) {
      if (requestId !== state.pointRequestId || state.point !== point) return;
      $("detailsTime").textContent = `Could not load the readings: ${err.message}`;
      return;
    }
    renderDetails();
  }

  /**
   * Show a point's values in a popup and in the panel.
   * @param {L.LatLng} latlng
   * @param {{city?: Object, fly?: boolean}} [options]
   */
  function openPoint(latlng, options = {}) {
    $("mapHint").hidden = true;
    state.point = { latlng, city: options.city || null, station: null, payload: null };
    markSelectedStation();
    const cell = heat ? heat.cellAt(latlng.lat, latlng.lng) : null;

    pointerLayer.clearLayers();
    L.circleMarker(latlng, { className: "click-ring", radius: 6, interactive: false, weight: 2 }).addTo(pointerLayer);
    if (options.fly) {
      const zoom = Math.max(map.getZoom(), 8);
      if (reduceMotion) map.setView(latlng, zoom); else map.flyTo(latlng, zoom, { duration: 0.6 });
    }
    state.popup = L.popup({ autoPanPadding: [24, 24], maxWidth: 280, className: "allergen-popup" })
      .setLatLng(latlng).setContent(popupContent(latlng, cell)).openOn(map);

    renderCities();
    refreshPoint();
  }

  function closeDetails() {
    state.point = null;
    state.popup = null;
    $("pointDetails").hidden = true;
    pointerLayer.clearLayers();
    map.closePopup();
    renderCities();
    markSelectedStation();
  }

  map.on("click", (event) => openPoint(event.latlng));
  $("detailsClose").addEventListener("click", closeDetails);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && state.point) closeDetails();
  });

  // ── Loading frames ───────────────────────────────────────────────────────
  function setError(message) {
    $("mapError").hidden = !message;
    $("mapErrorText").textContent = message || "";
  }

  function renderAll() {
    renderModeControls();
    renderSlider();
    renderDayControls();
    renderHeader();
    renderLegend();
    renderStatus();
    renderCities();
    renderStationsControl();
    refreshPoint();
  }

  async function showFrame() {
    const key = frameKey();
    const requestId = ++state.requestId;
    const panel = $("mapPanel");
    panel.classList.add("is-refreshing");
    setError("");
    try {
      let frame = null;
      if (key) {
        try {
          frame = await fetchFrame(key);
        } catch (err) {
          if (err.status !== 404) throw err;
        }
      }
      if (requestId !== state.requestId) return;
      state.frame = frame;
      if (heat) {
        if (frame) heat.setFrame(frame.values, scaleOf()); else heat.clearFrame();
      }
      syncUrl();
      scheduleStations();
      await loadCities();
      if (requestId !== state.requestId) return;
      renderAll();
      prefetch();
    } catch (err) {
      if (requestId !== state.requestId) return;
      state.frame = null;
      if (heat) heat.clearFrame();
      setError(`Could not load the map data: ${err.message}`);
      renderAll();
      scheduleStations();
    } finally {
      if (requestId === state.requestId) panel.classList.remove("is-refreshing");
    }
  }

  async function loadTimes(kind, variable) {
    if (!state.times[kind][variable]) {
      const body = await API.getGridTimes(variable, kind);
      state.times[kind][variable] = body.items || [];
    }
    return state.times[kind][variable];
  }

  /** After the variable or the mode changed: align the time axis, then show. */
  async function reposition({ keepTime = true } = {}) {
    try {
      if (state.mode === "hourly") {
        const previous = currentHour()?.timestamp;
        const items = await loadTimes("hourly", state.variable);
        let index = indexOfNow(items);
        if (keepTime && previous) {
          const found = items.findIndex((item) => item.timestamp === previous);
          if (found >= 0) index = found;
        }
        state.hourIndex = Math.max(0, Math.min(index, items.length - 1));
      } else {
        const items = await loadTimes("daily", state.variable);
        const dates = items.map((item) => item.date);
        if (!dates.length) state.date = null;
        else if (!state.date || !dates.includes(state.date)) {
          // The last day that is not a forecast, else the last day there is.
          const past = items.filter((item) => !item.is_forecast);
          state.date = (past.length ? past[past.length - 1] : items[items.length - 1]).date;
        }
      }
    } catch (err) {
      setError(`Could not load the stored times: ${err.message}`);
      return;
    }
    await showFrame();
  }

  // ── Controls ─────────────────────────────────────────────────────────────
  function syncUrl() {
    const params = new URLSearchParams(window.location.search);
    params.set("v", state.variable);
    params.set("mode", state.mode);
    params.delete("t"); params.delete("d"); params.delete("stat");
    if (state.mode === "hourly" && currentHour()) params.set("t", currentHour().timestamp);
    if (state.mode === "daily" && state.date) { params.set("d", state.date); params.set("stat", state.stat); }
    if (state.stations.wanted) params.set("st", "1"); else params.delete("st");
    history.replaceState(null, "", `${window.location.pathname}?${params}`);
  }

  $("stationsToggle").addEventListener("change", (event) => {
    state.stations.wanted = event.target.checked;
    syncUrl();
    clearTimeout(stationsTimer);
    loadStations();
  });

  $("allergenSelect").addEventListener("change", (event) => {
    state.variable = event.target.value;
    // The squares of the previous variable come off at once (they were
    // coloured on its scale); the new variable's arrive with its frame.
    renderStations();
    renderStationsControl();
    reposition({ keepTime: true });
  });

  $("modeControl").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-mode]");
    if (!button || button.dataset.mode === state.mode) return;
    stopPlaying();
    state.mode = button.dataset.mode;
    renderModeControls();
    renderStationsControl();
    if (state.mode !== "hourly") loadStations();   // squares off in "Past days"
    reposition({ keepTime: true });
  });

  $("statControl").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-stat]");
    if (!button || button.dataset.stat === state.stat) return;
    state.stat = button.dataset.stat;
    renderModeControls();
    showFrame();
  });

  let sliderTimer = null;
  $("hourSlider").addEventListener("input", (event) => {
    state.hourIndex = Number(event.target.value);
    renderSlider();
    clearTimeout(sliderTimer);
    sliderTimer = setTimeout(showFrame, 120);
  });

  $("nowBtn").addEventListener("click", () => {
    stopPlaying();
    state.hourIndex = indexOfNow(hourlyItems());
    showFrame();
  });

  function stopPlaying() {
    state.playing = false;
    clearInterval(state.timer);
    state.timer = null;
    const button = $("playBtn");
    button.textContent = "▶";
    button.setAttribute("aria-pressed", "false");
    button.setAttribute("aria-label", "Play through the hours");
  }

  function startPlaying() {
    const items = hourlyItems();
    if (items.length < 2) return;
    state.playing = true;
    const button = $("playBtn");
    button.textContent = "❚❚";
    button.setAttribute("aria-pressed", "true");
    button.setAttribute("aria-label", "Pause");
    if (state.hourIndex >= items.length - 1) state.hourIndex = 0;
    state.timer = setInterval(async () => {
      if (state.hourIndex >= hourlyItems().length - 1) { stopPlaying(); return; }
      state.hourIndex += 1;
      renderSlider();
      await showFrame();
    }, PLAY_INTERVAL_MS);
  }

  $("playBtn").addEventListener("click", () => (state.playing ? stopPlaying() : startPlaying()));

  $("dayInput").addEventListener("change", (event) => {
    if (!event.target.value) return;
    state.date = event.target.value;
    showFrame();
  });
  $("dayPrev").addEventListener("click", () => { state.date = shiftDay(state.date, -1); renderDayControls(); showFrame(); });
  $("dayNext").addEventListener("click", () => { state.date = shiftDay(state.date, 1); renderDayControls(); showFrame(); });

  $("retryBtn").addEventListener("click", () => (state.def ? showFrame() : init()));

  $("locateBtn").addEventListener("click", () => {
    if (!navigator.geolocation) { setError("Your browser does not share your location."); return; }
    const button = $("locateBtn");
    button.disabled = true;
    navigator.geolocation.getCurrentPosition(
      (position) => {
        button.disabled = false;
        const latlng = L.latLng(position.coords.latitude, position.coords.longitude);
        if (heat && !heat.covers(latlng.lat, latlng.lng)) {
          setError("Your location is outside the grid (the map covers Greece).");
          return;
        }
        if (reduceMotion) map.setView(latlng, 10); else map.flyTo(latlng, 10, { duration: 0.8 });
        openPoint(latlng);
      },
      () => { button.disabled = false; setError("Location access was refused or failed."); },
      { timeout: 10000, maximumAge: 300000 },
    );
  });

  // ── Start ────────────────────────────────────────────────────────────────
  async function loadProfile() {
    const user = await Session.current();
    if (!user) return;
    try {
      const body = await API.getProfile();
      state.profile = body.profile ? body.profile.allergens || {} : {};
    } catch (err) {
      state.profile = {};
    }
  }

  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  async function init() {
    setError("");
    const params = new URLSearchParams(window.location.search);
    const profile = loadProfile();
    let def;
    try {
      def = await API.getGridDefinition();
    } catch (err) {
      setError(err.status === 503
        ? "The Greece-wide grid has not been collected yet. The collector's first pass fills it."
        : `Could not load the grid: ${err.message}`);
      $("cityList").removeAttribute("aria-busy");
      renderStationsControl();
      return;
    }
    state.def = def;
    def.variables.forEach((v) => { state.scales[v.key] = GridHeat.scale(v.scale.edges); });
    heat = L.gridHeatLayer(def).addTo(map);
    fetch(BOUNDARY_URL).then((r) => (r.ok ? r.json() : null)).then((geo) => { if (geo) heat.setMask(geo); }).catch(() => {});
    renderMeta();

    // Which variable to open on: the URL, the profile, else what is most
    // pronounced in the cities right now.
    state.cities[0] = await API.getMapReadings(0).catch(() => null);
    await Promise.race([profile, delay(1500)]);
    const mine = Object.entries(state.profile).sort((a, b) => b[1] - a[1]).map(([key]) => PROFILE_TO_VARIABLE[key]).find(Boolean);
    const requested = params.get("v");
    state.variable = (def.variables.some((v) => v.key === requested) && requested) || mine || mostPronouncedVariable(state.cities[0]);
    state.mode = params.get("mode") === "daily" ? "daily" : "hourly";
    state.stat = params.get("stat") === "max" ? "max" : "mean";
    state.date = params.get("d") || null;
    state.stations.wanted = params.get("st") === "1";
    renderSelect();
    renderModeControls();
    renderStationsControl();

    if (state.mode === "hourly") {
      const items = await loadTimes("hourly", state.variable).catch(() => []);
      const wanted = params.get("t");
      const found = wanted ? items.findIndex((item) => item.timestamp === wanted) : -1;
      state.hourIndex = found >= 0 ? found : indexOfNow(items);
      await showFrame();
    } else {
      await reposition({ keepTime: false });
    }

    await profile;
    if (Object.keys(state.profile).length) { renderSelect(); renderDetails(); }
  }

  init();
})();
