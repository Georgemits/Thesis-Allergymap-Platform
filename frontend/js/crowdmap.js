/**
 * crowdmap.js — the crowdsensing view of the map: where symptoms were
 * reported, how many reports, how strong.
 *
 * The other view of the map (js/map.js) shows what models and stations say
 * is in the air. This one shows what people say they feel, from where they
 * are: the subjective half of the platform, mobile crowdsensing. It follows
 * the allergens map of the Allergymap papers (Kalogiros et al. 2018, section
 * IV.A): "there are two factors that yield the colors of the heatmap. The
 * first one is the level of the allergen affection scale that each user
 * inserted into the database. The second one is the dense of location
 * traces located in a specific area. The more the traces the lower the
 * transparency of the color layer is."
 *
 * So the page draws two separate things per area, and never blends them
 * into one number:
 *
 * - **colour = intensity**: the mean of the reported scores (VAS 0-12), in
 *   four flat classes with the level colours of the rest of the site
 *   (js/scales.js, "vas_12");
 * - **opacity = density**: how many reports the area has. One report is
 *   faint, a busy area is solid. The count at which an area is drawn solid
 *   comes with the data (`density_reference`), so the same count looks the
 *   same wherever the map is panned.
 *
 * Data: GET /api/reports/crowd (backend/app/services/crowd_map.py) puts the
 * reports of a period into cells and returns, per cell, its centre, the
 * number of reports and their mean and highest score. Reports are stored at
 * their exact position, but the page never receives one: the cells follow
 * the zoom, halving at every level, and stop at about 450 m. A click asks
 * for one cell's details (/api/reports/crowd/cell).
 *
 * Two ways to draw the cells:
 *
 * - "Heat": one continuous surface. Every cell is spread over its
 *   neighbourhood with a bell-shaped weight, and at each point of the map the
 *   page takes the weighted mean of the scores around it (the colour, on a
 *   continuous green-yellow-orange-red ramp through the class colours) and
 *   the weighted number of reports around it (the opacity). The surface is
 *   computed here, on a small canvas, and handed to the map as an image laid
 *   over the screen's area; it is drawn again whenever the map stops moving.
 *   It is drawing, not data: neighbouring areas run into each other so that
 *   the country reads as one picture. The readout and the popup always give
 *   a cell's own count and mean.
 * - "Cells": the squares exactly as counted, one flat colour per class.
 *
 * Simulated reports (backend/scripts/seed_crowd_reports.py) are drawn only
 * while the "Simulated reports" switch is on; the map then carries a notice,
 * and every count says how many of its reports are simulated.
 *
 * An ES module used by js/map.js, which owns the map and tells this module
 * when its view is the one on screen. `API`, `Scales` are globals.
 */

const EMPTY = { type: "FeatureCollection", features: [] };
//: Opacity of a cell with one report, and of one at the density reference.
const MIN_OPACITY = 0.28;
const MAX_OPACITY = 0.92;
//: The heat surface. How far a cell is spread, as the standard deviation of
//: the bell in cell widths; how far out the bell is followed, in standard
//: deviations; and how many pixels the surface may have (it is stretched
//: over the screen, so it needs far fewer than the screen has).
const SURFACE_SIGMA_CELLS = 1.15;
const SURFACE_REACH = 2.6;
const SURFACE_MAX_PIXELS = 240000;
//: Opacity of the surface rises with the logarithm of the local number of
//: reports per cell; this sets how early it rises.
const SURFACE_GAIN = 8;
//: How far past the screen cells are asked for, as a share of its size.
const FETCH_PADDING = 0.3;
const MOVE_DEBOUNCE_MS = 220;
export const CROWD_WINDOWS = [
  { hours: 24, label: "24 hours", text: "the last 24 hours" },
  { hours: 168, label: "7 days", text: "the last 7 days" },
  { hours: 720, label: "30 days", text: "the last 30 days" },
];
//: A range of days ("Dates") opens on this many days, ending today, and may
//: not be longer than the backend serves.
const DEFAULT_RANGE_DAYS = 3;
const MAX_RANGE_DAYS = 366;
const DAYS_TIME_ZONE = "Europe/Athens";
export const CROWD_VIEWS = ["heat", "cells"];
//: The layers of this view, for the page to show and hide.
export const CROWD_LAYER_IDS = ["crowd-cells", "crowd-heat", "crowd-cells-line", "crowd-focus-halo", "crowd-focus"];

/** "#rrggbb" as [r, g, b]. */
const rgbOf = (hex) => [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16));
/** Web Mercator's y of a latitude: the map's vertical axis. */
const mercatorY = (lat) => Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));

/** A transparent image, for the surface's source until the first surface is drawn. */
function blankImage() {
  const canvas = document.createElement("canvas");
  canvas.width = 2;
  canvas.height = 2;
  return canvas.toDataURL("image/png");
}

/**
 * The continuous colour ramp of the heat surface: the colour of each class
 * at the middle of the class, blended in between, and held beyond the first
 * and last middles.
 * @param {{edges: number[], colours: string[]}} scale from `Scales.build`
 * @param {number} top the top of the score scale
 * @returns {{stops: Array<{at: number, rgb: number[]}>, colourOf: function(number): number[], css: string}}
 */
