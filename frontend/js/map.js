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
 * - where, what and when, chosen in the bar over the map (js/mapbar.js):
 *   the country, a prefecture or a city; one variable, or several allergens
 *   together as the highest level any of them has (js/mixedframe.js); one
 *   day or a range of days;
 * - how: by prefecture, by grid cell or as filled contours, with the cell
 *   grid drawn on top on request (js/maplayers.js draws, js/mapstyle.js is
 *   the basemap, the map engine is MapLibre GL JS in vendor/maplibre-gl);
 * - how the days are read, under the map: one day hour by hour with a
 *   slider, or as its mean or maximum; a range as its mean or maximum;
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
 * switched off and said to be, and a variable without stored frames says so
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
import { MapBar } from "./mapbar.js";
import { MapFold } from "./mapfold.js";
import { KEY_SEPARATOR, mixFrames } from "./mixedframe.js";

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
const ATTRIBUTIONS = ["© EuroGeographics for the administrative boundaries", I18n.t("Data: CAMS, Open-Meteo")];
const STATIONS_ATTRIBUTION = I18n.t("Stations: ΕΔΠΑΡ/EEA via OpenAQ");
//: The credits while the symptom reports are on the map.
const CROWD_ATTRIBUTIONS = ["© EuroGeographics for the administrative boundaries", I18n.t("Symptom reports: AllergyMap participants")];

const PLAY_INTERVAL_MS = 900;
const PREFETCH_FRAMES = 3;
//: Once the newest stored hour is this far behind, the present hour is not covered.
const STALE_AFTER_MS = 60 * 60 * 1000;
//: A frame with a smaller share of valued cells than this is called incomplete.
const INCOMPLETE_BELOW = 0.75;
const FRAME_CACHE_LIMIT = 240;
//: The longest range of days the map may cover (the backend's limit).
const MAX_RANGE_DAYS = 186;
//: How close the reports' map goes to a city chosen in the bar.
const CITY_ZOOM = 11;
//: Rows the ranking shows before "Show all".
const RANKING_TOP = 10;
//: Stations: wait this long after the slider stops before asking for the hour.
const STATIONS_DEBOUNCE_MS = 250;
const STATIONS_CACHE_LIMIT = 120;
const STATIONS_SERIES_HOURS = 48;
const NO_STATIONS_NOTES = {
  pollen: I18n.t("No stations measure this allergen in real time; pollen is not measured hourly anywhere in Greece."),
  weather: I18n.t("The measuring stations collected here report particulates, not the weather."),
  particles: I18n.t("No stations measure this variable in real time."),
  mix: I18n.t("Stations measure one kind of particle each: choose one alone to see them."),
};

