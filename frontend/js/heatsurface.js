/**
 * heatsurface.js — the heat surface of the symptom reports, as a picture.
 *
 * Two maps draw symptom reports as one continuous surface whose colour is
 * the mean score around a place and whose opacity is how many reports are
 * around it: the public reports map (js/crowdmap.js) and a participant's own
 * map in myHealth (js/ownmap.js). This module is the drawing they share, so
 * that the two look the same and the rule is written once.
 *
 * It knows nothing about a map engine or about where the areas came from.
 * It is given areas (a centre, a number of reports and their mean score),
 * the box of the world to draw and how large that box is on screen, and it
 * returns a picture of the box.
 *
 * An ES module without imports. Nothing here touches the page.
 */

//: Opacity of an area with one report, and of one at the density reference.
const MIN_OPACITY = 0.28;
const MAX_OPACITY = 0.92;
//: How far an area is spread, as the standard deviation of the bell in area
//: widths; how far out the bell is followed, in standard deviations; and how
//: many pixels the surface may have (it is stretched over the screen, so it
//: needs far fewer than the screen has).
const SURFACE_SIGMA_CELLS = 1.15;
const SURFACE_REACH = 2.6;
//: An area counted whole (see `drawSurface`) keeps more weight far out: its
//: bell is followed further, so that the surface fades out and does not end
//: in a visible edge.
const SURFACE_REACH_WHOLE = 4.5;
const SURFACE_MAX_PIXELS = 240000;
//: Opacity of the surface rises with the logarithm of the local number of
//: reports per area; this sets how early it rises.
const SURFACE_GAIN = 8;

/** "#rrggbb" as [r, g, b]. */
const rgbOf = (hex) => [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16));
/** Web Mercator's y of a latitude: the map's vertical axis. */
const mercatorY = (lat) => Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));

/** A transparent image, for the surface's source until the first surface is drawn. */
export function blankImage() {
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

/**
 * How opaque an area with `n` reports is drawn where areas are drawn one by
 * one (the cells of the public map, the keys of the legends).
 * @param {number} n reports in the area
 * @param {number} reference the number of reports from which an area is solid
 * @returns {number} between `MIN_OPACITY` and `MAX_OPACITY`
 */
export function areaOpacity(n, reference) {
  const share = Math.min(1, Math.log(1 + n) / Math.log(1 + Math.max(2, reference || 5)));
  return +(MIN_OPACITY + (MAX_OPACITY - MIN_OPACITY) * share).toFixed(3);
}

/**
 * Draw the heat surface of a box of the world.
 *
 * Every area with reports is spread over its neighbourhood with a
 * bell-shaped weight (a Gaussian, `SURFACE_SIGMA_CELLS` area widths wide),
 * multiplied by its number of reports. At each pixel two sums are kept: the
 * weights, and the weights times the areas' mean scores. Their ratio is the
 * mean score of the reports around the pixel, which gives the colour; the
 * sum of weights, divided by what one area's bell adds up to, is the number
 * of reports per area around it, which gives the opacity. A place far from
 * every report gets no weight and stays clear.
 *
 * Dividing by the bell spreads an area's reports thin over its
 * neighbourhood. That suits a crowd, where every area has neighbours with
 * reports and the surface should read as how busy a region is. One person's
 * places are few and far apart, and spread thin they would hardly show:
 * with `whole` the weights are not divided, so that an area standing alone
 * is as opaque at its centre as its own number of reports makes it.
 *
 * @param {Object} options
 * @param {HTMLCanvasElement} options.canvas the canvas to draw on (reused between calls)
 * @param {number[]} options.box `[west, south, east, north]` in degrees
 * @param {number} options.screenWidth the box's width on screen, in CSS pixels
 * @param {number} options.screenHeight its height on screen
 * @param {{forEach: function}} options.areas each `{lat, lon, n, mean}`: an
 *   area's centre, number of reports and mean score (an array or a Map)
 * @param {number} options.areaWidthDeg the width of an area in degrees of longitude
 * @param {number} options.reference the number of reports from which an area is solid
 * @param {{colourOf: function(number): number[]}} options.ramp from `buildRamp`
 * @param {boolean} [options.whole=false] count an area whole at its centre
 *   instead of spreading its reports over its neighbourhood (see above)
 * @returns {?{url: string, coordinates: number[][]}} the picture and its four
 *   corners, as a MapLibre image source takes them; null when the box has no
 *   size on screen
 */
export function drawSurface({ canvas, box, screenWidth, screenHeight, areas, areaWidthDeg, reference, ramp, whole = false }) {
  const [west, south, east, north] = box;
  if (!(screenWidth > 0 && screenHeight > 0)) return null;
  const shrink = Math.min(0.5, Math.sqrt(SURFACE_MAX_PIXELS / (screenWidth * screenHeight)));
  const width = Math.max(2, Math.round(screenWidth * shrink));
  const height = Math.max(2, Math.round(screenHeight * shrink));

  const top = mercatorY(Math.min(85, north));
  const bottom = mercatorY(Math.max(-85, south));
  const perLng = width / (east - west);
  const perY = height / (top - bottom);
  const sigma = Math.max(0.8, SURFACE_SIGMA_CELLS * areaWidthDeg * perLng);   // pixels
  const reach = Math.ceil(sigma * (whole ? SURFACE_REACH_WHOLE : SURFACE_REACH));
  const falloff = 1 / (2 * sigma * sigma);

  const weights = new Float32Array(width * height);
  const scores = new Float32Array(width * height);
  const bellX = new Float32Array(2 * reach + 3);
  areas.forEach((area) => {
    const x = (area.lon - west) * perLng;
    const y = (top - mercatorY(area.lat)) * perY;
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
      const column = area.n * Math.exp(-dy * dy * falloff);
      let index = py * width + x0;
      for (let px = x0; px <= x1; px += 1, index += 1) {
        const weight = column * bellX[px - x0];
        weights[index] += weight;
        scores[index] += weight * area.mean;
      }
    }
  });

  // What one area's bell adds up to, in pixels: turns a sum of weights into
  // reports per area. The opacity then follows the same reference count as
  // the areas drawn one by one.
  const areaPixels = areaWidthDeg * perLng;
  const bellMass = whole ? 1 : (2 * Math.PI * sigma * sigma) / (areaPixels * areaPixels);
  const full = Math.log(1 + Math.max(2, reference) * SURFACE_GAIN);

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
    const rgb = ramp.colourOf(scores[index] / weight);
    data[offset] = rgb[0];
    data[offset + 1] = rgb[1];
    data[offset + 2] = rgb[2];
    data[offset + 3] = Math.round(opacity * 255);
  }
  context.putImageData(image, 0, 0);
  return {
    url: canvas.toDataURL("image/png"),
    coordinates: [[west, north], [east, north], [east, south], [west, south]],
  };
}
