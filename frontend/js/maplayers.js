/**
 * maplayers.js — the data layers of the map: one frame, three ways to see it.
 *
 * The backend serves a frame as one value per cell of the 0.1° grid and one
 * per prefecture (GET /api/env/grid/hourly, /daily). This module owns the
 * MapLibre sources and layers that draw it, and switches between three views:
 *
 * - **Prefectures** ("regions"): every prefecture (νομός) is filled with the
 *   colour of its own value, the average of the cells over its land, as the
 *   backend computed it. Borders between prefectures are drawn on top.
 * - **Grid cells** ("cells"): every cell is a square in the colour of its
 *   value. This is the data exactly as stored, with nothing in between.
 * - **Smooth** ("smooth"): filled contours. The lines where the value
 *   crosses a class edge are found by interpolating linearly between the
 *   centres of neighbouring cells (marching squares, vendor/d3), so the
 *   field looks continuous while every colour still stops at a published
 *   threshold. The interpolation is drawing, not data: readouts in this
 *   view show the cell's own value, as in the cell view.
 *
 * All three use the same flat colour per class (js/scales.js): there is no
 * gradient inside a class, so the place where a colour changes is always a
 * class edge. The cell grid can be drawn over any view (`setGridLines`), to
 * show the resolution the values really have.
 *
 * Geometry notes:
 *
 * - The prefecture polygons (data/regions.geojson) run a few kilometres into
 *   the sea, the cells are squares that cross coasts and borders, and the
 *   contours run a cell past the last value. The basemap draws the sea on
 *   top of all of them (js/mapstyle.js), and `mask-outside` (the inverse of
 *   data/greece-outline.geojson) covers what would colour another country.
 * - Colours are set through feature state, so a new frame repaints the
 *   polygons that are already on the GPU instead of sending them again.
 *
 * `window.d3` (d3-array + d3-contour) must be loaded before this module is
 * used for the smooth view; without it that view is simply not offered.
 */
import { COLOURS, FONTS, inverseOf } from "./mapstyle.js";

export const VIEWS = ["regions", "cells", "smooth"];

const EMPTY = { type: "FeatureCollection", features: [] };
const TRANSPARENT = "rgba(0, 0, 0, 0)";
//: Ink of outlines drawn over the data (hover) and of the selection.
const INK = "#1f2a33";
const ACCENT = "#004380";
//: Stands for "below every edge" where the contouring needs a finite number.
const FLOOR = -1e30;

const visibility = (on) => (on ? "visible" : "none");

/** The square of one grid cell as a GeoJSON ring. */
function cellRing(grid, cell) {
  const size = grid.cell_size_deg;
  const south = +(grid.lat_min + cell[0] * size).toFixed(5);
  const west = +(grid.lon_min + cell[1] * size).toFixed(5);
  const north = +(south + size).toFixed(5);
  const east = +(west + size).toFixed(5);
  return [[west, south], [east, south], [east, north], [west, north], [west, south]];
}

/** Every cell of the grid as a polygon whose id is its position in a frame. */
function cellsGeoJson(grid) {
  return {
    type: "FeatureCollection",
    features: grid.cells.map((cell, index) => ({
      type: "Feature", id: index, properties: { land: cell[2] ? 1 : 0 },
      geometry: { type: "Polygon", coordinates: [cellRing(grid, cell)] },
    })),
  };
}

/** One point per prefecture, where its name goes. */
/**
 * The name a prefecture's label shows. On a Greek page the Greek name, in
 * capitals as Greek writes them: without the accent (the style's own
 * "uppercase" would keep it).
 */
function labelOf(properties) {
  if (I18n.pageLang() !== "el" || !properties.name_el) return properties.name;
  return properties.name_el.normalize("NFD").replace(/\u0301/g, "").normalize("NFC").toUpperCase();
}

function regionLabelsGeoJson(regions) {
  if (!regions) return EMPTY;
  return {
    type: "FeatureCollection",
    features: regions.features.filter((f) => Array.isArray(f.properties.label)).map((f) => ({
      type: "Feature", id: f.id,
      properties: { name: f.properties.name, name_el: f.properties.name_el, label: labelOf(f.properties) },
      geometry: { type: "Point", coordinates: f.properties.label },
    })),
  };
}

