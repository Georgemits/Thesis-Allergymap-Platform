/**
 * map.js — the landing page (index.html): the environment across Greece.
 *
 * Data: the Greece-wide grid (backend/app/routes/grid.py). One request gives
 * the grid, the variables with the scale each is read on, the three map
 * categories and the prefectures (GET /api/env/grid); one gives the hours or
 * days stored for a variable (/times); and one per frame (/hourly, /daily)
 * gives a value for every 0.1° cell and for every prefecture. This file is
 * the page around those frames:
 *
 * - what is shown: a category (allergens, humidity and temperature, dust
 *   and particles) and one variable of it;
 * - how: by prefecture, by grid cell or as filled contours, with the cell
 *   grid drawn on top on request (js/maplayers.js draws, js/mapstyle.js is
 *   the basemap, the map engine is MapLibre GL JS in vendor/maplibre-gl);
 * - when: hour by hour with a slider, or day by day (mean or maximum);
 * - the legend, with how many prefectures (or how much of the land) fall in
 *   each class; the readout under the pointer; the details of a selected
 *   prefecture (/region), grid cell (/point), city or measuring station;
 *   the ranking; and the ten collected cities and the measuring stations
 *   as markers.
 *
 * Honesty rules the page keeps:
 * - One flat colour per class, with a hard edge at every threshold
 *   (js/scales.js). The thresholds are published ones (AAAAI/NAB for pollen,
 *   European AQI bands for particulates), so the same colour means the same
 *   level every day and "high" is only ever a published word. Temperature
 *   and humidity have no published allergy scale: they are shown in plain
 *   value classes and never given a level.
 * - Every number is said to be what it is: a prefecture's value is the
 *   average of its grid cells (with the highest cell beside it), a cell's
 *   value belongs to about 11 × 9 km and never to the pixel under the
 *   pointer, and the smooth view is drawing between cell centres, so its
 *   readouts give the cell's own stored value.
 * - "0" (estimated, none in the air) and "no data" are different things and
 *   look different; forecast hours are labelled as forecasts.
 * - A measured value is a measurement and the field is a model estimate: a
 *   station is a square, its popup says "measured" and "model (cell)" side
 *   by side, and the squares are offered only for the variables a station
 *   measures and only hour by hour.
 *
 * The page also has to work against a backend that is one step behind (the
 * frontend is served straight from the folder, the backend is an image that
 * has to be rebuilt): without prefecture values the prefecture view is
 * switched off and said to be, and a category without stored frames says so
 * instead of showing an empty map without a reason.
 *
 * The same map has a second source, switched to with "Symptom reports" in
 * the toolbar: where participants reported symptoms, how many reports and
 * how strong (js/crowdmap.js, mobile crowdsensing). This file owns the map
 * and the switch (`setSource`); while the reports are on, its own layers,
 * markers and controls are out of the way and the pointer belongs to that
 * module.
 *
 * An ES module (MapLibre 6 ships as one). `API`, `Session`, `Scales` and
 * `midSentence` (navbar.js) are the globals of the classic scripts
 * index.html loads before it.
 */
import * as maplibregl from "../vendor/maplibre-gl/maplibre-gl.esm.js";
import { buildStyle, probeBasemap, PLACE_LABEL_ZOOMS } from "./mapstyle.js";
import { DataLayers, dataLayers, dataSources } from "./maplayers.js";
import { CrowdMap, crowdLayers, crowdSources } from "./crowdmap.js";

maplibregl.setWorkerUrl(new URL("../vendor/maplibre-gl/maplibre-gl-worker.esm.js", import.meta.url).href);

const TIME_ZONE = "Europe/Athens";
//: [[west, south], [east, north]]: what the map opens on, and how far it may be dragged.
const GREECE_BOUNDS = [[19.3, 34.75], [29.7, 41.8]];
const MAX_BOUNDS = [[6, 27], [44, 49]];
const DATA_FILES = {
  regions: new URL("../data/regions.geojson", import.meta.url).href,
  borders: new URL("../data/region-borders.geojson", import.meta.url).href,
  outline: new URL("../data/greece-outline.geojson", import.meta.url).href,
  land: new URL("../data/land.geojson", import.meta.url).href,
};
const FONTS_URL = new URL("../vendor/fonts/", import.meta.url).href;
//: Credits the map shows beside the basemap's own (the first is the notice
//: the boundaries' licence asks for, word for word), and the one added while
//: station squares are on the map. The panel's footer names every source in full.
const ATTRIBUTIONS = ["© EuroGeographics for the administrative boundaries", "Data: CAMS, Open-Meteo"];
const STATIONS_ATTRIBUTION = "Stations: ΕΔΠΑΡ/EEA via OpenAQ";
//: The credits while the symptom reports are on the map.
const CROWD_ATTRIBUTIONS = ["© EuroGeographics for the administrative boundaries", "Symptom reports: AllergyMap participants"];

const PLAY_INTERVAL_MS = 900;
const PREFETCH_FRAMES = 3;
//: Once the newest stored hour is this far behind, the present hour is not covered.
const STALE_AFTER_MS = 60 * 60 * 1000;
//: A frame with a smaller share of valued cells than this is called incomplete.
const INCOMPLETE_BELOW = 0.75;
const FRAME_CACHE_LIMIT = 240;
//: The longest range of days "Past days" may cover (the backend's limit).
const MAX_RANGE_DAYS = 186;
//: Rows the ranking shows before "Show all".
const RANKING_TOP = 10;
//: Stations: wait this long after the slider stops before asking for the hour.
const STATIONS_DEBOUNCE_MS = 250;
const STATIONS_CACHE_LIMIT = 120;
const STATIONS_SERIES_HOURS = 48;
const NO_STATIONS_NOTES = {
  pollen: "No stations measure this allergen in real time; pollen is not measured hourly anywhere in Greece.",
  weather: "The measuring stations collected here report particulates, not the weather.",
  particles: "No stations measure this variable in real time.",
};

//: The categories of a backend that does not send them yet, by variable group.
const CATEGORY_FALLBACK = [
  { key: "allergens", label: "Allergens", groups: ["pollen"] },
  { key: "weather", label: "Humidity and temperature", groups: ["weather"] },
  { key: "particles", label: "Dust and particles", groups: ["particles"] },
];
const SHORT_LABELS = {
  temperature_2m: "Temperature", relative_humidity_2m: "Humidity",
  dust: "Saharan dust", pm10: "PM10", pm2_5: "PM2.5",
};
const SHORT_LEVELS = { none: "None", low: "Low", moderate: "Mod.", high: "High", "very high": "V. high" };
const VIEW_NOTES = {
  regions: "One colour per prefecture: the average of its grid cells.",
  cells: "One colour per grid cell of 0.1° (about 11 × 9 km): the values as stored.",
  smooth: "Contours drawn between cell centres; every colour still ends at a class edge.",
};
//: The hint on the map, for a pointer that can hover and for a finger.
const VIEW_HINTS = {
  regions: ["Move over a prefecture for its value, click it for every factor.", "Tap a prefecture for its value."],
  cells: ["Move over the map for a cell's value, click for every factor.", "Tap the map for a cell's value."],
  smooth: ["Move over the map for a cell's value, click for every factor.", "Tap the map for a cell's value."],
};
const canHover = window.matchMedia("(hover: hover)").matches;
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
//: Wide enough for the legend to float on the map, opened (css: the same width).
const wideScreen = window.matchMedia("(min-width: 1101px)");

//: Layers of the environmental view that are hidden while the symptom
//: reports are shown (the prefecture borders stay, for orientation).
const ENV_ONLY_LAYERS = ["regions-fill", "regions-hover-fill", "cells-fill", "contours-fill", "cells-lines",
  "region-labels", "regions-hover-line", "regions-selected-line", "focus-cell-halo", "focus-cell"];
//: How far in each source may be zoomed: the grid is 10 km cells, a report is a street.
const MAX_ZOOM = { env: 12, crowd: 16 };

