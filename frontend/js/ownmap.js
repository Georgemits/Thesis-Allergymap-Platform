/**
 * ownmap.js — the participant's own map in "My symptoms" of myHealth
 * (myhealth.html): where they had their symptoms.
 *
 * The chart of the section says when the symptoms started, peaked and
 * dropped; this map says where they were. It is what the Allergymap papers
 * call "myAllergymap", and it is drawn the way the public symptom reports
 * map is (js/crowdmap.js): one continuous surface whose
 *
 * - **colour is the intensity**: the mean score of the reports around a
 *   place, on the same green-yellow-orange-red ramp through the four classes
 *   of the 0-12 scale;
 * - **opacity is the density**: how many reports are around it.
 *
 * The surface itself is drawn by js/heatsurface.js, which both maps use.
 * The one difference in the drawing is that an area here counts whole at
 * its centre: the public map spreads an area's reports over its
 * neighbourhood, which suits a crowd, but one person's places are few and
 * far apart and would hardly show.
 *
 * What differs from the public map:
 *
 * - it shows only the signed-in participant's own reports, and only to them
 *   (GET /api/reports/me/map, backend/app/services/own_map.py);
 * - its period and its question are the ones of the section's filter row:
 *   js/symptoms.js tells this module what to show (`show`), so that chart
 *   and map are always about the same reports;
 * - its areas go on halving with the zoom past the public map's 445 m, down
 *   to about 56 m: the reader is the person who made the reports;
 * - an area says more: on how many days it has reports, from when to when,
 *   the day of its highest score and how many of its days were days with
 *   symptoms (at or above the chart's dashed line).
 *
 * The map opens on the places the reports of the period were made at, and
 * is framed again only when the period changes. Pointing at the surface
 * reads the area under the pointer; a click marks the area and writes its
 * details under the map (not in a popup over it: the map is small, and on a
 * phone a popup would cover it). The same areas are listed in a table under
 * the map, which is also all there is when the browser cannot draw a map.
 *
 * An ES module (MapLibre 6 ships as one), loaded by js/symptoms.js the first
 * time there is something to show. `API` and `Scales` are globals of the
 * classic scripts myhealth.html loads.
 */
import * as maplibregl from "../vendor/maplibre-gl/maplibre-gl.esm.js";
import { buildStyle, probeBasemap } from "./mapstyle.js";
import { areaOpacity, blankImage, buildRamp, drawSurface } from "./heatsurface.js";

maplibregl.setWorkerUrl(new URL("../vendor/maplibre-gl/maplibre-gl-worker.esm.js", import.meta.url).href);

const EMPTY = { type: "FeatureCollection", features: [] };
//: [[west, south], [east, north]]: what the map shows until it has reports to frame.
const GREECE_BOUNDS = [[19.3, 34.75], [29.7, 41.8]];
//: The zoom levels the areas follow (backend: own_map.OWN_MAX_ZOOM), and the
//: level asked for when there is no map to take a zoom from.
const MIN_LEVEL = 6;
const MAX_LEVEL = 14;
const LEVEL_WITHOUT_MAP = 11;
//: Framing the reports of a period: the room left around them, in pixels,
//: and how close the map goes when they are all at one place.
const FRAME_PADDING = 56;
const FRAME_MAX_ZOOM = 13;
//: How far past the screen the surface is drawn, as a share of its size, so
//: that a small pan shows no edge.
const SURFACE_PADDING = 0.3;
const MOVE_DEBOUNCE_MS = 200;
//: The surface of an area reaches past the area itself: a click or the
//: pointer this many area widths from an area's centre still means it.
const PICK_RADIUS_AREAS = 2;
//: Answers kept, by period, question and level; and rows the table shows.
const CACHE_MAX_ENTRIES = 60;
const TABLE_MAX_ROWS = 40;

