/**
 * mapstyle.js — the basemap under and over the data layers of the map.
 *
 * The map is drawn by MapLibre GL JS (vendor/maplibre-gl). A MapLibre style
 * is an ordered list of layers; this module builds that list around three
 * slots the page fills with its own layers (js/maplayers.js):
 *
 *     background (land)
 *     ── data slot ──   prefecture / cell / contour fills, the grid lines
 *     sea               drawn ON TOP of the fills
 *     rivers, roads, country borders
 *     ── line slot ──   prefecture borders, the outline of the selection
 *     place names
 *     ── label slot ──  prefecture names
 *
 * Drawing the sea above the data is what makes the coast exact: the fills
 * come from generalised boundaries and from 0.1° squares, and both simply
 * run out under the sea, which is cut from OpenStreetMap's own coastline.
 *
 * Two basemaps, chosen once when the page loads:
 *
 * - **Vector tiles** (the normal case): OpenStreetMap data in the
 *   OpenMapTiles schema, served by OpenFreeMap's public instance, which
 *   needs no key and allows custom styles (https://openfreemap.org). Only
 *   the tiles come from there. The style is this file: a quiet, almost
 *   colourless base, so that the only colour on the map is the data.
 * - **Fallback**, when the tile server cannot be reached (offline, blocked,
 *   down): land and sea are drawn from `data/land.geojson`, the same
 *   generalised boundaries the prefectures come from. Everything the page
 *   does still works; only roads and place names other than the
 *   prefectures' are missing. `probeBasemap()` decides between the two with
 *   one request and a short timeout, so a dead tile server costs the page
 *   a few seconds once instead of an empty map.
 *
 * Text is drawn with the style's `font-faces`: the font files in
 * vendor/fonts (Montserrat for Latin, Manrope for Greek, the faces of the
 * rest of the site), rendered by the browser itself. No glyph server is
 * involved, so labels look the same in both basemaps.
 */

/** TileJSON of OpenFreeMap's planet tiles (OpenMapTiles schema). */
export const BASEMAP_TILEJSON_URL = "https://tiles.openfreemap.org/planet";
/** How long the page waits for the tile server before using the fallback. */
export const BASEMAP_TIMEOUT_MS = 4000;

export const BASEMAP_ATTRIBUTION =
  '<a href="https://openfreemap.org" target="_blank" rel="noopener">OpenFreeMap</a> ' +
  '<a href="https://www.openmaptiles.org/" target="_blank" rel="noopener">© OpenMapTiles</a> ' +
  'Data from <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>';

/** The basemap's few colours. The data scales (js/scales.js) are the rest. */
export const COLOURS = {
  land: "#f3f4f2",
  sea: "#a9c8de",
  coast: "#6f93b0",
  river: "#a9c8de",
  roadCasing: "rgba(72, 88, 104, 0.28)",
  road: "rgba(255, 255, 255, 0.82)",
  border: "#7c8894",
  label: "#2c3944",
  labelMinor: "#4a5864",
  labelCountry: "#7c8894",
  labelWater: "#2f5d82",
  halo: "rgba(255, 255, 255, 0.92)",
};

/** Font names used in `text-font`, each declared in the style's `font-faces`. */
export const FONTS = { regular: "Map Regular", bold: "Map Bold", italic: "Map Italic" };

// Unicode ranges of the vendored subsets, as their publisher (Fontsource)
// declares them for the web.
const LATIN = ["U+0000-00FF", "U+0131", "U+0152-0153", "U+02BB-02BC", "U+02C6", "U+02DA", "U+02DC",
  "U+0304", "U+0308", "U+0329", "U+2000-206F", "U+20AC", "U+2122", "U+2191", "U+2193", "U+2212",
  "U+2215", "U+FEFF", "U+FFFD"];
const LATIN_EXT = ["U+0100-02BA", "U+02BD-02C5", "U+02C7-02CC", "U+02CE-02D7", "U+02DD-02FF",
  "U+1D00-1DBF", "U+1E00-1E9F", "U+1EF2-1EFF", "U+2020", "U+20A0-20AB", "U+20AD-20C0", "U+2113",
  "U+2C60-2C7F", "U+A720-A7FF"];