const state = {
  source: "env",          // "env" (what is in the air) | "crowd" (symptom reports)
  def: null,
  scales: {},             // variable -> Scales.build(...)
  categories: [],         // [{key, label, description, variables: [keys]}]
  category: null,
  lastVariable: {},       // category -> the variable last looked at in it
  variable: null,
  view: "regions",        // "regions" | "cells" | "smooth"
  gridLines: false,
  mode: "hourly",         // "hourly" | "daily"
  stat: "mean",
  times: { hourly: {}, daily: {} },   // kind -> variable -> items
  hourIndex: 0,
  date: null,             // "Past days": the day, or the first day of a range
  dateTo: null,           // the last day of a range; null for a single day
  frames: new Map(),      // key -> frame payload
  frame: null,            // the frame on screen
  cities: {},             // offset hours -> /api/env/map payload
  cityPayload: null,
  profile: {},
  // What the details panel is about:
  //   {kind: "region", index, lngLat, payload}
  //   {kind: "cell", lngLat, city, payload}
  //   {kind: "station", lngLat, station, series}
  selection: null,
  popup: null,
  atHome: true,           // the camera has not been moved since the page fitted the country to the map's box
  ranking: "regions",     // "regions" | "cities"
  rankingExpanded: false,
  playing: false,
  timer: null,
  requestId: 0,           // frame loads
  pointRequestId: 0,      // details loads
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

let map = null;           // the MapLibre map, or null when it could not be created
let layers = null;        // DataLayers, once the grid is known
let crowd = null;         // CrowdMap: the symptom reports, once there is a page to draw on
const cityMarkers = {};   // city name -> {marker, element}
const stationMarkers = {};  // station id -> {marker, element}
let locationMarker = null;

// ── Formatting ─────────────────────────────────────────────────────────────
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
const plainDayFormat = new Intl.DateTimeFormat("en-GB", { timeZone: TIME_ZONE, day: "numeric", month: "short", year: "numeric" });
/** Whole days from one "YYYY-MM-DD" to another (0 for the same day). */
const daysBetween = (first, last) => Math.round((new Date(`${last}T12:00:00Z`) - new Date(`${first}T12:00:00Z`)) / 86400000);
/**
 * The day or days a daily frame is about: "Mon, 23 Nov 2026" for one day,
 * "23 Nov to 25 Nov 2026" for a range.
 */
function formatSpan(first, last = null) {
  if (!last || last === first) return formatDay(first);
  const noon = (text) => new Date(`${text}T12:00:00Z`);
  const start = first.slice(0, 4) === last.slice(0, 4) ? shortDateFormat.format(noon(first)) : plainDayFormat.format(noon(first));
  return fixSept(`${start} to ${plainDayFormat.format(noon(last))}`);
}
const wholeFormat = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const tenthFormat = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 1 });
const percentFormat = new Intl.NumberFormat("en-GB", { style: "percent", maximumFractionDigits: 0 });
/** A value as text: one decimal below 10 and for temperatures, none above. */
function formatValue(value, key = state.variable) {
  if (value === null || value === undefined) return "—";
  return (key === "temperature_2m" || Math.abs(value) < 10 ? tenthFormat : wholeFormat).format(value);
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
function shiftDay(dateText, days) {
  const d = new Date(`${dateText}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}
function setPressed(container, attribute, value) {
  container.querySelectorAll(`button[data-${attribute}]`).forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset[attribute] === value));
  });
}
/**
 * Bring the details section into view: by scrolling the panel on a wide
 * screen (where it is the scroll container; `scrollIntoView` there would
 * also nudge the window), the page on a phone.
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

// ── Data helpers ───────────────────────────────────────────────────────────
const variableMeta = (key = state.variable) => (state.def?.variables || []).find((v) => v.key === key);
const scaleOf = (key = state.variable) => state.scales[key];
const hourlyItems = () => state.times.hourly[state.variable] || [];
const dailyItems = () => state.times.daily[state.variable] || [];
const currentHour = () => hourlyItems()[state.hourIndex] || null;
const shortLabel = (variable) => SHORT_LABELS[variable.key] || variable.label.replace(/ pollen.*$/i, "");
const categoryOf = (key) => state.categories.find((category) => category.variables.includes(key)) || null;

function levelOf(value, key = state.variable) {
  const scale = scaleOf(key);
  return scale ? scale.levelOf(value) : null;
}

/** Whether any frame is stored for a variable (the definition's availability). */
function hasFrames(key) {
  const availability = state.def?.availability?.[key];
  if (!availability) return false;
  return ((availability.hourly?.frames || 0) + (availability.daily?.frames || 0)) > 0;
}

/**
 * The class of a value as a chip: the map's own colour as a dot, beside the
 * published level ("High") or, for a scale without levels, the value range
 * of the class ("15 – 20"). Null for a missing value.
 */
function classChip(key, value, level = null) {
  const scale = scaleOf(key);
  if (!scale || value === null || value === undefined) return null;
  const index = scale.classOf(value);
  if (index === null) return null;
  const chip = el("span", "level-chip");
  const dot = el("span", "level-dot");
  dot.style.background = scale.colours[index];
  const name = scale.names ? (level?.name || scale.names[index]) : null;
  chip.append(dot, name ? Scales.levelTitle(name) : scale.ranges[index]);
  return chip;
}

/** "385 grains/m³ [High]" as nodes, or "no data". */
function valueNodes(key, value, { numberClass = null } = {}) {
  const meta = variableMeta(key);
  if (value === null || value === undefined) return [el("span", "is-missing", "no data")];
  const nodes = [el(numberClass ? "span" : "strong", numberClass, formatValue(value, key)), ` ${meta.unit}`];
  const chip = classChip(key, value);
  if (chip) nodes.push(" ", chip);
  return nodes;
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
  return state.date ? `d|${state.variable}|${state.date}|${state.stat}|${rangeEnd() || ""}` : null;
}

/** The last day of the range chosen in "Past days", or null for a single day. */
function rangeEnd() {
  return state.date && state.dateTo && state.dateTo > state.date ? state.dateTo : null;
}

/** "mean" / "maximum" of the frame on screen, named for one day or for a range. */
function statName(stat = state.stat, ranged = Boolean(rangeEnd())) {
  if (ranged) return stat === "max" ? "Period maximum" : "Period mean";
  return stat === "max" ? "Daily maximum" : "Daily mean";
}

async function fetchFrame(key) {
  if (state.frames.has(key)) return state.frames.get(key);
  const [kind, variable, when, stat, to] = key.split("|");
  const payload = kind === "h"
    ? await API.getGridHourly(variable, when)
    : await API.getGridDaily(variable, when, stat, to || null);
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
 * the cities right now, relative to its published scale, or, out of pollen
 * season, whichever allergen or particle is.
 */
function mostPronouncedVariable(cityPayload) {
  const levelled = state.def.variables.filter((v) => scaleOf(v.key).kind === "levels" && v.allergen);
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
  const pollen = best(levelled.filter((v) => v.group === "pollen"));
  if (pollen.key && pollen.score >= 0.1) return pollen.key;
  return best(levelled).key || state.def.variables[0].key;
}

/** The categories the definition sends, or the same three built from the variables' groups. */
function categoriesOf(def) {
  if (Array.isArray(def.categories) && def.categories.length) return def.categories;
  return CATEGORY_FALLBACK.map((category) => ({
    key: category.key,
    label: category.label,
    description: "",
    variables: def.variables.filter((v) => category.groups.includes(v.group)).map((v) => v.key),
  }));
}

/**
 * Put the prefecture polygons in the order of the frames' `region_values`
 * (the definition's `regions.items`) and number them in that order.
 * @returns {{regions: ?Object, regionView: boolean}} `regionView` is false
 *   when the backend sends no prefectures, or other ones than the file has.
 */
function alignRegions(geojson, def) {
  if (!geojson?.features?.length) return { regions: null, regionView: false };
  const number = (features) => { features.forEach((feature, index) => { feature.id = index; }); };
  const items = def.regions?.items;
  if (!Array.isArray(items) || !items.length) {
    number(geojson.features);
    return { regions: geojson, regionView: false };
  }
  const byCode = new Map(geojson.features.map((feature) => [feature.properties.code, feature]));
  const features = items.map((item) => byCode.get(item.code));
  if (features.some((feature) => !feature) || features.length !== geojson.features.length) {
    number(geojson.features);
    return { regions: geojson, regionView: false };
  }
  number(features);
  return { regions: { ...geojson, features }, regionView: true };
}

// ── Rendering: what and when ───────────────────────────────────────────────
/**
 * The category tabs and, under them, the variables of the chosen category.
 * The buttons are built once and then only updated, so the one that was
 * just pressed keeps the keyboard focus.
 */
function renderCategories() {
  const tabs = $("categoryTabs");
  if (tabs.dataset.built !== "yes") {
    tabs.textContent = "";
    state.categories.forEach((category) => {
      const button = el("button", "category-tab", category.label);
      button.type = "button";
      button.dataset.category = category.key;
      if (!category.variables.length) {
        button.disabled = true;
        button.title = "Not served by this backend yet: rebuild the backend and the collector.";
      } else if (category.description) {
        button.title = category.description;
      }
      tabs.appendChild(button);
    });
    tabs.dataset.built = "yes";
  }
  setPressed(tabs, "category", state.category);

  const chips = $("variableChips");
  const category = state.categories.find((c) => c.key === state.category);
  const keys = category?.variables || [];
  const signature = [state.category, Object.keys(state.profile).sort().join(","),
    keys.map((key) => (hasFrames(key) ? 1 : 0)).join("")].join("|");
  if (chips.dataset.signature !== signature) {
    chips.textContent = "";
    keys.forEach((key) => {
      const meta = variableMeta(key);
      if (!meta) return;
      const button = el("button", "variable-chip", shortLabel(meta));
      button.type = "button";
      button.dataset.variable = key;
      button.title = `${meta.label} (${meta.unit})`;
      if (state.profile[meta.allergen]) button.title += " · in your allergy profile";
      if (!hasFrames(key)) {
        button.classList.add("is-empty");
        button.title += " · no frames stored yet";
      }
      chips.appendChild(button);
    });
    chips.dataset.signature = signature;
  }
  setPressed(chips, "variable", state.variable);

  const meta = variableMeta();
  const note = $("categoryNote");
  if (!meta) { note.textContent = ""; return; }
  const scale = scaleOf();
  note.textContent = scale.kind === "levels"
    ? `${meta.label}, in ${meta.unit}. Levels: ${meta.scale.source}.`
    : `${meta.label}, in ${meta.unit}. ${meta.scale.source}`;
}

function renderModeControls() {
  setPressed($("modeControl"), "mode", state.mode);
  $("hourlyControls").hidden = state.mode !== "hourly";
  $("dailyControls").hidden = state.mode !== "daily";
  setPressed($("statControl"), "stat", state.stat);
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
  const inputTo = $("dayToInput");
  const last = rangeEnd() || state.date;
  // Either end may be moved past the other; the other then follows it.
  [input, inputTo].forEach((field) => {
    if (items.length) {
      field.min = items[0].date;
      field.max = items[items.length - 1].date;
    }
    field.disabled = !items.length;
  });
  input.value = state.date || "";
  inputTo.value = last || "";
  const days = state.date ? daysBetween(state.date, last) + 1 : 0;
  const ranged = days > 1;
  $("dayRangeNote").textContent = !days ? "" : ranged ? `${wholeFormat.format(days)} days, Athens time` : "One day, Athens time";
  $("dayPrev").disabled = !items.length || !state.date || state.date <= input.min;
  $("dayNext").disabled = !items.length || !state.date || last >= input.max;
  $("dayPrev").setAttribute("aria-label", ranged ? `Previous ${days} days` : "Previous day");
  $("dayNext").setAttribute("aria-label", ranged ? `Next ${days} days` : "Next day");
  // The statistic is named after what it is of: a day, or a period.
  $("statControl").querySelectorAll("button[data-stat]").forEach((button) => {
    button.textContent = statName(button.dataset.stat);
  });
}

/** Move the day, or the whole range keeping its length, inside the stored days. */
function shiftDays(direction) {
  const items = dailyItems();
  if (!items.length || !state.date) return;
  const ranged = Boolean(rangeEnd());
  const last = rangeEnd() || state.date;
  const length = daysBetween(state.date, last) + 1;
  const room = direction > 0 ? daysBetween(last, items[items.length - 1].date) : daysBetween(items[0].date, state.date);
  const step = direction * Math.min(length, Math.max(0, room));
  if (!step) return;
  state.date = shiftDay(state.date, step);
  state.dateTo = ranged ? shiftDay(last, step) : null;
  renderDayControls();
  showFrame();
}

/**
 * Keep the chosen days a range the backend serves, after one end was
 * picked: in order and not too long. The end that was not touched gives way.
 * @param {"from"|"to"} edited
 */
function keepRangeValid(edited) {
  if (!state.date) { state.dateTo = null; return; }
  if (state.dateTo && state.dateTo < state.date) {
    if (edited === "from") state.dateTo = null; else { state.date = state.dateTo; state.dateTo = null; }
  }
  if (state.dateTo === state.date) state.dateTo = null;
  if (state.dateTo && daysBetween(state.date, state.dateTo) + 1 > MAX_RANGE_DAYS) {
    if (edited === "from") state.dateTo = shiftDay(state.date, MAX_RANGE_DAYS - 1);
    else state.date = shiftDay(state.dateTo, -(MAX_RANGE_DAYS - 1));
  }
}

function renderHeader() {
  const meta = variableMeta();
  $("panelTitle").textContent = meta ? meta.label : "Allergens and air";
  const frame = state.frame;
  const target = $("dataAsOf");
  target.textContent = "";
  if (!frame) {
    target.textContent = state.mode === "hourly" ? "No estimates are stored for this hour."
      : rangeEnd() ? "No estimates are stored for these days." : "No estimates are stored for this day.";
    return;
  }
  if (state.mode === "hourly") {
    target.append(`${frame.is_forecast ? "Forecast" : "Estimates"} for ${formatTime(frame.timestamp)} (Athens time)`);
  } else {
    target.append(frame.to
      ? `${statName(frame.stat, true)}, ${formatSpan(frame.date, frame.to)}`
      : `${statName(frame.stat, false)} for ${formatDay(frame.date)}`);
    if (frame.is_forecast) target.append(" ", badge(frame.to ? "includes forecast" : "forecast", "neutral"));
  }
}

function renderViewControls() {
  const available = layers ? layers.availableViews() : [];
  $("viewControl").querySelectorAll("button[data-view]").forEach((button) => {
    const view = button.dataset.view;
    const offered = available.includes(view);
    button.disabled = !offered;
    button.setAttribute("aria-pressed", String(view === state.view));
    if (!offered && view === "regions") {
      button.title = "A value per prefecture needs the updated backend: rebuild the backend container.";
    }
  });
  $("gridToggle").checked = state.gridLines;
  $("gridToggle").disabled = !map;
  $("mapHint").textContent = VIEW_HINTS[state.view][canHover ? 0 : 1];
}

/**
 * The legend: one row per class, highest first, with its flat colour, its
 * name or range, and how much of the country is in it right now. The strip
 * above the rows is the same classes in one line, for a small screen.
 */
function renderLegend() {
  const meta = variableMeta();
  const scale = scaleOf();
  const list = $("legendClasses");
  const strip = $("legendStrip");
  list.textContent = "";
  strip.textContent = "";
  if (!meta || !scale) return;
  $("legendTitle").textContent = meta.label;
  $("legendUnit").textContent = meta.unit;

  const counts = layers ? layers.classCounts() : { regions: [], cells: [], regionsWithValue: 0, cellsWithValue: 0 };
  const byRegion = state.view === "regions";
  const total = byRegion ? counts.regionsWithValue : counts.cellsWithValue;
  const share = (index) => {
    if (!total) return "";
    if (byRegion) return String(counts.regions[index]);
    const percent = (100 * counts.cells[index]) / total;
    return percent > 0 && percent < 1 ? "<1%" : `${Math.round(percent)}%`;
  };

  const head = el("li", "legend-row legend-head");
  head.setAttribute("aria-hidden", "true");
  head.append(el("span"), el("span", null, scale.names ? "Level" : "Class"),
    el("span", null, scale.names ? "Range" : ""), el("span", null, byRegion ? "Pref." : "Land"));
  list.appendChild(head);

  for (let index = scale.count - 1; index >= 0; index -= 1) {
    const row = el("li", "legend-row");
    const swatch = el("span", "legend-swatch");
    swatch.style.background = scale.colours[index];
    const count = el("span", "legend-count", share(index));
    if (total) {
      count.title = byRegion
        ? `${counts.regions[index]} of ${total} prefectures`
        : `${counts.cells[index]} of ${total} land cells`;
    }
    row.append(swatch, el("span", "legend-name", scale.labels[index]),
      el("span", "legend-range", scale.names ? scale.ranges[index] : ""), count);
    list.appendChild(row);
  }
  list.setAttribute("aria-label",
    `Colour classes of ${meta.label} in ${meta.unit}, highest first, with ` +
    (byRegion ? "the number of prefectures in each" : "the share of the land in each"));

  for (let index = 0; index < scale.count; index += 1) {
    const block = el("span", "strip-block");
    block.style.background = scale.colours[index];
    const label = scale.names
      ? SHORT_LEVELS[scale.names[index]] || scale.labels[index]
      : (index === 0 ? "" : tenthFormat.format(scale.edges[index - 1]));
    block.appendChild(el("span", scale.names ? "strip-label" : "strip-label strip-edge", label));
    strip.appendChild(block);
  }
  strip.classList.toggle("strip-classes", !scale.names);

  $("legendNote").textContent = VIEW_NOTES[state.view] +
    (total && ((byRegion && total < (layers?.regions.length || 0)) || (!byRegion && state.frame?.coverage < 1))
      ? " Land without a value is left uncoloured." : "");
  // The station glyph shows the scale's third colour: a sample, not a value.
  $("legendStations").querySelector(".legend-station-glyph").style
    .setProperty("--station-fill", scale.colours[Math.min(2, scale.count - 1)]);
}

/**
 * Said when the stored hours of the variable on screen stop before the
 * present hour (the collector has not run for a while): the map then shows
 * the newest hour it has, and the visitor must know that it is not now.
 */
function staleNotice() {
  if (state.mode !== "hourly") return "";
  const items = hourlyItems();
  const newest = items[items.length - 1];
  if (!newest || Date.now() - new Date(newest.timestamp).getTime() < STALE_AFTER_MS) return "";
  return `Not up to date: nothing is stored for the present hour. The newest ${midSentence(variableMeta().label)} ` +
    `estimate is for ${formatTime(newest.timestamp)}; the collector's next pass brings the map up to date.`;
}

function renderStatus() {
  const status = $("mapStatus");
  const meta = variableMeta();
  const scale = scaleOf();
  const notes = [];
  if (meta && !state.frame) {
    notes.push(hasFrames(state.variable)
      ? "Nothing to colour: no frame is stored for this time. Move the slider or pick another day."
      : `No ${midSentence(meta.label)} frames have been collected yet. The collector's ${
        meta.group === "weather" ? "weather pass (once a day)" : "grid pass"} fills them.`);
  } else if (meta) {
    const stale = staleNotice();
    if (stale) notes.push(stale);
    const days = state.mode === "daily" ? state.frame.days : null;
    if (state.mode === "daily" && rangeEnd() && !state.frame.to) {
      // A backend from before ranges of days ignores `to`.
      notes.push("This backend does not serve a range of days yet, so the map shows the first day only. " +
        "It is an image that has to be rebuilt after an update: docker compose up -d --build backend.");
    }
    if (days && days.missing) {
      notes.push(`${wholeFormat.format(days.missing)} of the ${wholeFormat.format(days.asked)} days ${days.missing === 1 ? "has" : "have"} no stored ` +
        `${midSentence(meta.label)} frame; the map is of the other ${wholeFormat.format(days.stored)}.`);
    }
    const values = state.frame.values.filter((v) => v !== null);
    const share = state.frame.values.length ? values.length / state.frame.values.length : 0;
    if (!values.length) {
      notes.push(`No ${midSentence(meta.label)} estimates in this frame.`);
    } else if (share < INCOMPLETE_BELOW) {
      // The last hours of a forecast, or a pass that lost part of its requests.
      notes.push(`This frame is incomplete: ${percentFormat.format(share)} of the grid cells have an estimate in it.`);
    } else if (scale.kind === "levels" && values.every((v) => v === 0)) {
      notes.push(`The model estimates 0 ${meta.unit} of ${midSentence(meta.label)} everywhere at this time, so the whole country is in the "none" class.`);
    } else if (scale.kind === "levels" && Math.max(...values) < scale.edges[0]) {
      notes.push(`${meta.label} is below the "low" threshold everywhere at this time.`);
    }
  }
  const text = notes.join(" ");
  status.textContent = text;
  status.hidden = !text;
}

function renderMeta() {
  const def = state.def;
  $("estimateNote").textContent = def.note;
  const sources = $("sourceList");
  sources.textContent = "";
  def.sources.forEach((s) => sources.appendChild(el("li", null, s)));
  if (def.regions?.attribution) {
    $("boundarySource").textContent = `${def.regions.attribution}. ${def.regions.note || ""}`.trim();
  }
}

// ── The readout that follows the pointer ───────────────────────────────────
function showReadout(point, nodes) {
  const box = $("hoverReadout");
  box.textContent = "";
  box.append(...nodes);
  box.hidden = false;
  const stage = $("mapStage");
  const width = box.offsetWidth;
  const height = box.offsetHeight;
  let left = point.x + 16;
  let top = point.y + 16;
  if (left + width > stage.clientWidth - 8) left = point.x - width - 12;
  if (top + height > stage.clientHeight - 8) top = point.y - height - 12;
  box.style.transform = `translate(${Math.max(8, Math.round(left))}px, ${Math.max(8, Math.round(top))}px)`;
}

function hideReadout() {
  $("hoverReadout").hidden = true;
}

/** Whether the sea (or a lake) is drawn at a point of the map. */
function isWater(point) {
  if (!map) return false;
  const ids = ["bm-water", "fb-sea"].filter((id) => map.getLayer(id));
  if (!ids.length) return false;
  return map.queryRenderedFeatures(point, { layers: ids }).length > 0;
}

/** The prefecture at a point of Greek land, or null (sea, abroad). */
function regionUnder(point, lngLat) {
  if (!layers || isWater(point)) return null;
  return layers.regionAt(lngLat.lng, lngLat.lat);
}

let pointer = null;         // {point, lngLat} of the last pointer move over the map
let hoverPending = false;
let overMarker = false;

function updateHover() {
  hoverPending = false;
  if (state.source === "crowd") {
    if (pointer && crowd) crowd.hover(pointer.point, pointer.lngLat);
    return;
  }
  if (!layers || !pointer || overMarker || !state.frame) {
    if (!overMarker) hideReadout();
    layers?.hover({});
    return;
  }
  const { point, lngLat } = pointer;
  const region = regionUnder(point, lngLat);
  // Without the prefecture polygons the grid alone says what is inside.
  const inside = layers.regions.length ? region !== null : layers.covers(lngLat.lat, lngLat.lng);
  if (!inside) { hideReadout(); layers.hover({}); return; }
  const meta = variableMeta();

  // What the open popup already describes gets its outline, not a second box.
  const selection = state.selection;
  const popupOpen = Boolean(state.popup);
  if (state.view === "regions" && region !== null) {
    layers.hover({ region });
    if (popupOpen && selection?.kind === "region" && selection.index === region) { hideReadout(); return; }
    const properties = layers.regionProperties(region);
    const value = layers.regionValue(region);
    const peak = state.frame.region_values?.max?.[region];
    const title = el("span", "hover-title", properties.name);
    if (properties.name_el) title.append(" ", el("span", "hover-native", properties.name_el));
    const line = el("span", "hover-value");
    line.append(...valueNodes(state.variable, value));
    const nodes = [el("span", "hover-label", "Prefecture"), title, line];
    if (peak !== null && peak !== undefined && value !== null) {
      nodes.push(el("span", "hover-note", `mean of its cells · highest cell ${formatValue(peak)} ${meta.unit}`));
    }
    showReadout(point, nodes);
    return;
  }

  const cell = layers.cellAt(lngLat.lat, lngLat.lng);
  if (!cell) { hideReadout(); layers.hover({}); return; }
  layers.hover({ cell: cell.index });
  if (popupOpen && selection?.kind === "cell" && layers.cellAt(selection.lngLat.lat, selection.lngLat.lng)?.index === cell.index) {
    hideReadout();
    return;
  }
  const line = el("span", "hover-value");
  line.append(...valueNodes(state.variable, cell.value));
  const nodes = [
    el("span", "hover-label", `Grid cell · centre ${formatCoord(cell.centre.lat, cell.centre.lng)}`),
    line,
  ];
  if (region !== null) nodes.push(el("span", "hover-note", layers.regionProperties(region).name));
  showReadout(point, nodes);
}

// ── Markers: the ten collected cities ──────────────────────────────────────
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
  // The cities themselves do not move: when this hour's readings could not
  // be loaded, the last ones still say where the markers go.
  state.cityPayload = state.cities[offset] || state.cityPayload;
}

function cityValue(city) {
  if (!layers || !state.frame) return null;
  const cell = layers.cellAt(city.lat, city.lon);
  return cell ? cell.value : null;
}

/**
 * A marker that is a real button: reachable with the keyboard, with its own
 * readout on hover and focus, and a click that does not also click the map.
 */
function makeMarker(className, innerClass, lngLat, { open, describe }) {
  const button = el("button", className);
  button.type = "button";
  button.appendChild(el("span", innerClass));
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    overMarker = false;
    hideReadout();          // the popup that opens says the same, and more
    open();
  });
  const show = () => {
    if (!map) return;
    overMarker = true;
    layers?.hover({});
    showReadout(map.project(lngLat), describe());
  };
  const hide = () => { overMarker = false; hideReadout(); };
  button.addEventListener("mouseenter", show);
  button.addEventListener("focus", show);
  button.addEventListener("mouseleave", hide);
  button.addEventListener("blur", hide);
  const marker = new maplibregl.Marker({ element: button, anchor: "center" }).setLngLat(lngLat).addTo(map);
  return { marker, element: button };
}