/**
 * The page's sources, for the style.
 * @param {{grid: Object, regions: ?Object, borders: ?Object, outline: ?Object}} geo
 */
export function dataSources({ grid, regions, borders, outline }) {
  return {
    regions: { type: "geojson", data: regions || EMPTY },
    "region-borders": { type: "geojson", data: borders || EMPTY },
    "region-labels": { type: "geojson", data: regionLabelsGeoJson(regions) },
    cells: { type: "geojson", data: cellsGeoJson(grid), tolerance: 0 },
    contours: { type: "geojson", data: EMPTY, tolerance: 0.15 },
    "mask-outside": { type: "geojson", data: outline ? inverseOf(outline) : EMPTY },
    focus: { type: "geojson", data: EMPTY },
    obstacles: { type: "geojson", data: EMPTY },
  };
}

/** The page's layers for the three slots of the style (js/mapstyle.js). */
export function dataLayers() {
  const state = (name) => ["boolean", ["feature-state", name], false];
  const zoom = (...stops) => ["interpolate", ["linear"], ["zoom"], ...stops];
  // A border between two administrative regions is drawn heavier than one
  // between two prefectures of the same region.
  const byKind = (region, prefecture) => ["case", ["==", ["get", "kind"], "region"], region, prefecture];
  return {
    data: [
      { id: "regions-fill", type: "fill", source: "regions",
        paint: { "fill-color": TRANSPARENT, "fill-antialias": true } },
      { id: "regions-hover-fill", type: "fill", source: "regions",
        paint: { "fill-color": INK, "fill-opacity": ["case", state("hover"), 0.1, 0] } },
      // Squares that share edges: without antialiasing they meet exactly,
      // with it a hairline of the background would show between two cells.
      { id: "cells-fill", type: "fill", source: "cells", layout: { visibility: "none" },
        paint: { "fill-color": TRANSPARENT, "fill-antialias": false } },
      { id: "contours-fill", type: "fill", source: "contours", layout: { visibility: "none" },
        paint: { "fill-color": TRANSPARENT, "fill-antialias": true } },
      { id: "cells-lines", type: "line", source: "cells", layout: { visibility: "none" }, minzoom: 5,
        paint: { "line-color": "rgba(31, 42, 51, 0.22)", "line-width": zoom(5, 0.25, 7, 0.6, 10, 1) } },
      { id: "mask-outside", type: "fill", source: "mask-outside",
        paint: { "fill-color": COLOURS.land, "fill-antialias": true } },
      // Under the sea, so the part of a prefecture's outline that lies
      // offshore (its polygon is grown into the sea) is never seen.
      { id: "regions-hover-line", type: "line", source: "regions",
        layout: { "line-join": "round" },
        paint: { "line-color": INK, "line-width": zoom(5, 1.4, 9, 2.4),
          "line-opacity": ["case", state("hover"), 0.85, 0] } },
      { id: "regions-selected-line", type: "line", source: "regions",
        layout: { "line-join": "round" },
        paint: { "line-color": ACCENT, "line-width": zoom(5, 2.2, 9, 3.4),
          "line-opacity": ["case", state("selected"), 1, 0] } },
    ],
    lines: [
      { id: "region-borders-casing", type: "line", source: "region-borders",
        layout: { "line-join": "round", "line-cap": "round" },
        paint: { "line-color": "rgba(31, 42, 51, 0.22)", "line-width": zoom(5, byKind(1.9, 1.4), 9, byKind(3.4, 2.6)) } },
      { id: "region-borders", type: "line", source: "region-borders",
        layout: { "line-join": "round", "line-cap": "round" },
        paint: { "line-color": "#ffffff", "line-width": zoom(5, byKind(0.9, 0.5), 9, byKind(1.8, 1.1)) } },
      { id: "focus-cell-halo", type: "line", source: "focus",
        paint: { "line-color": "#ffffff", "line-width": ["case", ["==", ["get", "kind"], "selected"], 5, 3.5] } },
      { id: "focus-cell", type: "line", source: "focus",
        paint: { "line-color": ["case", ["==", ["get", "kind"], "selected"], ACCENT, INK],
          "line-width": ["case", ["==", ["get", "kind"], "selected"], 2.6, 1.5] } },
    ],
    labels: [
      // A name may move a little above or below its point when something is
      // in the way (the marker of a collected city, most often), but never
      // sideways: beside its point it would sit on the neighbour's land.
      { id: "region-labels", type: "symbol", source: "region-labels", minzoom: 5.6,
        layout: {
          "text-field": ["get", "label"], "text-font": [FONTS.bold],
          "text-size": zoom(5.6, 9.5, 7, 11.5, 9, 14.5), "text-transform": "uppercase",
          "text-letter-spacing": 0.07, "text-max-width": 7, "text-padding": 3,
          "text-variable-anchor": ["center", "top", "bottom"],
          "text-radial-offset": 0.8, "text-justify": "center",
        },
        paint: { "text-color": "#22313f", "text-halo-color": "rgba(255, 255, 255, 0.9)",
          "text-halo-width": 1.5 } },
      // Nothing is drawn by this layer. The page's markers are HTML elements
      // above the map, which the label placement cannot see; an invisible
      // letter at each marker reserves its place, so that no name is put
      // under a marker. Last in the style: the first to be placed.
      { id: "obstacles", type: "symbol", source: "obstacles",
        layout: { "text-field": "M", "text-font": [FONTS.bold], "text-size": 14,
          "text-allow-overlap": true, "text-padding": 1 },
        paint: { "text-opacity": 0 } },
    ],
  };
}

