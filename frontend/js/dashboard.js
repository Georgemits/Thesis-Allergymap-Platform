/**
 * dashboard.js — Chart.js charts for env data and report severity.
 * Loads on dashboard.html.
 */

// Chart.js defaults to dark tick/legend text and light gridlines, which are
// invisible against the clinical dark theme (css/style.css). Pull the actual
// theme colors from the CSS custom properties instead of duplicating hex
// values here, so the two never drift apart.
(() => {
  const theme = getComputedStyle(document.documentElement);
  Chart.defaults.color = theme.getPropertyValue("--text-secondary").trim();
  Chart.defaults.borderColor = theme.getPropertyValue("--border").trim();
  // Chart.js's default line borderWidth (3px) reads as heavy with this many
  // overlapping series; every line chart below inherits this instead of
  // repeating a per-dataset borderWidth.
  Chart.defaults.elements.line.borderWidth = 1.5;
})();

let pollenChart, aqiChart, weatherChart, severityChart;

function destroyAll() {
  [pollenChart, aqiChart, weatherChart, severityChart].forEach((c) => c?.destroy());
}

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

function labels(docs) {
  return docs.map((d) => new Date(d.timestamp).toLocaleDateString("el-GR"));
}

function buildPollenChart(docs) {
  const ctx = document.getElementById("pollenChart");
  const pollenTypes = ["grass_pollen", "olive_pollen", "ragweed_pollen", "birch_pollen", "alder_pollen", "mugwort_pollen"];

  pollenChart = new Chart(ctx, {
    type: "line",
    data: {
      labels: labels(docs),
      datasets: pollenTypes.map((key) => ({
        label: key.replace("_pollen", "").replace("_", " "),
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
  const ctx = document.getElementById("aqiChart");
  aqiChart = new Chart(ctx, {
    type: "bar",
    data: {
      labels: labels(docs),
      datasets: [
        { label: "European AQI", data: docs.map((d) => d.air_quality?.european_aqi ?? null), backgroundColor: CHART_COLORS.european_aqi },
        { label: "PM10", data: docs.map((d) => d.air_quality?.pm10 ?? null), backgroundColor: CHART_COLORS.pm10 },
        { label: "PM2.5", data: docs.map((d) => d.air_quality?.pm2_5 ?? null), backgroundColor: CHART_COLORS.pm2_5 },
      ],
    },
    options: { responsive: true, plugins: { legend: { position: "bottom" } } },
  });
}

function buildWeatherChart(docs) {
  const ctx = document.getElementById("weatherChart");
  weatherChart = new Chart(ctx, {
    type: "line",
    data: {
      labels: labels(docs),
      datasets: [
        {
          label: "Temperature (°C)",
          data: docs.map((d) => d.weather?.temperature_2m ?? null),
          borderColor: CHART_COLORS.temperature, backgroundColor: fillOf(CHART_COLORS.temperature),
          yAxisID: "yTemp", tension: 0.3, fill: false, spanGaps: true,
        },
        {
          label: "Humidity (%)",
          data: docs.map((d) => d.weather?.relative_humidity_2m ?? null),
          borderColor: CHART_COLORS.humidity, backgroundColor: fillOf(CHART_COLORS.humidity),
          yAxisID: "yHum", tension: 0.3, fill: false, spanGaps: true,
        },
      ],
    },
    options: {
      responsive: true,
      scales: {
        yTemp: { type: "linear", position: "left", title: { display: true, text: "°C" } },
        yHum:  { type: "linear", position: "right", grid: { drawOnChartArea: false }, title: { display: true, text: "%" } },
      },
      plugins: { legend: { position: "bottom" } },
    },
  });
}

async function buildSeverityChart(city) {
  const ctx = document.getElementById("severityChart");
  try {
    const reports = await API.getCityReports(city, 200);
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
    severityChart = new Chart(ctx, {
      type: "bar",
      data: {
        labels: days,
        datasets: [{ label: "Avg Severity", data: avgs, backgroundColor: CHART_COLORS.severity }],
      },
      options: {
        responsive: true,
        scales: { y: { min: 0, max: 10 } },
        plugins: { legend: { position: "bottom" } },
      },
    });
  } catch {
    severityChart = new Chart(ctx, {
      type: "bar",
      data: { labels: [], datasets: [{ label: "No data", data: [] }] },
      options: { responsive: true },
    });
  }
}

// ---------------------------------------------------------------------------
// Custom date range (task: "custom date range for pollen forecasts")
// ---------------------------------------------------------------------------

const startDateInput = document.getElementById("startDateInput");
const endDateInput = document.getElementById("endDateInput");
const rangeHintEl = document.getElementById("rangeHint");

/** Read the active custom range, or null if either field is empty. */
function getActiveRange() {
  const start = startDateInput.value;
  const end = endDateInput.value;
  return start && end ? { start, end } : null;
}

document.getElementById("clearRangeBtn").addEventListener("click", () => {
  startDateInput.value = "";
  endDateInput.value = "";
  rangeHintEl.textContent = "";
  loadDashboard();
});

/** Clamp the date pickers to what the providers can realistically populate. */
async function initCapabilityHints() {
  try {
    const caps = await API.getCapabilities();
    const today = new Date();
    const toISO = (d) => d.toISOString().slice(0, 10);

    const minDate = new Date(today);
    minDate.setDate(minDate.getDate() - caps.open_meteo.max_past_days);
    const maxDate = new Date(today);
    maxDate.setDate(maxDate.getDate() + caps.open_meteo.forecast_days);

    [startDateInput, endDateInput].forEach((el) => {
      el.min = toISO(minDate);
      el.max = toISO(maxDate);
    });

    rangeHintEl.textContent =
      `Pollen forecast: Google covers the next ${caps.google_pollen.max_forecast_days} days (primary); ` +
      `Open-Meteo covers ${caps.open_meteo.max_past_days} days back to ${caps.open_meteo.forecast_days} days ` +
      `ahead (fallback + history). Dates outside Google's window use Open-Meteo automatically.`;
  } catch (err) {
    console.warn("Could not load provider capabilities:", err.message);
  }
}

async function loadDashboard() {
  const city = document.getElementById("citySelect").value;
  const range = getActiveRange();
  destroyAll();

  if (range && range.end < range.start) {
    rangeHintEl.textContent = "End date must not be before start date.";
    return;
  }

  try {
    const docs = range
      ? await API.getCityTimeseriesRange(city, range.start, range.end)
      : await API.getCityTimeseries(city, parseInt(document.getElementById("daysSelect").value, 10));
    buildPollenChart(docs);
    buildAqiChart(docs);
    buildWeatherChart(docs);
  } catch (err) {
    console.warn("Env data unavailable:", err.message);
    // Render empty charts so the page still loads
    ["pollenChart", "aqiChart", "weatherChart"].forEach((id) => {
      new Chart(document.getElementById(id), {
        type: "line",
        data: { labels: [], datasets: [{ label: "No data available", data: [] }] },
        options: { responsive: true },
      });
    });
  }

  await buildSeverityChart(city);
}

document.getElementById("loadBtn").addEventListener("click", loadDashboard);
initCapabilityHints();
loadDashboard();