function renderCityMarkers() {
  if (!map) return;
  const meta = variableMeta();
  const selected = state.selection?.kind === "cell" ? state.selection.city?.city : null;
  (state.cityPayload?.cities || []).forEach((city) => {
    const value = cityValue(city);
    let entry = cityMarkers[city.city];
    if (!entry) {
      entry = makeMarker("city-marker", "city-dot", [city.lon, city.lat], {
        open: () => openCell({ lng: city.lon, lat: city.lat }, { city: entry.city }),
        describe: () => {
          const line = el("span", "hover-value");
          line.append(...valueNodes(state.variable, cityValue(entry.city)));
          return [el("span", "hover-label", "Collected city"), el("span", "hover-title", entry.city.city), line];
        },
      });
      cityMarkers[city.city] = entry;
    }
    entry.city = city;
    const label = `${city.city}: ${value === null ? "no data" : `${formatValue(value)} ${meta.unit}`}`;
    entry.element.setAttribute("aria-label", `${label}. Show details.`);
    entry.element.classList.toggle("no-data", value === null);
    entry.element.classList.toggle("is-selected", selected === city.city);
  });
  reserveMarkerSpace();
}

/** Tell the label placement where the markers are, so no name lands under one. */
function reserveMarkerSpace() {
  if (!layers) return;
  const points = Object.values(cityMarkers).map((entry) => [entry.city.lon, entry.city.lat]);
  Object.values(stationMarkers).forEach((entry) => points.push([entry.station.lon, entry.station.lat]));
  const signature = points.map((point) => point.join(",")).join(";");
  if (signature === reserveMarkerSpace.signature) return;
  reserveMarkerSpace.signature = signature;
  layers.setObstacles(points);
}

