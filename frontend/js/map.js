/**
 * map.js — the landing map (index.html).
 *
 * Ten Greek cities, coloured by how much of one allergen is estimated to be
 * in the air, for now or for the next two days. Clicking a coloured area (or
 * a city marker, or a row in the ranking) shows the numbers behind the colour.
 *
 * Data: one request, GET /api/env/map?offset_hours=N, which returns every
 * allergen for every city at that hour (backend/app/services/map_snapshot.py).
 * Switching allergen redraws from that response; switching time fetches the
 * other hour once and keeps it.
 *
 * Honesty rules the page keeps:
 * - A value belongs to a city, never to the clicked point. The details say
 *   which city and how far away it is.
 * - Colour intensity uses a fixed scale per allergen (the server's
 *   `reference`), so the same colour means the same amount every day.
 * - "0" (estimated, none in the air) and "no data" are different things and
 *   are shown differently.
 * - Words like "High" appear only from published scales: Google's pollen
 *   index categories and the European Air Quality Index bands.
 */
(() => {
  const TIME_ZONE = "Europe/Athens";
  const GREECE_BOUNDS = [[34.7, 19.3], [41.8, 29.7]];

  // Single-hue ramp, light -> dark, ending in the brand blue. Validated as an
  // ordered scale: monotone lightness, visible steps, light end >= 2:1 on white.
  const HEAT_GRADIENT = { 0.2: "#8fb9e1", 0.4: "#5a93cc", 0.6: "#2f73b5", 0.8: "#145796", 1.0: "#004380" };
  const HIT_RADIUS_MAX_M = 80000;

  const GROUP_LABELS = { pollen: "Pollen", particles: "Dust and particles" };

  // Status tones for the published category scales (text label always shown).
  const UPI_TONES = {
    "None": "neutral", "Very Low": "good", "Low": "good",
    "Moderate": "warn", "High": "bad", "Very High": "bad",
  };
  const AQI_TONES = {
    "Good": "good", "Fair": "good", "Moderate": "warn",
    "Poor": "bad", "Very poor": "bad", "Extremely poor": "bad",
  };

  const $ = (id) => document.getElementById(id);
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const state = {
    offset: 0,
    allergen: null,
    payloads: {},        // offset -> response
    profile: {},         // allergen key -> severity, when signed in
    selectedCity: null,
    lastDistanceKm: null,
    popup: null,
    requestId: 0,
  };

  // ── Formatting ───────────────────────────────────────────────────────────
  const timeFormat = new Intl.DateTimeFormat("en-GB", {
    timeZone: TIME_ZONE, weekday: "short", day: "numeric", month: "short",
    hour: "2-digit", minute: "2-digit",
  });

  function formatTime(iso) {
    const when = new Date(iso);
    // Newer ICU data abbreviates September as "Sept" in en-GB.
    return isNaN(when) ? "" : timeFormat.format(when).replace("Sept", "Sep");
  }

  function formatValue(value) {
    if (value === null || value === undefined) return "—";
    const digits = Math.abs(value) < 10 ? 1 : 0;
    return new Intl.NumberFormat("en-GB", {
      maximumFractionDigits: digits, minimumFractionDigits: 0,
    }).format(value);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function badge(text, tone) {
    return el("span", `badge badge-${tone || "neutral"}`, text);
  }

  // ── Map ──────────────────────────────────────────────────────────────────
  const map = L.map("map", {
    zoomControl: false,
    minZoom: 5,
    maxZoom: 12,
    zoomSnap: 0.5,
  });
  map.fitBounds(GREECE_BOUNDS);
  L.control.zoom({ position: "topright" }).addTo(map);
  L.control.scale({ position: "bottomright", imperial: false }).addTo(map);

  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    className: "basemap-tiles",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);
  map.attributionControl.addAttribution("Data: CAMS via Open-Meteo, Google Pollen API");

  /**
   * Blob size in pixels. Smaller on a narrow map, where the same pixel radius
   * would merge neighbouring cities into one large, misleading area.
   */
  function heatSize() {
    const scale = Math.max(0, Math.min(1, (map.getSize().x - 360) / 540));
    return { radius: Math.round(24 + 20 * scale), blur: Math.round(14 + 12 * scale) };
  }

  // maxZoom: 0 keeps colour intensity the same at every zoom level
  // (Leaflet.heat otherwise dims points below its maxZoom).
  const heatLayer = L.heatLayer([], {
    ...heatSize(),
    max: 1,
    maxZoom: 0,
    minOpacity: 0.12,
    gradient: HEAT_GRADIENT,
  }).addTo(map);
  map.on("resize", () => heatLayer.setOptions(heatSize()));

  const markerLayer = L.layerGroup().addTo(map);
  const pointerLayer = L.layerGroup().addTo(map);
  const markers = {};

  // ── Data helpers ─────────────────────────────────────────────────────────
  const payload = () => state.payloads[state.offset];

  function allergenMeta(key = state.allergen) {
    return (payload()?.allergens || []).find((a) => a.key === key);
  }

  function readingOf(city, key = state.allergen) {
    return city.readings?.[key] || { value: null };
  }

  /** Share of the colour scale a value reaches, 0..1. */
  function intensity(value, reference) {
    if (value === null || value === undefined || !reference) return 0;
    return Math.max(0, Math.min(1, value / reference));
  }

  /**
   * The allergen to open the map on: the pollen that is most pronounced right
   * now (relative to its own scale), or, out of pollen season, whichever
   * allergen is most pronounced.
   */
  function mostPronouncedAllergen(data) {
    const best = (allergens) => {
      let key = null;
      let score = 0;
      allergens.forEach((a) => {
        data.cities.forEach((city) => {
          const s = intensity(readingOf(city, a.key).value, a.reference);
          if (s > score) {
            score = s;
            key = a.key;
          }
        });
      });
      return { key, score };
    };
    const pollen = best(data.allergens.filter((a) => a.group === "pollen"));
    if (pollen.key && pollen.score >= 0.1) return pollen.key;
    return best(data.allergens).key || pollen.key || data.allergens[0]?.key || null;
  }

  // ── Rendering ────────────────────────────────────────────────────────────
  function renderSelect(data) {
    const select = $("allergenSelect");
    select.textContent = "";
    const groups = {};
    data.allergens.forEach((a) => { (groups[a.group] = groups[a.group] || []).push(a); });
    Object.entries(groups).forEach(([group, items]) => {
      const optgroup = el("optgroup");
      optgroup.label = GROUP_LABELS[group] || group;
      items.forEach((a) => {
        const mine = state.profile[a.key] ? " · in your profile" : "";
        const option = el("option", null, `${a.label} (${a.unit})${mine}`);
        option.value = a.key;
        optgroup.appendChild(option);
      });
      select.appendChild(optgroup);
    });
    select.value = state.allergen;
    select.disabled = false;
  }

  function renderTimeControl(data) {
    const now = new Date(data.now);
    $("timeControl").querySelectorAll("button").forEach((button) => {
      const offset = Number(button.dataset.offset);
      const meta = allergenMeta();
      const until = meta?.available_until ? new Date(meta.available_until) : null;
      const reachable = offset === 0 || (until && until >= new Date(now.getTime() + offset * 3600e3 - 3 * 3600e3));
      button.disabled = !reachable;
      button.title = reachable ? "" : "No forecast that far ahead for this allergen";
      button.setAttribute("aria-pressed", String(offset === state.offset));
    });
  }

  function renderLegend(data) {
    const meta = allergenMeta();
    const ref = meta?.reference;
    const unit = meta?.unit || "";
    $("legendMid").textContent = ref ? `${formatValue(ref / 2)}` : "";
    $("legendMax").textContent = ref ? `${formatValue(ref)}+ ${unit}` : unit;
    $("legendNote").textContent = ref
      ? `Colour reaches full strength at ${formatValue(ref)} ${unit}: the 95th percentile of all non-zero ${meta.label.toLowerCase()} values recorded.`
      : `No non-zero ${meta ? meta.label.toLowerCase() : "allergen"} values have been recorded yet, so there is no colour scale.`;

    const values = data.cities.map((c) => readingOf(c).value);
    const known = values.filter((v) => v !== null && v !== undefined);
    const status = $("mapStatus");
    let text = "";
    if (!known.length) {
      text = `No ${meta?.label.toLowerCase() || "allergen"} estimates for this hour.`;
    } else if (known.every((v) => v === 0)) {
      text = `All cities with data report 0 ${unit} of ${meta.label.toLowerCase()} for this hour, so there is nothing to colour.`;
    }
    status.textContent = text;
    status.hidden = !text;
  }

  function renderHeat(data) {
    const ref = allergenMeta()?.reference;
    const points = data.cities
      .map((city) => [city.lat, city.lon, intensity(readingOf(city).value, ref)])
      .filter((p) => p[2] > 0);
    heatLayer.setLatLngs(points);
  }

  function markerLabel(city) {
    const meta = allergenMeta();
    const reading = readingOf(city);
    const value = reading.value === null ? "no data" : `${formatValue(reading.value)} ${meta.unit}`;
    return `${city.city}: ${value}`;
  }

  function renderMarkers(data) {
    data.cities.forEach((city) => {
      let marker = markers[city.city];
      if (!marker) {
        marker = L.marker([city.lat, city.lon], {
          keyboard: true,
          icon: L.divIcon({
            className: "station-marker",
            html: '<span class="station-dot"></span>',
            iconSize: [26, 26],
            iconAnchor: [13, 13],
          }),
        });
        marker.on("click", () => openCity(city.city, { via: "marker" }));
        // Leaflet makes the marker focusable, but only turns Enter into a
        // click for markers with a bound popup; these open their own.
        marker.on("keydown", (event) => {
          const key = event.originalEvent.key;
          if (key === "Enter" || key === " ") {
            event.originalEvent.preventDefault();
            openCity(city.city, { via: "marker" });
          }
        });
        marker.addTo(markerLayer);
        markers[city.city] = marker;
      }
      const label = markerLabel(city);
      marker.unbindTooltip();
      // An element, not a string: Leaflet would insert a string as HTML.
      marker.bindTooltip(el("span", null, label),
        { direction: "top", offset: [0, -12], className: "station-tooltip" });
      marker.getElement()?.setAttribute("aria-label", `${label}. Show details.`);
      marker.getElement()?.classList.toggle("is-selected", city.city === state.selectedCity);
      marker.getElement()?.classList.toggle("no-data", readingOf(city).value === null);
    });
  }

  function renderRanking(data) {
    const meta = allergenMeta();
    const list = $("cityList");
    list.textContent = "";
    list.removeAttribute("aria-busy");

    const rows = [...data.cities].sort((a, b) => {
      const va = readingOf(a).value;
      const vb = readingOf(b).value;
      if (va === null && vb === null) return a.city.localeCompare(b.city);
      if (va === null) return 1;
      if (vb === null) return -1;
      return vb - va || a.city.localeCompare(b.city);
    });

    rows.forEach((city) => {
      const reading = readingOf(city);
      const li = el("li");
      const button = el("button", "city-row");
      button.type = "button";
      button.setAttribute("aria-pressed", String(city.city === state.selectedCity));

      const name = el("span", "city-name", city.city);
      const bar = el("span", "city-bar");
      bar.setAttribute("aria-hidden", "true");
      const fill = el("span", "city-bar-fill");
      fill.style.width = `${Math.round(intensity(reading.value, meta?.reference) * 100)}%`;
      bar.appendChild(fill);

      const value = el("span", "city-value");
      if (reading.value === null) {
        value.textContent = "no data";
        value.classList.add("is-missing");
      } else {
        value.append(formatValue(reading.value), " ", el("small", null, meta.unit));
      }

      button.append(name, bar, value);
      button.addEventListener("click", () => openCity(city.city, { via: "list", fly: true }));
      li.appendChild(button);
      list.appendChild(li);
    });
  }

  function renderMeta(data) {
    const offsetText = state.offset === 0 ? "Estimates for now" : `Forecast, ${state.offset} h ahead`;
    $("dataAsOf").textContent = `${offsetText}: ${formatTime(data.at)} (Athens time)`;
    $("estimateNote").textContent = data.note;
    const sources = $("sourceList");
    sources.textContent = "";
    data.sources.forEach((source) => sources.appendChild(el("li", null, source)));
  }

  function renderAll() {
    const data = payload();
    if (!data) return;
    renderMeta(data);
    renderTimeControl(data);
    renderLegend(data);
    renderHeat(data);
    renderMarkers(data);
    renderRanking(data);
    if (state.selectedCity) openCity(state.selectedCity, { via: "refresh", keepPopup: true });
  }

  // ── Details ──────────────────────────────────────────────────────────────
  /** A published category when there is one (Google's pollen index), else a dash. */
  function levelCell(reading) {
    if (reading.upi && reading.upi.category) {
      return badge(reading.upi.category, UPI_TONES[reading.upi.category]);
    }
    const dash = el("span", "muted", "—");
    dash.title = "No published category for this value";
    return dash;
  }

  function renderDetails(city, distanceKm) {
    const data = payload();
    const section = $("cityDetails");
    $("detailsTitle").textContent = city.city;
    $("detailsKicker").textContent = distanceKm === null
      ? "Data point"
      : `Nearest data point · ${formatValue(distanceKm)} km away`;
    $("detailsTime").textContent = city.has_data
      ? `${state.offset === 0 ? "Model estimates" : "Forecast"} for ${formatTime(data.at)} (Athens time).`
      : "No estimates are stored for this city and hour.";

    const tbody = $("detailsRows");
    tbody.textContent = "";
    let lastGroup = null;
    data.allergens.forEach((meta) => {
      if (meta.group !== lastGroup) {
        const groupRow = el("tr", "group-row");
        const th = el("th", null, GROUP_LABELS[meta.group] || meta.group);
        th.colSpan = 3;
        th.scope = "colgroup";
        groupRow.appendChild(th);
        tbody.appendChild(groupRow);
        lastGroup = meta.group;
      }
      const reading = readingOf(city, meta.key);
      const row = el("tr");
      if (meta.key === state.allergen) row.classList.add("is-selected");
      const label = el("th", null, meta.label);
      label.scope = "row";
      if (state.profile[meta.key]) label.appendChild(el("span", "mine-tag", "yours"));
      const value = el("td", "num");
      if (reading.value === null) {
        value.textContent = "no data";
        value.classList.add("muted");
      } else {
        value.append(formatValue(reading.value), " ", el("small", null, meta.unit));
        if (reading.path === "air_quality.pm2_5") value.append(el("small", "muted", " (PM2.5)"));
      }
      const level = el("td");
      level.appendChild(levelCell(reading));
      row.append(label, value, level);
      tbody.appendChild(row);
    });

    const context = $("detailsContext");
    context.textContent = "";
    const add = (term, ...content) => {
      context.appendChild(el("dt", null, term));
      const dd = el("dd");
      dd.append(...content);
      context.appendChild(dd);
    };
    const aqi = city.air_quality || {};
    if (aqi.european_aqi !== null && aqi.european_aqi !== undefined) {
      add("Air quality (European AQI)", `${aqi.european_aqi} `, badge(aqi.band, AQI_TONES[aqi.band]));
    }
    const weather = city.weather || {};
    if (weather.temperature_2m !== null && weather.temperature_2m !== undefined) {
      add("Temperature", `${formatValue(weather.temperature_2m)} °C`);
    }
    if (weather.relative_humidity_2m !== null && weather.relative_humidity_2m !== undefined) {
      add("Humidity", `${Math.round(weather.relative_humidity_2m)} %`);
    }
    if (city.pollen_source) {
      add("Pollen index", city.pollen_source === "google"
        ? "Google Pollen API" : "not available (Open-Meteo only)");
    }
    section.hidden = false;
  }

  function popupContent(city, distanceKm) {
    const meta = allergenMeta();
    const reading = readingOf(city);
    const box = el("div", "map-popup");
    box.appendChild(el("p", "popup-kicker", distanceKm === null
      ? "Data point"
      : `Nearest data point · ${formatValue(distanceKm)} km away`));
    box.appendChild(el("h3", "popup-city", city.city));

    const value = el("p", "popup-value");
    if (reading.value === null) {
      value.textContent = "No data";
      value.classList.add("is-missing");
    } else {
      value.append(el("span", "popup-number", formatValue(reading.value)), " ",
        el("span", "popup-unit", meta.unit));
    }
    box.appendChild(value);

    const when = state.offset === 0 ? "estimate" : "forecast";
    box.appendChild(el("p", "popup-label", `${meta.label} · ${formatTime(payload().at)} · ${when}`));
    if (reading.upi && reading.upi.category) {
      box.appendChild(badge(`Pollen index: ${reading.upi.category}`, UPI_TONES[reading.upi.category]));
    } else if (reading.value === 0) {
      box.appendChild(badge("None estimated", "neutral"));
    }

    const more = el("button", "popup-more", "All readings for this city");
    more.type = "button";
    more.addEventListener("click", () => {
      $("cityDetails").scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "start" });
      $("detailsClose").focus({ preventScroll: true });
    });
    box.appendChild(more);
    return box;
  }

  function findCity(name) {
    return payload()?.cities.find((c) => c.city === name) || null;
  }

  /**
   * Show a city's values in a popup and in the panel.
   * @param {string} name city
   * @param {{via?: string, clickLatLng?: L.LatLng, fly?: boolean, keepPopup?: boolean}} options
   */
  function openCity(name, options = {}) {
    const city = findCity(name);
    if (!city) return;
    $("mapHint").hidden = true;
    state.selectedCity = name;
    const cityLatLng = L.latLng(city.lat, city.lon);

    let distanceKm = null;
    if (!options.keepPopup) {
      pointerLayer.clearLayers();
      if (options.clickLatLng) {
        distanceKm = map.distance(options.clickLatLng, cityLatLng) / 1000;
        L.polyline([options.clickLatLng, cityLatLng], {
          className: "leader-line", interactive: false, weight: 1.5,
        }).addTo(pointerLayer);
        L.circleMarker(options.clickLatLng, {
          className: "click-ring", radius: 5, interactive: false, weight: 2,
        }).addTo(pointerLayer);
      }
      state.popup = L.popup({ autoPanPadding: [24, 24], maxWidth: 280, className: "allergen-popup" })
        .setLatLng(cityLatLng)
        .setContent(popupContent(city, distanceKm))
        .openOn(map);
      if (options.fly) {
        const zoom = Math.max(map.getZoom(), 7);
        if (reduceMotion) map.setView(cityLatLng, zoom);
        else map.flyTo(cityLatLng, zoom, { duration: 0.6 });
      }
    } else {
      distanceKm = state.lastDistanceKm;
      if (state.popup && state.popup.isOpen()) {
        state.popup.setContent(popupContent(city, distanceKm));
      }
    }
    state.lastDistanceKm = distanceKm;

    renderDetails(city, distanceKm);
    Object.entries(markers).forEach(([cityName, marker]) => {
      marker.getElement()?.classList.toggle("is-selected", cityName === name);
    });
    $("cityList").querySelectorAll(".city-row").forEach((row) => {
      row.setAttribute("aria-pressed", String(row.querySelector(".city-name").textContent === name));
    });
  }

  function closeDetails() {
    state.selectedCity = null;
    state.lastDistanceKm = null;
    $("cityDetails").hidden = true;
    pointerLayer.clearLayers();
    map.closePopup();
    Object.values(markers).forEach((m) => m.getElement()?.classList.remove("is-selected"));
    $("cityList").querySelectorAll(".city-row").forEach((row) => row.setAttribute("aria-pressed", "false"));
  }

  /** How far from a city a click still counts as "on its colour". */
  function hitRadiusMetres(latlng) {
    const { radius, blur } = heatSize();
    const reach = Math.max(24, (radius + blur) * 0.8);
    const point = map.latLngToContainerPoint(latlng);
    const edge = map.containerPointToLatLng([point.x + reach, point.y]);
    return Math.min(HIT_RADIUS_MAX_M, map.distance(latlng, edge));
  }

  map.on("click", (event) => {
    const data = payload();
    if (!data) return;
    let nearest = null;
    let nearestDistance = Infinity;
    data.cities.forEach((city) => {
      const distance = map.distance(event.latlng, [city.lat, city.lon]);
      if (distance < nearestDistance) {
        nearest = city;
        nearestDistance = distance;
      }
    });
    if (nearest && nearestDistance <= hitRadiusMetres(event.latlng)) {
      openCity(nearest.city, { via: "map", clickLatLng: event.latlng });
      return;
    }
    closeDetails();
    state.popup = L.popup({ className: "allergen-popup", maxWidth: 240 })
      .setLatLng(event.latlng)
      .setContent(el("p", "popup-empty",
        "No data point near here. AllergyMap has estimates for 10 Greek cities: pick a coloured area or a city marker."))
      .openOn(map);
  });

  $("detailsClose").addEventListener("click", closeDetails);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && state.selectedCity) closeDetails();
  });

  // ── Controls ─────────────────────────────────────────────────────────────
  function syncUrl() {
    const params = new URLSearchParams(window.location.search);
    params.set("allergen", state.allergen);
    if (state.offset) params.set("t", String(state.offset));
    else params.delete("t");
    history.replaceState(null, "", `${window.location.pathname}?${params}`);
  }

  $("allergenSelect").addEventListener("change", (event) => {
    state.allergen = event.target.value;
    syncUrl();
    renderAll();
  });

  $("timeControl").addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-offset]");
    if (!button || button.disabled) return;
    const offset = Number(button.dataset.offset);
    if (offset === state.offset) return;
    await load(offset);
  });

  $("retryBtn").addEventListener("click", () => load(state.offset));

  function setError(message) {
    $("mapError").hidden = !message;
    $("mapErrorText").textContent = message || "";
  }

  async function load(offset) {
    const requestId = ++state.requestId;
    const panel = $("mapPanel");
    panel.classList.add("is-refreshing");
    setError("");
    try {
      if (!state.payloads[offset]) {
        state.payloads[offset] = await API.getMapReadings(offset);
      }
      if (requestId !== state.requestId) return;   // a newer request won
      state.offset = offset;
      const data = payload();
      if (!state.allergen || !data.allergens.some((a) => a.key === state.allergen)) {
        state.allergen = mostPronouncedAllergen(data);
      }
      renderSelect(data);
      syncUrl();
      renderAll();
    } catch (err) {
      if (requestId !== state.requestId) return;
      setError(`Could not load the map data: ${err.message}`);
      $("cityList").removeAttribute("aria-busy");
    } finally {
      if (requestId === state.requestId) panel.classList.remove("is-refreshing");
    }
  }

  /** Signed in with a profile: remember which allergens affect them. */
  async function loadProfile() {
    const user = await Session.current();
    if (!user) return;
    try {
      const body = await API.getProfile();
      state.profile = body.profile ? body.profile.allergens || {} : {};
    } catch (err) {
      state.profile = {};
    }
  }

  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  async function init() {
    const params = new URLSearchParams(window.location.search);
    const requested = params.get("allergen");
    const offset = [0, 24, 48].includes(Number(params.get("t"))) ? Number(params.get("t")) : 0;

    // The map is public and must not wait long for the account: the profile
    // gets a short head start so the first view can already be the
    // participant's own allergen, and is applied later if it is slower.
    const profile = loadProfile();
    const prefetch = API.getMapReadings(offset)
      .then((data) => { state.payloads[offset] = data; })
      .catch(() => {});   // load() below retries and reports the error
    await Promise.all([Promise.race([profile, delay(1500)]), prefetch]);

    const mine = () => Object.entries(state.profile).sort((a, b) => b[1] - a[1])[0]?.[0];
    state.allergen = requested || mine() || null;
    await load(offset);

    await profile;
    if (payload() && Object.keys(state.profile).length) {
      renderSelect(payload());
      renderAll();
    }
  }

  init();
})();
