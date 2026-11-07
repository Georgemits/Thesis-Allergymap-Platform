/**
 * heatlayer.js — draws one grid frame as a smooth colour field over Greece.
 *
 * The backend serves a frame as one value per cell of a regular 0.1° grid
 * (GET /api/env/grid, /hourly, /daily). This file turns it into pixels:
 *
 * - `GridHeat.scale(edges)` builds the colour scale from the published
 *   thresholds the backend sends with every frame (AAAAI/NAB bands for pollen,
 *   European AQI bands for particulates): green at "low", yellow at
 *   "moderate", orange at "high", red at "very high", fading linearly in the
 *   value between one edge and the next. Below the first edge the land is a
 *   pale wash, so covered territory with nothing in the air still reads as
 *   covered, and open sea stays uncoloured.
 * - `L.gridHeatLayer(grid, options)` is a Leaflet layer with one canvas. For
 *   every screen pixel it interpolates bilinearly between the four nearest
 *   cell centres (ignoring cells without data) and clips the result to the
 *   land polygon, so the field ends at the coast instead of at a cell edge.
 *
 * Honesty rule: the interpolation is display smoothing. The data has one
 * value per cell (about 11 × 9 km); `cellAt()` returns that value, which is
 * what the readouts and the details panel show, never an interpolated one.
 */
const GridHeat = (() => {
  //: Colour of each published level, and of "extreme" (twice the top edge).
  const LEVEL_COLOURS = [
    [232, 240, 236],   // none: pale wash on land
    [46, 158, 68],     // low: green
    [242, 194, 0],     // moderate: yellow
    [242, 140, 0],     // high: orange
    [215, 48, 31],     // very high: red
    [122, 0, 0],       // beyond twice the "very high" edge: dark red
  ];
  const ALPHA_NONE = 0.42;
  const ALPHA_LEVEL = 0.8;

  /**
   * Build a colour scale from band edges.
   * @param {number[]} edges lower bounds of low / moderate / high / very high
   * @returns {{edges: number[], levels: string[], colour: function(number): number[],
   *            css: function(number): string, stops: Array}}
   */
  function scale(edges) {
    const e = edges.map(Number);
    const top = e[3] * 2;
    // Anchor values of the six colours, in value space.
    const anchors = [0, e[0], e[1], e[2], e[3], top];

    function colour(value) {
      if (value === null || value === undefined || Number.isNaN(value)) return null;
      const v = Math.max(0, value);
      let i = 0;
      while (i < 4 && v >= anchors[i + 1]) i += 1;
      const span = anchors[i + 1] - anchors[i];
      const t = span > 0 ? Math.min(1, (v - anchors[i]) / span) : 1;
      const a = LEVEL_COLOURS[i];
      const b = LEVEL_COLOURS[i + 1];
      const alpha = i === 0 ? ALPHA_NONE + (ALPHA_LEVEL - ALPHA_NONE) * t : ALPHA_LEVEL;
      return [
        Math.round(a[0] + (b[0] - a[0]) * t),
        Math.round(a[1] + (b[1] - a[1]) * t),
        Math.round(a[2] + (b[2] - a[2]) * t),
        alpha,
      ];
    }

    const css = (value) => {
      const c = colour(value);
      return c ? `rgba(${c[0]}, ${c[1]}, ${c[2]}, ${c[3].toFixed(2)})` : "transparent";
    };

    return {
      edges: e,
      levels: ["none", "low", "moderate", "high", "very high"],
      colour,
      css,
      stops: LEVEL_COLOURS.map((rgb, i) => ({ value: anchors[i], rgb })),
    };
  }

  /** Level index (0 none … 4 very high) of a value on a scale. */
  function level(edges, value) {
    if (value === null || value === undefined || Number.isNaN(value)) return null;
    let i = 0;
    edges.forEach((edge) => { if (value >= edge) i += 1; });
    return i;
  }

  return { scale, level, LEVEL_COLOURS };
})();