// ── Ranking ────────────────────────────────────────────────────────────────
/** How far along its scale a value is, 0 to 1, for the ranking's bar. */
function barFraction(scale, value) {
  if (value === null || value === undefined) return 0;
  const edges = scale.edges;
  const from = scale.kind === "levels" ? 0 : edges[0];
  const to = edges[edges.length - 1];
  return Math.max(0, Math.min(1, (value - from) / (to - from || 1)));
}

function rankingRow({ name, native, value, selected, onOpen }) {
  const meta = variableMeta();
  const scale = scaleOf();
  const li = el("li");
  const button = el("button", "city-row");
  button.type = "button";
  button.setAttribute("aria-pressed", String(selected));
  const nameCell = el("span", "city-name", name);
  if (native) nameCell.title = native;
  const bar = el("span", "city-bar");
  bar.setAttribute("aria-hidden", "true");
  const fill = el("span", "city-bar-fill");
  fill.style.width = `${Math.round(barFraction(scale, value) * 100)}%`;
  fill.style.background = value === null || value === undefined ? "transparent" : scale.colourOf(value);
  bar.appendChild(fill);
  const valueCell = el("span", "city-value");
  if (value === null || value === undefined) {
    valueCell.textContent = "no data";
    valueCell.classList.add("is-missing");
  } else {
    valueCell.append(formatValue(value), " ", el("small", null, meta.unit));
  }
  button.append(nameCell, bar, valueCell);
  button.addEventListener("click", onOpen);
  li.appendChild(button);
  return li;
}

function byValueThenName(a, b) {
  const aMissing = a.value === null || a.value === undefined;
  const bMissing = b.value === null || b.value === undefined;
  if (aMissing && bMissing) return a.name.localeCompare(b.name);
  if (aMissing) return 1;
  if (bMissing) return -1;
  return b.value - a.value || a.name.localeCompare(b.name);
}

function renderRanking() {
  const list = $("rankingList");
  const more = $("rankingMore");
  list.textContent = "";
  list.removeAttribute("aria-busy");
  const regionsOffered = Boolean(layers?.regionView);
  const regionsButton = $("rankingControl").querySelector('[data-ranking="regions"]');
  regionsButton.disabled = !regionsOffered;
  if (!regionsOffered) {
    state.ranking = "cities";
    regionsButton.title = "A value per prefecture needs the updated backend: rebuild the backend container.";
  }
  setPressed($("rankingControl"), "ranking", state.ranking);

  let rows;
  if (state.ranking === "regions") {
    rows = layers.regions.map((region, index) => ({
      name: region.properties.name,
      native: region.properties.name_el,
      value: layers.regionValue(index),
      selected: state.selection?.kind === "region" && state.selection.index === index,
      onOpen: () => openRegion(index, { fly: true }),
    }));
  } else {
    const selected = state.selection?.kind === "cell" ? state.selection.city?.city : null;
    rows = (state.cityPayload?.cities || []).map((city) => ({
      name: city.city,
      value: cityValue(city),
      selected: selected === city.city,
      onOpen: () => openCell({ lng: city.lon, lat: city.lat }, { city, fly: true }),
    }));
  }
  rows.sort(byValueThenName);

  const meta = variableMeta();
  $("rankingTitle").textContent = meta?.key === "temperature_2m" ? "Warmest first"
    : meta?.key === "relative_humidity_2m" ? "Most humid first" : "Highest first";
  if (!rows.length) {
    list.appendChild(el("li", "ranking-empty", "Nothing to rank yet."));
    more.hidden = true;
    return;
  }
  // A selected row is always in the list, even beyond the first ten.
  const selectedAt = rows.findIndex((row) => row.selected);
  const expanded = state.rankingExpanded || selectedAt >= RANKING_TOP;
  (expanded ? rows : rows.slice(0, RANKING_TOP)).forEach((row) => list.appendChild(rankingRow(row)));
  more.hidden = rows.length <= RANKING_TOP;
  more.textContent = expanded ? `Show the first ${RANKING_TOP}` : `Show all ${rows.length}`;
  more.setAttribute("aria-expanded", String(expanded));
}

// ── Measuring stations ─────────────────────────────────────────────────────
// Squares for the measured hourly means (GET /api/env/stations), shown only
// hour by hour and only for a variable that stations measure; they follow
// the slider, each fetch guarded by a request id like the frames.
const stationsVisible = () => state.stations.wanted && state.mode === "hourly" && state.stations.supported[state.variable] !== false;
const stationWindow = () => state.stations.payload?.window_hours || 3;
const levelName = (level) => (typeof level === "string" ? level : level?.name) || null;
const levelIndex = (level) => (typeof level === "object" && level && typeof level.index === "number" ? level.index : null);
const hasValue = (station) => !!station && station.value !== null && station.value !== undefined;

