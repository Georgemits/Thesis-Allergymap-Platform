/**
 * mixedframe.js — one map of several allergens together.
 *
 * Olive at 100 grains/m³ is "moderate" and grass at 100 is "high": the
 * concentrations of different pollens have different thresholds and cannot
 * be added or averaged. What they share is the published level. So the map
 * of several variables shows, in every place, the highest level any of them
 * has there, and says which one that is.
 *
 * To compare them, each value is turned into its position on its own scale:
 * the number of its level (0 "none" ... 4 "very high") plus how far it is
 * towards the next one. The whole part is exactly the published level, so
 * no colour differs from what the variable's own map would show; the
 * fraction only decides between two variables of the same level, orders the
 * ranking and lets the smooth view draw its contours.
 *
 * Pure functions, used by js/map.js.
 */

/** Between the variables' names in a key: "olive_pollen.birch_pollen". */
export const KEY_SEPARATOR = ".";
//: A position never reaches the next level by rounding.
const ALMOST_ONE = 0.999;

/**
 * Where a value is on its own scale, as level + fraction; null for no value.
 * @param {{edges: number[], classOf: function(?number): ?number}} scale
 * @param {?number} value
 */
export function positionOf(scale, value) {
  const level = scale.classOf(value);
  if (level === null) return null;
  const { edges } = scale;
  const from = level === 0 ? 0 : edges[level - 1];
  const to = level < edges.length ? edges[level] : from * 2;      // the last level has no end
  return level + Math.max(0, Math.min(ALMOST_ONE, (value - from) / (to - from)));
}

/** The highest position at each place, and the number of the part it comes from (-1 for none). */
function highest(lists, scales, length) {
  const values = new Array(length).fill(null);
  const drivers = new Array(length).fill(-1);
  lists.forEach((list, part) => {
    if (!list) return;
    for (let i = 0; i < length; i += 1) {
      const position = positionOf(scales[part], list[i]);
      if (position !== null && (values[i] === null || position > values[i])) {
        values[i] = position;
        drivers[i] = part;
      }
    }
  });
  return { values, drivers };
}

/**
 * The frames of several variables for the same time, as one frame.
 *
 * @param {Array<{key: string, scale: Object, frame: ?Object}>} parts one per
 *   variable; `frame` is null when nothing is stored for it at that time.
 * @returns {?Object} a frame like the backend's, its values positions, with
 *   `drivers` and `region_drivers` (the variable's key per cell and per
 *   prefecture), `parts` (key -> its own frame) and `absent` (the keys
 *   without a frame); null when no variable has one.
 */
export function mixFrames(parts) {
  const present = parts.filter((part) => part.frame);
  if (!present.length) return null;
  const scales = present.map((part) => part.scale);
  const frames = present.map((part) => part.frame);
  const keyOf = (part) => (part < 0 ? null : present[part].key);

  const cells = highest(frames.map((frame) => frame.values), scales, frames[0].values.length);
  const mixed = {
    ...frames[0],
    variable: parts.map((part) => part.key).join(KEY_SEPARATOR),
    values: cells.values,
    drivers: cells.drivers.map(keyOf),
    coverage: cells.values.filter((value) => value !== null).length / (cells.values.length || 1),
    is_forecast: frames.some((frame) => frame.is_forecast),
    region_values: null,
    region_drivers: null,
    parts: Object.fromEntries(present.map((part) => [part.key, part.frame])),
    absent: parts.filter((part) => !part.frame).map((part) => part.key),
  };
  if (frames.every((frame) => frame.region_values?.mean)) {
    const length = frames[0].region_values.mean.length;
    const means = highest(frames.map((frame) => frame.region_values.mean), scales, length);
    mixed.region_values = {
      mean: means.values,
      max: highest(frames.map((frame) => frame.region_values.max), scales, length).values,
    };
    mixed.region_drivers = means.drivers.map(keyOf);
  }
  // Of a range of days, the variable with the most missing ones speaks for all.
  const days = frames.map((frame) => frame.days).filter(Boolean);
  if (days.length) mixed.days = days.reduce((worst, item) => (item.missing > worst.missing ? item : worst));
  return mixed;
}