L.GridHeatLayer = L.Layer.extend({
  options: {
    pane: "overlayPane",
    //: Pixels per sample on large canvases (2 halves the work on phones).
    coarseAbove: 900000,
  },

  /**
   * @param {Object} grid the definition from GET /api/env/grid
   * @param {Object} [options]
   */
  initialize(grid, options) {
    L.setOptions(this, options);
    this._grid = grid;
    this._nLat = grid.n_lat;
    this._nLon = grid.n_lon;
    this._cellSize = grid.cell_size_deg;
    // Row-major lookup: (row * n_lon + col) -> index into the frame, or -1.
    this._lookup = new Int32Array(this._nLat * this._nLon).fill(-1);
    grid.cells.forEach((cell, index) => { this._lookup[cell[0] * this._nLon + cell[1]] = index; });
    this._values = null;
    this._scale = null;
    this._maskRings = null;
    this._maskGeoJson = null;
  },

  /** Show a frame. `values` is the API's list (null for missing). */
  setFrame(values, scale) {
    const array = new Float32Array(values.length);
    for (let i = 0; i < values.length; i += 1) {
      const v = values[i];
      array[i] = v === null || v === undefined ? NaN : v;
    }
    this._values = array;
    this._scale = scale;
    this.redraw();
    return this;
  },

  clearFrame() {
    this._values = null;
    this.redraw();
    return this;
  },

  /** Clip the field to a GeoJSON land polygon (Feature, FeatureCollection or geometry). */
  setMask(geojson) {
    this._maskGeoJson = geojson;
    this._maskRings = null;   // projected lazily, once a map is attached
    this.redraw();
    return this;
  },

  onAdd(map) {
    this._map = map;
    if (!this._canvas) {
      const canvas = L.DomUtil.create("canvas", "grid-heat-canvas leaflet-layer");
      canvas.style.pointerEvents = "none";
      this._canvas = canvas;
      this._offscreen = document.createElement("canvas");
    }
    if (map.options.zoomAnimation && L.Browser.any3d) {
      L.DomUtil.addClass(this._canvas, "leaflet-zoom-animated");
    }
    this.getPane().appendChild(this._canvas);
    this._reset();
  },

  onRemove() {
    L.DomUtil.remove(this._canvas);
  },

  getEvents() {
    const events = { viewreset: this._reset, moveend: this._reset, zoomend: this._reset, resize: this._reset };
    if (this._map.options.zoomAnimation && L.Browser.any3d) events.zoomanim = this._animateZoom;
    return events;
  },

  _animateZoom(e) {
    const scale = this._map.getZoomScale(e.zoom);
    const offset = this._map._latLngBoundsToNewLayerBounds(this._map.getBounds(), e.zoom, e.center).min;
    L.DomUtil.setTransform(this._canvas, offset, scale);
  },

  _reset() {
    const topLeft = this._map.containerPointToLayerPoint([0, 0]);
    L.DomUtil.setPosition(this._canvas, topLeft);
    const size = this._map.getSize();
    if (this._canvas.width !== size.x || this._canvas.height !== size.y) {
      this._canvas.width = size.x;
      this._canvas.height = size.y;
      this._offscreen.width = size.x;
      this._offscreen.height = size.y;
    }
    this.redraw();
  },

  // ── Sampling ────────────────────────────────────────────────────────────
  /** The frame index of the cell containing a point, or -1. */
  _indexAt(lat, lon) {
    const row = Math.floor((lat - this._grid.lat_min) / this._cellSize + 1e-9);
    const col = Math.floor((lon - this._grid.lon_min) / this._cellSize + 1e-9);
    if (row < 0 || col < 0 || row >= this._nLat || col >= this._nLon) return -1;
    return this._lookup[row * this._nLon + col];
  },

  /**
   * The stored value of the cell containing a point.
   * @returns {?{index: number, row: number, col: number, value: ?number,
   *             centre: {lat: number, lng: number}}}
   */
  cellAt(lat, lon) {
    const index = this._indexAt(lat, lon);
    if (index < 0) return null;
    const cell = this._grid.cells[index];
    const value = this._values ? this._values[index] : NaN;
    return {
      index,
      row: cell[0],
      col: cell[1],
      land: cell[2] !== 0,
      value: Number.isNaN(value) ? null : value,
      centre: {
        lat: this._grid.lat_min + (cell[0] + 0.5) * this._cellSize,
        lng: this._grid.lon_min + (cell[1] + 0.5) * this._cellSize,
      },
    };
  },

  /** Whether the point lies on a cell the grid samples (land or coastal ring). */
  covers(lat, lon) {
    return this._indexAt(lat, lon) >= 0;
  },

  // ── Drawing ─────────────────────────────────────────────────────────────
  redraw() {
    if (!this._map || !this._canvas) return this;
    const ctx = this._canvas.getContext("2d");
    const w = this._canvas.width;
    const h = this._canvas.height;
    ctx.clearRect(0, 0, w, h);
    if (!this._values || !this._scale || !w || !h) return this;

    const image = this._renderField(w, h);
    const off = this._offscreen.getContext("2d");
    off.clearRect(0, 0, w, h);
    off.putImageData(image, 0, 0);

    ctx.save();
    if (this._clipToLand(ctx)) ctx.clip("evenodd");
    ctx.drawImage(this._offscreen, 0, 0);
    ctx.restore();
    return this;
  },

  /** Bilinear interpolation between cell centres, into an ImageData. */
  _renderField(w, h) {
    const map = this._map;
    const step = w * h > this.options.coarseAbove ? 2 : 1;
    const image = new ImageData(w, h);
    const data = image.data;
    const values = this._values;
    const lookup = this._lookup;
    const nLat = this._nLat;
    const nLon = this._nLon;
    const latMin = this._grid.lat_min;
    const lonMin = this._grid.lon_min;
    const inv = 1 / this._cellSize;
    const colour = this._scale.colour;

    // Web Mercator is separable: longitude depends on x only, latitude on y.
    const lons = new Float64Array(w);
    for (let x = 0; x < w; x += step) lons[x] = map.containerPointToLatLng([x, 0]).lng;
    const lats = new Float64Array(h);
    for (let y = 0; y < h; y += step) lats[y] = map.containerPointToLatLng([0, y]).lat;

    const cache = new Map();   // quantised value -> rgba, saves colour() calls
    for (let y = 0; y < h; y += step) {
      const fr = (lats[y] - latMin) * inv - 0.5;
      const r0 = Math.floor(fr);
      const tr = fr - r0;
      if (r0 < -1 || r0 >= nLat) continue;
      for (let x = 0; x < w; x += step) {
        const fc = (lons[x] - lonMin) * inv - 0.5;
        const c0 = Math.floor(fc);
        if (c0 < -1 || c0 >= nLon) continue;
        const tc = fc - c0;

        let sum = 0;
        let weight = 0;
        for (let dr = 0; dr <= 1; dr += 1) {
          const r = r0 + dr;
          if (r < 0 || r >= nLat) continue;
          const wr = dr ? tr : 1 - tr;
          for (let dc = 0; dc <= 1; dc += 1) {
            const c = c0 + dc;
            if (c < 0 || c >= nLon) continue;
            const index = lookup[r * nLon + c];
            if (index < 0) continue;
            const v = values[index];
            if (v !== v) continue;   // NaN
            const wgt = wr * (dc ? tc : 1 - tc);
            sum += v * wgt;
            weight += wgt;
          }
        }
        if (weight <= 0) continue;
        const value = sum / weight;
        const key = Math.round(value * 10);
        let rgba = cache.get(key);
        if (rgba === undefined) {
          rgba = colour(key / 10);
          cache.set(key, rgba);
        }
        if (!rgba) continue;
        const alpha = Math.round(rgba[3] * 255);
        for (let dy = 0; dy < step && y + dy < h; dy += 1) {
          let p = ((y + dy) * w + x) * 4;
          for (let dx = 0; dx < step && x + dx < w; dx += 1) {
            data[p] = rgba[0]; data[p + 1] = rgba[1]; data[p + 2] = rgba[2]; data[p + 3] = alpha;
            p += 4;
          }
        }
      }
    }
    return image;
  },

  /** Project the land rings once (world pixels at zoom 0). */
  _projectMask() {
    const rings = [];
    const addPolygon = (polygon) => polygon.forEach((ring) => {
      rings.push(ring.map(([lng, lat]) => this._map.project([lat, lng], 0)));
    });
    const addGeometry = (geometry) => {
      if (!geometry) return;
      if (geometry.type === "Polygon") addPolygon(geometry.coordinates);
      else if (geometry.type === "MultiPolygon") geometry.coordinates.forEach(addPolygon);
      else if (geometry.type === "GeometryCollection") geometry.geometries.forEach(addGeometry);
    };
    const g = this._maskGeoJson;
    if (g.type === "FeatureCollection") g.features.forEach((f) => addGeometry(f.geometry));
    else if (g.type === "Feature") addGeometry(g.geometry);
    else addGeometry(g);
    this._maskRings = rings;
  },

  /** Trace the land outline in container pixels; false when there is no mask. */
  _clipToLand(ctx) {
    if (!this._maskGeoJson) return false;
    if (!this._maskRings) this._projectMask();
    const map = this._map;
    const scale = map.getZoomScale(map.getZoom(), 0);
    const origin = map.getPixelOrigin();
    const shift = map.layerPointToContainerPoint([0, 0]);
    const ox = origin.x - shift.x;
    const oy = origin.y - shift.y;
    const w = this._canvas.width;
    const h = this._canvas.height;

    ctx.beginPath();
    this._maskRings.forEach((ring) => {
      let lastX = NaN;
      let lastY = NaN;
      let minX = Infinity; let maxX = -Infinity; let minY = Infinity; let maxY = -Infinity;
      const pts = [];
      for (let i = 0; i < ring.length; i += 1) {
        const x = ring[i].x * scale - ox;
        const y = ring[i].y * scale - oy;
        // Drop vertices that land on the same pixel as the previous one.
        if (Math.abs(x - lastX) < 0.5 && Math.abs(y - lastY) < 0.5) continue;
        pts.push(x, y);
        lastX = x; lastY = y;
        if (x < minX) minX = x; if (x > maxX) maxX = x; if (y < minY) minY = y; if (y > maxY) maxY = y;
      }
      // Rings entirely off-screen contribute nothing to the clip.
      if (maxX < -2 || minX > w + 2 || maxY < -2 || minY > h + 2 || pts.length < 6) return;
      ctx.moveTo(pts[0], pts[1]);
      for (let i = 2; i < pts.length; i += 2) ctx.lineTo(pts[i], pts[i + 1]);
      ctx.closePath();
    });
    return true;
  },
});

L.gridHeatLayer = (grid, options) => new L.GridHeatLayer(grid, options);