/** The checkbox and the line under it: what is shown, or why nothing can be. */
function renderStationsControl() {
  const box = $("stationsToggle");
  const note = $("stationsNote");
  const s = state.stations;
  const meta = variableMeta();
  note.classList.remove("is-error");
  if (!state.def || !meta) {
    box.disabled = true;
    box.checked = false;
    note.textContent = "";
    return;
  }
  if (meta.group !== "particles") {
    // Known without asking: the stations collected here are air-quality monitors.
    box.disabled = true;
    box.checked = false;
    note.textContent = NO_STATIONS_NOTES[meta.group] || NO_STATIONS_NOTES.particles;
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
    note.textContent = NO_STATIONS_NOTES.particles;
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

/** Whether the squares may be asked for at all: a particle variable, hour by hour. */
function stationsWanted() {
  return stationsVisible() && variableMeta()?.group === "particles";
}

/** Fetch the stations for the frame on screen (or clear them when they are not wanted). */
async function loadStations() {
  const s = state.stations;
  const requestId = ++s.requestId;
  if (!stationsWanted()) {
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
  if (!stationsWanted()) { loadStations(); return; }
  stationsTimer = setTimeout(loadStations, STATIONS_DEBOUNCE_MS);
}

function markSelectedStation() {
  const selected = state.selection?.kind === "station" ? state.selection.station.id : null;
  Object.entries(stationMarkers).forEach(([id, entry]) => {
    entry.element.classList.toggle("is-selected", selected === id);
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
  const visible = stationsWanted();
  const scale = scaleOf();
  const items = visible && scale && map && s.variable === state.variable ? s.items.filter(hasValue) : [];
  const seen = new Set();

  items.forEach((station) => {
    seen.add(station.id);
    let entry = stationMarkers[station.id];
    if (!entry) {
      entry = makeMarker("station-marker", "station-square", [station.lon, station.lat], {
        open: () => openStation(station.id),
        describe: () => {
          const current = entry.station;
          const units = current.units || variableMeta().unit;
          const line = el("span", "hover-value");
          line.append(el("strong", null, formatMeasured(current.value)), ` ${units}`);
          const chip = classChip(state.variable, current.value);
          if (chip) line.append(" ", chip);
          return [el("span", "hover-label", "Measuring station · measured"),
            el("span", "hover-title", current.name), line];
        },
      });
      stationMarkers[station.id] = entry;
    }
    entry.station = station;
    const level = levelIndex(station.level) !== null ? station.level : levelOf(station.value);
    const element = entry.element;
    element.style.setProperty("--station-fill", scale.colourOf(station.value) || "#ffffff");
    element.setAttribute("aria-label", `${stationLabel(station)}. Show details.`);
    element.classList.toggle("is-selected", state.selection?.kind === "station" && state.selection.station.id === station.id);
    // Where squares overlap (a city's cluster at the national zoom), the
    // higher level, and within it the higher value, is drawn on top, so the
    // cluster shows its worst value.
    element.style.zIndex = String(10 + (levelIndex(level) || 0) * 1000 + Math.min(990, Math.round(Math.max(0, station.value))));
  });
  Object.keys(stationMarkers).forEach((id) => {
    if (seen.has(id)) return;
    stationMarkers[id].marker.remove();
    delete stationMarkers[id];
  });
  reserveMarkerSpace();

  $("legendStations").hidden = !(visible && items.length);
  // While squares are on, the city dots recede (css: smaller), so the
  // measured values carry the map, and the map credits their source.
  $("mapStage").classList.toggle("stations-on", visible && items.length > 0);
  setCredits(visible && items.length > 0);

  // The open station follows the frame: its square may have a new value, or
  // none within the window at this hour.
  const selection = state.selection;
  if (selection?.kind === "station") {
    if (!visible) { closeDetails(); return; }
    if (s.variable !== state.variable || s.loading) return;
    const fresh = s.items.find((item) => item.id === selection.station.id);
    selection.station = fresh || { ...selection.station, value: null, observed_at: null, level: null, model: null };
    updatePopup();
    renderDetails();
  }
}

/** The station's last 48 h, summarised in one sentence of the details. */
async function loadStationSeries(station) {
  const selection = state.selection;
  const requestId = ++state.pointRequestId;
  try {
    const body = await API.getStation(station.id, state.variable, STATIONS_SERIES_HOURS);
    if (requestId !== state.pointRequestId || state.selection !== selection) return;
    selection.series = body.series || [];
  } catch (err) {
    if (requestId !== state.pointRequestId || state.selection !== selection) return;
    selection.series = null;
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

// ── Details: the panel section about the selected place ────────────────────
function detailsContext() {
  const context = $("detailsContext");
  context.textContent = "";
  return (term, ...content) => {
    context.appendChild(el("dt", null, term));
    const dd = el("dd");
    dd.append(...content);
    context.appendChild(dd);
  };
}

function detailsHead(...labels) {
  const head = $("detailsHead");
  head.textContent = "";
  if (!labels.length) return;
  const row = el("tr");
  labels.forEach((label, index) => {
    const th = el("th", index > 0 && index < labels.length - 1 ? "num" : null, label);
    th.scope = "col";
    row.appendChild(th);
  });
  head.appendChild(row);
}

function groupRow(label, span) {
  const row = el("tr", "group-row");
  const th = el("th", null, label);
  th.colSpan = span;
  th.scope = "colgroup";
  row.appendChild(th);
  return row;
}

/** A figure of the details table; its unit is in the row's or the group's heading. */
function numberCell(key, value) {
  const cell = el("td", "num");
  if (value === null || value === undefined) {
    cell.textContent = "no data";
    cell.classList.add("muted");
  } else {
    cell.textContent = formatValue(value, key);
  }
  return cell;
}

function chipCell(key, value, level = null) {
  const cell = el("td");
  const chip = classChip(key, value, level);
  if (chip) cell.appendChild(chip);
  else cell.appendChild(el("span", "muted", "—"));
  return cell;
}

/**
 * The first cell of a factor's row: its short name (the group's heading
 * says what it is a kind of) and, unless the heading carries it, its unit.
 */
function factorHeader(variable, withUnit = true) {
  const label = el("th", null, shortLabel(variable));
  label.scope = "row";
  label.title = variable.label;
  if (withUnit) label.append(" ", el("small", "factor-unit", variable.unit));
  return label;
}

/**
 * One row per variable, under the heading of its category. A category whose
 * variables share a unit names it once, in the heading; `makeRow` is told
 * whether the row still has to carry its own.
 */
function eachVariableByCategory(tbody, span, makeRow) {
  state.categories.forEach((category) => {
    const variables = category.variables.map((key) => variableMeta(key)).filter(Boolean);
    if (!variables.length) return;
    const units = new Set(variables.map((variable) => variable.unit));
    const shared = units.size === 1 ? variables[0].unit : null;
    const heading = groupRow(category.label, span);
    if (shared) heading.firstChild.append(" ", el("small", "group-unit", shared));
    tbody.appendChild(heading);
    variables.forEach((variable) => {
      const row = makeRow(variable, !shared);
      if (variable.key === state.variable) row.classList.add("is-selected");
      tbody.appendChild(row);
    });
  });
}

function setDetailsTitle(kicker, title, subtitle = "") {
  $("detailsKicker").textContent = kicker;
  $("detailsTitle").textContent = title;
  const node = $("detailsSubtitle");
  node.textContent = subtitle;
  node.hidden = !subtitle;
}

function actionButton(label, onClick) {
  const button = el("button", "btn-secondary btn-small", label);
  button.type = "button";
  button.addEventListener("click", onClick);
  return button;
}

function renderRegionDetails(selection) {
  const properties = layers.regionProperties(selection.index);
  const item = state.def.regions?.items?.[selection.index] || {};
  const meta = variableMeta();
  const sameAsRegion = properties.region === properties.name;
  setDetailsTitle("Prefecture", properties.name,
    [properties.name_el, sameAsRegion ? "" : `${properties.region} region`].filter(Boolean).join(" · "));
  const tbody = $("detailsRows");
  tbody.textContent = "";
  const add = detailsContext();
  const actions = $("detailsActions");
  actions.textContent = "";
  detailsHead("Factor", "Mean", "Highest cell", "Level");

  const frame = state.frame;
  const frameRow = () => {
    const row = el("tr", "is-selected");
    const value = layers.regionValue(selection.index);
    row.append(factorHeader(meta), numberCell(meta.key, value),
      numberCell(meta.key, frame?.region_values?.max?.[selection.index] ?? null),
      chipCell(meta.key, value));
    return row;
  };
  const payload = selection.payload;
  const wantsPayload = state.mode === "hourly" || state.stat === "mean";
  const payloadFits = payload && payload.kind === state.mode;

  if (payloadFits && wantsPayload) {
    const readings = payload.readings;
    const first = Object.values(readings).find((r) => r.timestamp || r.date);
    if (state.mode === "hourly") {
      const forecast = Object.values(readings).some((r) => r.is_forecast);
      $("detailsTime").textContent = `${forecast ? "Forecast" : "Model estimates"} for ${
        first ? formatTime(first.timestamp) : formatTime(currentHour()?.timestamp)} (Athens time), over the prefecture's land.`;
    } else {
      $("detailsTime").textContent = payload.to
        ? `Means of the days ${formatSpan(payload.date, payload.to)}, over the prefecture's land; "highest cell" is the cell with the highest mean of the period.`
        : `Daily means for ${formatDay(payload.date)}, over the prefecture's land; "highest cell" is the cell with the highest daily mean.`;
    }
    eachVariableByCategory(tbody, 4, (variable, withUnit) => {
      const reading = readings[variable.key] || {};
      const row = el("tr");
      row.append(factorHeader(variable, withUnit), numberCell(variable.key, reading.mean ?? null),
        numberCell(variable.key, reading.max ?? null),
        chipCell(variable.key, reading.mean ?? null, reading.level));
      return row;
    });
  } else {
    if (!frame) {
      $("detailsTime").textContent = "No frame is stored for this time.";
    } else if (state.mode === "daily" && state.stat === "max") {
      $("detailsTime").textContent = frame.to
        ? `Period maximum, ${formatSpan(frame.date, frame.to)}: each cell's highest hour of these days, averaged over the prefecture's land. Choose "Period mean" or "Hour by hour" for every factor.`
        : `Daily maximum for ${formatDay(frame.date)}: each cell's highest hour of the day, averaged over the prefecture's land. Choose "Daily mean" or "Hour by hour" for every factor.`;
    } else if (selection.error) {
      $("detailsTime").textContent = `Could not load the other factors: ${selection.error}`;
    } else {
      $("detailsTime").textContent = "Loading the other factors…";
    }
    if (frame && meta) tbody.appendChild(frameRow());
  }

  if (!sameAsRegion) add("Region", `${properties.region}${properties.region_el ? ` (${properties.region_el})` : ""}`);
  if (item.area_km2) add("Area", `${wholeFormat.format(item.area_km2)} km²`);
  if (item.cells) add("Grid cells", `${item.cells} cells of 0.1° (about 11 × 9 km) cover its land`);
  add("How it is computed", "the mean is the average of those cells, each counted by the share of it that lies on the prefecture's land; a model estimate, not a measurement");
  if (map) actions.appendChild(actionButton("Zoom to the prefecture", () => fitRegion(selection.index)));
  if (map && state.view === "regions" && layers.availableViews().includes("cells")) {
    actions.appendChild(actionButton("See its grid cells", () => { setView("cells"); fitRegion(selection.index); }));
  }
  $("pointDetails").hidden = false;
}

function renderCellDetails(selection) {
  const meta = variableMeta();
  const { lng, lat } = selection.lngLat;
  const cell = layers ? layers.cellAt(lat, lng) : null;
  const regionIndex = layers ? layers.regionAt(lng, lat) : null;
  // The prefecture the point itself lies in; near a border the backend's
  // answer (the one holding most of the cell) can be the neighbour.
  const regionName = (regionIndex !== null ? layers.regionProperties(regionIndex).name : "")
    || selection.payload?.region?.name || "";

  setDetailsTitle(
    selection.city ? "Collected city"
      : (cell ? `${cell.land ? "Grid cell" : "Coastal sea cell"} · centre ${formatCoord(cell.centre.lat, cell.centre.lng)}` : "Point"),
    selection.city ? selection.city.city : formatCoord(lat, lng),
    regionName ? `${regionName} prefecture` : "");

  const tbody = $("detailsRows");
  tbody.textContent = "";
  const add = detailsContext();
  const actions = $("detailsActions");
  actions.textContent = "";
  detailsHead("Factor", "Value", "Level");

  if (!cell) {
    detailsHead();
    $("detailsTime").textContent = "This point is outside the grid (open sea or outside Greece): no estimates.";
    $("pointDetails").hidden = false;
    return;
  }

  const row = (variable, reading, withUnit = true) => {
    const tr = el("tr");
    tr.append(factorHeader(variable, withUnit), numberCell(variable.key, reading?.value ?? null),
      chipCell(variable.key, reading?.value ?? null, reading?.level));
    return tr;
  };

  if (state.mode === "hourly") {
    const payload = selection.payload;
    if (!payload) {
      $("detailsTime").textContent = selection.error ? `Could not load the readings: ${selection.error}` : "Loading…";
      if (meta && state.frame) {
        const tr = row(meta, { value: cell.value });
        tr.classList.add("is-selected");
        tbody.appendChild(tr);
      }
    } else {
      const stamps = Object.values(payload.readings).map((r) => r.timestamp).filter(Boolean);
      const when = stamps[0] ? formatTime(stamps[0]) : (currentHour() ? formatTime(currentHour().timestamp) : "");
      const forecast = Object.values(payload.readings).some((r) => r.is_forecast);
      $("detailsTime").textContent = `${forecast ? "Forecast" : "Model estimates"} for ${when} (Athens time), for the grid cell containing this point.`;
      eachVariableByCategory(tbody, 3, (variable, withUnit) => row(variable, payload.readings[variable.key], withUnit));
      if (payload.nearest_city && !selection.city) {
        add("Nearest collected city", `${payload.nearest_city.name}, ${formatValue(payload.nearest_city.distance_km, null)} km`);
      }
      const station = payload.nearest_station;
      if (station && station.values) {
        const figures = ["pm10", "pm2_5"].filter((key) => station.values[key] !== null && station.values[key] !== undefined)
          .map((key) => `${SHORT_LABELS[key]} ${formatMeasured(station.values[key])}`);
        if (figures.length) {
          add("Nearest station", `${station.name}, ${formatValue(station.distance_km, null)} km: measured ${figures.join(", ")} µg/m³ at ${formatClock(station.observed_at, stamps[0])}`);
        }
      }
    }
  } else {
    const frame = state.frame;
    $("detailsTime").textContent = frame
      ? `${statName(frame.stat, Boolean(frame.to))} ${frame.to ? `of ${formatSpan(frame.date, frame.to)}` : `for ${formatDay(frame.date)}`}, for the grid cell containing this point. Switch to "Hour by hour" for every factor at one hour.`
      : "No frame is stored for this day.";
    if (meta) {
      const tr = row(meta, cell.value === null ? null : { value: cell.value });
      tr.classList.add("is-selected");
      tbody.appendChild(tr);
    }
  }

  // Google's pollen index for a collected city (daily, per plant).
  if (selection.city && meta?.group === "pollen") {
    const reading = selection.city.readings?.[meta.allergen];
    if (reading?.upi?.category) {
      add("Google pollen index", `${meta.label}: `, badge(reading.upi.category, UPI_TONES[reading.upi.category]));
    } else if (selection.city.pollen_source) {
      add("Google pollen index", selection.city.pollen_source === "google" ? "no index for this plant" : "not available");
    }
  }
  if (!cell.land) {
    add("Coastal cell", "the centre of this cell lies at sea; it is sampled so that coasts and small islands are covered, and the map colours only the land inside it");
  }
  add("Resolution", "one value per 0.1° cell (about 11 × 9 km), a model estimate, not a measurement");
  if (regionIndex !== null && layers.regionView) {
    actions.appendChild(actionButton(`Show ${regionName || "the prefecture"} as a whole`, () => openRegion(regionIndex, { fly: true })));
  }
  $("pointDetails").hidden = false;
}

function stationRow(label, value, units, key, chipValue, note) {
  const row = el("tr");
  const th = el("th", null, label);
  th.scope = "row";
  const cell = el("td", "num");
  if (value === null || value === undefined) { cell.textContent = "no data"; cell.classList.add("muted"); }
  else cell.append(value, " ", el("small", null, units));
  const last = el("td");
  const chip = chipValue === null || chipValue === undefined ? null : classChip(key, chipValue);
  if (chip) last.appendChild(chip);
  else last.appendChild(el("span", "muted", note || "—"));
  row.append(th, cell, last);
  return row;
}

function renderStationDetails(selection) {
  const station = selection.station;
  const meta = variableMeta();
  const units = station.units || meta.unit;
  setDetailsTitle("Measuring station", station.name);
  const tbody = $("detailsRows");
  tbody.textContent = "";
  const add = detailsContext();
  $("detailsActions").textContent = "";
  detailsHead();

  const hour = currentHour();
  if (!hasValue(station)) {
    $("detailsTime").textContent = `No ${midSentence(meta.label)} value within ${stationWindow()} h of ${hour ? formatTime(hour.timestamp) : "this hour"} (Athens time): stations report past hours only, and a station can have gaps.`;
  } else {
    $("detailsTime").textContent = `${meta.label}: the hourly mean measured at ${formatTime(station.observed_at)} (Athens time), beside the model's estimate for the grid cell the station stands in.`;
    // No unit here: the row is set in capitals and "µ" has no capital form.
    tbody.appendChild(groupRow(meta.label, 3));
    tbody.appendChild(stationRow("Measured", formatMeasured(station.value), units, meta.key, station.value));
    const model = station.model;
    if (model && model.value !== null && model.value !== undefined) {
      tbody.appendChild(stationRow("Model (cell)", formatMeasured(model.value), units, meta.key, model.value));
      tbody.appendChild(stationRow("Difference", formatSigned(station.value - model.value), units, meta.key, null, "measured − model"));
    } else {
      tbody.appendChild(stationRow("Model (cell)", null, units, meta.key, null, "no frame for this hour"));
    }
  }

  add("Network", station.network || "—");
  if (hasValue(station)) add("Observed", `${formatTime(station.observed_at)} (Athens time), the hour's mean`);
  add("Station", `${station.id}: a reference monitor; its value is a measurement, the hourly mean of that hour`);
  if (station.model?.frame_at) add("Model", `the estimate for the 0.1° cell containing the station, frame of ${formatTime(station.model.frame_at)}`);
  add("Position", formatCoord(station.lat, station.lon));
  if (selection.series) add(`Last ${STATIONS_SERIES_HOURS} h`, seriesSentence(selection.series, units));
  $("pointDetails").hidden = false;
}

function renderDetails() {
  const selection = state.selection;
  if (!selection) { $("pointDetails").hidden = true; return; }
  if (selection.kind === "station") renderStationDetails(selection);
  else if (selection.kind === "region") renderRegionDetails(selection);
  else renderCellDetails(selection);
}

// ── Popup: the selected place, on the map ──────────────────────────────────
function frameCaption() {
  const frame = state.frame;
  if (!frame) return "";
  return state.mode === "hourly"
    ? `${formatTime(frame.timestamp)} · ${frame.is_forecast ? "forecast" : "estimate"}`
    : frame.to ? `${formatSpan(frame.date, frame.to)} · ${frame.stat === "max" ? "maximum" : "mean"} of ${frame.days?.stored ?? ""} days`
      : `${formatDay(frame.date)} · daily ${frame.stat}`;
}

function popupShell(kicker, title) {
  const box = el("div", "map-popup");
  box.appendChild(el("p", "popup-kicker", kicker));
  box.appendChild(el("h3", "popup-city", title));
  return box;
}

function popupValue(box, key, value, missingText) {
  const meta = variableMeta(key);
  const line = el("p", "popup-value");
  if (value === null || value === undefined) {
    line.textContent = missingText;
    line.classList.add("is-missing");
  } else {
    line.append(el("span", "popup-number", formatValue(value, key)), " ", el("span", "popup-unit", meta.unit));
  }
  box.appendChild(line);
}

function popupMore(box, label) {
  const more = el("button", "popup-more", label);
  more.type = "button";
  more.addEventListener("click", revealDetails);
  box.appendChild(more);
}

function popupContent(selection) {
  const meta = variableMeta();
  if (selection.kind === "station") {
    const station = selection.station;
    const units = station.units || meta.unit;
    const box = popupShell("Measuring station", station.name);
    box.classList.add("station-popup");
    if (station.network) box.appendChild(el("p", "popup-label", station.network));
    const frameAt = currentHour()?.timestamp || null;
    if (!hasValue(station)) {
      const line = el("p", "popup-value is-missing", `No value within ${stationWindow()} h of this hour`);
      box.appendChild(line);
      box.appendChild(el("p", "popup-label", `${meta.label} · stations report past hours only`));
    } else {
      const line = el("p", "popup-value");
      line.append(el("span", "popup-number", formatMeasured(station.value)), " ", el("span", "popup-unit", units));
      box.appendChild(line);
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
      const chip = classChip(meta.key, station.value);
      if (chip) box.appendChild(chip);
    }
    popupMore(box, "Station details");
    return box;
  }

  if (selection.kind === "region") {
    const properties = layers.regionProperties(selection.index);
    const value = layers.regionValue(selection.index);
    const box = popupShell("Prefecture", properties.name);
    popupValue(box, meta.key, value, "No data");
    box.appendChild(el("p", "popup-label", `${meta.label} · mean of its cells · ${frameCaption()}`));
    const chip = classChip(meta.key, value);
    if (chip) box.appendChild(chip);
    popupMore(box, "All factors here");
    return box;
  }

  const { lng, lat } = selection.lngLat;
  const cell = layers ? layers.cellAt(lat, lng) : null;
  const box = popupShell(
    selection.city ? "Collected city" : (cell && !cell.land ? "Coastal sea cell" : "Grid cell"),
    selection.city ? selection.city.city : formatCoord(lat, lng));
  popupValue(box, meta.key, cell ? cell.value : null, cell ? "No data" : "Outside the grid");
  box.appendChild(el("p", "popup-label", `${meta.label} · ${frameCaption()}`));
  const chip = cell ? classChip(meta.key, cell.value) : null;
  if (chip) box.appendChild(chip);
  popupMore(box, "All factors here");
  return box;
}

/** Open the popup of the selection, or bring the open one up to date. */
function updatePopup({ open = false } = {}) {
  const selection = state.selection;
  if (!map || !selection || !selection.lngLat) return;
  if (!state.popup && !open) return;      // the visitor closed it: leave it closed
  if (!state.popup) {
    // Narrow enough to stay on a small map whichever side of the point
    // MapLibre opens it on (it may hang its whole width to one side).
    const width = Math.min(300, Math.floor(($("mapStage").clientWidth - 16) / 1.5));
    const popup = new maplibregl.Popup({
      closeOnClick: false, focusAfterOpen: false, maxWidth: `${width}px`, offset: 12, className: "allergen-popup",
    });
    popup.on("close", () => { if (state.popup === popup) state.popup = null; });
    state.popup = popup;
    popup.setLngLat([selection.lngLat.lng, selection.lngLat.lat]).setDOMContent(popupContent(selection)).addTo(map);
    return;
  }
  state.popup.setLngLat([selection.lngLat.lng, selection.lngLat.lat]).setDOMContent(popupContent(selection));
}

function closePopup() {
  const popup = state.popup;
  state.popup = null;
  if (popup) popup.remove();
}

// ── Selecting a place ──────────────────────────────────────────────────────
function hideHint() {
  $("mapHint").hidden = true;
}

/**
 * Room to leave around what the map is fitted to: for the toolbar above,
 * the controls on the right and, on a wide map, the legend in the bottom
 * left corner, so that the country opens beside the legend and not under it.
 */
function fitPadding() {
  const width = $("mapStage").clientWidth;
  if (width < 560) return { top: 64, right: 24, bottom: 56, left: 24 };
  return { top: 72, right: 64, bottom: 48, left: Math.round(Math.min(280, Math.max(48, width * 0.24))) };
}

function fitRegion(index) {
  const bounds = layers?.regionBounds(index);
  if (!map || !bounds) return;
  map.fitBounds(bounds, { padding: fitPadding(), maxZoom: 9.5, duration: reduceMotion ? 0 : 700 });
}

function flyTo(lngLat, minimumZoom) {
  if (!map) return;
  map.flyTo({
    center: [lngLat.lng, lngLat.lat], zoom: Math.max(map.getZoom(), minimumZoom),
    duration: reduceMotion ? 0 : 700,
  });
}

function afterSelecting() {
  renderRanking();
  renderCityMarkers();
  markSelectedStation();
}

/**
 * Bring the selection up to date with the frame on screen: the popup, the
 * panel, and (where the backend has them) every factor's readings there.
 */
async function refreshSelection() {
  const selection = state.selection;
  if (!selection) return;
  updatePopup();
  renderDetails();
  // A station is brought up to date by renderStations(), once the frame's
  // stations have arrived.
  if (selection.kind === "station") return;
  const requestId = ++state.pointRequestId;
  const stale = () => requestId !== state.pointRequestId || state.selection !== selection;
  try {
    if (selection.kind === "region") {
      const code = layers.regionProperties(selection.index).code;
      let payload = null;
      if (state.mode === "hourly") {
        payload = await API.getGridRegion(code, { at: currentHour()?.timestamp || null });
      } else if (state.stat === "mean" && state.date) {
        payload = await API.getGridRegion(code, { date: state.date, to: rangeEnd() });
      } else {
        return;
      }
      if (stale()) return;
      selection.payload = payload;
      selection.error = null;
    } else {
      const { lng, lat } = selection.lngLat;
      if (state.mode !== "hourly" || !layers || !layers.cellAt(lat, lng)) return;
      const payload = await API.getGridPoint(lat, lng, currentHour()?.timestamp || null);
      if (stale()) return;
      selection.payload = payload;
      selection.error = null;
    }
  } catch (err) {
    if (stale()) return;
    selection.error = err.message;
  }
  renderDetails();
}

/**
 * Show a prefecture: outlined on the map, in a popup, and every factor in
 * the panel.
 * @param {number} index the prefecture's position in the frames
 * @param {{lngLat?: {lng: number, lat: number}, fly?: boolean}} [options]
 *   where the popup goes (default: where the prefecture's name is drawn)
 */
function openRegion(index, options = {}) {
  if (!layers || !layers.regionProperties(index)) return;
  hideHint();
  const properties = layers.regionProperties(index);
  const anchor = options.lngLat
    || (Array.isArray(properties.label) ? { lng: properties.label[0], lat: properties.label[1] } : null);
  state.selection = { kind: "region", index, lngLat: anchor, payload: null, error: null };
  layers.select({ region: index });
  if (options.fly) fitRegion(index);
  updatePopup({ open: true });
  afterSelecting();
  refreshSelection();
}

/**
 * Show the grid cell containing a point (or a collected city, which is the
 * cell it stands in).
 * @param {{lng: number, lat: number}} lngLat
 * @param {{city?: Object, fly?: boolean}} [options]
 */
function openCell(lngLat, options = {}) {
  hideHint();
  const point = { lng: lngLat.lng, lat: lngLat.lat };
  state.selection = { kind: "cell", lngLat: point, city: options.city || null, payload: null, error: null };
  const cell = layers ? layers.cellAt(point.lat, point.lng) : null;
  layers?.select({ cell: cell ? cell.index : null });
  if (options.fly) flyTo(point, 8);
  updatePopup({ open: true });
  afterSelecting();
  refreshSelection();
}

/** Open a station's popup and details. */
function openStation(id, options = {}) {
  const station = state.stations.items.find((item) => item.id === id);
  if (!station) return;
  hideHint();
  const point = { lng: station.lon, lat: station.lat };
  state.selection = { kind: "station", lngLat: point, station, series: null };
  layers?.select({});
  if (options.fly) flyTo(point, 8);
  updatePopup({ open: true });
  afterSelecting();
  renderDetails();
  loadStationSeries(station);
}

function closeDetails() {
  if (!state.selection && !state.popup) return;
  state.selection = null;
  $("pointDetails").hidden = true;
  layers?.select({});
  closePopup();
  afterSelecting();
}

// ── Loading frames ─────────────────────────────────────────────────────────
function setError(message) {
  $("mapError").hidden = !message;
  $("mapErrorText").textContent = message || "";
}

function paintFrame() {
  if (!layers) return;
  const frame = state.frame;
  if (frame) layers.show(scaleOf(), frame.values, frame.region_values?.mean || null);
  else layers.clearFrame();
}

function renderAll() {
  renderCategories();
  renderModeControls();
  renderSlider();
  renderDayControls();
  renderHeader();
  renderViewControls();
  renderLegend();
  renderStatus();
  renderRanking();
  renderCityMarkers();
  renderStationsControl();
  refreshSelection();
  if (pointer && !hoverPending) { hoverPending = true; requestAnimationFrame(updateHover); }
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
    paintFrame();
    syncUrl();
    scheduleStations();
    await loadCities();
    if (requestId !== state.requestId) return;
    renderAll();
    prefetch();
  } catch (err) {
    if (requestId !== state.requestId) return;
    state.frame = null;
    paintFrame();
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
      const previous = keepTime ? state.frame?.timestamp || null : null;
      const items = await loadTimes("hourly", state.variable);
      let index = indexOfNow(items);
      if (previous) {
        const found = items.findIndex((item) => item.timestamp === previous);
        if (found >= 0) index = found;
      }
      state.hourIndex = Math.max(0, Math.min(index, items.length - 1));
    } else {
      const items = await loadTimes("daily", state.variable);
      const dates = items.map((item) => item.date);
      const [oldest, newest] = [dates[0], dates[dates.length - 1]];
      // A range only has to lie inside the stored days; a single day has to be one of them.
      const ranged = Boolean(rangeEnd()) && state.date >= oldest && state.date <= newest;
      if (!dates.length) { state.date = null; state.dateTo = null; }
      else if (ranged) {
        if (state.dateTo > newest) state.dateTo = newest;
        keepRangeValid("from");
      } else if (!state.date || !dates.includes(state.date)) {
        // The last day that is not a forecast, else the last day there is.
        const past = items.filter((item) => !item.is_forecast);
        state.date = (past.length ? past[past.length - 1] : items[items.length - 1]).date;
        state.dateTo = null;
      } else {
        state.dateTo = null;
      }
    }
  } catch (err) {
    // A variable without a single stored frame has no time axis: say that
    // in the status line, not as an error.
    if (err.status !== 404 && err.status !== 400) {
      setError(`Could not load the stored times: ${err.message}`);
      return;
    }
    state.times[state.mode][state.variable] = [];
    if (state.mode === "hourly") state.hourIndex = 0; else { state.date = null; state.dateTo = null; }
  }
  await showFrame();
}

// ── Controls ───────────────────────────────────────────────────────────────
function syncUrl() {
  const params = new URLSearchParams(window.location.search);
  params.set("v", state.variable);
  params.set("mode", state.mode);
  params.set("view", state.view);
  params.delete("t"); params.delete("d"); params.delete("d2"); params.delete("stat");
  if (state.mode === "hourly" && currentHour()) params.set("t", currentHour().timestamp);
  if (state.mode === "daily" && state.date) {
    params.set("d", state.date);
    if (rangeEnd()) params.set("d2", rangeEnd());
    params.set("stat", state.stat);
  }
  if (state.gridLines) params.set("grid", "1"); else params.delete("grid");
  if (state.stations.wanted) params.set("st", "1"); else params.delete("st");
  if (state.source === "crowd") params.set("src", "crowd"); else params.delete("src");
  crowd?.writeUrl(params);
  history.replaceState(null, "", `${window.location.pathname}?${params}`);
}

/**
 * Switch the map between its two sources: the environment (what models and
 * stations say is in the air) and the symptom reports (what participants
 * say they feel, js/crowdmap.js).
 */
function setSource(source) {
  if (!["env", "crowd"].includes(source) || source === state.source || !crowd) return;
  state.source = source;
  const toCrowd = source === "crowd";
  $("mapLayout").dataset.source = source;
  setPressed($("sourceControl"), "source", source);
  stopPlaying();
  hideReadout();
  closeDetails();
  if (map) {
    ENV_ONLY_LAYERS.forEach((id) => {
      if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", toCrowd ? "none" : "visible");
    });
    // Back in the environment, the view decides which of its fills is on.
    if (!toCrowd && layers) { layers.setView(state.view); layers.setGridLines(state.gridLines); applyLabelZooms(); }
    if (toCrowd) {
      Object.keys(PLACE_LABEL_ZOOMS).forEach((id) => {
        if (map.getLayer(id)) map.setLayerZoomRange(id, PLACE_LABEL_ZOOMS[id].normal, 24);
      });
    }
    map.setMaxZoom(MAX_ZOOM[source]);
    setCredits(toCrowd ? false : stationsVisible() && state.stations.items.length > 0);
  }
  crowd.setActive(toCrowd);
  document.title = toCrowd
    ? "AllergyMap — Symptom reports across Greece"
    : "AllergyMap — Environmental map of Greece";
  syncUrl();
}

/** Show another variable (and, with it, its category). */
function selectVariable(key) {
  if (!variableMeta(key) || key === state.variable) return;
  state.variable = key;
  const category = categoryOf(key);
  if (category) {
    state.category = category.key;
    state.lastVariable[category.key] = key;
  }
  stopPlaying();
  renderCategories();
  // The squares of the previous variable come off at once (they were
  // coloured on its scale); the new variable's arrive with its frame.
  renderStations();
  renderStationsControl();
  reposition({ keepTime: true });
}

/**
 * Which place names the basemap draws depends on the view: while the
 * prefectures carry their own names, towns wait for a closer zoom.
 */
function applyLabelZooms() {
  if (!map) return;
  Object.entries(PLACE_LABEL_ZOOMS).forEach(([id, zooms]) => {
    if (map.getLayer(id)) map.setLayerZoomRange(id, state.view === "regions" ? zooms.withRegionNames : zooms.normal, 24);
  });
}

/** Switch between the prefecture, grid-cell and smooth views. */
function setView(view) {
  if (!layers || !layers.availableViews().includes(view) || view === state.view) return;
  state.view = view;
  layers.setView(view);
  applyLabelZooms();
  layers.hover({});
  hideReadout();
  // A selected prefecture belongs to the prefecture view; a selected cell
  // is a cell in every view.
  if (state.selection?.kind === "region" && view !== "regions") closeDetails();
  renderViewControls();
  renderLegend();
  syncUrl();
}

$("sourceControl").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-source]");
  if (button) setSource(button.dataset.source);
});

$("categoryTabs").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-category]");
  if (!button || button.dataset.category === state.category) return;
  const category = state.categories.find((c) => c.key === button.dataset.category);
  if (!category || !category.variables.length) return;
  const remembered = state.lastVariable[category.key];
  selectVariable(category.variables.includes(remembered) ? remembered : category.variables[0]);
});