const GREEK = ["U+0370-0377", "U+037A-037F", "U+0384-038A", "U+038C", "U+038E-03A1", "U+03A3-03FF"];

/**
 * The style's `font-faces`: which font file draws which characters.
 * @param {string} base absolute URL of vendor/fonts/ (with the slash)
 */
export function fontFaces(base) {
  const face = (file, range) => ({ url: `${base}${file}.woff2`, "unicode-range": range });
  return {
    [FONTS.regular]: [
      face("montserrat-latin-500-normal", LATIN),
      face("montserrat-latin-ext-500-normal", LATIN_EXT),
      face("manrope-greek-500-normal", GREEK),
    ],
    [FONTS.bold]: [
      face("montserrat-latin-600-normal", LATIN),
      face("montserrat-latin-ext-600-normal", LATIN_EXT),
      face("manrope-greek-600-normal", GREEK),
    ],
    [FONTS.italic]: [
      face("montserrat-latin-500-italic", LATIN),
      face("montserrat-latin-ext-500-italic", LATIN_EXT),
      face("manrope-greek-500-normal", GREEK),
    ],
  };
}

/**
 * Ask the tile server for its TileJSON, giving up after a short while.
 * @param {string} [url]
 * @param {number} [timeoutMs]
 * @returns {Promise<?Object>} the TileJSON (with a `tiles` array), or null
 *   when the server did not answer in time or answered something else.
 */