const wholeFormat = new Intl.NumberFormat(I18n.locale, { maximumFractionDigits: 0 });
const scoreFormat = new Intl.NumberFormat(I18n.locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const degreeFormat = new Intl.NumberFormat(I18n.locale, { minimumFractionDigits: 3, maximumFractionDigits: 3 });
const formatScore = (value) => (value === null || value === undefined ? "—" : scoreFormat.format(value));
/** "1 report", "12 reports"; the same for days and areas. */
const reportsText = (n) => I18n.tn("{n} report", "{n} reports", n);
const daysText = (n) => I18n.tn("{n} day", "{n} days", n);
const areasText = (n) => I18n.tn("{n} area", "{n} areas", n);
/** A length in metres as text: "445 m", "3.6 km". */
const formatLength = (metres) => (metres < 1000 ? `${wholeFormat.format(metres)} m`
  : `${I18n.fixed(metres / 1000, metres < 10000 ? 1 : 0)} km`);
//: The four points of the compass, as a coordinate names them.
const COMPASS = {
  N: I18n.tc("compass", "N"), S: I18n.tc("compass", "S"), E: I18n.tc("compass", "E"), W: I18n.tc("compass", "W"),
};
/** A position as text: "38.053° N, 23.830° E". */
const formatPosition = (lat, lon) =>
  `${degreeFormat.format(Math.abs(lat))}° ${lat < 0 ? COMPASS.S : COMPASS.N}, ${degreeFormat.format(Math.abs(lon))}° ${lon < 0 ? COMPASS.W : COMPASS.E}`;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

export class OwnMap {
  /**
   * @param {Object} options
   * @param {function(string): HTMLElement} options.$ element by id
   * @param {function(string, string): string} options.formatSpan two days as "2 Nov to 1 Dec 2026"
   * @param {function(string): string} options.formatDay a day as "Mon 9 Nov"
   */
  constructor({ $, formatSpan, formatDay }) {
    this.$ = $;
    this.formatSpan = formatSpan;
    this.formatDay = formatDay;

    this.map = null;
    this.engine = "idle";        // the map itself: "idle", "ready" or "failed"
    this.starting = null;        // the promise of the map being started
    this.query = null;           // the period as the API takes it: {days} or {from, to}
    this.key = null;             // the same period as text, to tell one from another
    this.measure = "overall";
    this.payload = null;         // the answer of /api/reports/me/map on screen
    this.level = null;           // the zoom level its areas are of
    this.areas = new Map();      // "row:column" -> the area, with its edges
    this.cache = new Map();      // "period|question|level" -> answer
    this.framedKey = null;       // the period the map was last framed for
    this.framing = false;
    this.scale = null;
    this.ramp = null;
    this.canvas = null;
    this.error = "";
    this.loading = false;
    this.requestId = 0;
    this.selected = null;        // "row:column" of the area whose details are shown
    this.timer = null;

    $("ownAreaClose").addEventListener("click", () => this.closeSelection());
  }

  // ── What to show ─────────────────────────────────────────────────────────
  /**
   * Show the reports of a period and a question. Called by js/symptoms.js
   * whenever its filter row changes, with the period of the chart.
   * @param {{query: Object, key: string, measure: string}} what
   */
  async show({ query, key, measure }) {
    if (key !== this.key) this.closeSelection();
    this.query = query;
    this.key = key;
    this.measure = measure;
    if (this.engine === "idle") {
      this.starting = this.starting || this._start();
      await this.starting;
    }
    await this._load();
  }

  /** The level whose areas are asked for: the map's zoom, within what the backend follows. */
  _level() {
    if (!this.map) return LEVEL_WITHOUT_MAP;
    return Math.floor(Math.max(MIN_LEVEL, Math.min(MAX_LEVEL, this.map.getZoom())));
  }

  /** Whether the map's box is on screen: it is not while another section of the page is open. */
  _visible() {
    const box = this.$("ownMap");
    return Boolean(this.map && box.clientWidth > 0 && box.clientHeight > 0);
  }

  async _load() {
    if (!this.query) return;
    const requestId = ++this.requestId;
    const level = this._level();
    const cacheKey = `${this.key}|${this.measure}|${level}`;
    let payload = this.cache.get(cacheKey);
    this.loading = !payload;
    this.error = "";
    this._renderStatus();
    try {
      if (!payload) {
        payload = await API.getMyMap({ ...this.query, measure: this.measure, zoom: level });
        if (this.cache.size >= CACHE_MAX_ENTRIES) this.cache.clear();
        this.cache.set(cacheKey, payload);
      }
      if (requestId !== this.requestId) return;
      // A new period: frame its reports, once, then ask for the areas of the zoom that gives.
      if (this.framedKey !== this.key && this._visible()) {
        this.framedKey = this.key;
        this._frame(payload.bounds);
        if (this._level() !== payload.cell.zoom) { await this._load(); return; }
      }
      // The name of the question arrives in English: once into the page's language.
      if (payload.measure_label) payload.measure_label = I18n.t(payload.measure_label);
      this.payload = payload;
      this._draw();
    } catch (err) {
      if (requestId !== this.requestId) return;
      console.error("My map:", err);
      this.payload = null;
      this.areas = new Map();
      this._renderSurface();
      this.error = err.status === 404
        ? I18n.t("This backend does not serve your own map yet. It is an image that has to be rebuilt after an update: docker compose up -d --build backend.")
        : I18n.t("Your map could not be loaded: {message}", { message: err.message });
    } finally {
      if (requestId === this.requestId) {
        this.loading = false;
        this.render();
      }
    }
  }

  /** Move the map onto a box of reports; back onto Greece when there is none. */
  _frame(bounds) {
    this.framing = true;
    try {
      if (bounds) {
        this.map.fitBounds([[bounds.west, bounds.south], [bounds.east, bounds.north]],
          { padding: FRAME_PADDING, maxZoom: FRAME_MAX_ZOOM, duration: 0 });
      } else {
        this.map.fitBounds(GREECE_BOUNDS, { padding: 12, duration: 0 });
      }
    } finally {
      this.framing = false;
    }
  }

  // ── The map ──────────────────────────────────────────────────────────────
  /**
   * Draw the map. When the browser cannot (no WebGL 2), the section keeps
   * its table of areas and says why there is no map.
   */
  async _start() {
    const $ = this.$;
    try {
      const basemap = await probeBasemap();
      const land = basemap ? null
        : await fetch(new URL("../data/land.geojson", import.meta.url).href)
          .then((response) => (response.ok ? response.json() : null)).catch(() => null);
      $("ownMapStage").hidden = false;
      const map = new maplibregl.Map({
        container: $("ownMap"),
        style: buildStyle({
          basemap, land,
          fontsUrl: new URL("../vendor/fonts/", import.meta.url).href,
          sources: {
            // The surface: an image this module lays over the screen's area.
            "own-surface": { type: "image", url: blankImage(),
              coordinates: [[19, 42], [30, 42], [30, 34], [19, 34]] },
            "own-focus": { type: "geojson", data: EMPTY },
          },
          layers: {
            // Under the sea, like the public map's: a surface on the coast ends at the coast.
            data: [{ id: "own-heat", type: "raster", source: "own-surface",
              paint: { "raster-opacity": 1, "raster-fade-duration": 0, "raster-resampling": "linear" } }],
            lines: [
              { id: "own-focus-halo", type: "line", source: "own-focus", paint: { "line-color": "#ffffff", "line-width": 5 } },
              { id: "own-focus", type: "line", source: "own-focus", paint: { "line-color": "#004380", "line-width": 2.6 } },
            ],
            labels: [],
          },
        }),
        bounds: GREECE_BOUNDS, fitBoundsOptions: { padding: 12 },
        minZoom: 4, maxZoom: 16, renderWorldCopies: false,
        dragRotate: false, pitchWithRotate: false, touchPitch: false,
        cooperativeGestures: true,   // the page scrolls past the map; two fingers (or Ctrl) move it
        locale: I18n.mapLocale(),    // the engine's own texts ("use two fingers…") in the page's language
      });
      this.map = map;
      map.touchZoomRotate.disableRotation();
      map.keyboard.disableRotation();
      map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
      map.addControl(new maplibregl.ScaleControl({ maxWidth: 110, unit: "metric" }), "bottom-left");
      map.on("error", (event) => console.warn("My map:", event?.error?.message || event));
      await new Promise((resolve, reject) => {
        map.once("style.load", resolve);
        setTimeout(() => reject(new Error("the map style did not load")), 15000);
      });

      map.on("moveend", () => {
        if (this.framing) return;
        // The surface covers the screen's area: it follows the screen at once,
        // with the areas there are; a new zoom level then brings its own.
        this._renderSurface();
        clearTimeout(this.timer);
        this.timer = setTimeout(() => {
          if (this.payload && this._level() !== this.payload.cell.zoom) this._load();
        }, MOVE_DEBOUNCE_MS);
      });
      map.on("mousemove", (event) => this._hover(event.point, event.lngLat));
      map.on("mouseout", () => this._hideReadout());
      map.on("movestart", () => this._hideReadout());
      map.on("click", (event) => this._select(event.lngLat));
      // The box changes size with the window, and has none while another
      // section of the page is open: follow it, and frame the reports the
      // first time it is on screen.
      if (typeof ResizeObserver !== "undefined") {
        new ResizeObserver(() => {
          if (!this._visible()) return;
          map.resize();
          if (this.framedKey !== this.key && this.query) this._load();
          else this._renderSurface();
        }).observe($("ownMap"));
      }
      this.engine = "ready";
    } catch (err) {
      console.error("My map:", err);
      try { this.map?.remove(); } catch { /* it never got that far */ }
      this.map = null;
      this.engine = "failed";
      $("ownMapStage").hidden = true;
      $("ownAreasBox").open = true;
    }
  }

  /** Take the areas of the answer on screen and draw them. */
  _draw() {
    const payload = this.payload;
    const height = payload.cell.lat_deg;
    const width = payload.cell.lon_deg;
    this.areas = new Map();
    payload.areas.forEach((area) => {
      const row = Math.floor(area.lat / height);
      const column = Math.floor(area.lon / width);
      this.areas.set(`${row}:${column}`, { ...area, south: row * height, west: column * width, height, width });
    });
    this.scale = Scales.build(payload.scale);
    this.ramp = buildRamp(this.scale, payload.scale_max);
    // The areas of another zoom level are other areas: the selected one is
    // kept, with its new numbers, only while its own area is still there.
    if (this.selected && (payload.cell.zoom !== this.level || !this.areas.has(this.selected))) this.closeSelection();
    else if (this.selected) this._showDetails(this.areas.get(this.selected));
    this.level = payload.cell.zoom;
    this._renderSurface();
  }

  /** Draw the surface for what is on screen and hand it to the map. */
  _renderSurface() {
    if (!this._visible()) return;
    const map = this.map;
    const source = map.getSource("own-surface");
    if (!source) return;
    if (!this.payload || !this.areas.size) { source.updateImage({ url: blankImage() }); return; }
    const bounds = map.getBounds();
    const padLng = (bounds.getEast() - bounds.getWest()) * SURFACE_PADDING;
    const padLat = (bounds.getNorth() - bounds.getSouth()) * SURFACE_PADDING;
    const container = map.getContainer();
    const surface = drawSurface({
      canvas: this.canvas || (this.canvas = document.createElement("canvas")),
      box: [bounds.getWest() - padLng, bounds.getSouth() - padLat, bounds.getEast() + padLng, bounds.getNorth() + padLat],
      screenWidth: container.clientWidth * (1 + 2 * SURFACE_PADDING),
      screenHeight: container.clientHeight * (1 + 2 * SURFACE_PADDING),
      areas: this.areas,
      areaWidthDeg: this.payload.cell.lon_deg,
      reference: this.payload.density_reference,
      ramp: this.ramp,
      whole: true,       // one person's places stand alone: each shows for its own reports
    });
    if (surface) source.updateImage(surface);
  }

  // ── Reading an area ──────────────────────────────────────────────────────
  /**
   * The area a position means: the one it is in, or else the nearest one
   * whose surface reaches it. Null when no area with reports is that near.
   */
  _areaAt(lngLat) {
    if (!this.payload) return null;
    const { lat_deg: height, lon_deg: width } = this.payload.cell;
    const inside = `${Math.floor(lngLat.lat / height)}:${Math.floor(lngLat.lng / width)}`;
    if (this.areas.has(inside)) return { ...this.areas.get(inside), key: inside };
    // Distances in area widths; a degree of latitude is that much longer than one of longitude here.
    const stretch = width / height;
    let nearest = null;
    let least = PICK_RADIUS_AREAS;
    this.areas.forEach((area, key) => {
      const distance = Math.hypot((area.lon - lngLat.lng) / width, ((area.lat - lngLat.lat) * stretch) / width);
      if (distance < least) { least = distance; nearest = { ...area, key }; }
    });
    return nearest;
  }

  /** A mean score as a chip: the class colour as a dot, beside the text. */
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
    return index === this.scale.count - 1 ? I18n.t("{low} to {high}", { low, high: this.payload.scale_max })
      : I18n.t("{low} to under {high}", { low, high: this.scale.edges[index] });
  }

  _hover(point, lngLat) {
    const area = this._areaAt(lngLat);
    this.map.getCanvas().style.cursor = area ? "pointer" : "";
    // What the details under the map already say does not get a second box.
    if (!area || this.selected === area.key) { this._hideReadout(); return; }
    const value = el("span", "hover-value");
    value.append(el("strong", null, formatScore(area.mean)), I18n.t(" of {max}, mean score ", { max: this.payload.scale_max }),
      this._chip(area.mean, this._className(area.mean)));
    const box = this.$("ownMapReadout");
    box.textContent = "";
    box.append(
      el("span", "hover-label", I18n.t("{measure} · area of about {size}",
        { measure: this.payload.measure_label, size: formatLength(this.payload.cell.approx_m) })),
      el("span", "hover-title", I18n.t("{reports} on {days}", { reports: reportsText(area.n), days: daysText(area.days) })),
      value,
      el("span", "hover-note", I18n.t("highest {score} · click for more", { score: formatScore(area.max) })));
    box.hidden = false;
    // Beside the pointer, on the side that has room.
    const stage = this.$("ownMapStage");
    let left = point.x + 16;
    let top = point.y + 16;
    if (left + box.offsetWidth > stage.clientWidth - 8) left = point.x - box.offsetWidth - 12;
    if (top + box.offsetHeight > stage.clientHeight - 8) top = point.y - box.offsetHeight - 12;
    box.style.transform = `translate(${Math.max(8, Math.round(left))}px, ${Math.max(8, Math.round(top))}px)`;
  }

  _hideReadout() {
    this.$("ownMapReadout").hidden = true;
  }

  _select(lngLat) {
    const area = this._areaAt(lngLat);
    if (!area) { this.closeSelection(); return; }
    this._hideReadout();
    this.selected = area.key;
    this._showDetails(area);
  }

  /** Mark an area on the map and write what is known about it under the map. */
  _showDetails(area) {
    const $ = this.$;
    const payload = this.payload;
    const { south, west, height, width } = area;
    this.map.getSource("own-focus")?.setData({
      type: "Feature", properties: {},
      geometry: { type: "Polygon", coordinates: [[
        [west, south], [west + width, south], [west + width, south + height], [west, south + height], [west, south],
      ]] },
    });

    $("ownAreaTitle").textContent = I18n.t("{reports} on {days} in the marked area",
      { reports: reportsText(area.n), days: daysText(area.days) });
    const figures = $("ownAreaFigures");
    figures.textContent = "";
    const figure = (label, value, note) => {
      const item = el("div", "figure");
      const dd = el("dd", "figure-value");
      dd.append(value);
      item.append(el("dt", null, label), dd);
      if (note) item.appendChild(el("dd", "figure-note", note));
      figures.appendChild(item);
    };
    figure(I18n.t("Mean score"), this._chip(area.mean, `${formatScore(area.mean)} / ${payload.scale_max}`), this._className(area.mean));
    figure(I18n.t("Highest"), `${formatScore(area.max)} / ${payload.scale_max}`, I18n.t("on {day}", { day: this.formatDay(area.max_day) }));
    figure(I18n.t("Days with a report"), wholeFormat.format(area.days),
      area.days > 1 ? I18n.t("{from} to {to}", { from: this.formatDay(area.first_day), to: this.formatDay(area.last_day) })
        : this.formatDay(area.first_day));
    figure(I18n.t("Days at {threshold} or more", { threshold: payload.threshold }), wholeFormat.format(area.symptom_days),
      I18n.tn("of {n} day", "of {n} days", area.days));

    const size = formatLength(payload.cell.approx_m);
    const about = {
      measure: payload.measure_label, span: this.formatSpan(payload.from, payload.to), size,
      position: formatPosition(area.lat, area.lon),
    };
    let note = area.city
      ? I18n.t("{measure}, {span}. An area of about {size} × {size} around {position}; the nearest collected city is {city}.",
        { ...about, city: I18n.t(area.city) })
      : I18n.t("{measure}, {span}. An area of about {size} × {size} around {position}.", about);
    if (area.by_city) {
      note += area.by_city === area.n
        ? (area.n === 1 ? I18n.t(" This report was placed by picking a city: it sits at the city's reference point, not where you were.")
          : I18n.t(" These reports were placed by picking a city: they sit at the city's reference point, not where you were."))
        : I18n.tn(" {n} of these reports was placed by picking a city, at the city's reference point.",
          " {n} of these reports were placed by picking a city, at the city's reference point.", area.by_city);
    }
    $("ownAreaNote").textContent = note;
    $("ownArea").hidden = false;
  }

  closeSelection() {
    this.selected = null;
    this.$("ownArea").hidden = true;
    this.map?.getSource("own-focus")?.setData(EMPTY);
  }

  // ── Around the map: the sentence above it, the legend, the table ─────────
  render() {
    this._renderStatus();
    this._renderSummary();
    this._renderLegend();
    this._renderTable();
  }

  _renderStatus() {
    const $ = this.$;
    const payload = this.payload;
    let text = "";
    if (this.error) text = this.error;
    else if (this.loading && !payload) text = I18n.t("Loading your map…");
    else if (payload && !payload.reports.total) {
      text = payload.reports.placed
        ? I18n.t("No report of this period answers this question, so there is nothing to place on the map. The form has asked it since December 2026.")
        : I18n.t("No report of this period has a position to place it at.");
    }
    const status = $("ownMapStatus");
    status.textContent = text;
    status.hidden = !text;
    status.classList.toggle("is-error", Boolean(this.error));
    $("ownMapStage").classList.toggle("is-refreshing", this.loading);
    $("ownMapMissing").hidden = this.engine !== "failed";
  }

  _renderSummary() {
    const payload = this.payload;
    const sub = this.$("ownMapSub");
    if (!payload) { sub.textContent = ""; return; }
    const reports = payload.reports;
    if (!reports.total) { sub.textContent = `${payload.measure_label}, ${this.formatSpan(payload.from, payload.to)}.`; return; }
    let text = I18n.t("{measure}, {span}: {reports} in {areas} of about {size}.", {
      measure: payload.measure_label, span: this.formatSpan(payload.from, payload.to),
      reports: reportsText(reports.total), areas: areasText(payload.areas.length), size: formatLength(payload.cell.approx_m),
    });
    // The reports of the period that are not on the map, and why.
    const unanswered = reports.placed - reports.total;
    const unplaced = reports.period - reports.placed;
    const left = [];
    if (unanswered > 0) left.push(I18n.tn("{n} does not answer this question", "{n} do not answer this question", unanswered));
    if (unplaced > 0) left.push(I18n.tn("{n} has no position", "{n} have no position", unplaced));
    if (left.length) text += I18n.t(" Not on the map: {list}.", { list: left.join(", ") });
    sub.textContent = text;
  }

  _renderLegend() {
    const $ = this.$;
    const payload = this.payload;
    // The legend explains the surface: without a map there is none to explain.
    const shown = Boolean(payload && payload.reports.total && this.scale && this.engine === "ready");
    $("ownMapLegend").hidden = !shown;
    $("ownMapNote").hidden = !shown;
    if (!shown) return;
    $("ownLegendTitle").textContent = I18n.t("{measure}: mean score, 0 to {max}", { measure: payload.measure_label, max: payload.scale_max });
    $("ownRampBar").style.background = this.ramp.css;
    const ticks = $("ownRampTicks");
    ticks.textContent = "";
    [0, ...this.scale.edges, payload.scale_max].forEach((value) => {
      const tick = el("span", "crowd-ramp-tick", String(value));
      tick.style.left = `${(value / payload.scale_max) * 100}%`;
      ticks.appendChild(tick);
    });
    // Density: one colour at the opacity of 1 report, a few, and a solid area.
    const reference = Math.max(2, payload.density_reference);
    const steps = [...new Set([1, Math.max(2, Math.round(Math.sqrt(reference))), reference])];
    const sample = this.scale.colours[Math.min(2, this.scale.count - 1)];
    const density = $("ownDensity");
    density.textContent = "";
    steps.forEach((n, index) => {
      const item = el("span", "density-step");
      const swatch = el("span", "density-swatch");
      swatch.style.background = sample;
      swatch.style.opacity = String(areaOpacity(n, reference));
      item.append(swatch, el("span", "density-label", index === steps.length - 1 ? `${wholeFormat.format(n)}+` : wholeFormat.format(n)));
      density.appendChild(item);
    });
    const smallest = formatLength(payload.smallest_cell_m);
    $("ownMapNote").textContent = [
      I18n.t("Colour: the mean score of your reports around a place. Opacity: how many of them are around it " +
        "(solid from about {n} in an area). Neighbouring areas are blended into one surface.", { n: wholeFormat.format(reference) }),
      payload.cell.zoom < MAX_LEVEL ? I18n.t("Zoom in for smaller areas, down to about {size}.", { size: smallest })
        : I18n.t("These are the smallest areas, about {size}.", { size: smallest }),
      I18n.t("Only you see this map: the public map never shows an area smaller than 445 m, or a single report."),
    ].join(" ");
  }

  _renderTable() {
    const $ = this.$;
    const payload = this.payload;
    const box = $("ownAreasBox");
    const shown = Boolean(payload && payload.areas.length);
    box.hidden = !shown;
    if (!shown) return;
    const table = $("ownAreasTable");
    const head = table.tHead.rows[0];
    head.textContent = "";
    [I18n.t("Nearest city"), I18n.t("Centre of the area"), I18n.t("Reports"), I18n.t("Days"), I18n.t("Mean"), I18n.t("Highest"),
      I18n.t("Days at {threshold} or more", { threshold: payload.threshold }), I18n.t("First"), I18n.t("Last")]
      .forEach((title, index) => {
        const cell = el("th", index > 1 && index < 7 ? "is-number" : null, title);
        cell.scope = "col";
        head.appendChild(cell);
      });
    const body = table.tBodies[0];
    body.textContent = "";
    payload.areas.slice(0, TABLE_MAX_ROWS).forEach((area) => {
      const row = el("tr");
      const city = el("th", null, area.city ? I18n.t(area.city) : "—");
      city.scope = "row";
      const mean = el("td", "is-number");
      mean.appendChild(this._chip(area.mean));
      row.append(city, el("td", "mono", formatPosition(area.lat, area.lon)),
        el("td", "is-number", wholeFormat.format(area.n)), el("td", "is-number", wholeFormat.format(area.days)),
        mean, el("td", "is-number", formatScore(area.max)), el("td", "is-number", wholeFormat.format(area.symptom_days)),
        el("td", null, this.formatDay(area.first_day)), el("td", null, this.formatDay(area.last_day)));
      body.appendChild(row);
    });
    const size = formatLength(payload.cell.approx_m);
    $("ownAreasNote").textContent = I18n.t("Areas of about {size} × {size}, the one with the most reports first", { size }) +
      (payload.areas.length > TABLE_MAX_ROWS
        ? I18n.t("; the first {shown} of {total}.", { shown: TABLE_MAX_ROWS, total: wholeFormat.format(payload.areas.length) }) : ".") +
      (this.engine === "ready" ? I18n.t(" The table follows the zoom of the map.") : "");
  }
}