$("variableChips").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-variable]");
  if (button) selectVariable(button.dataset.variable);
});

$("viewControl").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-view]");
  if (button && !button.disabled) setView(button.dataset.view);
});

$("gridToggle").addEventListener("change", (event) => {
  state.gridLines = event.target.checked;
  layers?.setGridLines(state.gridLines);
  syncUrl();
});

$("legendToggle").addEventListener("click", () => {
  const legend = $("mapLegend");
  const open = legend.classList.toggle("is-collapsed") === false;
  $("legendToggle").setAttribute("aria-expanded", String(open));
});

$("rankingControl").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-ranking]");
  if (!button || button.disabled || button.dataset.ranking === state.ranking) return;
  state.ranking = button.dataset.ranking;
  state.rankingExpanded = false;
  renderRanking();
});

$("rankingMore").addEventListener("click", () => {
  state.rankingExpanded = !state.rankingExpanded;
  // "Show the first 10" must win over a selected row further down.
  if (!state.rankingExpanded && state.selection) closeDetails();
  renderRanking();
});

$("stationsToggle").addEventListener("change", (event) => {
  state.stations.wanted = event.target.checked;
  syncUrl();
  clearTimeout(stationsTimer);
  loadStations();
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
  keepRangeValid("from");
  renderDayControls();
  showFrame();
});
$("dayToInput").addEventListener("change", (event) => {
  if (!event.target.value || !state.date) return;
  state.dateTo = event.target.value;
  keepRangeValid("to");
  renderDayControls();
  showFrame();
});
$("dayPrev").addEventListener("click", () => shiftDays(-1));
$("dayNext").addEventListener("click", () => shiftDays(1));

