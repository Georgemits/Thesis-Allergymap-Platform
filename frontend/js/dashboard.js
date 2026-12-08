/**
 * dashboard.js — the "Environment" section of myHealth (myhealth.html): one
 * city's pollen, air quality and weather over time, and the severity of the
 * reports made there, as Chart.js charts.
 *
 * The charts are drawn the first time the section is opened (js/myhealth.js):
 * Chart.js sizes a chart from its box, and a hidden box has no size.
 *
 * Uses api.js, myhealth.js and Chart.js (from a CDN; when it does not load,
 * the section says so and the rest of the page works).
 */
(() => {
  // Chart.js brings its own text and gridline colours. Pull the theme's from the
  // CSS custom properties (css/style.css) instead of duplicating hex values
  // here, so the two never drift apart.
  function applyTheme() {
    const theme = getComputedStyle(document.documentElement);
    Chart.defaults.color = theme.getPropertyValue("--text-secondary").trim();
    Chart.defaults.borderColor = theme.getPropertyValue("--border").trim();
    // Chart.js's default line borderWidth (3px) reads as heavy with this many
    // overlapping series; every line chart below inherits this instead of
    // repeating a per-dataset borderWidth.
    Chart.defaults.elements.line.borderWidth = 1.5;
  }

  /**
   * Every chart on the page, by canvas id. A canvas can hold one chart at a
   * time, so each is destroyed before its canvas is drawn on again -- including
   * the empty placeholders drawn when the data could not be loaded.
   */
  const charts = {};

  function draw(canvasId, config) {
    charts[canvasId]?.destroy();
    charts[canvasId] = new Chart(document.getElementById(canvasId), config);
  }

  function destroyAll() {
    Object.keys(charts).forEach((canvasId) => {
      charts[canvasId].destroy();
      delete charts[canvasId];
    });
  }

  /** The environmental charts, in page order. */
  const ENV_CHART_IDS = ["pollenChart", "aqiChart", "temperatureChart", "humidityChart"];

  /** The severity chart's window; the card's heading says the same. */
  const SEVERITY_DAYS = 30;
  /** Top of the VAS scale the report form uses (0 to 12, as in the Allergymap papers). */
  const VAS_MAX = 12;

  /**
   * Chart colors.
   *
   * Keyed by the thing being drawn, never by position in a list: a filter that
   * removes one pollen must not repaint the others. The six categorical hues
   * were validated for a light chart surface -- lightness band, chroma floor,
   * colour-vision separation (worst adjacent pair ΔE 8.2 deutan) and >= 3:1
   * contrast against white -- so the series stay distinguishable in print, on a
   * projector and to a colourblind reader.
   *
   * The old palette was pastel because the page used to be dark; on white those
   * tones dropped below the contrast floor.
   */
  const CHART_COLORS = {
    grass_pollen:   "#1F6FB2",
    olive_pollen:   "#D2620A",
    ragweed_pollen: "#0F9D8F",
    birch_pollen:   "#8B5CF6",
    alder_pollen:   "#C2185B",
    mugwort_pollen: "#5E8C1A",
    european_aqi:   "#1F6FB2",
    pm10:           "#D2620A",
    pm2_5:          "#8B5CF6",
    temperature:    "#D2620A",
    humidity:       "#1F6FB2",
    severity:       "#1F6FB2",
  };

  /** Same hue at 20% for a fill under a line. */
  function fillOf(color) {
    return color + "33";
  }

  //: The name of each pollen series in the chart's legend.
  const POLLEN_NAMES = {
    grass_pollen: I18n.t("grass"), olive_pollen: I18n.t("olive"), ragweed_pollen: I18n.t("ragweed"),
    birch_pollen: I18n.t("birch"), alder_pollen: I18n.t("alder"), mugwort_pollen: I18n.t("mugwort"),
  };

  function labels(docs) {
    return docs.map((d) => new Date(d.timestamp).toLocaleDateString("el-GR"));
  }

  function buildPollenChart(docs) {
    const pollenTypes = ["grass_pollen", "olive_pollen", "ragweed_pollen", "birch_pollen", "alder_pollen", "mugwort_pollen"];

    draw("pollenChart", {
      type: "line",
      data: {
        labels: labels(docs),
        datasets: pollenTypes.map((key) => ({
          label: POLLEN_NAMES[key],
          data: docs.map((d) => d.pollen?.[key] ?? null),
          borderColor: CHART_COLORS[key],
          backgroundColor: fillOf(CHART_COLORS[key]),
          tension: 0.3,
          fill: false,
          spanGaps: true,
        })),
      },
      options: { responsive: true, plugins: { legend: { position: "bottom" } } },
    });
  }

  function buildAqiChart(docs) {
    draw("aqiChart", {
      type: "bar",
      data: {
        labels: labels(docs),
        datasets: [
          { label: I18n.t("European AQI"), data: docs.map((d) => d.air_quality?.european_aqi ?? null), backgroundColor: CHART_COLORS.european_aqi },
          { label: "PM10", data: docs.map((d) => d.air_quality?.pm10 ?? null), backgroundColor: CHART_COLORS.pm10 },
          { label: "PM2.5", data: docs.map((d) => d.air_quality?.pm2_5 ?? null), backgroundColor: CHART_COLORS.pm2_5 },
        ],
      },
      options: { responsive: true, plugins: { legend: { position: "bottom" } } },
    });
  }

  /**
   * One measure on one chart with one y-axis.
   *
   * Temperature and humidity used to share a plot with an axis each. Two axes on
   * one plot make the lines cross wherever the two ranges happen to put them, so
   * the picture suggested a relation the data did not show. Each has its own
   * chart now; the card's heading names the series, so there is no legend box.
   *
   * @param {string} canvasId
   * @param {Object[]} docs hourly snapshots
   * @param {{label: string, values: Array<?number>, color: string, unit: string,
   *          min?: number, max?: number}} series
   */
  function buildSingleSeriesChart(canvasId, docs, { label, values, color, unit, min, max }) {
    draw(canvasId, {
      type: "line",
      data: {
        labels: labels(docs),
        datasets: [{
          label,
          data: values,
          borderColor: color, backgroundColor: fillOf(color),
          tension: 0.3, fill: false, spanGaps: true,
        }],
      },
      options: {
        responsive: true,
        scales: { y: { min, max, title: { display: true, text: unit } } },
        plugins: { legend: { display: false } },
      },
    });
  }

  function buildTemperatureChart(docs) {
    buildSingleSeriesChart("temperatureChart", docs, {
      label: I18n.t("Temperature (°C)"),
      values: docs.map((d) => d.weather?.temperature_2m ?? null),
      color: CHART_COLORS.temperature,
      unit: "°C",
    });
  }

  function buildHumidityChart(docs) {
    buildSingleSeriesChart("humidityChart", docs, {
      label: I18n.t("Relative humidity (%)"),
      values: docs.map((d) => d.weather?.relative_humidity_2m ?? null),
      color: CHART_COLORS.humidity,
      unit: "%",
      // A percentage of saturation: the whole 0-100 range is its frame, so the
      // same humidity sits at the same height for every city and period.
      min: 0,
      max: 100,
    });
  }

  async function buildSeverityChart(city) {
    try {
      const reports = await API.getCityReports(city, { days: SEVERITY_DAYS, limit: 500 });
      // Bucket by day
      const byDay = {};
      reports.forEach((r) => {
        const day = r.timestamp?.slice(0, 10) ?? "unknown";
        if (!byDay[day]) byDay[day] = [];
        byDay[day].push(r.overall_severity);
      });
      const days = Object.keys(byDay).sort();
      const avgs = days.map((d) => {
        const vals = byDay[d];
        return +(vals.reduce((a, b) => a + b, 0) / vals.length).toFixed(2);
      });
      draw("severityChart", {
        type: "bar",
        data: {
          labels: days,
          datasets: [{ label: I18n.t("Avg Severity"), data: avgs, backgroundColor: CHART_COLORS.severity }],
        },
        options: {
          responsive: true,
          scales: { y: { min: 0, max: VAS_MAX } },   // the VAS scale of the report form
          plugins: { legend: { position: "bottom" } },
        },
      });
    } catch {
      draw("severityChart", {
        type: "bar",
        data: { labels: [], datasets: [{ label: I18n.t("No data"), data: [] }] },
        options: { responsive: true },
      });
    }
  }

  // ---------------------------------------------------------------------------
  // Custom date range (task: "custom date range for pollen forecasts")
  // ---------------------------------------------------------------------------

  const citySelect = document.getElementById("envCitySelect");
  const startDateInput = document.getElementById("startDateInput");
  const endDateInput = document.getElementById("endDateInput");
  const rangeHintEl = document.getElementById("rangeHint");

  /** What the line under the controls says when there is nothing to correct. */
  let sourceHint = "";

  function showHint(text = sourceHint) {
    rangeHintEl.textContent = text;
  }

  /** Read the active custom range, or null if either field is empty. */
  function getActiveRange() {
    const start = startDateInput.value;
    const end = endDateInput.value;
    return start && end ? { start, end } : null;
  }

  document.getElementById("clearRangeBtn").addEventListener("click", () => {
    startDateInput.value = "";
    endDateInput.value = "";
    loadDashboard();
  });

  /** "25 May 2026", read as a UTC day like the date-range filter reads its dates. */
  function formatDay(isoInstant) {
    return new Date(isoInstant).toLocaleDateString(I18n.locale, {
      day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
    });
  }

  /**
   * Limit the date pickers to the days the collection holds, and say where the
   * charts' numbers come from.
   *
   * The charts read what the collector has stored, so the range on offer is the
   * stored one (`collected` in GET /api/env/capabilities) and not what a single
   * request to a provider could return. They draw the hourly values from
   * Open-Meteo; Google's daily pollen index is stored beside them but is shown
   * on the map, not here.
   */
  async function initDateRange() {
    try {
      const caps = await API.getCapabilities();
      const collected = caps.collected;
      // A backend from before October 2026 does not say what is stored: leave
      // the pickers open and the line empty instead of guessing.
      if (!collected) return;
      if (!collected.from || !collected.to) {
        sourceHint = I18n.t("No environmental data has been collected yet.");
        showHint();
        return;
      }

      [startDateInput, endDateInput].forEach((el) => {
        el.min = collected.from.slice(0, 10);
        el.max = collected.to.slice(0, 10);
      });

      sourceHint = I18n.t(
        "The charts show hourly model estimates from Open-Meteo: pollen and air quality from CAMS, " +
        "and the weather. Data is stored from {from} to {to}; " +
        "the days after today are forecasts. Google's daily pollen index is not drawn here: the map shows it.",
        { from: formatDay(collected.from), to: formatDay(collected.to) });
      // Leave a correction on screen ("End date must not be before...") if one is showing.
      if (!rangeHintEl.textContent) showHint();
    } catch (err) {
      console.warn("Could not load the collected date range:", err.message);
    }
  }

  async function loadDashboard() {
    if (typeof Chart === "undefined") return;   // start() has said so
    const city = citySelect.value;
    const range = getActiveRange();
    destroyAll();

    if (range && range.end < range.start) {
      showHint(I18n.t("End date must not be before start date."));
      return;
    }
    showHint();

    try {
      const docs = range
        ? await API.getCityTimeseriesRange(city, range.start, range.end)
        : await API.getCityTimeseries(city, parseInt(document.getElementById("daysSelect").value, 10));
      buildPollenChart(docs);
      buildAqiChart(docs);
      buildTemperatureChart(docs);
      buildHumidityChart(docs);
    } catch (err) {
      console.warn("Env data unavailable:", err.message);
      // Render empty charts so the page still loads
      ENV_CHART_IDS.forEach((canvasId) => {
        draw(canvasId, {
          type: "line",
          data: { labels: [], datasets: [{ label: I18n.t("No data available"), data: [] }] },
          options: { responsive: true },
        });
      });
    }

    await buildSeverityChart(city);
  }

  document.getElementById("loadBtn").addEventListener("click", loadDashboard);

  /** Draw the section, the first time it is opened. */
  function start() {
    if (typeof Chart === "undefined") {
      // The chart library comes from a CDN; without it there is nothing to draw with.
      const box = document.getElementById("envUnavailable");
      box.textContent = I18n.t("The charts could not be drawn: the chart library did not load. Check the connection and reload the page.");
      box.hidden = false;
      return;
    }
    applyTheme();
    // Open on the city the rest of the page is about ("Today" writes it into ?city=).
    const wanted = new URLSearchParams(window.location.search).get("city");
    if (wanted && Array.from(citySelect.options).some((option) => option.value === wanted)) citySelect.value = wanted;
    initDateRange();
    loadDashboard();
  }

  MyHealth.onFirstShow("environment", start);
})();