export async function probeBasemap(url = BASEMAP_TILEJSON_URL, timeoutMs = BASEMAP_TIMEOUT_MS) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, { signal: controller.signal, credentials: "omit" });
    if (!response.ok) return null;
    const body = await response.json();
    return Array.isArray(body.tiles) && body.tiles.length ? body : null;
  } catch (err) {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Everything that is NOT inside a polygonal GeoJSON, as one MultiPolygon:
 * a rectangle around the world with the shape's outer rings as holes, plus
 * the shape's own holes as islands. Used for the two masks: "not Greece"
 * (hides what the square cells colour across a border) and, in the fallback
 * basemap, "not land" (the sea).
 * @param {Object} geojson Feature, FeatureCollection or geometry
 * @returns {{type: "Feature", properties: {}, geometry: Object}}
 */
export function inverseOf(geojson) {
  const world = [[-180, -85], [180, -85], [180, 85], [-180, 85], [-180, -85]];
  const holes = [];
  const islands = [];
  const addPolygon = (rings) => {
    if (!rings.length) return;
    holes.push(rings[0]);
    rings.slice(1).forEach((ring) => islands.push([ring]));
  };
  const addGeometry = (geometry) => {
    if (!geometry) return;
    if (geometry.type === "Polygon") addPolygon(geometry.coordinates);
    else if (geometry.type === "MultiPolygon") geometry.coordinates.forEach(addPolygon);
    else if (geometry.type === "GeometryCollection") geometry.geometries.forEach(addGeometry);
  };
  if (geojson.type === "FeatureCollection") geojson.features.forEach((f) => addGeometry(f.geometry));
  else if (geojson.type === "Feature") addGeometry(geojson.geometry);
  else addGeometry(geojson);
  return {
    type: "Feature",
    properties: {},
    geometry: { type: "MultiPolygon", coordinates: [[world, ...holes], ...islands] },
  };
}

const EMPTY = { type: "FeatureCollection", features: [] };

/**
 * A place's name on the background map. On an English page in Latin script,
 * the English name where there is one; on a Greek page the Greek name, or
 * the name the place has locally.
 */
const NAME = I18n.pageLang() === "el"
  ? ["coalesce", ["get", "name:el"], ["get", "name"]]
  : ["coalesce", ["get", "name:en"], ["get", "name_en"], ["get", "name:latin"], ["get", "name"]];

const line = (id, sourceLayer, filter, paint, extra = {}) => ({
  id, type: "line", source: "basemap", "source-layer": sourceLayer, filter,
  layout: { "line-cap": "round", "line-join": "round" }, paint, ...extra,
});

const zoomRamp = (...stops) => ["interpolate", ["exponential", 1.4], ["zoom"], ...stops];

/** Sea, rivers, roads and country borders from the vector tiles. */
function vectorBaseLayers() {
  const isLine = ["match", ["geometry-type"], ["LineString", "MultiLineString"], true, false];
  const road = (classes) => ["all", isLine, ["match", ["get", "class"], classes, true, false],
    ["!=", ["get", "brunnel"], "tunnel"]];
  return [
    { id: "bm-water", type: "fill", source: "basemap", "source-layer": "water",
      filter: ["all", ["match", ["geometry-type"], ["Polygon", "MultiPolygon"], true, false],
        ["!=", ["get", "brunnel"], "tunnel"]],
      // The outline is the coastline: one darker pixel between sea and land.
      paint: { "fill-color": COLOURS.sea, "fill-antialias": true, "fill-outline-color": COLOURS.coast } },
    line("bm-waterway", "waterway", ["match", ["get", "class"], ["river", "canal"], true, false],
      { "line-color": COLOURS.river, "line-width": zoomRamp(8, 0.6, 12, 2) }, { minzoom: 8 }),

    line("bm-road-major-casing", "transportation", road(["motorway", "trunk"]),
      { "line-color": COLOURS.roadCasing, "line-width": zoomRamp(6, 1.2, 9, 2.6, 12, 5.5) }, { minzoom: 6 }),
    line("bm-road-primary-casing", "transportation", road(["primary"]),
      { "line-color": COLOURS.roadCasing, "line-width": zoomRamp(8, 1.2, 12, 4.2) }, { minzoom: 8 }),
    line("bm-road-minor", "transportation", road(["secondary", "tertiary"]),
      { "line-color": COLOURS.road, "line-width": zoomRamp(10, 0.6, 12, 1.6) }, { minzoom: 10 }),
    line("bm-road-primary", "transportation", road(["primary"]),
      { "line-color": COLOURS.road, "line-width": zoomRamp(8, 0.5, 12, 2.6) }, { minzoom: 8 }),
    line("bm-road-major", "transportation", road(["motorway", "trunk"]),
      { "line-color": COLOURS.road, "line-width": zoomRamp(6, 0.5, 9, 1.4, 12, 3.6) }, { minzoom: 6 }),

    line("bm-border-country", "boundary",
      ["all", ["==", ["get", "admin_level"], 2], ["!=", ["get", "maritime"], 1]],
      { "line-color": COLOURS.border, "line-width": zoomRamp(4, 0.8, 9, 1.6) }),
  ];
}

/** Sea and place names from the vector tiles; `showPlaces` is flipped by the page. */
function vectorLabelLayers() {
  const place = (id, classes, minzoom, size, font, colour, extra = {}) => ({
    id, type: "symbol", source: "basemap", "source-layer": "place", minzoom,
    filter: ["match", ["get", "class"], classes, true, false],
    layout: {
      "text-field": NAME, "text-font": [font], "text-size": size, "text-max-width": 8,
      "text-padding": 4, ...(extra.layout || {}),
    },
    paint: { "text-color": colour, "text-halo-color": COLOURS.halo, "text-halo-width": 1.4,
      ...(extra.paint || {}) },
  });
  return [
    { id: "bm-label-water", type: "symbol", source: "basemap", "source-layer": "water_name",
      filter: ["match", ["get", "class"], ["ocean", "sea"], true, false],
      layout: { "text-field": NAME, "text-font": [FONTS.italic], "text-size": zoomRamp(4, 11, 9, 15),
        "text-letter-spacing": 0.12, "text-max-width": 6 },
      paint: { "text-color": COLOURS.labelWater, "text-halo-color": "rgba(255,255,255,0.6)",
        "text-halo-width": 1 } },
    place("bm-label-suburb", ["suburb", "quarter", "neighbourhood"], 11,
      zoomRamp(11, 10.5, 13, 12.5), FONTS.regular, COLOURS.labelMinor,
      { layout: { "text-transform": "uppercase", "text-letter-spacing": 0.06 } }),
    place("bm-label-village", ["village", "hamlet"], 9.5,
      zoomRamp(9.5, 10.5, 13, 13), FONTS.regular, COLOURS.labelMinor),
    // Islands are much of what there is to name in the Aegean: the larger
    // ones first (the tiles rank them by size).
    place("bm-label-island", ["island"], 7, zoomRamp(7, 10, 11, 13), FONTS.italic, COLOURS.labelMinor,
      { layout: { "symbol-sort-key": ["coalesce", ["get", "rank"], 10], "text-max-width": 6 } }),
    place("bm-label-town", ["town"], 7.5, zoomRamp(7.5, 11, 12, 15), FONTS.regular, COLOURS.label),
    // A city's name goes beside its point, so that the page's own city
    // marker (js/map.js) and the name do not sit on each other.
    place("bm-label-city", ["city"], 5, zoomRamp(5, 11.5, 8, 14, 12, 19), FONTS.bold, COLOURS.label,
      { layout: { "symbol-sort-key": ["coalesce", ["get", "rank"], 10],
        "text-variable-anchor": ["top", "bottom", "left", "right"], "text-radial-offset": 0.7,
        "text-justify": "auto" } }),
    place("bm-label-country", ["country"], 3, zoomRamp(4, 10.5, 7, 13), FONTS.regular,
      COLOURS.labelCountry,
      { layout: { "text-transform": "uppercase", "text-letter-spacing": 0.14 }, paint: { "text-halo-width": 1 } }),
  ];
}

/**
 * From which zoom each kind of place name is drawn: normally, and while the
 * prefectures carry their own names (the prefecture view), when towns would
 * crowd them at the national zoom. The page applies one or the other with
 * `map.setLayerZoomRange`.
 */
export const PLACE_LABEL_ZOOMS = {
  "bm-label-city": { normal: 5, withRegionNames: 7.4 },
  "bm-label-town": { normal: 7.5, withRegionNames: 8.6 },
  "bm-label-island": { normal: 7, withRegionNames: 8.2 },
  "bm-label-village": { normal: 9.5, withRegionNames: 10 },
};

/**
 * Build the whole style.
 * @param {Object} options
 * @param {?Object} options.basemap the TileJSON from `probeBasemap`, or null
 *   for the fallback basemap
 * @param {string} options.fontsUrl absolute URL of vendor/fonts/
 * @param {Object} options.sources the page's own sources (GeoJSON)
 * @param {{data: Object[], lines: Object[], labels: Object[]}} options.layers
 *   the page's layers for the three slots
 * @param {?Object} [options.land] `data/land.geojson`, needed by the fallback
 * @returns {Object} a MapLibre style
 */
export function buildStyle({ basemap, fontsUrl, sources, layers, land = null }) {
  const style = {
    version: 8,
    name: basemap ? "AllergyMap clinical (vector tiles)" : "AllergyMap clinical (fallback)",
    "font-faces": fontFaces(fontsUrl),
    sources: { ...sources },
    layers: [],
  };

  if (basemap) {
    style.sources.basemap = {
      type: "vector",
      tiles: basemap.tiles,
      minzoom: basemap.minzoom ?? 0,
      maxzoom: basemap.maxzoom ?? 14,
      attribution: BASEMAP_ATTRIBUTION,
    };
    style.layers = [
      { id: "bg", type: "background", paint: { "background-color": COLOURS.land } },
      ...layers.data,
      ...vectorBaseLayers(),
      ...layers.lines,
      ...vectorLabelLayers(),
      ...layers.labels,
    ];
  } else {
    style.sources["fallback-land"] = { type: "geojson", data: land || EMPTY };
    style.sources["fallback-sea"] = { type: "geojson", data: land ? inverseOf(land) : EMPTY };
    style.layers = [
      { id: "bg", type: "background", paint: { "background-color": COLOURS.land } },
      ...layers.data,
      { id: "fb-sea", type: "fill", source: "fallback-sea",
        paint: { "fill-color": COLOURS.sea, "fill-antialias": true } },
      { id: "fb-coast", type: "line", source: "fallback-land",
        paint: { "line-color": COLOURS.coast, "line-width": 0.8 } },
      ...layers.lines,
      ...layers.labels,
    ];
  }
  return style;
}