$("retryBtn").addEventListener("click", () => (state.def ? showFrame() : init()));
$("detailsClose").addEventListener("click", closeDetails);
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (state.source === "crowd") crowd?.closeSelection();
  else if (state.selection) closeDetails();
});

/** Show where the visitor is: the grid cell around their position. */
function locate(button) {
  if (!navigator.geolocation) { setError("Your browser does not share your location."); return; }
  button.disabled = true;
  navigator.geolocation.getCurrentPosition(
    (position) => {
      button.disabled = false;
      const lngLat = { lng: position.coords.longitude, lat: position.coords.latitude };
      if (layers && !layers.covers(lngLat.lat, lngLat.lng)) {
        setError("Your location is outside the grid (the map covers Greece).");
        return;
      }
      setError("");
      if (map) {
        if (!locationMarker) {
          locationMarker = new maplibregl.Marker({ element: el("span", "location-dot"), anchor: "center" });
        }
        locationMarker.setLngLat([lngLat.lng, lngLat.lat]).addTo(map);
      }
      flyTo(lngLat, 9);
      openCell(lngLat);
    },
    () => { button.disabled = false; setError("Location access was refused or failed."); },
    { timeout: 10000, maximumAge: 300000 },
  );
}

// ── The map itself ─────────────────────────────────────────────────────────
/** "My location", as a button in the map's own control stack. */
class LocateControl {
  onAdd() {
    this.container = el("div", "maplibregl-ctrl maplibregl-ctrl-group");
    const button = el("button", "map-locate");
    button.type = "button";
    button.title = "Show my location";
    button.setAttribute("aria-label", "Show my location");
    button.innerHTML =
      '<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true" focusable="false">' +
      '<circle cx="10" cy="10" r="5.2" fill="none" stroke="currentColor" stroke-width="1.6"/>' +
      '<circle cx="10" cy="10" r="1.9" fill="currentColor"/>' +
      '<path d="M10 1.5v3M10 15.5v3M1.5 10h3M15.5 10h3" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>';
    button.addEventListener("click", () => locate(button));
    this.container.appendChild(button);
    return this.container;
  }

