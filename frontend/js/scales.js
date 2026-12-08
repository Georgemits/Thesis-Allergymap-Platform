/**
 * scales.js — the colour classes every value on the site is shown in.
 *
 * The backend sends, with each variable, the scale it is read on
 * (GET /api/env/grid, GET /api/status): the lower edges of its bands and,
 * for allergens and particulates, the published names of those bands (none,
 * low, moderate, high, very high; AAAAI National Allergy Bureau for pollen,
 * European Air Quality Index for particulates). This file adds the one thing
 * the backend leaves to the page: which colour each band is drawn in.
 *
 * One flat colour per band, with a hard cut-off at each edge. A value just
 * below a threshold and one just above it are on different sides of a
 * published line and are drawn so; the number itself is always shown beside
 * the colour (legend, readout, tables), so nothing depends on telling two
 * shades apart.
 *
 * - Levels (allergens, particulates): a pale tint for "none", then green,
 *   yellow, orange, red. The same five colours mean the same five words on
 *   the map, in the legend and on the health status page.
 * - Classes (temperature, humidity): no level is published for the weather,
 *   so these are plain value classes of equal width, cold to warm and dry to
 *   humid, labelled with their ranges only.
 *
 * Exposes a global `Scales`; used by the map (js/map.js) and the health
 * status page (js/health.js).
 */
const Scales = (() => {
  //: One colour per published level, "none" first.
  const LEVEL_COLOURS = ["#dfe9e2", "#52b256", "#f7d44a", "#f29a2e", "#d93b2b"];

  //: Class palettes for the scales that have no levels, by scale name
  //: (app/services/grid_frames.py CLASS_SCALES): one colour per class.
  const CLASS_PALETTES = {
    // below 0, 0-5, 5-10, ..., 35-40, 40 and above
    temperature_5c: ["#2f5f9e", "#4a86c0", "#7fb1d8", "#b4d6e8", "#e3eef0",
                     "#fbeeb8", "#f9cf7a", "#f4a259", "#e66f41", "#c4392d"],
    // below 20, 20-30, ..., 80-90, 90 and above
    humidity_10pct: ["#efe2c4", "#e6dab2", "#d3dfbd", "#b4dbc5", "#8fcfca",
                     "#66bbc8", "#4aa0c1", "#3b81b2", "#2f5f99"],
    // Mean symptom score on the 0-12 VAS scale, in quarters of the scale
    // (app/services/crowd_map.py): the four level colours after "none".
    vas_12: ["#52b256", "#f7d44a", "#f29a2e", "#d93b2b"],
  };

  //: A neutral ramp for a class scale this file has no palette for.
  const FALLBACK_RAMP = ["#eef2f5", "#d6e0e9", "#b9cbdb", "#98b3cc", "#7699bc",
                         "#577fab", "#3d6699", "#2a4f85", "#1c3a6e", "#122a57"];

  // The names of the levels as they are shown, in the page's language
  // (js/i18n.js); the backend names them in lower case, in English.
  const LEVEL_TITLES = {
    none: I18n.tc("level", "None"), low: I18n.tc("level", "Low"), moderate: I18n.tc("level", "Moderate"),
    high: I18n.tc("level", "High"), "very high": I18n.tc("level", "Very high"),
  };
  //: Badge tone of each level (css: .badge-good and friends).
  const LEVEL_TONES = { none: "neutral", low: "good", moderate: "warn", high: "bad", "very high": "bad" };

  const numberFormat = new Intl.NumberFormat(I18n.pageLocale(), { maximumFractionDigits: 1 });
  const formatEdge = (value) => numberFormat.format(value);

  /** Relative luminance of a "#rrggbb" colour (WCAG 2.1). */
  function luminance(hex) {
    const channel = (offset) => {
      const c = parseInt(hex.slice(offset, offset + 2), 16) / 255;
      return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
  }

  /** Dark or white ink, whichever reads better on a fill colour. */
  function inkOn(hex) {
    return luminance(hex) > 0.4 ? "#1f2a33" : "#ffffff";
  }

  /**
   * Build the classes of one scale.
   * @param {{kind?: string, name?: string, edges: number[], levels?: ?string[]}} definition
   *   the `scale` object the backend sends with a variable.
   * @returns {{kind: string, edges: number[], count: number, colours: string[],
   *            names: ?string[], labels: string[], ranges: string[],
   *            classOf: function(?number): ?number, colourOf: function(?number): ?string,
   *            levelOf: function(?number): ?{index: number, name: string}}}
   *   `count` classes; `ranges[i]` is the value range of class i as text
   *   ("< 1", "1 – 15", "≥ 1,500"); `names` are the published level names or
   *   null; `labels[i]` is the name when there is one, else the range.
   */
  function build(definition) {
    const edges = (definition.edges || []).map(Number);
    const count = edges.length + 1;
    const names = Array.isArray(definition.levels) && definition.levels.length === count
      ? definition.levels.slice() : null;
    const kind = names ? "levels" : "classes";

    let colours;
    if (names) colours = LEVEL_COLOURS.slice(0, count);
    else if (CLASS_PALETTES[definition.name] && CLASS_PALETTES[definition.name].length === count) {
      colours = CLASS_PALETTES[definition.name].slice();
    } else {
      colours = Array.from({ length: count }, (_, i) =>
        FALLBACK_RAMP[Math.round((i * (FALLBACK_RAMP.length - 1)) / Math.max(1, count - 1))]);
    }

    const ranges = Array.from({ length: count }, (_, i) => {
      if (i === 0) return `< ${formatEdge(edges[0])}`;
      if (i === count - 1) return `≥ ${formatEdge(edges[i - 1])}`;
      return `${formatEdge(edges[i - 1])} – ${formatEdge(edges[i])}`;
    });

    /** Index of the class a value falls in: how many edges it reaches. */
    function classOf(value) {
      if (value === null || value === undefined || Number.isNaN(value)) return null;
      let index = 0;
      for (let i = 0; i < edges.length; i += 1) if (value >= edges[i]) index += 1;
      return index;
    }

    return {
      kind,
      edges,
      count,
      colours,
      names,
      ranges,
      labels: names ? names.map((name) => LEVEL_TITLES[name] || name) : ranges,
      inks: colours.map(inkOn),
      classOf,
      colourOf: (value) => { const i = classOf(value); return i === null ? null : colours[i]; },
      levelOf: (value) => {
        const i = classOf(value);
        return i === null || !names ? null : { index: i, name: names[i] };
      },
    };
  }

  return {
    build,
    inkOn,
    LEVEL_COLOURS,
    LEVEL_TITLES,
    LEVEL_TONES,
    /** Title-case name of a level ("very high" -> "Very high"). */
    levelTitle: (name) => LEVEL_TITLES[name] || name,
    /** Badge tone of a level name. */
    levelTone: (name) => LEVEL_TONES[name] || "neutral",
  };
})();
