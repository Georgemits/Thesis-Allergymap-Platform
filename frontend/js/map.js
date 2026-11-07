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
 * pollen index).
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
 */
(() => {
  const TIME_ZONE = "Europe/Athens";
  const GREECE_BOUNDS = [[34.6, 19.2], [41.9, 29.8]];
  const BOUNDARY_URL = "data/greece.geojson";
  const PLAY_INTERVAL_MS = 900;
  const PREFETCH_FRAMES = 3;
  const FRAME_CACHE_LIMIT = 240;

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
    point: null,            // {latlng, city?, payload?}
    popup: null,
    playing: false,
    timer: null,
    requestId: 0,           // frame loads
    pointRequestId: 0,      // point-details loads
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
  function formatCoord(lat, lng) {
    return `${Math.abs(lat).toFixed(2)}°${lat >= 0 ? "N" : "S"} ${Math.abs(lng).toFixed(2)}°${lng >= 0 ? "E" : "W"}`;
  }
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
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
          icon: L.divIcon({ className: "station-marker", html: '<span class="station-dot"></span>', iconSize: [26, 26], iconAnchor: [13, 13] }),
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
      marker.bindTooltip(el("span", null, label), { direction: "top", offset: [0, -12], className: "station-tooltip" });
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
      fill.style.background = value === null ? "transparent" : scaleOf().css(value).replace(/, [\d.]+\)$/, ", 1)");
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
    more.addEventListener("click", () => {
      $("pointDetails").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "start" });
      $("detailsClose").focus({ preventScroll: true });
    });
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
    state.point = { latlng, city: options.city || null, payload: null };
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
    history.replaceState(null, "", `${window.location.pathname}?${params}`);
  }

  $("allergenSelect").addEventListener("change", (event) => {
    state.variable = event.target.value;
    reposition({ keepTime: true });
  });

  $("modeControl").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-mode]");
    if (!button || button.dataset.mode === state.mode) return;
    stopPlaying();
    state.mode = button.dataset.mode;
    renderModeControls();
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
    renderSelect();
    renderModeControls();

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