  onRemove() {
    this.container.remove();
  }
}

// The credits and the scale share the map's bottom right corner, the scale
// above the credits. MapLibre has no call to change the credits of a control,
// so both controls are put back, in that order, when the credits change.
let creditControls = [];
let creditsWithStations = null;
function setCredits(withStations) {
  // While the symptom reports are shown the credits are theirs.
  const key = state.source === "crowd" ? "crowd" : Boolean(withStations);
  if (!map || key === creditsWithStations) return;
  creditsWithStations = key;
  creditControls.forEach((control) => map.removeControl(control));
  creditControls = [
    new maplibregl.AttributionControl({
      customAttribution: key === "crowd" ? CROWD_ATTRIBUTIONS
        : withStations ? [...ATTRIBUTIONS, STATIONS_ATTRIBUTION] : ATTRIBUTIONS,
    }),
    new maplibregl.ScaleControl({ maxWidth: 110, unit: "metric" }),
  ];
  creditControls.forEach((control) => map.addControl(control, "bottom-right"));
}

const fetchJson = (url) => fetch(url).then((response) => (response.ok ? response.json() : null)).catch(() => null);

// Nothing here depends on the grid definition, so it all starts at once.
const geometry = {
  regions: fetchJson(DATA_FILES.regions),
  borders: fetchJson(DATA_FILES.borders),
  outline: fetchJson(DATA_FILES.outline),
  basemap: probeBasemap(),
};

/**
 * Create the map on the grid's cells and the prefectures. Resolves once its
 * style is loaded; `map` stays null when the browser cannot draw it.
 */
async function createMap(def) {
  const [regionsFile, borders, outline, basemap] = await Promise.all(
    [geometry.regions, geometry.borders, geometry.outline, geometry.basemap]);
  const land = basemap ? null : await fetchJson(DATA_FILES.land);
  const { regions, regionView } = alignRegions(regionsFile, def);

  const note = $("basemapNote");
  if (!basemap) {
    note.textContent = "No background map: coastlines only";
    note.title = "The background map's server could not be reached, so only coastlines and prefecture borders are drawn. The data are not affected.";
    note.hidden = false;
  }

  try {
    // The symptom reports are drawn in the same slots as the environmental
    // data: their fills under the sea (and under the mask that covers the
    // neighbouring countries), their outlines above it.
    const own = dataLayers();
    const reports = crowdLayers();
    const mask = own.data.findIndex((layer) => layer.id === "mask-outside");
    own.data.splice(mask < 0 ? own.data.length : mask, 0, ...reports.data);
    own.lines.push(...reports.lines);
    const style = buildStyle({
      basemap, land, fontsUrl: FONTS_URL,
      sources: { ...dataSources({ grid: def, regions, borders, outline }), ...crowdSources() },
      layers: own,
    });
    map = new maplibregl.Map({
      container: "map", style,
      bounds: GREECE_BOUNDS, fitBoundsOptions: { padding: fitPadding() },
      minZoom: 4, maxZoom: 12, maxBounds: MAX_BOUNDS, renderWorldCopies: false,
      dragRotate: false, pitchWithRotate: false, touchPitch: false, rollEnabled: false,
      attributionControl: false,
    });
    map.touchZoomRotate.disableRotation();
    map.keyboard.disableRotation();
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    map.addControl(new LocateControl(), "top-right");
    setCredits(false);
    map.on("error", (event) => console.warn("Map:", event?.error?.message || event));
    // Until the camera is moved (a gesture, a control, a selection), the
    // country stays fitted to the map's box when the box changes size: a
    // window resized, a phone turned, a browser pane still opening while
    // the page loads. A resize is told from other moves by its "resize"
    // event, which MapLibre fires between the move's start and its end;
    // a gesture cannot be told by its originalEvent, which the first notch
    // of a mouse wheel comes without.
    let resizing = false;
    map.on("movestart", (event) => { if (!event.refit) resizing = false; });
    map.on("resize", () => {
      resizing = true;
      if (state.atHome) map.fitBounds(GREECE_BOUNDS, { padding: fitPadding(), duration: 0 }, { refit: true });
    });
    map.on("moveend", (event) => {
      if (event.refit) return;          // the refit above: the resize's own end follows it
      if (!resizing) state.atHome = false;
      resizing = false;
    });

    // The style, not the first complete render: the data can be painted
    // while the background tiles are still on their way.
    await new Promise((resolve, reject) => {
      map.once("style.load", resolve);
      setTimeout(() => reject(new Error("the map style did not load")), 15000);
    });

    map.on("mousemove", (event) => {
      pointer = { point: event.point, lngLat: event.lngLat };
      if (!hoverPending) { hoverPending = true; requestAnimationFrame(updateHover); }
    });
    map.on("mouseout", () => { pointer = null; hideReadout(); layers?.hover({}); });
    map.on("movestart", hideReadout);
    map.on("click", (event) => {
      hideHint();
      if (state.source === "crowd") { crowd?.click(event.lngLat); return; }
      if (!layers) return;
      const region = regionUnder(event.point, event.lngLat);
      const inside = layers.regions.length ? region !== null : layers.covers(event.lngLat.lat, event.lngLat.lng);
      if (!inside) { closeDetails(); return; }
      if (state.view === "regions" && region !== null) openRegion(region, { lngLat: event.lngLat });
      else openCell(event.lngLat);
    });
  } catch (err) {
    console.error("Map:", err);
    try { map?.remove(); } catch { /* it never got that far */ }
    map = null;
    $("map").textContent = "";
    $("map").appendChild(el("p", "map-unavailable",
      "This browser could not draw the map (it needs WebGL 2). The lists and tables beside it still show every value."));
    $("mapToolbar").hidden = true;
    $("mapHint").hidden = true;
    note.hidden = true;
  }

  layers = new DataLayers(map, def, regions, { regionView });
  crowd = new CrowdMap({ map, maplibregl, $, showReadout, hideReadout, onChange: syncUrl });
}

// ── Start ──────────────────────────────────────────────────────────────────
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
    $("rankingList").removeAttribute("aria-busy");
    $("rankingList").textContent = "";
    $("categoryTabs").textContent = "";
    $("dataAsOf").textContent = "No data to show yet.";
    renderStationsControl();
    return;
  }
  state.def = def;
  def.variables.forEach((v) => { state.scales[v.key] = Scales.build(v.scale); });
  state.categories = categoriesOf(def);
  renderMeta();

  if (!wideScreen.matches) {
    $("mapLegend").classList.add("is-collapsed");
    $("legendToggle").setAttribute("aria-expanded", "false");
    $("crowdLegend").classList.add("is-collapsed");
    $("crowdLegendToggle").setAttribute("aria-expanded", "false");
  }

  const cities = API.getMapReadings(0).catch(() => null);
  await createMap(def);
  $("mapStage").classList.remove("is-waiting");   // the overlays have a map under them now

  // Which variable to open on: the URL, the profile, else what is most
  // pronounced in the cities right now.
  state.cities[0] = await cities;
  await Promise.race([profile, delay(1500)]);
  const mine = Object.entries(state.profile).sort((a, b) => b[1] - a[1]).map(([key]) => PROFILE_TO_VARIABLE[key]).find(Boolean);
  const requested = params.get("v");
  state.variable = (def.variables.some((v) => v.key === requested) && requested)
    || (def.variables.some((v) => v.key === mine) && mine)
    || mostPronouncedVariable(state.cities[0]);
  state.category = categoryOf(state.variable)?.key || state.categories[0]?.key || null;
  if (state.category) state.lastVariable[state.category] = state.variable;
  state.mode = params.get("mode") === "daily" ? "daily" : "hourly";
  state.stat = params.get("stat") === "max" ? "max" : "mean";
  state.date = params.get("d") || null;
  state.dateTo = params.get("d2") || null;
  state.stations.wanted = params.get("st") === "1";
  state.gridLines = params.get("grid") === "1";
  const views = layers.availableViews();
  state.view = views.includes(params.get("view")) ? params.get("view") : layers.view;
  if (!layers.regionView) state.ranking = "cities";
  layers.setView(state.view);
  layers.setGridLines(state.gridLines);
  applyLabelZooms();
  renderCategories();
  renderModeControls();
  renderViewControls();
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

  // The address may ask for the symptom reports instead (…?src=crowd).
  crowd.readUrl(params);
  if (params.get("src") === "crowd") setSource("crowd");

  await profile;
  if (Object.keys(state.profile).length) { renderCategories(); renderDetails(); }
}

init();