/** Ray casting: whether a point lies inside one linear ring. */
function inRing(x, y, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i, i += 1) {
    const xi = ring[i][0]; const yi = ring[i][1];
    const xj = ring[j][0]; const yj = ring[j][1];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

/** Bounding box [west, south, east, north] of polygons (arrays of rings). */
function boundsOf(polygons) {
  let west = Infinity; let south = Infinity; let east = -Infinity; let north = -Infinity;
  polygons.forEach((rings) => rings[0].forEach(([x, y]) => {
    if (x < west) west = x; if (x > east) east = x;
    if (y < south) south = y; if (y > north) north = y;
  }));
  return [west, south, east, north];
}

export class DataLayers {
  /**
   * @param {?Object} map the MapLibre map, its style built with
   *   `dataSources` and `dataLayers`; null when the browser could not create
   *   one (no WebGL 2), in which case nothing is drawn but every value can
   *   still be read (the page's lists and tables keep working)
   * @param {Object} grid the definition from GET /api/env/grid
   * @param {?Object} regions data/regions.geojson, its features in the
   *   order of the frames' `region_values`; null when it could not be loaded
   * @param {{regionView?: boolean}} [options] `regionView: false` when the
   *   backend sends no value per prefecture, so that view is not offered
   *   (the prefectures are still used to say where a point is)
   */
  constructor(map, grid, regions, { regionView = true } = {}) {
    this.map = map;
    this.grid = grid;
    this.nLat = grid.n_lat;
    this.nLon = grid.n_lon;
    this.size = grid.cell_size_deg;
    // Row-major lookup: (row * n_lon + col) -> position in a frame, or -1.
    this.lookup = new Int32Array(this.nLat * this.nLon).fill(-1);
    grid.cells.forEach((cell, index) => { this.lookup[cell[0] * this.nLon + cell[1]] = index; });

    this.regions = (regions?.features || []).map((feature) => {
      const polygons = feature.geometry.type === "Polygon"
        ? [feature.geometry.coordinates] : feature.geometry.coordinates;
      return { id: feature.id, properties: feature.properties, polygons, bounds: boundsOf(polygons),
        parts: polygons.map((rings) => ({ rings, bounds: boundsOf([rings]) })) };
    });

    this.regionView = Boolean(regionView) && this.regions.length > 0;
    this.view = this.regionView ? "regions" : "cells";
    this.gridLines = false;
    this.scale = null;
    this.values = null;          // Float32Array, NaN where missing
    this.regionValues = null;    // (number|null)[] in prefecture order
    this.cellClasses = null;     // what the cell polygons currently show
    this.painted = { regions: false, cells: false, smooth: false };
    this.hovered = { cell: null, region: null };
    this.selected = { cell: null, region: null };
  }

  get hasContours() { return typeof window.d3 !== "undefined" && typeof window.d3.contours === "function"; }

  /** The views this page can show, in menu order. */
  availableViews() {
    return VIEWS.filter((view) =>
      (view !== "regions" || this.regionView) && (view !== "smooth" || this.hasContours));
  }

  // ── What is drawn ───────────────────────────────────────────────────────
  /**
   * Show a frame of one variable.
   * @param {Object} scale the variable's classes and colours (`Scales.build`)
   * @param {?Array<?number>} values one value per cell (null for missing),
   *   or null for "nothing to show"
   * @param {?Array<?number>} [regionValues] one value per prefecture, or null
   */
  show(scale, values, regionValues = null) {
    if (scale !== this.scale) {
      this.scale = scale;
      this._applyScale();
    }
    this._setValues(values, regionValues);
    this._paint();
  }

  /** Empty the map: there is no frame for the chosen time. */
  clearFrame() {
    this._setValues(null, null);
    this._paint();
  }

  /** Point the fill colours at the classes of the current scale. */
  _applyScale() {
    if (!this.map) return;
    const byClass = (input) => {
      const expression = ["match", input];
      this.scale.colours.forEach((colour, index) => expression.push(index, colour));
      expression.push(TRANSPARENT);
      return expression;
    };
    const fromState = byClass(["coalesce", ["feature-state", "cls"], -1]);
    this.map.setPaintProperty("regions-fill", "fill-color", fromState);
    this.map.setPaintProperty("cells-fill", "fill-color", fromState);
    this.map.setPaintProperty("contours-fill", "fill-color", byClass(["get", "cls"]));
  }

  _setValues(values, regionValues) {
    if (values) {
      const array = new Float32Array(values.length);
      for (let i = 0; i < values.length; i += 1) {
        const v = values[i];
        array[i] = v === null || v === undefined ? NaN : v;
      }
      this.values = array;
    } else {
      this.values = null;
    }
    this.regionValues = regionValues && regionValues.length === this.regions.length ? regionValues : null;
    this.painted = { regions: false, cells: false, smooth: false };
  }

  /** Switch between "regions", "cells" and "smooth". */
  setView(view) {
    if (!this.availableViews().includes(view)) return;
    this.view = view;
    const map = this.map;
    if (!map) return;
    map.setLayoutProperty("regions-fill", "visibility", visibility(view === "regions"));
    map.setLayoutProperty("regions-hover-fill", "visibility", visibility(view === "regions"));
    map.setLayoutProperty("cells-fill", "visibility", visibility(view === "cells"));
    map.setLayoutProperty("contours-fill", "visibility", visibility(view === "smooth"));
    map.setLayoutProperty("region-labels", "visibility", visibility(view === "regions"));
    this._applyGridLines();
    this._paint();
  }

  /**
   * Say where the page's markers are, so that no label is placed under one.
   * @param {Array<[number, number]>} points [lng, lat] of every marker
   */
  setObstacles(points) {
    this.map?.getSource("obstacles")?.setData({
      type: "FeatureCollection",
      features: points.map((point) => ({
        type: "Feature", properties: {}, geometry: { type: "Point", coordinates: point },
      })),
    });
  }

  /** Draw the outline of every cell over the current view, or not. */
  setGridLines(on) {
    this.gridLines = Boolean(on);
    this._applyGridLines();
  }

  _applyGridLines() {
    if (this.map) this.map.setLayoutProperty("cells-lines", "visibility", visibility(this.gridLines));
  }

  /** Bring the layer of the current view up to date with the frame. */
  _paint() {
    if (!this.scale || !this.map) return;
    if (this.view === "regions" && !this.painted.regions) this._paintRegions();
    if (this.view === "cells" && !this.painted.cells) this._paintCells();
    if (this.view === "smooth" && !this.painted.smooth) this._paintContours();
  }

  _paintRegions() {
    this.regions.forEach((region, index) => {
      const value = this.regionValues ? this.regionValues[index] : null;
      const cls = this.scale.classOf(value);
      this.map.setFeatureState({ source: "regions", id: region.id }, { cls: cls === null ? -1 : cls });
    });
    this.painted.regions = true;
  }

  _paintCells() {
    const count = this.grid.cells.length;
    const next = new Int8Array(count).fill(-1);
    if (this.values) {
      for (let i = 0; i < count; i += 1) {
        const cls = this.scale.classOf(this.values[i]);
        next[i] = cls === null ? -1 : cls;
      }
    }
    // Only the cells whose class changed are touched: between two hours of
    // a quiet field that is a small part of the grid.
    const previous = this.cellClasses;
    for (let i = 0; i < count; i += 1) {
      if (!previous || previous[i] !== next[i]) {
        this.map.setFeatureState({ source: "cells", id: i }, { cls: next[i] });
      }
    }
    this.cellClasses = next;
    this.painted.cells = true;
  }

  _paintContours() {
    const source = this.map.getSource("contours");
    if (!source) return;
    source.setData(this.values && this.hasContours ? this._contours() : EMPTY);
    this.painted.smooth = true;
  }

  /**
   * Filled contours of the frame: for every class, the area where the
   * interpolated value reaches the class's lower edge. The features are in
   * class order, so each is drawn over the lower ones and what stays
   * visible of a feature is exactly its own class.
   */
  _contours() {
    const pad = 1;                       // a ring of empty cells around the grid
    const n = this.nLon + 2 * pad;
    const m = this.nLat + 2 * pad;
    const field = new Float64Array(n * m).fill(NaN);
    const sampled = new Uint8Array(n * m);
    this.grid.cells.forEach((cell, index) => {
      const at = (cell[0] + pad) * n + cell[1] + pad;
      field[at] = this.values[index];
      sampled[at] = 1;
    });
    // Carry the values one cell outwards, into cells the grid does not
    // sample (open sea, abroad), so that the fill reaches the far edge of
    // the outermost cells instead of stopping at their centres. The sea and
    // the mask cover the overshoot. A sampled cell that has no value is
    // left empty: missing data is not painted over.
    const grown = field.slice();
    for (let row = 0; row < m; row += 1) {
      for (let col = 0; col < n; col += 1) {
        const at = row * n + col;
        if (sampled[at]) continue;
        let sum = 0; let count = 0;
        for (let dr = -1; dr <= 1; dr += 1) {
          for (let dc = -1; dc <= 1; dc += 1) {
            const r = row + dr; const c = col + dc;
            if (r < 0 || c < 0 || r >= m || c >= n) continue;
            const v = field[r * n + c];
            if (v === v) { sum += v; count += 1; }   // not NaN
          }
        }
        if (count) grown[at] = sum / count;
      }
    }
    const values = Array.from(grown, (v) => (v === v ? v : -Infinity));
    const thresholds = [FLOOR, ...this.scale.edges];
    const shapes = window.d3.contours().size([n, m]).thresholds(thresholds)(values);
    const lonMin = this.grid.lon_min; const latMin = this.grid.lat_min; const size = this.size;
    const place = ([x, y]) => [+(lonMin + (x - pad) * size).toFixed(4), +(latMin + (y - pad) * size).toFixed(4)];
    return {
      type: "FeatureCollection",
      features: shapes.map((shape, cls) => ({
        type: "Feature", properties: { cls },
        geometry: { type: "MultiPolygon",
          coordinates: shape.coordinates.map((polygon) => polygon.map((ring) => ring.map(place))) },
      })).filter((feature) => feature.geometry.coordinates.length),
    };
  }

  // ── Reading values ──────────────────────────────────────────────────────
  /** The frame position of the cell containing a point, or -1. */
  indexAt(lat, lon) {
    const row = Math.floor((lat - this.grid.lat_min) / this.size + 1e-9);
    const col = Math.floor((lon - this.grid.lon_min) / this.size + 1e-9);
    if (row < 0 || col < 0 || row >= this.nLat || col >= this.nLon) return -1;
    return this.lookup[row * this.nLon + col];
  }

  /**
   * The stored value of the cell containing a point.
   * @returns {?{index: number, land: boolean, value: ?number, centre: {lat: number, lng: number}}}
   */
  cellAt(lat, lon) {
    const index = this.indexAt(lat, lon);
    if (index < 0) return null;
    const cell = this.grid.cells[index];
    const value = this.values ? this.values[index] : NaN;
    return {
      index,
      land: cell[2] !== 0,
      value: Number.isNaN(value) ? null : value,
      centre: {
        lat: this.grid.lat_min + (cell[0] + 0.5) * this.size,
        lng: this.grid.lon_min + (cell[1] + 0.5) * this.size,
      },
    };
  }

  /** Whether the point lies on a cell the grid samples. */
  covers(lat, lon) { return this.indexAt(lat, lon) >= 0; }

  /** The position (in prefecture order) of the prefecture under a point, or null. */
  regionAt(lng, lat) {
    for (let index = 0; index < this.regions.length; index += 1) {
      const region = this.regions[index];
      const [west, south, east, north] = region.bounds;
      if (lng < west || lng > east || lat < south || lat > north) continue;
      for (const part of region.parts) {
        const b = part.bounds;
        if (lng < b[0] || lng > b[2] || lat < b[1] || lat > b[3]) continue;
        if (!inRing(lng, lat, part.rings[0])) continue;
        if (part.rings.slice(1).some((hole) => inRing(lng, lat, hole))) continue;
        return index;
      }
    }
    return null;
  }

  regionValue(index) {
    return this.regionValues && index !== null && index !== undefined ? this.regionValues[index] : null;
  }

  regionProperties(index) { return this.regions[index]?.properties || null; }

  /** [[west, south], [east, north]] of a prefecture, for `map.fitBounds`. */
  regionBounds(index) {
    const b = this.regions[index]?.bounds;
    return b ? [[b[0], b[1]], [b[2], b[3]]] : null;
  }

  /**
   * How many prefectures and how many land cells fall in each class.
   * @returns {{regions: number[], cells: number[], regionsWithValue: number, cellsWithValue: number}}
   */
  classCounts() {
    const size = this.scale ? this.scale.count : 0;
    const regions = new Array(size).fill(0);
    const cells = new Array(size).fill(0);
    let regionsWithValue = 0; let cellsWithValue = 0;
    if (this.scale && this.regionValues) {
      this.regionValues.forEach((value) => {
        const cls = this.scale.classOf(value);
        if (cls !== null) { regions[cls] += 1; regionsWithValue += 1; }
      });
    }
    if (this.scale && this.values) {
      this.grid.cells.forEach((cell, index) => {
        if (!cell[2]) return;                    // the sea ring is not land
        const cls = this.scale.classOf(this.values[index]);
        if (cls !== null) { cells[cls] += 1; cellsWithValue += 1; }
      });
    }
    return { regions, cells, regionsWithValue, cellsWithValue };
  }

  // ── Hover and selection ─────────────────────────────────────────────────
  _setRegionState(index, name, on) {
    if (!this.map || index === null || index === undefined || !this.regions[index]) return;
    this.map.setFeatureState({ source: "regions", id: this.regions[index].id }, { [name]: on });
  }

  /** Outline what is under the pointer: a prefecture, a cell, or nothing. */
  hover({ cell = null, region = null } = {}) {
    if (region !== this.hovered.region) {
      this._setRegionState(this.hovered.region, "hover", false);
      this._setRegionState(region, "hover", true);
      this.hovered.region = region;
    }
    if (cell !== this.hovered.cell) {
      this.hovered.cell = cell;
      this._updateFocus();
    }
  }

  /** Mark what the details panel is about. */
  select({ cell = null, region = null } = {}) {
    if (region !== this.selected.region) {
      this._setRegionState(this.selected.region, "selected", false);
      this._setRegionState(region, "selected", true);
      this.selected.region = region;
    }
    if (cell !== this.selected.cell) {
      this.selected.cell = cell;
      this._updateFocus();
    }
  }

  _updateFocus() {
    const features = [];
    const add = (index, kind) => {
      if (index === null || index === undefined || index < 0) return;
      features.push({ type: "Feature", properties: { kind },
        geometry: { type: "LineString", coordinates: cellRing(this.grid, this.grid.cells[index]) } });
    };
    if (this.hovered.cell !== this.selected.cell) add(this.hovered.cell, "hover");
    add(this.selected.cell, "selected");
    this.map?.getSource("focus")?.setData({ type: "FeatureCollection", features });
  }
}