export function buildRamp(scale, top) {
  const bounds = [0, ...scale.edges, top];
  const stops = scale.colours.map((colour, index) => ({
    at: (bounds[index] + bounds[index + 1]) / 2, rgb: rgbOf(colour),
  }));
  const colourOf = (value) => {
    if (value <= stops[0].at) return stops[0].rgb;
    for (let index = 1; index < stops.length; index += 1) {
      if (value <= stops[index].at) {
        const low = stops[index - 1];
        const high = stops[index];
        const share = (value - low.at) / (high.at - low.at);
        return low.rgb.map((channel, i) => Math.round(channel + (high.rgb[i] - channel) * share));
      }
    }
    return stops[stops.length - 1].rgb;
  };
  const css = `linear-gradient(to right, ${stops.map((stop) =>
    `rgb(${stop.rgb.join(",")}) ${((stop.at / top) * 100).toFixed(1)}%`).join(", ")})`;
  return { stops, colourOf, css };
}

const wholeFormat = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
const scoreFormat = new Intl.NumberFormat("en-GB", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const formatScore = (value) => (value === null || value === undefined ? "—" : scoreFormat.format(value));
const dateFormat = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Athens", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
});
const formatWhen = (iso) => { const d = new Date(iso); return isNaN(d) ? "" : dateFormat.format(d).replace("Sept", "Sep"); };

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