//: The categories of a backend that does not send them yet, by variable group.
const CATEGORY_FALLBACK = [
  { key: "allergens", label: I18n.t("Allergens"), groups: ["pollen"] },
  { key: "weather", label: I18n.t("Humidity and temperature"), groups: ["weather"] },
  { key: "particles", label: I18n.t("Dust and particles"), groups: ["particles"] },
];
//: The chip of all the allergens together.
const ALL_ALLERGENS = "all-allergens";
//: What several variables together are read on: the published levels, by number.
const LEVEL_NAMES = ["none", "low", "moderate", "high", "very high"];
const LEVEL_EDGES = [1, 2, 3, 4];
//: Names written out in the bar before "+2".
const NAMES_SHOWN = 2;
const SHORT_LABELS = {
  temperature_2m: I18n.t("Temperature"), relative_humidity_2m: I18n.t("Humidity"),
  dust: I18n.t("Saharan dust"), pm10: "PM10", pm2_5: "PM2.5",
};
const SHORT_LEVELS = { none: I18n.tc("level", "None"), low: I18n.tc("level", "Low"), moderate: I18n.t("Mod."), high: I18n.tc("level", "High"), "very high": I18n.t("V. high") };
const VIEW_NOTES = {
  regions: I18n.t("One colour per prefecture: the average of its grid cells."),
  cells: I18n.t("One colour per grid cell of 0.1° (about 11 × 9 km): the values as stored."),
  smooth: I18n.t("Contours drawn between cell centres; every colour still ends at a class edge."),
};
//: The hint on the map, for a pointer that can hover and for a finger.
const VIEW_HINTS = {
  regions: [I18n.t("Move over a prefecture for its value, click it for every factor."), I18n.t("Tap a prefecture for its value.")],
  cells: [I18n.t("Move over the map for a cell's value, click for every factor."), I18n.t("Tap the map for a cell's value.")],
  smooth: [I18n.t("Move over the map for a cell's value, click for every factor."), I18n.t("Tap the map for a cell's value.")],
};
const canHover = window.matchMedia("(hover: hover)").matches;
const UPI_TONES = {
  "None": "neutral", "Very Low": "good", "Low": "good",
  "Moderate": "warn", "High": "bad", "Very High": "bad",
};
//: The same categories as they are shown.
const UPI_NAMES = {
  "None": I18n.tc("upi", "None"), "Very Low": I18n.tc("upi", "Very Low"), "Low": I18n.tc("upi", "Low"),
  "Moderate": I18n.tc("upi", "Moderate"), "High": I18n.tc("upi", "High"), "Very High": I18n.tc("upi", "Very High"),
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
  variables: [],          // the chosen variables, in the definition's order
  variable: null,         // their key: the one variable, or several joined ("olive_pollen.birch_pollen")
  mixes: {},              // key of several variables -> what variableMeta gives for them
  opening: false,         // the variables are the page's own choice: the visitor's first one replaces them
  place: "",              // the bar's "Where": "" (all of Greece), "region:<code>" or "city:<name>"
  view: "regions",        // "regions" | "cells" | "smooth"
  gridLines: false,
  detail: "hours",        // how one day is read: "hours" | "day" (its mean or maximum)
  mode: "hourly",         // what is on screen, from the days and `detail`: "hourly" | "daily"
  stat: "mean",
  times: { hourly: {}, daily: {} },   // kind -> variable -> items
  hourIndex: 0,           // position in the hours of `date`
  hour: null,             // the hour last looked at, to stay on it from day to day
  daysPicked: false,      // the days were chosen by the visitor: the other map follows them
  date: null,             // the day, or the first day of a range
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
let bar = null;           // MapBar: where, what, when
//: The panel and the controls out of the map's way.
const fold = new MapFold({ map: () => map, isHome: () => state.atHome, fitHome });
let crowd = null;         // CrowdMap: the symptom reports, once there is a page to draw on
const cityMarkers = {};   // city name -> {marker, element}
const stationMarkers = {};  // station id -> {marker, element}
let locationMarker = null;

// ── Formatting ─────────────────────────────────────────────────────────────
const timeFormat = new Intl.DateTimeFormat(I18n.locale, {
  timeZone: TIME_ZONE, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const shortDateFormat = new Intl.DateTimeFormat(I18n.locale, { timeZone: TIME_ZONE, day: "numeric", month: "short" });
const dayFormat = new Intl.DateTimeFormat(I18n.locale, {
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
const plainDayFormat = new Intl.DateTimeFormat(I18n.locale, { timeZone: TIME_ZONE, day: "numeric", month: "short", year: "numeric" });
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
  return fixSept(I18n.t("{from} to {to}", { from: start, to: plainDayFormat.format(noon(last)) }));
}
const weekdayFormat = new Intl.DateTimeFormat(I18n.locale, { timeZone: TIME_ZONE, weekday: "short", day: "numeric", month: "short" });
/** The same in fewer words, for the bar and the dock: the year only when it is not this one. */
function shortSpan(first, last = null) {
  const year = athensDay(Date.now()).slice(0, 4);
  if (first.slice(0, 4) !== year || (last || first).slice(0, 4) !== year) return formatSpan(first, last);
  const text = (day, format) => fixSept(format.format(new Date(`${day}T12:00:00Z`)));
  if (!last || last === first) return text(first, weekdayFormat);
  return `${text(first, shortDateFormat)} – ${text(last, shortDateFormat)}`;
}
/** The calendar day of an instant in Athens, "YYYY-MM-DD". */
const athensDayFormat = new Intl.DateTimeFormat("en-CA", { timeZone: TIME_ZONE });
const athensDay = (instant) => athensDayFormat.format(new Date(instant));
const wholeFormat = new Intl.NumberFormat(I18n.locale, { maximumFractionDigits: 0 });
const tenthFormat = new Intl.NumberFormat(I18n.locale, { maximumFractionDigits: 1 });
const percentFormat = new Intl.NumberFormat(I18n.locale, { style: "percent", maximumFractionDigits: 0 });
/** A value as text: one decimal below 10 and for temperatures, none above. */
function formatValue(value, key = state.variable) {
  if (value === null || value === undefined) return "—";
  if (state.mixes[key]) return Scales.levelTitle(scaleOf(key).levelOf(value).name);   // a level, not an amount
  return (key === "temperature_2m" || Math.abs(value) < 10 ? tenthFormat : wholeFormat).format(value);
}
// Measurements keep one decimal, the monitors' own precision, so that a
// measured and a model value can be compared digit for digit.
const measuredFormat = new Intl.NumberFormat(I18n.locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const signedFormat = new Intl.NumberFormat(I18n.locale, { minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: "exceptZero" });
const formatMeasured = (value) => (value === null || value === undefined ? "—" : measuredFormat.format(value));
const formatSigned = (value) => (value === null || value === undefined ? "—" : signedFormat.format(value));
const clockFormat = new Intl.DateTimeFormat(I18n.locale, { timeZone: TIME_ZONE, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
/** "14:00", or "14:00, 8 Nov" when the instant is on another day than `sameDayAs`. */
function formatClock(iso, sameDayAs = null) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const text = clockFormat.format(d);
  if (sameDayAs && formatShortDate(iso) !== formatShortDate(sameDayAs)) return `${text}, ${formatShortDate(iso)}`;
  return text;
}
//: The four points of the compass, as a coordinate names them.
const COMPASS = {
  N: I18n.tc("compass", "N"), S: I18n.tc("compass", "S"), E: I18n.tc("compass", "E"), W: I18n.tc("compass", "W"),
};
function formatCoord(lat, lng) {
  return `${I18n.fixed(Math.abs(lat), 2)}°${lat >= 0 ? COMPASS.N : COMPASS.S} ${I18n.fixed(Math.abs(lng), 2)}°${lng >= 0 ? COMPASS.E : COMPASS.W}`;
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
const variableMeta = (key = state.variable) => (state.def?.variables || []).find((v) => v.key === key) || state.mixes[key];
/** Whether several variables are on the map together. */
const isMix = () => state.variables.length > 1;
const scaleOf = (key = state.variable) => state.scales[key];
/** The stored hours of the chosen day. */
const hourlyItems = () => (state.times.hourly[state.variable] || []).filter((item) => item.day === state.date);
const dailyItems = () => state.times.daily[state.variable] || [];
const currentHour = () => hourlyItems()[state.hourIndex] || null;
/** The name on a variable's chip: "Olive" for "Olive pollen" (set by translateDefinition). */
const shortLabel = (variable) => variable.short;
/** A collected city's name in the page's language (the backend names the cities in English). */
const cityName = (name) => I18n.t(name);

/**
 * A prefecture's names for the page's language: in English the name with
 * its Greek form beside it (`other`), in Greek the Greek name alone. The
 * same for the region the prefecture belongs to.
 */
function regionNames(properties) {
  const greek = I18n.pageLang() === "el";
  return {
    name: (greek && properties.name_el) || properties.name,
    other: greek ? "" : properties.name_el || "",
    region: (greek && properties.region_el) || properties.region,
    regionOther: greek ? "" : properties.region_el || "",
  };
}

function levelOf(value, key = state.variable) {
  const scale = scaleOf(key);
  return scale ? scale.levelOf(value) : null;
}

/** Whether any frame is stored for a variable (the definition's availability). */
function hasFrames(key) {
  if (state.mixes[key]) return key.split(KEY_SEPARATOR).some(hasFrames);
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

/** "Olive": which of several variables sets the level of a place; "" when none is in the air. */
function driverText(value, driver) {
  const meta = driver && value >= LEVEL_EDGES[0] ? variableMeta(driver) : null;
  return meta ? shortLabel(meta) : "";
}

/**
 * "385 grains/m³ [High]" as nodes, or "no data"; "[High] Olive" when the map
 * is of several variables and `driver` is the one that sets the level.
 */
function valueNodes(key, value, { numberClass = null, driver = null } = {}) {
  const meta = variableMeta(key);
  if (value === null || value === undefined) return [el("span", "is-missing", I18n.t("no data"))];
  if (state.mixes[key]) return [classChip(key, value), " ", el("strong", null, driverText(value, driver))];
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

/** The last day of the chosen range, or null for a single day. */
function rangeEnd() {
  return state.date && state.dateTo && state.dateTo > state.date ? state.dateTo : null;
}

/** "mean" / "maximum" of the frame on screen, named for one day or for a range. */
function statName(stat = state.stat, ranged = Boolean(rangeEnd())) {
  if (ranged) return stat === "max" ? I18n.t("Period maximum") : I18n.t("Period mean");
  return stat === "max" ? I18n.t("Daily maximum") : I18n.t("Daily mean");
}

async function fetchFrame(key) {
  if (state.frames.has(key)) return state.frames.get(key);
  const [kind, variable, when, stat, to] = key.split("|");
  if (state.mixes[variable]) {
    // One frame per variable, kept on their own; a variable without one is left out and said to be.
    const parts = await Promise.all(variable.split(KEY_SEPARATOR).map(async (part) => ({
      key: part, scale: scaleOf(part),
      frame: await fetchFrame(key.replace(variable, part)).catch((err) => {
        if (err.status === 404) return null;
        throw err;
      }),
    })));
    return mixFrames(parts);
  }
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
    fetchFrame(`h|${state.variable}|${item.timestamp}`).catch(() => {});
  }
}

/**
 * What to open the map on: all the allergens together while there is pollen
 * in the cities; out of pollen season, the allergen or particle that is most
 * pronounced there right now, relative to its published scale.
 * @returns {string[]} the variables' keys
 */
function openingVariables(cityPayload) {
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
  if (pollen.key && pollen.score >= 0.1) return allergenKeys();
  return [best(levelled).key || state.def.variables[0].key];
}

/**
 * The definition's texts in the page's language. The backend writes them in
 * English and they are only read by people: keys, groups and level names
 * stay as sent. Each variable also gets `short`, the name on its chip.
 */
function translateDefinition(def) {
  if (def.note) def.note = I18n.t(def.note);
  def.sources = (def.sources || []).map((source) => I18n.t(source));
  def.variables.forEach((variable) => {
    variable.short = SHORT_LABELS[variable.key] || I18n.t(variable.label.replace(/ pollen.*$/i, ""));
    variable.label = I18n.t(variable.label);
    variable.unit = I18n.t(variable.unit);
    if (variable.scale?.source) variable.scale.source = I18n.t(variable.scale.source);
  });
  (def.categories || []).forEach((category) => {
    category.label = I18n.t(category.label);
    if (category.description) category.description = I18n.t(category.description);
  });
  if (def.regions?.attribution) def.regions.attribution = I18n.t(def.regions.attribution);
  if (def.regions?.note) def.regions.note = I18n.t(def.regions.note);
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
const allergenKeys = () => state.def.variables.filter((v) => v.group === "pollen").map((v) => v.key);
/** Whether every pollen is chosen (whatever else is chosen with them). */
const allAllergensChosen = () => allergenKeys().length > 1 && allergenKeys().every((key) => state.variables.includes(key));

/**
 * Choose the variables of the map: `state.variables`, and `state.variable`
 * as the one key everything is stored under. Several variables get a scale
 * of their own (the published levels) and a name made of theirs.
 */
function setVariables(keys) {
  state.variables = state.def.variables.map((v) => v.key).filter((key) => keys.includes(key));
  state.variable = state.variables.join(KEY_SEPARATOR);
  if (!isMix() || state.mixes[state.variable]) return;
  const chosen = state.variables.map((key) => variableMeta(key));
  const all = allAllergensChosen();
  const names = all ? [I18n.t("All allergens"), ...chosen.filter((v) => v.group !== "pollen").map(shortLabel)] : chosen.map(shortLabel);
  const rest = names.length - NAMES_SHOWN;
  const label = names.slice(0, NAMES_SHOWN).join(", ") + (rest > 0 ? ` +${rest}` : "");
  state.mixes[state.variable] = { key: state.variable, label, short: label, names: names.join(", "), unit: "", group: "mix" };
  const scale = Scales.build({ edges: LEVEL_EDGES, levels: LEVEL_NAMES });
  scale.ranges.fill("");            // each variable has its own thresholds
  state.scales[state.variable] = scale;
}

/** A chip of "What" was pressed: add the variable, take it away, or start over with it. */
function chooseVariable(key) {
  const pollen = allergenKeys();
  if (state.opening) {
    state.opening = false;
    if (key !== ALL_ALLERGENS || !allAllergensChosen()) state.variables = [];
  }
  const others = state.variables.filter((k) => !pollen.includes(k) && scaleOf(k).kind === "levels");
  let next;
  if (key === ALL_ALLERGENS) next = allAllergensChosen() ? others : [...pollen, ...others];
  else if (scaleOf(key).kind !== "levels" || (state.variables.length && scaleOf(state.variables[0]).kind !== "levels")) {
    next = [key];                   // the weather has no levels to compare: it is shown alone
  } else if (pollen.includes(key) && allAllergensChosen()) next = [key, ...others];
  else next = state.variables.includes(key) ? state.variables.filter((k) => k !== key) : [...state.variables, key];
  if (!next.length) return;         // the map always shows something
  setVariables(next);
  stopPlaying();
  // The squares of the previous variable come off at once (they were
  // coloured on its scale); the new variable's arrive with its frame.
  renderStations();
  renderStationsControl();
  renderBar();
  settle();
}

/** The groups of "What": the allergens with "All" first, the particles, the weather. */
function variableChoices() {
  const all = allAllergensChosen();
  return state.categories.filter((category) => category.variables.length).map((category) => {
    const chips = category.variables.map((key) => {
      const meta = variableMeta(key);
      const pollen = meta.group === "pollen";
      return {
        key, label: shortLabel(meta), empty: !hasFrames(key),
        pressed: state.variables.includes(key) && !(pollen && all),
        title: `${meta.label} (${meta.unit})` + (state.profile[meta.allergen] ? I18n.t(" · in your allergy profile") : "")
          + (hasFrames(key) ? "" : I18n.t(" · no frames stored yet")),
      };
    });
    const levels = category.variables.every((key) => scaleOf(key).kind === "levels");
    if (category.variables.includes(allergenKeys()[0]) && chips.length > 1) {
      chips.unshift({ key: ALL_ALLERGENS, label: I18n.t("All allergens"), empty: false, pressed: all,
        title: I18n.t("Every allergen together: each place shows the highest level any of them has there") });
    }
    return { title: category.label, chips, note: levels ? "" : I18n.t("Shown one at a time: the weather has no allergy levels to compare.") };
  });
}

function placeText() {
  const place = places().find((item) => item.key === state.place);
  return place ? place.name : I18n.t("All of Greece");
}

/** Bring the bar over the map up to date, with the map that is on screen. */
function renderBar() {
  if (!bar) return;
  bar.setPlaces(places());
  const common = { where: placeText(), place: state.place, choices: variableChoices() };
  if (state.source === "crowd") {
    const { min, max } = crowd.dayLimits();
    const ranged = crowd.period === "range";
    bar.update({
      ...common, what: crowd.measureName(), when: ranged ? shortSpan(crowd.from, crowd.to) : sentenceStart(crowd.periodText()),
      days: { from: ranged ? crowd.from : null, to: ranged ? crowd.to : null, min, max, signature: "crowd", has: (day) => day >= min && day <= max },
    });
    return;
  }
  const stored = storedDays();
  bar.update({
    ...common, what: isMix() ? variableMeta().label : shortLabel(variableMeta()),
    when: state.date ? shortSpan(state.date, rangeEnd()) : I18n.t("No days stored"),
    days: { from: state.date, to: rangeEnd(), min: stored[0] || null, max: stored[stored.length - 1] || null,
      signature: `${state.variable}|${stored.length}`, has: (day) => stored.includes(day) },
  });
}
const sentenceStart = (text) => text.charAt(0).toUpperCase() + text.slice(1);

/** How the values are read: the variable, its unit and whose levels they are. */
function renderReadingNote() {
  const meta = variableMeta();
  const note = $("categoryNote");
  if (isMix()) {
    note.textContent = I18n.t("{names}: each place shows the highest level any of them has there. Concentrations are not added up, because each has its own thresholds: choose one alone to see them.",
      { names: meta.names });
    return;
  }
  note.textContent = scaleOf().kind === "levels"
    ? I18n.t("{label}, in {unit}. Levels: {source}.", { label: meta.label, unit: meta.unit, source: meta.scale.source })
    : I18n.t("{label}, in {unit}. {source}", { label: meta.label, unit: meta.unit, source: meta.scale.source });
}

// ── The dock under the map: the chosen days, and how they are read ─────────
function renderDock() {
  const stored = storedDays();
  const last = rangeEnd() || state.date;
  const ranged = Boolean(rangeEnd());
  const days = ranged ? daysBetween(state.date, last) + 1 : 1;
  $("dockDays").textContent = state.date ? shortSpan(state.date, rangeEnd()) : I18n.t("No days stored");
  $("dayPrev").disabled = !state.date || state.date <= stored[0];
  $("dayNext").disabled = !state.date || last >= stored[stored.length - 1];
  $("dayPrev").setAttribute("aria-label", ranged ? I18n.t("Previous {days} days", { days }) : I18n.t("Previous day"));
  $("dayNext").setAttribute("aria-label", ranged ? I18n.t("Next {days} days", { days }) : I18n.t("Next day"));

  const detail = $("detailControl");
  setPressed(detail, "detail", state.mode === "hourly" ? "hours" : state.stat);
  const daily = ranged || dailyStored(state.date);
  detail.querySelectorAll("button[data-detail]").forEach((button) => {
    const hours = button.dataset.detail === "hours";
    button.disabled = hours ? ranged || !hourlyItems().length : !daily;
    button.title = !hours ? statName(button.dataset.detail)
      : ranged ? I18n.t("Hours are shown for one day: choose a single day")
        : button.disabled ? I18n.t("No hours are stored for this day, only its mean and maximum") : I18n.t("Hour by hour");
  });
  renderSlider();
}

function renderSlider() {
  const items = hourlyItems();
  const slider = $("hourSlider");
  $("hourlyControls").hidden = state.mode !== "hourly";
  slider.max = String(Math.max(0, items.length - 1));
  slider.value = String(state.hourIndex);
  slider.disabled = items.length < 2;
  $("playBtn").disabled = items.length < 2;
  $("nowBtn").disabled = !storedDays().includes(athensDay(Date.now()));
  const item = currentHour();
  const readout = $("timeReadout");
  readout.textContent = item ? formatClock(item.timestamp) : "—";
  if (item) slider.setAttribute("aria-valuetext", formatTime(item.timestamp));
  if (item?.is_forecast) readout.append(" ", badge(I18n.t("forecast"), "neutral"));
}

const dailyStored = (day) => dailyItems().some((item) => item.date === day);

/** The days the map can show, oldest first: those with hours and those with a daily frame. */
function storedDays() {
  const hourly = state.times.hourly[state.variable] || [];
  const daily = dailyItems();
  const cache = storedDays.cache;
  if (cache.hourly !== hourly || cache.daily !== daily) {
    storedDays.cache = { hourly, daily, days: [...new Set([...hourly.map((item) => item.day), ...daily.map((item) => item.date)])].sort() };
  }
  return storedDays.cache.days;
}
storedDays.cache = {};

/** Move the day, or the whole range keeping its length, inside the stored days. */
function shiftDays(direction) {
  const stored = storedDays();
  if (!stored.length || !state.date) return;
  const last = rangeEnd();
  if (last) {
    const length = daysBetween(state.date, last) + 1;
    const room = direction > 0 ? daysBetween(last, stored[stored.length - 1]) : daysBetween(stored[0], state.date);
    const step = direction * Math.min(length, Math.max(0, room));
    if (step) showDays(shiftDay(state.date, step), shiftDay(last, step));
    return;
  }
  const next = direction > 0 ? stored.find((day) => day > state.date) : stored.filter((day) => day < state.date).pop();
  if (next) showDays(next);
}

/** Show the days chosen by the visitor: one, or a range not longer than the backend serves. */
function showDays(from, to = null) {
  stopPlaying();
  state.date = from;
  state.dateTo = to && to > from ? to : null;
  if (state.dateTo && daysBetween(from, to) + 1 > MAX_RANGE_DAYS) state.dateTo = shiftDay(from, MAX_RANGE_DAYS - 1);
  state.daysPicked = true;
  settle();
}

function renderHeader() {
  const meta = variableMeta();
  $("panelTitle").textContent = meta.label;
  const frame = state.frame;
  const target = $("dataAsOf");
  target.textContent = "";
  if (!frame) {
    target.textContent = state.mode === "hourly" ? I18n.t("No estimates are stored for this hour.")
      : rangeEnd() ? I18n.t("No estimates are stored for these days.") : I18n.t("No estimates are stored for this day.");
    return;
  }
  if (state.mode === "hourly") {
    const time = formatTime(frame.timestamp);
    target.append(frame.is_forecast
      ? I18n.t("Forecast for {time} (Athens time)", { time })
      : I18n.t("Estimates for {time} (Athens time)", { time }));
  } else {
    target.append(frame.to
      ? `${statName(frame.stat, true)}, ${formatSpan(frame.date, frame.to)}`
      : I18n.t("{stat} for {day}", { stat: statName(frame.stat, false), day: formatDay(frame.date) }));
    if (frame.is_forecast) target.append(" ", badge(frame.to ? I18n.t("includes forecast") : I18n.t("forecast"), "neutral"));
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
      button.title = I18n.t("A value per prefecture needs the updated backend: rebuild the backend container.");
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
  $("legendUnit").textContent = isMix() ? I18n.t("highest level of those chosen") : meta.unit;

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
  head.append(el("span"), el("span", null, scale.names ? I18n.t("Level") : I18n.t("Class")),
    el("span", null, scale.names && !isMix() ? I18n.t("Range") : ""), el("span", null, byRegion ? I18n.t("Pref.") : I18n.t("Land")));
  list.appendChild(head);

  for (let index = scale.count - 1; index >= 0; index -= 1) {
    const row = el("li", "legend-row");
    const swatch = el("span", "legend-swatch");
    swatch.style.background = scale.colours[index];
    const count = el("span", "legend-count", share(index));
    if (total) {
      count.title = byRegion
        ? I18n.t("{n} of {total} prefectures", { n: counts.regions[index], total })
        : I18n.t("{n} of {total} land cells", { n: counts.cells[index], total });
    }
    row.append(swatch, el("span", "legend-name", scale.labels[index]),
      el("span", "legend-range", scale.names ? scale.ranges[index] : ""), count);
    list.appendChild(row);
  }
  list.setAttribute("aria-label", isMix() ? I18n.t("Levels of {names}, highest first", { names: meta.names }) : byRegion
    ? I18n.t("Colour classes of {label} in {unit}, highest first, with the number of prefectures in each",
      { label: meta.label, unit: meta.unit })
    : I18n.t("Colour classes of {label} in {unit}, highest first, with the share of the land in each",
      { label: meta.label, unit: meta.unit }));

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
      ? I18n.t(" Land without a value is left uncoloured.") : "");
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
  const items = state.times.hourly[state.variable] || [];
  const newest = items[items.length - 1];
  if (!newest || Date.now() - new Date(newest.timestamp).getTime() < STALE_AFTER_MS) return "";
  return I18n.t("Not up to date: nothing is stored for the present hour. The newest {label} " +
    "estimate is for {time}; the collector's next pass brings the map up to date.",
    { label: midSentence(variableMeta().label), time: formatTime(newest.timestamp) });
}

function renderStatus() {
  const status = $("mapStatus");
  const meta = variableMeta();
  const scale = scaleOf();
  const notes = [];
  if (meta && !state.frame) {
    const label = midSentence(meta.label);
    notes.push(hasFrames(state.variable)
      ? I18n.t("Nothing to colour: no frame is stored for this time. Move the slider or pick another day.")
      : meta.group === "weather"
        ? I18n.t("No {label} frames have been collected yet. The collector's weather pass (once a day) fills them.", { label })
        : I18n.t("No {label} frames have been collected yet. The collector's grid pass fills them.", { label }));
  } else if (meta) {
    const stale = staleNotice();
    if (stale) notes.push(stale);
    if (state.frame.absent?.length) {
      notes.push(I18n.t("Nothing is stored for {names} at this time; the map is of the others.",
        { names: state.frame.absent.map((key) => shortLabel(variableMeta(key))).join(", ") }));
    }
    const days = state.mode === "daily" ? state.frame.days : null;
    if (state.mode === "daily" && rangeEnd() && !state.frame.to) {
      // A backend from before ranges of days ignores `to`.
      notes.push(I18n.t("This backend does not serve a range of days yet, so the map shows the first day only. " +
        "It is an image that has to be rebuilt after an update: docker compose up -d --build backend."));
    }
    if (days && days.missing) {
      const figures = {
        missing: wholeFormat.format(days.missing), asked: wholeFormat.format(days.asked),
        label: midSentence(meta.label), stored: wholeFormat.format(days.stored),
      };
      notes.push(days.missing === 1
        ? I18n.t("{missing} of the {asked} days has no stored {label} frame; the map is of the other {stored}.", figures)
        : I18n.t("{missing} of the {asked} days have no stored {label} frame; the map is of the other {stored}.", figures));
    }
    const values = state.frame.values.filter((v) => v !== null);
    const share = state.frame.values.length ? values.length / state.frame.values.length : 0;
    if (!values.length) {
      notes.push(I18n.t("No {label} estimates in this frame.", { label: midSentence(meta.label) }));
    } else if (share < INCOMPLETE_BELOW) {
      // The last hours of a forecast, or a pass that lost part of its requests.
      notes.push(I18n.t("This frame is incomplete: {share} of the grid cells have an estimate in it.", { share: percentFormat.format(share) }));
    } else if (isMix()) {
      if (Math.max(...values) < scale.edges[0]) notes.push(I18n.t("None of the chosen reaches the \"low\" level anywhere at this time."));
    } else if (scale.kind === "levels" && values.every((v) => v === 0)) {
      notes.push(I18n.t("The model estimates 0 {unit} of {label} everywhere at this time, so the whole country is in the \"none\" class.", { unit: meta.unit, label: midSentence(meta.label) }));
    } else if (scale.kind === "levels" && Math.max(...values) < scale.edges[0]) {
      notes.push(I18n.t("{label} is below the \"low\" threshold everywhere at this time.", { label: meta.label }));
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
    const names = regionNames(properties);
    const title = el("span", "hover-title", names.name);
    if (names.other) title.append(" ", el("span", "hover-native", names.other));
    const line = el("span", "hover-value");
    line.append(...valueNodes(state.variable, value, { driver: state.frame.region_drivers?.[region] }));
    const nodes = [el("span", "hover-label", I18n.t("Prefecture")), title, line];
    if (peak !== null && peak !== undefined && value !== null) {
      nodes.push(el("span", "hover-note", I18n.t("mean of its cells · highest cell {value} {unit}", { value: formatValue(peak), unit: meta.unit })));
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
  line.append(...valueNodes(state.variable, cell.value, { driver: state.frame.drivers?.[cell.index] }));
  const nodes = [
    el("span", "hover-label", I18n.t("Grid cell · centre {centre}", { centre: formatCoord(cell.centre.lat, cell.centre.lng) })),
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

/** Which of several variables sets the level of a city's cell. */
function cityDriver(city) {
  const cell = layers?.cellAt(city.lat, city.lon);
  return cell ? state.frame?.drivers?.[cell.index] : null;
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
          line.append(...valueNodes(state.variable, cityValue(entry.city), { driver: cityDriver(entry.city) }));
          return [el("span", "hover-label", I18n.t("Collected city")), el("span", "hover-title", cityName(entry.city.city)), line];
        },
      });
      cityMarkers[city.city] = entry;
    }
    entry.city = city;
    const label = `${cityName(city.city)}: ${value === null ? I18n.t("no data") : `${formatValue(value)} ${meta.unit}`}`;
    entry.element.setAttribute("aria-label", I18n.t("{label}. Show details.", { label }));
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
    valueCell.textContent = I18n.t("no data");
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
    regionsButton.title = I18n.t("A value per prefecture needs the updated backend: rebuild the backend container.");
  }
  setPressed($("rankingControl"), "ranking", state.ranking);

  let rows;
  if (state.ranking === "regions") {
    rows = layers.regions.map((region, index) => ({
      name: regionNames(region.properties).name,
      native: regionNames(region.properties).other,
      value: layers.regionValue(index),
      selected: state.selection?.kind === "region" && state.selection.index === index,
      onOpen: () => openRegion(index, { fly: true }),
    }));
  } else {
    const selected = state.selection?.kind === "cell" ? state.selection.city?.city : null;
    rows = (state.cityPayload?.cities || []).map((city) => ({
      name: cityName(city.city),
      value: cityValue(city),
      selected: selected === city.city,
      onOpen: () => openCell({ lng: city.lon, lat: city.lat }, { city, fly: true }),
    }));
  }
  rows.sort(byValueThenName);

  const meta = variableMeta();
  $("rankingTitle").textContent = meta?.key === "temperature_2m" ? I18n.t("Warmest first")
    : meta?.key === "relative_humidity_2m" ? I18n.t("Most humid first") : I18n.t("Highest first");
  if (!rows.length) {
    list.appendChild(el("li", "ranking-empty", I18n.t("Nothing to rank yet.")));
    more.hidden = true;
    return;
  }
  // A selected row is always in the list, even beyond the first ten.
  const selectedAt = rows.findIndex((row) => row.selected);
  const expanded = state.rankingExpanded || selectedAt >= RANKING_TOP;
  (expanded ? rows : rows.slice(0, RANKING_TOP)).forEach((row) => list.appendChild(rankingRow(row)));
  more.hidden = rows.length <= RANKING_TOP;
  more.textContent = expanded ? I18n.t("Show the first {n}", { n: RANKING_TOP }) : I18n.t("Show all {n}", { n: rows.length });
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
    note.textContent = I18n.t("Stations report hourly means: choose one day and \"Hours\" to see them.");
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
    note.textContent = I18n.t("Hourly means measured by reference monitors, as squares beside the model field.");
  } else if (s.error) {
    note.textContent = s.error;
    note.classList.add("is-error");
  } else if (s.loading && (!s.items.length || s.variable !== state.variable)) {
    note.textContent = I18n.t("Loading stations…");
  } else {
    const shown = s.items.filter(hasValue).length;
    note.textContent = shown
      ? I18n.tn("{n} station with a value within {hours} h of this hour; the model's value for each station's cell is in its popup.",
        "{n} stations with a value within {hours} h of this hour; the model's value for each station's cell is in its popup.",
        shown, { hours: stationWindow() })
      : I18n.t("No station value within {hours} h of this hour (stations report past hours only, not the forecast).", { hours: stationWindow() });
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
      s.error = I18n.t("No station measurements have been collected yet; the collector's hourly pass fills them.");
    } else {
      s.error = I18n.t("Could not load the stations: {message}", { message: err.message });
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
  const text = I18n.t("Station {name}, measured {value} {units}",
    { name: station.name, value: formatMeasured(station.value), units });
  return level ? `${text}, ${midSentence(Scales.levelTitle(level))}` : text;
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
          return [el("span", "hover-label", I18n.t("Measuring station · measured")),
            el("span", "hover-title", current.name), line];
        },
      });
      stationMarkers[station.id] = entry;
    }
    entry.station = station;
    const level = levelIndex(station.level) !== null ? station.level : levelOf(station.value);
    const element = entry.element;
    element.style.setProperty("--station-fill", scale.colourOf(station.value) || "#ffffff");
    element.setAttribute("aria-label", I18n.t("{label}. Show details.", { label: stationLabel(station) }));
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
  if (!measured) return I18n.t("no measured hours in the last {hours} h.", { hours: STATIONS_SERIES_HOURS });
  if (!pairs.length) return I18n.t("{n} measured hours, none with a stored model frame to compare with.", { n: measured });
  const mean = (key) => pairs.reduce((sum, row) => sum + row[key], 0) / pairs.length;
  const gap = mean("obs") - mean("model");
  const verdict = Math.abs(gap) < 0.05 ? I18n.t("the same on average")
    : gap > 0
      ? I18n.t("the model lower by {gap} {units} on average", { gap: formatMeasured(Math.abs(gap)), units })
      : I18n.t("the model higher by {gap} {units} on average", { gap: formatMeasured(Math.abs(gap)), units });
  return I18n.t("{n} hours with both values: measured {measured} {units} on average against {model} from the model, {verdict}.", { n: pairs.length, measured: formatMeasured(mean("obs")), units, model: formatMeasured(mean("model")), verdict });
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
    cell.textContent = I18n.t("no data");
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
      if (state.variables.includes(variable.key)) row.classList.add("is-selected");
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

/** The frame on screen of one of the chosen variables. */
const frameOf = (key) => (isMix() ? state.frame?.parts[key] : state.frame);

function renderRegionDetails(selection) {
  const properties = layers.regionProperties(selection.index);
  const item = state.def.regions?.items?.[selection.index] || {};
  const names = regionNames(properties);
  const sameAsRegion = properties.region === properties.name;
  setDetailsTitle(I18n.t("Prefecture"), names.name,
    [names.other, sameAsRegion ? "" : I18n.t("{region} region", { region: names.region })].filter(Boolean).join(" · "));
  const tbody = $("detailsRows");
  tbody.textContent = "";
  const add = detailsContext();
  const actions = $("detailsActions");
  actions.textContent = "";
  detailsHead(I18n.t("Factor"), I18n.t("Mean"), I18n.t("Highest cell"), I18n.t("Level"));

  const frame = state.frame;
  // Several variables with one unit name it once, over them.
  const units = new Set(state.variables.map((key) => variableMeta(key).unit));
  const unit = isMix() && units.size === 1 ? variableMeta(state.variables[0]).unit : null;
  const frameRow = (key) => {
    const row = el("tr", "is-selected");
    const values = frameOf(key)?.region_values;
    const value = values?.mean?.[selection.index] ?? null;
    row.append(factorHeader(variableMeta(key), !unit), numberCell(key, value),
      numberCell(key, values?.max?.[selection.index] ?? null), chipCell(key, value));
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
      const time = first ? formatTime(first.timestamp) : formatTime(currentHour()?.timestamp);
      $("detailsTime").textContent = forecast
        ? I18n.t("Forecast for {time} (Athens time), over the prefecture's land.", { time })
        : I18n.t("Model estimates for {time} (Athens time), over the prefecture's land.", { time });
    } else {
      $("detailsTime").textContent = payload.to
        ? I18n.t("Means of the days {days}, over the prefecture's land; \"highest cell\" is the cell with the highest mean of the period.", { days: formatSpan(payload.date, payload.to) })
        : I18n.t("Daily means for {day}, over the prefecture's land; \"highest cell\" is the cell with the highest daily mean.", { day: formatDay(payload.date) });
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
      $("detailsTime").textContent = I18n.t("No frame is stored for this time.");
    } else if (state.mode === "daily" && state.stat === "max") {
      $("detailsTime").textContent = frame.to
        ? I18n.t("Period maximum, {days}: each cell's highest hour of these days, averaged over the prefecture's land. Choose \"Mean\", or one day and \"Hours\", for every factor.", { days: formatSpan(frame.date, frame.to) })
        : I18n.t("Daily maximum for {day}: each cell's highest hour of the day, averaged over the prefecture's land. Choose \"Mean\" or \"Hours\" for every factor.", { day: formatDay(frame.date) });
    } else if (selection.error) {
      $("detailsTime").textContent = I18n.t("Could not load the other factors: {error}", { error: selection.error });
    } else {
      $("detailsTime").textContent = I18n.t("Loading the other factors…");
    }
    if (frame && unit) {
      const heading = groupRow("", 4);
      heading.firstChild.append(el("small", "group-unit", unit));
      tbody.appendChild(heading);
    }
    if (frame) state.variables.forEach((key) => tbody.appendChild(frameRow(key)));
  }

  if (!sameAsRegion) add(I18n.t("Region"), `${names.region}${names.regionOther ? ` (${names.regionOther})` : ""}`);
  if (item.area_km2) add(I18n.t("Area"), `${wholeFormat.format(item.area_km2)} km²`);
  if (item.cells) add(I18n.t("Grid cells"), I18n.t("{n} cells of 0.1° (about 11 × 9 km) cover its land", { n: item.cells }));
  add(I18n.t("How it is computed"), I18n.t("the mean is the average of those cells, each counted by the share of it that lies on the prefecture's land; a model estimate, not a measurement"));
  if (map) actions.appendChild(actionButton(I18n.t("Zoom to the prefecture"), () => fitRegion(selection.index)));
  if (map && state.view === "regions" && layers.availableViews().includes("cells")) {
    actions.appendChild(actionButton(I18n.t("See its grid cells"), () => { setView("cells"); fitRegion(selection.index); }));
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
  const regionName = (regionIndex !== null ? regionNames(layers.regionProperties(regionIndex)).name : "")
    || selection.payload?.region?.name || "";
  const centre = cell ? formatCoord(cell.centre.lat, cell.centre.lng) : "";

  setDetailsTitle(
    selection.city ? I18n.t("Collected city")
      : !cell ? I18n.t("Point")
        : cell.land ? I18n.t("Grid cell · centre {centre}", { centre })
          : I18n.t("Coastal sea cell · centre {centre}", { centre }),
    selection.city ? cityName(selection.city.city) : formatCoord(lat, lng),
    regionName ? I18n.t("{name} prefecture", { name: regionName }) : "");

  const tbody = $("detailsRows");
  tbody.textContent = "";
  const add = detailsContext();
  const actions = $("detailsActions");
  actions.textContent = "";
  detailsHead(I18n.t("Factor"), I18n.t("Value"), I18n.t("Level"));

  if (!cell) {
    detailsHead();
    $("detailsTime").textContent = I18n.t("This point is outside the grid (open sea or outside Greece): no estimates.");
    $("pointDetails").hidden = false;
    return;
  }

  const row = (variable, reading, withUnit = true) => {
    const tr = el("tr");
    tr.append(factorHeader(variable, withUnit), numberCell(variable.key, reading?.value ?? null),
      chipCell(variable.key, reading?.value ?? null, reading?.level));
    return tr;
  };

  // What the frame on screen says of the chosen variables, without asking for more.
  const chosenRows = () => state.variables.forEach((key) => {
    const tr = row(variableMeta(key), { value: frameOf(key)?.values[cell.index] ?? null });
    tr.classList.add("is-selected");
    tbody.appendChild(tr);
  });

  if (state.mode === "hourly") {
    const payload = selection.payload;
    if (!payload) {
      $("detailsTime").textContent = selection.error ? I18n.t("Could not load the readings: {error}", { error: selection.error }) : I18n.t("Loading…");
      if (state.frame) chosenRows();
    } else {
      const stamps = Object.values(payload.readings).map((r) => r.timestamp).filter(Boolean);
      const when = stamps[0] ? formatTime(stamps[0]) : (currentHour() ? formatTime(currentHour().timestamp) : "");
      const forecast = Object.values(payload.readings).some((r) => r.is_forecast);
      $("detailsTime").textContent = forecast
        ? I18n.t("Forecast for {time} (Athens time), for the grid cell containing this point.", { time: when })
        : I18n.t("Model estimates for {time} (Athens time), for the grid cell containing this point.", { time: when });
      eachVariableByCategory(tbody, 3, (variable, withUnit) => row(variable, payload.readings[variable.key], withUnit));
      if (payload.nearest_city && !selection.city) {
        add(I18n.t("Nearest collected city"), I18n.t("{name}, {km} km", { name: cityName(payload.nearest_city.name), km: formatValue(payload.nearest_city.distance_km, null) }));
      }
      const station = payload.nearest_station;
      if (station && station.values) {
        const figures = ["pm10", "pm2_5"].filter((key) => station.values[key] !== null && station.values[key] !== undefined)
          .map((key) => `${SHORT_LABELS[key]} ${formatMeasured(station.values[key])}`);
        if (figures.length) {
          add(I18n.t("Nearest station"), I18n.t("{name}, {km} km: measured {figures} µg/m³ at {time}", { name: station.name, km: formatValue(station.distance_km, null), figures: figures.join(", "), time: formatClock(station.observed_at, stamps[0]) }));
        }
      }
    }
  } else {
    const frame = state.frame;
    $("detailsTime").textContent = frame
      ? (frame.to
        ? I18n.t('{stat} of {days}, for the grid cell containing this point. Choose one day and "Hours" for every factor.',
          { stat: statName(frame.stat, true), days: formatSpan(frame.date, frame.to) })
        : I18n.t('{stat} for {day}, for the grid cell containing this point. Choose one day and "Hours" for every factor.',
          { stat: statName(frame.stat, false), day: formatDay(frame.date) }))
      : I18n.t("No frame is stored for this day.");
    chosenRows();
  }

  // Google's pollen index for a collected city (daily, per plant).
  if (selection.city && meta?.group === "pollen") {
    const reading = selection.city.readings?.[meta.allergen];
    if (reading?.upi?.category) {
      add(I18n.t("Google pollen index"), `${meta.label}: `, badge(UPI_NAMES[reading.upi.category] || reading.upi.category, UPI_TONES[reading.upi.category]));
    } else if (selection.city.pollen_source) {
      add(I18n.t("Google pollen index"), selection.city.pollen_source === "google" ? I18n.t("no index for this plant") : I18n.t("not available"));
    }
  }
  if (!cell.land) {
    add(I18n.t("Coastal cell"), I18n.t("the centre of this cell lies at sea; it is sampled so that coasts and small islands are covered, and the map colours only the land inside it"));
  }
  add(I18n.t("Resolution"), I18n.t("one value per 0.1° cell (about 11 × 9 km), a model estimate, not a measurement"));
  if (regionIndex !== null && layers.regionView) {
    actions.appendChild(actionButton(regionName ? I18n.t("Show {name} as a whole", { name: regionName }) : I18n.t("Show the prefecture as a whole"), () => openRegion(regionIndex, { fly: true })));
  }
  $("pointDetails").hidden = false;
}

function stationRow(label, value, units, key, chipValue, note) {
  const row = el("tr");
  const th = el("th", null, label);
  th.scope = "row";
  const cell = el("td", "num");
  if (value === null || value === undefined) { cell.textContent = I18n.t("no data"); cell.classList.add("muted"); }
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
  setDetailsTitle(I18n.t("Measuring station"), station.name);
  const tbody = $("detailsRows");
  tbody.textContent = "";
  const add = detailsContext();
  $("detailsActions").textContent = "";
  detailsHead();

  const hour = currentHour();
  if (!hasValue(station)) {
    const figures = { label: midSentence(meta.label), hours: stationWindow() };
    $("detailsTime").textContent = hour
      ? I18n.t("No {label} value within {hours} h of {time} (Athens time): stations report past hours only, and a station can have gaps.",
        { ...figures, time: formatTime(hour.timestamp) })
      : I18n.t("No {label} value within {hours} h of this hour (Athens time): stations report past hours only, and a station can have gaps.", figures);
  } else {
    $("detailsTime").textContent = I18n.t("{label}: the hourly mean measured at {time} (Athens time), beside the model's estimate for the grid cell the station stands in.", { label: meta.label, time: formatTime(station.observed_at) });
    // No unit here: the row is set in capitals and "µ" has no capital form.
    tbody.appendChild(groupRow(meta.label, 3));
    tbody.appendChild(stationRow(I18n.t("Measured"), formatMeasured(station.value), units, meta.key, station.value));
    const model = station.model;
    if (model && model.value !== null && model.value !== undefined) {
      tbody.appendChild(stationRow(I18n.t("Model (cell)"), formatMeasured(model.value), units, meta.key, model.value));
      tbody.appendChild(stationRow(I18n.t("Difference"), formatSigned(station.value - model.value), units, meta.key, null, I18n.t("measured − model")));
    } else {
      tbody.appendChild(stationRow(I18n.t("Model (cell)"), null, units, meta.key, null, I18n.t("no frame for this hour")));
    }
  }

  add(I18n.t("Network"), station.network || "—");
  if (hasValue(station)) add(I18n.t("Observed"), I18n.t("{time} (Athens time), the hour's mean", { time: formatTime(station.observed_at) }));
  add(I18n.t("Station"), I18n.t("{id}: a reference monitor; its value is a measurement, the hourly mean of that hour", { id: station.id }));
  if (station.model?.frame_at) add(I18n.t("Model"), I18n.t("the estimate for the 0.1° cell containing the station, frame of {time}", { time: formatTime(station.model.frame_at) }));
  add(I18n.t("Position"), formatCoord(station.lat, station.lon));
  if (selection.series) add(I18n.t("Last {hours} h", { hours: STATIONS_SERIES_HOURS }), seriesSentence(selection.series, units));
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
  if (state.mode === "hourly") {
    return `${formatTime(frame.timestamp)} · ${frame.is_forecast ? I18n.t("forecast") : I18n.t("estimate")}`;
  }
  if (frame.to) {
    const figures = { days: formatSpan(frame.date, frame.to), n: frame.days?.stored ?? "" };
    return frame.stat === "max" ? I18n.t("{days} · maximum of {n} days", figures) : I18n.t("{days} · mean of {n} days", figures);
  }
  const day = formatDay(frame.date);
  return frame.stat === "max" ? I18n.t("{day} · daily max", { day }) : I18n.t("{day} · daily mean", { day });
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
  } else if (state.mixes[key]) {
    line.append(classChip(key, value));
  } else {
    line.append(el("span", "popup-number", formatValue(value, key)), " ", el("span", "popup-unit", meta.unit));
  }
  box.appendChild(line);
}

/** Of several variables, the one that sets the level: "because of: Olive". */
function popupDriver(box, value, driver) {
  const name = driverText(value, driver);
  if (name) box.appendChild(el("p", "popup-driver", I18n.t("because of: {name}", { name })));
}

function popupMore(box, label) {
  const more = el("button", "popup-more", label);
  more.type = "button";
  more.addEventListener("click", async () => {
    await fold.open();                // the details are in the panel
    revealDetails();
  });
  box.appendChild(more);
}

function popupContent(selection) {
  const meta = variableMeta();
  if (selection.kind === "station") {
    const station = selection.station;
    const units = station.units || meta.unit;
    const box = popupShell(I18n.t("Measuring station"), station.name);
    box.classList.add("station-popup");
    if (station.network) box.appendChild(el("p", "popup-label", station.network));
    const frameAt = currentHour()?.timestamp || null;
    if (!hasValue(station)) {
      const line = el("p", "popup-value is-missing", I18n.t("No value within {hours} h of this hour", { hours: stationWindow() }));
      box.appendChild(line);
      box.appendChild(el("p", "popup-label", I18n.t("{label} · stations report past hours only", { label: meta.label })));
    } else {
      const line = el("p", "popup-value");
      line.append(el("span", "popup-number", formatMeasured(station.value)), " ", el("span", "popup-unit", units));
      box.appendChild(line);
      box.appendChild(el("p", "popup-label", I18n.t("{label} · hourly mean, measured", { label: meta.label })));
      const rows = el("dl", "popup-rows");
      const add = (term, text) => { rows.appendChild(el("dt", null, term)); rows.appendChild(el("dd", null, text)); };
      add(I18n.t("Measured"), I18n.t("{value} {units} at {time}",
        { value: formatMeasured(station.value), units, time: formatClock(station.observed_at, frameAt) }));
      const model = station.model;
      if (model && model.value !== null && model.value !== undefined) {
        add(I18n.t("Model (cell)"), `${formatMeasured(model.value)} ${units}`);
        add(I18n.t("Difference"), `${formatSigned(station.value - model.value)} ${units}`);
      } else {
        add(I18n.t("Model (cell)"), I18n.t("no frame for this hour"));
      }
      box.appendChild(rows);
      const chip = classChip(meta.key, station.value);
      if (chip) box.appendChild(chip);
    }
    popupMore(box, I18n.t("Station details"));
    return box;
  }

  if (selection.kind === "region") {
    const properties = layers.regionProperties(selection.index);
    const value = layers.regionValue(selection.index);
    const box = popupShell(I18n.t("Prefecture"), regionNames(properties).name);
    popupValue(box, meta.key, value, I18n.t("No data"));
    popupDriver(box, value, state.frame?.region_drivers?.[selection.index]);
    box.appendChild(el("p", "popup-label", I18n.t("{label} · mean of its cells · {caption}", { label: meta.label, caption: frameCaption() })));
    const chip = isMix() ? null : classChip(meta.key, value);
    if (chip) box.appendChild(chip);
    popupMore(box, I18n.t("All factors here"));
    return box;
  }

  const { lng, lat } = selection.lngLat;
  const cell = layers ? layers.cellAt(lat, lng) : null;
  const box = popupShell(
    selection.city ? I18n.t("Collected city") : (cell && !cell.land ? I18n.t("Coastal sea cell") : I18n.t("Grid cell")),
    selection.city ? cityName(selection.city.city) : formatCoord(lat, lng));
  popupValue(box, meta.key, cell ? cell.value : null, cell ? I18n.t("No data") : I18n.t("Outside the grid"));
  if (cell) popupDriver(box, cell.value, state.frame?.drivers?.[cell.index]);
  box.appendChild(el("p", "popup-label", `${meta.label} · ${frameCaption()}`));
  const chip = cell && !isMix() ? classChip(meta.key, cell.value) : null;
  if (chip) box.appendChild(chip);
  popupMore(box, I18n.t("All factors here"));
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
 * Room to leave around what the map (`width` pixels wide) is fitted to: for
 * the bar and the toolbar above, the time dock below, the controls on the right and, on a wide map, the legend in the bottom
 * left corner, so that the country opens beside the legend and not under it.
 * `controls`: whether the bar and the toolbar are on the map.
 */
function fitPadding(width = $("mapStage").clientWidth, controls = !fold.folded) {
  if (width < 560) return { top: 80, right: 24, bottom: 40, left: 24 };
  return { top: controls ? 124 : 40, right: 64, bottom: wideScreen.matches ? 148 : 48, left: Math.round(Math.min(280, Math.max(48, width * 0.24))) };
}

/**
 * Fit the country to the map's box, or to what will be left of it when its
 * first `left` pixels are covered. Not a move of the visitor's.
 */
function fitHome({ duration = 0, left = 0, controls } = {}) {
  const padding = fitPadding($("mapStage").clientWidth - left, controls);
  padding.left += left;
  map?.fitBounds(GREECE_BOUNDS, { padding, duration }, { refit: true });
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

// ── Where: the places of the bar ───────────────────────────────────────────
/** All of Greece, the prefectures and the collected cities, as the bar lists them. */
function places() {
  if (!places.list) {
    const byName = (a, b) => a.name.localeCompare(b.name, I18n.locale);
    const regions = (layers?.regions || []).map(({ properties }) => ({
      key: `region:${properties.code}`, name: regionNames(properties).name,
      other: I18n.pageLang() === "el" ? "" : properties.name_el || "", group: I18n.t("Prefectures"),
    })).sort(byName);
    const cities = (state.cityPayload?.cities || []).map(({ city }) => ({
      key: `city:${city}`, name: cityName(city), other: "", group: I18n.t("Cities"),
    })).sort(byName);
    const list = [{ key: "", name: I18n.t("All of Greece"), other: "", group: "" }, ...cities, ...regions];
    if (!cities.length) return list;      // the cities have not arrived yet: ask again later
    places.list = list;
  }
  return places.list;
}

/** Take the map to a place of the bar and open what is known there; "" is the whole country. */
function goToPlace(key) {
  const [kind, ...rest] = key.split(":");
  const name = rest.join(":");
  const index = kind === "region" ? layers.regions.findIndex((region) => region.properties.code === name) : -1;
  const city = kind === "city" ? (state.cityPayload?.cities || []).find((item) => item.city === name) : null;
  if (index < 0 && !city) {
    state.place = "";
    closeDetails();
    crowd.closeSelection();
    state.atHome = true;
    fitHome({ duration: reduceMotion ? 0 : 700 });
  } else if (state.source === "crowd") {
    // The reports have no details of a place as a whole: the map goes there.
    state.place = key;
    crowd.closeSelection();
    if (city) flyTo({ lng: city.lon, lat: city.lat }, CITY_ZOOM); else fitRegion(index);
  } else if (city) openCell({ lng: city.lon, lat: city.lat }, { city, fly: true });
  else openRegion(index, { fly: true });
  renderBar();
  syncUrl();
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
  state.place = `region:${properties.code}`;
  layers.select({ region: index });
  if (options.fly) fitRegion(index);
  updatePopup({ open: true });
  afterSelecting();
  renderBar();
  syncUrl();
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
  if (options.city) state.place = `city:${options.city.city}`;
  const cell = layers ? layers.cellAt(point.lat, point.lng) : null;
  layers?.select({ cell: cell ? cell.index : null });
  if (options.fly) flyTo(point, 8);
  updatePopup({ open: true });
  afterSelecting();
  renderBar();
  syncUrl();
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
  if (message) fold.open();          // it is said in the panel
}

function paintFrame() {
  if (!layers) return;
  const frame = state.frame;
  if (frame) layers.show(scaleOf(), frame.values, frame.region_values?.mean || null);
  else layers.clearFrame();
}

function renderAll() {
  renderBar();
  renderReadingNote();
  renderDock();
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
    setError(I18n.t("Could not load the map data: {message}", { message: err.message }));
    renderAll();
    scheduleStations();
  } finally {
    if (requestId === state.requestId) panel.classList.remove("is-refreshing");
  }
}

/**
 * The stored hours or days of a variable, oldest first; for several, every
 * time any of them has. None is an empty list, not an error.
 */
async function loadTimes(kind, variable) {
  if (state.times[kind][variable]) return state.times[kind][variable];
  let items;
  if (state.mixes[variable]) {
    const time = kind === "hourly" ? "timestamp" : "date";
    const lists = await Promise.all(variable.split(KEY_SEPARATOR).map((part) => loadTimes(kind, part)));
    items = [...new Map(lists.flat().map((item) => [item[time], item])).values()].sort((a, b) => (a[time] < b[time] ? -1 : 1));
  } else {
    items = await API.getGridTimes(variable, kind).then((body) => body.items || []).catch((err) => {
      if (err.status === 404 || err.status === 400) return [];
      throw err;
    });
    if (kind === "hourly") items.forEach((item) => { item.day = athensDay(item.timestamp); });
  }
  state.times[kind][variable] = items;
  return items;
}

/**
 * After the variables or the days changed: keep the days inside what is
 * stored, settle whether they are read by the hour or as a whole, and show.
 */
async function settle() {
  const variable = state.variable;
  try {
    await Promise.all([loadTimes("hourly", variable), loadTimes("daily", variable)]);
  } catch (err) {
    if (variable === state.variable) setError(I18n.t("Could not load the stored times: {message}", { message: err.message }));
    return;
  }
  if (variable !== state.variable) return;      // another choice was made meanwhile
  const stored = storedDays();
  const newest = stored[stored.length - 1];
  // A range only has to overlap the stored days; a single day has to be one of them.
  if (rangeEnd() && state.date <= newest && state.dateTo >= stored[0]) {
    if (state.date < stored[0]) state.date = stored[0];
    if (state.dateTo > newest) state.dateTo = newest;
  } else {
    state.dateTo = null;
    if (!stored.includes(state.date)) {
      // Today, else the last day that is not a forecast, else the last there is.
      const today = athensDay(Date.now());
      state.date = stored.includes(today) ? today : stored.filter((day) => day < today).pop() || newest || null;
    }
  }
  const items = rangeEnd() ? [] : hourlyItems();
  state.mode = items.length && (state.detail === "hours" || !dailyStored(state.date)) ? "hourly" : "daily";
  if (state.mode === "hourly") {
    // The same hour, else the same time of another day, else the present one.
    const time = formatClock(state.hour || Date.now()).slice(0, 2);
    let index = items.findIndex((item) => item.timestamp === state.hour);
    if (index < 0) index = items.findIndex((item) => formatClock(item.timestamp).startsWith(time));
    setHour(index >= 0 ? index : indexOfNow(items));
  } else loadStations();                        // the squares are of one hour: off
  await showFrame();
}

function setHour(index) {
  state.hourIndex = index;
  state.hour = currentHour()?.timestamp || state.hour;
}

// ── Controls ───────────────────────────────────────────────────────────────
function syncUrl() {
  const params = new URLSearchParams(window.location.search);
  // What the page opened on by itself is not written: a reload chooses again.
  if (state.opening) params.delete("v"); else params.set("v", state.variable);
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
  if (state.place) params.set("p", state.place); else params.delete("p");
  if (state.source === "crowd") params.set("src", "crowd"); else params.delete("src");
  crowd?.writeUrl(params);
  history.replaceState(null, "", `${window.location.pathname}?${params}`);
}

/**
 * Switch the map between its two sources: the environment (what models and
 * stations say is in the air) and the symptom reports (what participants
 * say they feel, js/crowdmap.js). Days chosen by the visitor on one map
 * are shown on the other too, so that the two can be compared.
 * @param {"env"|"crowd"} source
 * @param {{follow?: boolean}} [options] false when the address already says which days
 */
function setSource(source, { follow = true } = {}) {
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
  if (toCrowd && follow && state.daysPicked && state.date <= athensDay(Date.now())) crowd.setDays(state.date, rangeEnd() || state.date);
  crowd.setActive(toCrowd);
  if (!toCrowd && follow && crowd.period === "range") showDays(crowd.from, crowd.to);
  renderBar();
  document.title = toCrowd
    ? I18n.t("AllergyMap — Symptom reports across Greece")
    : I18n.t("AllergyMap — Environmental map of Greece");
  syncUrl();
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

$("detailControl").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-detail]");
  if (!button || button.getAttribute("aria-pressed") === "true") return;
  stopPlaying();
  const { detail } = button.dataset;
  state.detail = detail === "hours" ? "hours" : "day";
  if (detail !== "hours") state.stat = detail;
  settle();
});

let sliderTimer = null;
$("hourSlider").addEventListener("input", (event) => {
  setHour(Number(event.target.value));
  renderSlider();
  clearTimeout(sliderTimer);
  sliderTimer = setTimeout(showFrame, 120);
});

$("nowBtn").addEventListener("click", () => {
  stopPlaying();
  state.date = athensDay(Date.now());
  state.dateTo = null;
  state.daysPicked = false;
  state.detail = "hours";
  state.hour = null;
  settle();
});

function stopPlaying() {
  state.playing = false;
  clearInterval(state.timer);
  state.timer = null;
  const button = $("playBtn");
  button.textContent = "▶";
  button.setAttribute("aria-pressed", "false");
  button.setAttribute("aria-label", I18n.t("Play through the hours"));
}

function startPlaying() {
  const items = hourlyItems();
  if (items.length < 2) return;
  state.playing = true;
  const button = $("playBtn");
  button.textContent = "❚❚";
  button.setAttribute("aria-pressed", "true");
  button.setAttribute("aria-label", I18n.t("Pause"));
  if (state.hourIndex >= items.length - 1) setHour(0);
  state.timer = setInterval(async () => {
    if (state.hourIndex >= hourlyItems().length - 1) { stopPlaying(); return; }
    setHour(state.hourIndex + 1);
    renderSlider();
    await showFrame();
  }, PLAY_INTERVAL_MS);
}

$("playBtn").addEventListener("click", () => (state.playing ? stopPlaying() : startPlaying()));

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
  if (!navigator.geolocation) { setError(I18n.t("Your browser does not share your location.")); return; }
  button.disabled = true;
  navigator.geolocation.getCurrentPosition(
    (position) => {
      button.disabled = false;
      const lngLat = { lng: position.coords.longitude, lat: position.coords.latitude };
      if (layers && !layers.covers(lngLat.lat, lngLat.lng)) {
        setError(I18n.t("Your location is outside the grid (the map covers Greece)."));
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
    () => { button.disabled = false; setError(I18n.t("Location access was refused or failed.")); },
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
    button.title = I18n.t("Show my location");
    button.setAttribute("aria-label", I18n.t("Show my location"));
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

/** The reports' map changed what it shows. */
function crowdChanged() {
  if (crowd.active && crowd.period === "hours") state.daysPicked = false;   // "7 days": no days to follow
  renderBar();
  syncUrl();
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
    note.textContent = I18n.t("No background map: coastlines only");
    note.title = I18n.t("The background map's server could not be reached, so only coastlines and prefecture borders are drawn. The data are not affected.");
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
      locale: I18n.mapLocale(),   // the engine's own texts (zoom buttons, gestures) in the page's language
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
    map.on("resize", (event) => {
      if (event.refit || fold.moving) return;      // js/mapfold.js places the camera itself
      resizing = true;
      if (state.atHome) fitHome();
    });
    map.on("moveend", (event) => {
      if (event.refit || fold.moving) return;      // the refit above: the resize's own end follows it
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
      I18n.t("This browser could not draw the map (it needs WebGL 2). The lists and tables beside it still show every value.")));
    $("mapToolbar").hidden = true;
    $("mapHint").hidden = true;
    note.hidden = true;
  }

  layers = new DataLayers(map, def, regions, { regionView });
  crowd = new CrowdMap({ map, maplibregl, $, showReadout, hideReadout, onChange: crowdChanged });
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
      ? I18n.t("The Greece-wide grid has not been collected yet. The collector's first pass fills it.")
      : I18n.t("Could not load the grid: {message}", { message: err.message }));
    $("rankingList").removeAttribute("aria-busy");
    $("rankingList").textContent = "";
    $("dataAsOf").textContent = I18n.t("No data to show yet.");
    renderStationsControl();
    return;
  }
  translateDefinition(def);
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

  // What to open on: the URL, the profile, else what is in the cities' air now.
  state.cities[0] = await cities;
  state.cityPayload = state.cities[0];
  await Promise.race([profile, delay(1500)]);
  const mine = Object.entries(state.profile).sort((a, b) => b[1] - a[1]).map(([key]) => PROFILE_TO_VARIABLE[key]).find(Boolean);
  const requested = params.get("v");
  const known = (requested || "").split(KEY_SEPARATOR).filter((key) => def.variables.some((v) => v.key === key));
  // Several only when each has levels; the weather is shown alone.
  const comparable = known.every((key) => scaleOf(key).kind === "levels");
  setVariables(known.length ? (comparable ? known : known.slice(0, 1)) : mine ? [mine] : openingVariables(state.cities[0]));
  state.opening = !known.length;
  state.detail = params.get("mode") === "daily" ? "day" : "hours";
  state.stat = params.get("stat") === "max" ? "max" : "mean";
  state.hour = isNaN(Date.parse(params.get("t"))) ? null : params.get("t");
  state.date = params.get("d") || (state.hour ? athensDay(state.hour) : null);
  state.dateTo = params.get("d2") || null;
  state.daysPicked = Boolean(params.get("d"));
  state.stations.wanted = params.get("st") === "1";
  state.gridLines = params.get("grid") === "1";
  const views = layers.availableViews();
  state.view = views.includes(params.get("view")) ? params.get("view") : layers.view;
  if (!layers.regionView) state.ranking = "cities";
  layers.setView(state.view);
  layers.setGridLines(state.gridLines);
  applyLabelZooms();
  bar = new MapBar({ $, onPlace: goToPlace, onVariable: chooseVariable,
    onDays: (from, to) => (state.source === "crowd" ? crowd.setDays(from, to || from) : showDays(from, to)) });
  renderBar();
  renderViewControls();
  renderStationsControl();
  await settle();

  // The address may ask for the symptom reports instead (…?src=crowd), and for a place.
  crowd.readUrl(params);
  if (params.get("src") === "crowd") setSource("crowd", { follow: false });
  if (params.get("p")) goToPlace(params.get("p"));

  await profile;
  if (Object.keys(state.profile).length) { renderBar(); renderDetails(); }
}

init();