/** "1 report", "2,340 reports". */
// Days are written "YYYY-MM-DD" and counted in Athens time, as the backend does.
const isDay = (text) => /^\d{4}-\d{2}-\d{2}$/.test(text || "") && !isNaN(new Date(`${text}T12:00:00Z`));
const athensDayFormat = new Intl.DateTimeFormat("en-CA", { timeZone: DAYS_TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit" });
const today = () => athensDayFormat.format(new Date());
function shiftDay(dayText, days) {
  const d = new Date(`${dayText}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}
const daysBetween = (first, last) => Math.round((new Date(`${last}T12:00:00Z`) - new Date(`${first}T12:00:00Z`)) / 86400000);
const longDayFormat = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "numeric", month: "short", year: "numeric" });
const shortDayFormat = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "numeric", month: "short" });
/** "23 Nov 2026"; without the year when `short`. */
function formatDay(dayText, short = false) {
  return (short ? shortDayFormat : longDayFormat).format(new Date(`${dayText}T12:00:00Z`)).replace("Sept", "Sep");
}
const reportCount = (n) => `${wholeFormat.format(n)} report${n === 1 ? "" : "s"}`;

/** A length in metres as text: "445 m", "3.6 km". */
function formatLength(metres) {
  return metres < 1000 ? `${wholeFormat.format(metres)} m` : `${(metres / 1000).toFixed(metres < 10000 ? 1 : 0)} km`;
}

/** The style's sources of this view. */
export function crowdSources() {
  return {
    "crowd-cells": { type: "geojson", data: EMPTY, tolerance: 0 },
    // The heat surface: an image this module computes and lays over the screen's area.
    "crowd-surface": { type: "image", url: blankImage(),
      coordinates: [[19, 42], [30, 42], [30, 34], [19, 34]] },
    "crowd-focus": { type: "geojson", data: EMPTY },
  };
}

/**
 * The style's layers of this view: `data` goes under the sea, with the
 * other fills; `lines` above it.
 */
export function crowdLayers() {
  return {
    data: [
      { id: "crowd-cells", type: "fill", source: "crowd-cells", layout: { visibility: "none" },
        paint: { "fill-color": "#52b256", "fill-opacity": ["get", "a"], "fill-antialias": false } },
      { id: "crowd-heat", type: "raster", source: "crowd-surface", layout: { visibility: "none" },
        paint: { "raster-opacity": 1, "raster-fade-duration": 0, "raster-resampling": "linear" } },
      // Under the sea like the fills, so a cell on the coast ends at the coast.
      { id: "crowd-cells-line", type: "line", source: "crowd-cells", layout: { visibility: "none" }, minzoom: 9,
        paint: { "line-color": "rgba(31, 42, 51, 0.28)", "line-width": 0.6 } },
    ],
    lines: [
      { id: "crowd-focus-halo", type: "line", source: "crowd-focus", layout: { visibility: "none" },
        paint: { "line-color": "#ffffff", "line-width": 5 } },
      { id: "crowd-focus", type: "line", source: "crowd-focus", layout: { visibility: "none" },
        paint: { "line-color": "#004380", "line-width": 2.6 } },
    ],
  };
}

export class CrowdMap {
  /**
   * @param {Object} options
   * @param {?Object} options.map the MapLibre map (null when it could not be drawn)
   * @param {Object} options.maplibregl the map engine, for the popup
   * @param {function(string): HTMLElement} options.$ element by id
   * @param {function({x: number, y: number}, Node[]): void} options.showReadout
   * @param {function(): void} options.hideReadout
   * @param {function(): void} options.onChange called when what is shown changed (for the URL)
   */
  constructor({ map, maplibregl, $, showReadout, hideReadout, onChange }) {
    this.map = map;
    this.maplibregl = maplibregl;
    this.$ = $;
    this.showReadout = showReadout;
    this.hideReadout = hideReadout;
    this.onChange = onChange || (() => {});

    this.active = false;
    this.measure = "overall";
    this.hours = 168;
    this.period = "hours";       // "hours": the last `hours` | "range": the days `from`..`to`
    this.from = null;            // "YYYY-MM-DD", Athens time
    this.to = null;
    this.view = "heat";
    this.simulated = true;       // ask for the simulated crowd; drawn only if there is one
    this.payload = null;         // the last answer of /api/reports/crowd
    this.fetched = null;         // {zoom, bbox, key} of that answer
    this.cells = new Map();      // "row:col" -> {lat, lon, n, mean, max}
    this.scale = null;
    this.ramp = null;            // the continuous colours of the heat surface
    this.surfaceCanvas = null;
    this.error = null;
    this.loading = false;
    this.requestId = 0;
    this.cellRequestId = 0;
    this.selected = null;        // "south:west" of the cell the popup is about
    this.popup = null;
    this.timer = null;

    this._onMoveEnd = () => {
      if (!this.active) return;
      // The surface covers the screen's area: it follows the screen at once,
      // with the cells there are; new cells, if needed, redraw it again.
      this._renderSurface();
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.refresh(), MOVE_DEBOUNCE_MS);
    };
    if (map) map.on("moveend", this._onMoveEnd);

    $("crowdWindow").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-hours], button[data-period]");
      if (!button) return;
      if (button.dataset.period === "range") {
        if (this.period === "range") return;
        this.period = "range";
        this._keepRangeValid();
      } else {
        this.period = "hours";
        this.hours = Number(button.dataset.hours);
      }
      this._periodChanged();
    });
    const onDate = (edited) => (event) => {
      if (!isDay(event.target.value)) return;      // cleared, or still being typed
      this[edited] = event.target.value;
      this._keepRangeValid(edited);
      this._periodChanged();
    };
    $("crowdFrom").addEventListener("change", onDate("from"));
    $("crowdTo").addEventListener("change", onDate("to"));
    $("crowdMeasures").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-measure]");
      if (!button) return;
      this.measure = button.dataset.measure;
      this.refresh({ force: true });
      this.onChange();
    });
    $("crowdSimulated").addEventListener("change", (event) => {
      this.simulated = event.target.checked;
      this.closeSelection();
      this.refresh({ force: true });
      this.onChange();
    });
    $("crowdViewControl").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-crowd-view]");
      if (!button) return;
      this.setView(button.dataset.crowdView);
      this.onChange();
    });
    $("crowdLegendToggle").addEventListener("click", () => {
      const collapsed = $("crowdLegend").classList.toggle("is-collapsed");
      $("crowdLegendToggle").setAttribute("aria-expanded", String(!collapsed));
    });
  }

  // ── The period ───────────────────────────────────────────────────────────
  /**
   * Make `from`..`to` a range the backend serves: both set, in order, not
   * in the future, not too long. The end the visitor did not touch gives way.
   * @param {"from"|"to"} [edited] the end that was just chosen
   */
  _keepRangeValid(edited = "to") {
    const last = today();
    if (!isDay(this.to)) this.to = last;
    if (!isDay(this.from)) this.from = shiftDay(this.to, -(DEFAULT_RANGE_DAYS - 1));
    if (this.to > last) this.to = last;
    if (this.from > last) this.from = last;
    if (this.from > this.to) {
      if (edited === "from") this.to = this.from; else this.from = this.to;
    }
    if (daysBetween(this.from, this.to) + 1 > MAX_RANGE_DAYS) {
      if (edited === "from") this.to = shiftDay(this.from, MAX_RANGE_DAYS - 1);
      else this.from = shiftDay(this.to, -(MAX_RANGE_DAYS - 1));
    }
  }

  _periodChanged() {
    this.closeSelection();
    this.renderControls();
    this.refresh({ force: true });
    this.onChange();
  }

  /** The period as the API takes it. */
  _periodQuery() {
    return this.period === "range" ? { from: this.from, to: this.to } : { hours: this.hours };
  }

  _periodKey() {
    return this.period === "range" ? `${this.from}..${this.to}` : String(this.hours);
  }

  /**
   * The period in words.
   * @param {boolean} [sentence] with its preposition ("in the last 7 days",
   *   "from 23 Nov to 25 Nov 2026", "on 23 Nov 2026"), to follow a count.
   */
  periodText(sentence = false) {
    if (this.period === "range" && isDay(this.from) && isDay(this.to)) {
      if (this.from === this.to) return `${sentence ? "on " : ""}${formatDay(this.from)}`;
      const sameYear = this.from.slice(0, 4) === this.to.slice(0, 4);
      return `${sentence ? "from " : ""}${formatDay(this.from, sameYear)} to ${formatDay(this.to)}`;
    }
    const text = CROWD_WINDOWS.find((w) => w.hours === this.hours)?.text || "the chosen period";
    return sentence ? `in ${text}` : text;
  }

  /** Read what to show from the page's address. */
  readUrl(params) {
    if (CROWD_WINDOWS.some((w) => String(w.hours) === params.get("ch"))) this.hours = Number(params.get("ch"));
    if (isDay(params.get("cf")) || isDay(params.get("ct"))) {
      this.period = "range";
      this.from = isDay(params.get("cf")) ? params.get("cf") : params.get("ct");
      this.to = isDay(params.get("ct")) ? params.get("ct") : params.get("cf");
      this._keepRangeValid();
    }
    if (params.get("cm")) this.measure = params.get("cm");
    if (CROWD_VIEWS.includes(params.get("cv"))) this.view = params.get("cv");
    if (params.get("sim") === "0") this.simulated = false;
  }

  /** Write what is shown into the page's address. */
  writeUrl(params) {
    ["ch", "cf", "ct", "cm", "cv", "sim"].forEach((key) => params.delete(key));
    if (!this.active) return;
    if (this.period === "range") { params.set("cf", this.from); params.set("ct", this.to); }
    else params.set("ch", String(this.hours));
    params.set("cm", this.measure);
    params.set("cv", this.view);
    if (!this.simulated) params.set("sim", "0");
  }

  /** Show or hide this view. The page hides its own layers and controls. */
  setActive(active) {
    this.active = Boolean(active);
    this.closeSelection();
    this._applyVisibility();
    if (this.active) {
      this.render();
      this._renderSurface();
      this.refresh({ force: !this.payload });
    } else {
      this.hideReadout();
    }
  }

  setView(view) {
    if (!CROWD_VIEWS.includes(view)) return;
    this.view = view;
    this._applyVisibility();
    this._renderSurface();
    this.render();
  }

  _applyVisibility() {
    const map = this.map;
    if (!map) return;
    const show = (id, on) => { if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", on ? "visible" : "none"); };
    show("crowd-heat", this.active && this.view === "heat");
    show("crowd-cells", this.active && this.view === "cells");
    show("crowd-cells-line", this.active && this.view === "cells");
    show("crowd-focus-halo", this.active);
    show("crowd-focus", this.active);
  }

  // ── Data ─────────────────────────────────────────────────────────────────
  /** The box cells are asked for: the screen and a margin around it. */
  _wantedBox() {
    const bounds = this.map.getBounds();
    const padLng = (bounds.getEast() - bounds.getWest()) * FETCH_PADDING;
    const padLat = (bounds.getNorth() - bounds.getSouth()) * FETCH_PADDING;
    return [bounds.getWest() - padLng, bounds.getSouth() - padLat, bounds.getEast() + padLng, bounds.getNorth() + padLat];
  }

  /** Whether the last answer still covers what is on screen. */
  _covered() {
    if (!this.fetched || !this.map) return false;
    const key = [this._periodKey(), this.measure, this.simulated].join("|");
    if (this.fetched.key !== key) return false;
    if (Math.floor(Math.max(6, Math.min(11, this.map.getZoom()))) !== this.fetched.level) return false;
    const bounds = this.map.getBounds();
    const [west, south, east, north] = this.fetched.bbox;
    return bounds.getWest() >= west && bounds.getEast() <= east && bounds.getSouth() >= south && bounds.getNorth() <= north;
  }

  /** Ask for the cells of what is on screen, unless the last answer covers it. */
  async refresh({ force = false } = {}) {
    if (!this.active) return;
    if (!force && this._covered()) return;
    const requestId = ++this.requestId;
    const zoom = this.map ? this.map.getZoom() : 6;
    const bbox = this.map ? this._wantedBox() : null;
    const key = [this._periodKey(), this.measure, this.simulated].join("|");
    this.loading = true;
    this.error = null;
    this.renderStatus();
    try {
      const payload = await API.getCrowdMap({
        ...this._periodQuery(), measure: this.measure, zoom, bbox, simulated: this.simulated,
      });
      if (requestId !== this.requestId) return;
      // A backend from before ranges of days ignores from/to and answers
      // with its default week: say so, do not show that week as the range.
      if (this.period === "range" && payload.period?.kind !== "range") {
        throw Object.assign(new Error("no ranges of days"), { outdated: true });
      }
      this.payload = payload;
      this.fetched = { key, bbox: bbox || [-180, -90, 180, 90], level: payload.cell.zoom };
      this.scale = Scales.build(payload.scale);
      this.ramp = buildRamp(this.scale, payload.scale_max);
      this._draw();
    } catch (err) {
      if (requestId !== this.requestId) return;
      // Back to the period the map on screen is of.
      if (err.outdated) { this.period = "hours"; this.onChange(); }
      this.error = err.outdated
        ? "This backend does not serve a range of dates yet. It is an image that has to be rebuilt after an update: docker compose up -d --build backend."
        : err.status === 404
          ? "This backend does not serve the symptom reports map yet. It is an image that has to be rebuilt after an update: docker compose up -d --build backend."
          : `Could not load the symptom reports: ${err.message}`;
    } finally {
      if (requestId === this.requestId) {
        this.loading = false;
        this.render();
      }
    }
  }

  /** How opaque a cell with `n` reports is drawn. */
  _opacity(n) {
    const reference = Math.max(2, this.payload?.density_reference || 5);
    const share = Math.min(1, Math.log(1 + n) / Math.log(1 + reference));
    return +(MIN_OPACITY + (MAX_OPACITY - MIN_OPACITY) * share).toFixed(3);
  }

  /** Put the cells of the last answer on the map. */
  _draw() {
    const map = this.map;
    const payload = this.payload;
    this.cells = new Map();
    if (!payload) return;
    const height = payload.cell.lat_deg;
    const width = payload.cell.lon_deg;
    const squares = [];
    payload.cells.forEach(([lat, lon, n, mean, max]) => {
      const row = Math.floor(lat / height);
      const column = Math.floor(lon / width);
      const south = row * height;
      const west = column * width;
      const properties = { n, mean, max, a: this._opacity(n) };
      this.cells.set(`${row}:${column}`, { lat, lon, n, mean, max, south, west });
      squares.push({
        type: "Feature", properties,
        geometry: { type: "Polygon", coordinates: [[
          [west, south], [west + width, south], [west + width, south + height], [west, south + height], [west, south],
        ]] },
      });
    });
    if (!map) return;
    map.getSource("crowd-cells")?.setData({ type: "FeatureCollection", features: squares });

    // Cells: one flat colour per class of the mean score.
    const colour = ["step", ["get", "mean"], this.scale.colours[0]];
    this.scale.edges.forEach((edge, index) => colour.push(edge, this.scale.colours[index + 1]));
    map.setPaintProperty("crowd-cells", "fill-color", colour);
    this._renderSurface();
  }

  /**
   * Draw the heat surface for what is on screen and hand it to the map.
   *
   * Every cell with reports is spread over its neighbourhood with a
   * bell-shaped weight (a Gaussian, `SURFACE_SIGMA_CELLS` cell widths wide),
   * multiplied by its number of reports. At each pixel two sums are kept:
   * the weights, and the weights times the cells' mean scores. Their ratio
   * is the mean score of the reports around the pixel, which gives the
   * colour; the sum of weights, divided by what one cell's bell adds up to,
   * is the number of reports per cell around it, which gives the opacity.
   * A place far from every report gets no weight and stays clear.
   */
  _renderSurface() {
    const map = this.map;
    const payload = this.payload;
    if (!map || !payload || !this.ramp || !this.active || this.view !== "heat") return;
    const source = map.getSource("crowd-surface");
    if (!source) return;

    // The area drawn: the screen and a margin, so that a small pan shows no edge.
    const [west, south, east, north] = this._wantedBox();
    const container = map.getContainer();
    const fullWidth = container.clientWidth * (1 + 2 * FETCH_PADDING);
    const fullHeight = container.clientHeight * (1 + 2 * FETCH_PADDING);
    if (!(fullWidth > 0 && fullHeight > 0)) return;
    const shrink = Math.min(0.5, Math.sqrt(SURFACE_MAX_PIXELS / (fullWidth * fullHeight)));
    const width = Math.max(2, Math.round(fullWidth * shrink));
    const height = Math.max(2, Math.round(fullHeight * shrink));

    const top = mercatorY(Math.min(85, north));
    const bottom = mercatorY(Math.max(-85, south));
    const perLng = width / (east - west);
    const perY = height / (top - bottom);
    const sigma = Math.max(0.8, SURFACE_SIGMA_CELLS * payload.cell.lon_deg * perLng);   // pixels
    const reach = Math.ceil(sigma * SURFACE_REACH);
    const falloff = 1 / (2 * sigma * sigma);

    const weights = new Float32Array(width * height);
    const scores = new Float32Array(width * height);
    const bellX = new Float32Array(2 * reach + 3);
    this.cells.forEach((cell) => {
      const x = (cell.lon - west) * perLng;
      const y = (top - mercatorY(cell.lat)) * perY;
      const x0 = Math.max(0, Math.floor(x - reach));
      const x1 = Math.min(width - 1, Math.ceil(x + reach));
      const y0 = Math.max(0, Math.floor(y - reach));
      const y1 = Math.min(height - 1, Math.ceil(y + reach));
      if (x0 > x1 || y0 > y1) return;
      for (let px = x0; px <= x1; px += 1) {
        const dx = px + 0.5 - x;
        bellX[px - x0] = Math.exp(-dx * dx * falloff);
      }
      for (let py = y0; py <= y1; py += 1) {
        const dy = py + 0.5 - y;
        const column = cell.n * Math.exp(-dy * dy * falloff);
        let index = py * width + x0;
        for (let px = x0; px <= x1; px += 1, index += 1) {
          const weight = column * bellX[px - x0];
          weights[index] += weight;
          scores[index] += weight * cell.mean;
        }
      }
    });

    // What one cell's bell adds up to, in pixels: turns a sum of weights into
    // reports per cell. The opacity then follows the same reference count as
    // the cells view.
    const cellPixels = payload.cell.lon_deg * perLng;
    const bellMass = (2 * Math.PI * sigma * sigma) / (cellPixels * cellPixels);
    const reference = Math.max(2, payload.density_reference);
    const full = Math.log(1 + reference * SURFACE_GAIN);

    const canvas = this.surfaceCanvas || (this.surfaceCanvas = document.createElement("canvas"));
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    const image = context.createImageData(width, height);
    const data = image.data;
    for (let index = 0, offset = 0; index < weights.length; index += 1, offset += 4) {
      const weight = weights[index];
      if (weight < 1e-4) continue;
      const density = weight / bellMass;
      const opacity = MAX_OPACITY * Math.min(1, Math.log(1 + density * SURFACE_GAIN) / full);
      if (opacity < 0.004) continue;
      const rgb = this.ramp.colourOf(scores[index] / weight);
      data[offset] = rgb[0];
      data[offset + 1] = rgb[1];
      data[offset + 2] = rgb[2];
      data[offset + 3] = Math.round(opacity * 255);
    }
    context.putImageData(image, 0, 0);
    source.updateImage({
      url: canvas.toDataURL("image/png"),
      coordinates: [[west, north], [east, north], [east, south], [west, south]],
    });
  }

  /** A mean score as a chip: the class colour as a dot, beside the number. */
  _chip(value, text = formatScore(value)) {
    const chip = el("span", "level-chip");
    const dot = el("span", "level-dot");
    dot.style.background = this.scale.colourOf(value);
    chip.append(dot, text);
    return chip;
  }

  /** The class of a mean score in words: "6 to under 9". */
  _className(value) {
    const index = this.scale.classOf(value);
    const low = index === 0 ? 0 : this.scale.edges[index - 1];
    const last = index === this.scale.count - 1;
    return last ? `${low} to ${this.payload.scale_max}` : `${low} to under ${this.scale.edges[index]}`;
  }

  /** The cell under a position, with its bounds, or null when it has no reports. */
  cellAt(lngLat) {
    if (!this.payload) return null;
    const height = this.payload.cell.lat_deg;
    const width = this.payload.cell.lon_deg;
    const cell = this.cells.get(`${Math.floor(lngLat.lat / height)}:${Math.floor(lngLat.lng / width)}`);
    return cell ? { ...cell, height, width } : null;
  }

  // ── Pointer ──────────────────────────────────────────────────────────────
  hover(point, lngLat) {
    const cell = this.active ? this.cellAt(lngLat) : null;
    // What the open popup already describes does not get a second box.
    if (!cell || (this.popup && this.selected === `${cell.south}:${cell.west}`)) { this.hideReadout(); return; }
    const value = el("span", "hover-value");
    value.append(el("strong", null, formatScore(cell.mean)), ` of ${this.payload.scale_max}, mean score `,
      this._chip(cell.mean, this._className(cell.mean)));
    this.showReadout(point, [
      el("span", "hover-label", `${this.payload.measure_label} · area of about ${formatLength(this.payload.cell.approx_m)}`),
      el("span", "hover-title", reportCount(cell.n)),
      value,
      el("span", "hover-note", `highest ${formatScore(cell.max)} · click for every question`),
    ]);
  }

  async click(lngLat) {
    if (!this.active || !this.map) return;
    const cell = this.cellAt(lngLat);
    if (!cell) { this.closeSelection(); return; }
    this.hideReadout();
    this._focus(cell);
    this.selected = `${cell.south}:${cell.west}`;
    const centre = [cell.west + cell.width / 2, cell.south + cell.height / 2];
    const box = el("div", "map-popup crowd-popup");
    box.append(el("p", "popup-kicker", "Symptom reports in this area"),
      el("p", "popup-label", "Loading…"));
    this._openPopup(centre, box);
    const requestId = ++this.cellRequestId;
    try {
      const details = await API.getCrowdCell({
        lat: centre[1], lon: centre[0], ...this._periodQuery(), zoom: this.payload.cell.zoom, simulated: this.simulated,
      });
      if (requestId !== this.cellRequestId) return;
      box.textContent = "";
      box.append(...this._detailNodes(details));
    } catch (err) {
      if (requestId !== this.cellRequestId) return;
      box.textContent = "";
      box.append(el("p", "popup-kicker", "Symptom reports in this area"),
        el("p", "popup-label", `Could not load the details: ${err.message}`));
    }
  }

  _detailNodes(details) {
    const nodes = [el("p", "popup-kicker", "Symptom reports in this area")];
    const reports = details.reports;
    nodes.push(el("h3", "popup-city", reportCount(reports.total)));
    if (reports.simulated) {
      nodes.push(el("p", "popup-label crowd-simulated-note",
        reports.real ? `${wholeFormat.format(reports.simulated)} of them simulated` : "all of them simulated"));
    }
    const table = el("table", "crowd-table");
    const head = el("tr");
    ["", "Reports", "Mean", "Highest"].forEach((text) => { const th = el("th", null, text); th.scope = "col"; head.appendChild(th); });
    table.appendChild(head);
    const row = (label, stats, current) => {
      const tr = el("tr", current ? "is-current" : null);
      const name = el("th", null, label);
      name.scope = "row";
      const mean = el("td", "num");
      if (stats.mean === null || stats.mean === undefined) mean.textContent = "—";
      else mean.appendChild(this._chip(stats.mean));
      tr.append(name, el("td", "num", wholeFormat.format(stats.n)), mean, el("td", "num", formatScore(stats.max)));
      return tr;
    };
    details.measures.forEach((stats) => table.appendChild(row(stats.label, stats, stats.key === this.measure)));
    if (details.work.n) table.appendChild(row("Effect on work", details.work, false));
    nodes.push(table);
    const size = formatLength(details.cell.approx_m);
    nodes.push(el("p", "popup-label",
      `Scores on the VAS scale, 0 to ${details.scale_max}. An area of about ${size} × ${size}, ${this.periodText()}` +
      (details.last_report_at ? `; latest report ${formatWhen(details.last_report_at)}.` : ".")));
    return nodes;
  }

  _openPopup(lngLat, content) {
    this.popup?.remove();
    const width = Math.min(320, Math.floor((this.$("mapStage").clientWidth - 16) / 1.3));
    this.popup = new this.maplibregl.Popup({
      closeOnClick: false, focusAfterOpen: false, maxWidth: `${width}px`, offset: 8, className: "allergen-popup",
    })
      .setLngLat(lngLat).setDOMContent(content).addTo(this.map);
    const popup = this.popup;
    popup.on("close", () => {
      if (this.popup === popup) { this.popup = null; this.selected = null; this._focus(null); }
    });
  }

  _focus(cell) {
    const source = this.map?.getSource("crowd-focus");
    if (!source) return;
    if (!cell) { source.setData(EMPTY); return; }
    const { south, west, height, width } = cell;
    source.setData({
      type: "Feature", properties: {},
      geometry: { type: "Polygon", coordinates: [[
        [west, south], [west + width, south], [west + width, south + height], [west, south + height], [west, south],
      ]] },
    });
  }

  closeSelection() {
    this.selected = null;
    this.cellRequestId += 1;
    this.popup?.remove();
    this.popup = null;
    this._focus(null);
  }

  // ── Rendering: the panel and the legend ───────────────────────────────────
  render() {
    this.renderControls();
    this.renderSummary();
    this.renderLegend();
    this.renderStatus();
  }

  renderControls() {
    const $ = this.$;
    const range = this.period === "range";
    $("crowdWindow").querySelectorAll("button[data-hours]").forEach((button) => {
      button.setAttribute("aria-pressed", String(!range && Number(button.dataset.hours) === this.hours));
    });
    $("crowdWindow").querySelector('button[data-period="range"]').setAttribute("aria-pressed", String(range));
    $("crowdDates").hidden = !range;
    if (range) {
      const last = today();
      // Either end may be moved past the other; the other then follows it.
      $("crowdFrom").value = this.from;
      $("crowdFrom").max = last;
      $("crowdTo").value = this.to;
      $("crowdTo").max = last;
      const days = daysBetween(this.from, this.to) + 1;
      $("crowdDatesNote").textContent = `${days === 1 ? "One whole day" : `${wholeFormat.format(days)} whole days`}, Athens time` +
        (this.to === last ? "; today counts up to now." : ".");
    }
    $("crowdViewControl").querySelectorAll("button[data-crowd-view]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.crowdView === this.view));
    });

    const chips = $("crowdMeasures");
    const measures = this.payload?.measures || [{ key: "overall", label: "All symptoms" }];
    if (!measures.some((m) => m.key === this.measure)) this.measure = "overall";
    if (chips.dataset.signature !== measures.map((m) => m.key).join(",")) {
      chips.textContent = "";
      measures.forEach((measure) => {
        const button = el("button", "variable-chip", measure.label);
        button.type = "button";
        button.dataset.measure = measure.key;
        chips.appendChild(button);
      });
      chips.dataset.signature = measures.map((m) => m.key).join(",");
    }
    chips.querySelectorAll("button").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.measure === this.measure));
    });

    // The switch is offered only where there is a simulated crowd to switch.
    const available = Boolean(this.payload?.simulated_available);
    const shown = available && this.simulated && (this.payload?.reports.simulated || 0) > 0;
    $("crowdSimulatedRow").hidden = !available;
    $("crowdSimulated").checked = this.simulated;
    $("crowdSimNote").textContent = !available ? ""
      : shown
        ? `${wholeFormat.format(this.payload.reports.simulated)} of the ${wholeFormat.format(this.payload.reports.total)} reports on the map are simulated: made by a script to show the map working, not sent by anyone.`
        : "A simulated crowd is stored for demonstration. Switch it on to see the map with many reports.";
    $("crowdSimBadge").hidden = !(this.active && shown);
    $("crowdSimBadge").textContent = shown && !this.payload.reports.real
      ? "Simulated reports: demonstration data" : "Includes simulated reports";
  }

  renderSummary() {
    const $ = this.$;
    const list = $("crowdSummary");
    const payload = this.payload;
    $("crowdTitle").textContent = payload ? payload.measure_label : "Symptom reports";
    $("crowdSub").textContent = !payload ? (this.error ? "No data to show." : "Loading the reports…")
      : `${reportCount(payload.reports.total)} ${this.periodText(true)}`;
    list.textContent = "";
    if (!payload) return;
    const add = (term, ...content) => {
      const dd = el("dd");
      dd.append(...content);
      list.append(el("dt", null, term), dd);
    };
    const reports = payload.reports;
    add("Reports", wholeFormat.format(reports.total),
      reports.simulated ? el("small", "summary-note", ` (${wholeFormat.format(reports.real)} real, ${wholeFormat.format(reports.simulated)} simulated)`) : "");
    add("Mean score", payload.mean === null ? "—" : `${formatScore(payload.mean)} of ${payload.scale_max}`);
    add("Areas with reports", wholeFormat.format(payload.cells_total));
    add("Busiest area", payload.max_count ? reportCount(payload.max_count) : "—");
    add("Area size now", `about ${formatLength(payload.cell.approx_m)}`,
      el("small", "summary-note", payload.cell.zoom < 11 ? " (zoom in for smaller areas, down to 445 m)" : " (the smallest shown, to keep a report from being located)"));
  }

  renderLegend() {
    const $ = this.$;
    const payload = this.payload;
    const scale = this.scale;
    const classes = $("crowdLegendClasses");
    const density = $("crowdLegendDensity");
    classes.textContent = "";
    density.textContent = "";
    if (!payload || !scale) return;
    const heat = this.view === "heat";
    classes.hidden = heat;
    $("crowdLegendRamp").hidden = !heat;
    if (heat && this.ramp) {
      $("crowdRampBar").style.background = this.ramp.css;
      const ticks = $("crowdRampTicks");
      ticks.textContent = "";
      [0, ...scale.edges, payload.scale_max].forEach((value) => {
        const tick = el("span", "crowd-ramp-tick", String(value));
        tick.style.left = `${(value / payload.scale_max) * 100}%`;
        ticks.appendChild(tick);
      });
    }
    $("crowdLegendTitle").textContent = `${payload.measure_label}: mean score`;
    $("crowdLegendUnit").textContent = `VAS 0–${payload.scale_max}`;
    const strip = $("crowdLegendStrip");
    strip.textContent = "";
    // How many of the areas on screen fall in each class.
    const counts = new Array(scale.count).fill(0);
    this.cells.forEach((cell) => { counts[scale.classOf(cell.mean)] += 1; });
    const head = el("li", "legend-row legend-head");
    head.setAttribute("aria-hidden", "true");
    head.append(el("span"), el("span", null, "Mean score"), el("span"), el("span", null, "Areas"));
    classes.appendChild(head);
    // Highest class first, as in the other legend.
    for (let index = scale.count - 1; index >= 0; index -= 1) {
      const row = el("li", "legend-row");
      const swatch = el("span", "legend-swatch");
      swatch.style.background = scale.colours[index];
      const low = index === 0 ? 0 : scale.edges[index - 1];
      const high = index === scale.count - 1 ? payload.scale_max : scale.edges[index];
      const last = index === scale.count - 1;
      row.append(swatch, el("span", "legend-name", last ? `${low} to ${high}` : `${low} to under ${high}`),
        el("span", "legend-range", ""), el("span", "legend-count", wholeFormat.format(counts[index])));
      classes.appendChild(row);
    }
    for (let index = 0; index < scale.count; index += 1) {
      const block = el("span", "strip-block");
      block.style.background = scale.colours[index];
      block.appendChild(el("span", "strip-label strip-edge", index === 0 ? "" : String(scale.edges[index - 1])));
      strip.appendChild(block);
    }
    strip.classList.add("strip-classes");

    // Density: the same colour at the opacity of 1 report, a few, and a busy area.
    const reference = Math.max(2, payload.density_reference);
    const steps = [...new Set([1, Math.max(2, Math.round(Math.sqrt(reference))), reference])];
    const sample = scale.colours[Math.min(2, scale.count - 1)];
    steps.forEach((n, index) => {
      const item = el("span", "density-step");
      const swatch = el("span", "density-swatch");
      swatch.style.background = sample;
      swatch.style.opacity = String(this._opacity(n));
      item.append(swatch, el("span", "density-label", index === steps.length - 1 ? `${wholeFormat.format(n)}+` : wholeFormat.format(n)));
      density.appendChild(item);
    });
    $("crowdLegendNote").textContent = heat
      ? `Colour: mean score of the reports around a place. Opacity: how many reports are around it (solid from about ${wholeFormat.format(reference)} per area). Neighbouring areas are blended; switch to Cells for the exact counts.`
      : `Colour: mean score of the reports in an area. Opacity: number of reports in it (solid from ${wholeFormat.format(reference)}).`;
  }

  renderStatus() {
    const $ = this.$;
    const status = $("crowdStatus");
    let text = "";
    let tone = "";
    if (this.error) { text = this.error; tone = "is-error"; }
    else if (this.loading && !this.payload) text = "Loading the reports…";
    else if (this.payload && !this.payload.reports.total) {
      const period = this.periodText(true);
      text = this.payload.simulated_available && !this.simulated
        ? `No reports from participants ${period}. Switch “Simulated reports” on to see the map with demonstration data.`
        : `No symptom reports ${period}.${this.period === "range" && this.to !== today() ? "" : " Reports appear here as soon as participants send them."}`;
    }
    status.textContent = text;
    status.hidden = !text;
    status.classList.toggle("is-error", tone === "is-error");
    $("mapPanel").classList.toggle("is-refreshing", this.active && this.loading);
  }
}
