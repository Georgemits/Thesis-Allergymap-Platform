/**
 * report.js — the symptom report form: the VAS sliders, where the report is
 * made, and submission. Loads on report.html, after api.js and session.js.
 *
 * Reporting needs an account: a visitor who is not signed in sees a prompt to
 * sign in, and the form stays disabled.
 *
 * What is asked follows the VAS tool of the Allergymap papers (Kalogiros et
 * al. 2018, Fig. 2; "A Complementary Sensing Platform...", Fig. 4): the day
 * as a whole, rhinitis, asthma, conjunctivitis, whether the participant was
 * at work or school and how much the symptoms affected it, each on a slider
 * from Low to High that runs from 0 to 12. The six single symptoms the form
 * asked before are still there, as optional detail, on the same scale.
 *
 * A report is placed at an exact position, as mobile crowdsensing needs: the
 * crowdsensing map (js/crowdmap.js) is built from where reports were made,
 * not from which city they belong to. The position is the browser's, shown
 * as a pin on a small map so that the participant can see it and correct it
 * by dragging the pin or clicking the map (the papers' "Is this your
 * location?" step). When the browser gives no position (access refused, not
 * supported, no answer), the participant places the pin themselves. Only
 * when the small map itself cannot be drawn does the form fall back to the
 * list of collected cities.
 *
 * The page's own text is translated by `I18n.apply()` before this script
 * runs (report.html); what this script writes goes through `I18n.t`.
 */

const VAS_MAX = 12;

// ── Sliders ────────────────────────────────────────────────────────────────
// Colour the live reading so the score is visible at a glance, not just as a
// number: below 3 low, 3 to 8 moderate, 9 to 12 high.
function severityClass(value) {
  if (value < 3) return "sev-low";
  if (value < 9) return "sev-mid";
  return "sev-high";
}

function updateRow(row) {
  const slider = row.querySelector("input[type=range]");
  const output = row.querySelector("output");
  const value = parseInt(slider.value, 10);
  output.textContent = value;
  output.classList.remove("sev-low", "sev-mid", "sev-high");
  output.classList.add(severityClass(value));
  slider.setAttribute("aria-valuetext", I18n.t("{value} of {max}", { value, max: VAS_MAX }));
  // How much of the track is filled in (css/style.css draws it).
  slider.style.setProperty("--fill", `${(value / VAS_MAX) * 100}%`);
}

document.querySelectorAll(".symptom-row").forEach((row) => {
  row.querySelector("input[type=range]").addEventListener("input", () => updateRow(row));
  updateRow(row);
});

// "Work/School today?": the question about work is asked only of someone
// who was there.
const workImpactRow = document.getElementById("workImpactRow");
const workRadios = [...document.querySelectorAll("input[name=atWork]")];

function atWork() {
  const checked = workRadios.find((radio) => radio.checked);
  return checked ? checked.value === "yes" : null;
}

function renderWork() {
  const asked = atWork() === true;
  workImpactRow.classList.toggle("is-off", !asked);
  workImpactRow.querySelector("input[type=range]").disabled = !asked;
}
workRadios.forEach((radio) => radio.addEventListener("change", renderWork));
renderWork();

// ── Where the report is made ───────────────────────────────────────────────
const statusEl = document.getElementById("locationStatus");
const pinMapEl = document.getElementById("pinMap");
const pinReadoutEl = document.getElementById("pinReadout");
const pinNoteEl = document.getElementById("pinNote");
const useMyLocationBtn = document.getElementById("useMyLocation");
const cityFieldEl = document.getElementById("cityField");
const cityEl = document.getElementById("city");

/** How long the browser gets to answer once access is allowed. */
const LOCATION_TIMEOUT_MS = 10000;
/** A position this recent is reused instead of measured again. */
const LOCATION_MAX_AGE_MS = 5 * 60 * 1000;
/** What the small map opens on before there is a position: Greece. */
const GREECE_BOUNDS = [[19.3, 34.75], [29.7, 41.8]];
const PIN_ZOOM = 15;
const CITY_ZOOM = 11;

/**
 * What is known about the participant's position.
 * `state`: "signed-out", "detecting", "located" (the browser answered) or
 * "unavailable" (it did not). `position` is what the report will carry; it
 * is the browser's until the participant moves the pin (`source: "pin"`).
 */
const place = {
  state: "detecting",
  position: null,       // {lat, lon}
  source: null,         // "device" | "pin"
  device: null,         // the browser's own answer, kept to go back to
  reason: "",           // why the browser gave no position, in words
  profileCity: "",      // the city saved in the allergy profile, if any
  cityCentres: {},      // city -> [lat, lon], to open the map near home
  map: "loading",       // the small map: "loading", "ready" or "failed"
  cities: "idle",       // the city list (fallback only): "idle", "loaded" or "failed"
};

let pinMap = null;      // the MapLibre map of the form
let pinMarker = null;
let maplibre = null;

function setStatus(text, tone) {
  statusEl.textContent = text;
  statusEl.classList.remove("success", "warn-box", "error");
  if (tone) statusEl.classList.add(tone);
}

const formatPosition = (position) => `${position.lat.toFixed(5)}, ${position.lon.toFixed(5)}`;

/** Bring the status line, the pin and the fallback list in line with `place`. */
function renderPlace() {
  const mapReady = place.map === "ready";
  pinMapEl.hidden = place.map === "failed" || place.state === "signed-out";
  cityFieldEl.hidden = !(place.map === "failed" && !place.position);
  cityEl.required = !cityFieldEl.hidden;
  pinNoteEl.hidden = !(mapReady && place.position);
  pinReadoutEl.textContent = place.position
    ? I18n.t("Position: {position}", { position: formatPosition(place.position) }) : "";
  useMyLocationBtn.hidden = !(place.source === "pin" && place.device);

  if (place.state === "signed-out") {
    setStatus(I18n.t("Your location is asked for once you are signed in."));
    return;
  }

  if (mapReady && pinMarker) {
    if (place.position) pinMarker.setLngLat([place.position.lon, place.position.lat]).addTo(pinMap);
    else pinMarker.remove();
  }

  if (place.position && place.source === "pin") {
    setStatus(I18n.t("Your report will be placed at the pin you set."), "success");
    return;
  }
  if (place.position) {
    setStatus(mapReady
      ? I18n.t("Location detected. Check the pin below: drag it or click the map if it is not where you are.")
      : I18n.t("Location detected. Your report will be placed at your position."), "success");
    return;
  }
  if (place.state === "detecting") {
    setStatus(I18n.t(
      "Detecting your location… If your browser asks, allow it, or click the map to place the pin yourself."));
    return;
  }

  // The browser gave no position: why (already in the page's language), then what to do.
  const { reason } = place;
  if (mapReady) {
    setStatus(I18n.t("{reason} Click the map to put the pin where you are; zoom in for an exact position.",
      { reason }), "warn-box");
  } else if (place.map === "loading") {
    setStatus(I18n.t("{reason} Loading the map…", { reason }), "warn-box");
  } else if (place.cities === "failed") {
    setStatus(I18n.t("{reason} The list of cities could not be loaded either. Reload the page to try again.",
      { reason }), "error");
  } else {
    setStatus(I18n.t("{reason} Choose the city you are in below.", { reason }), "warn-box");
  }
}

/** Put the pin somewhere by hand: a drag or a click on the small map. */
function setPin(lngLat) {
  place.position = { lat: Number(lngLat.lat.toFixed(6)), lon: Number(lngLat.lng.toFixed(6)) };
  place.source = "pin";
  renderPlace();
}

/** Move the small map to the position the report will carry. */
function showPosition({ animate = true } = {}) {
  if (!pinMap || !place.position) return;
  const camera = { center: [place.position.lon, place.position.lat], zoom: Math.max(pinMap.getZoom(), PIN_ZOOM) };
  if (animate) pinMap.easeTo({ ...camera, duration: 600 }); else pinMap.jumpTo(camera);
}

/** Ask the browser for the current position (only once signed in). */
function locateMe() {
  if (!navigator.geolocation) {
    place.state = "unavailable";
    place.reason = I18n.t("This browser cannot share a location.");
    renderPlace();
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      place.device = {
        lat: Number(pos.coords.latitude.toFixed(6)),
        lon: Number(pos.coords.longitude.toFixed(6)),
      };
      place.state = "located";
      // A pin the participant already placed while waiting stays where it is.
      if (place.source !== "pin") {
        place.position = { ...place.device };
        place.source = "device";
        showPosition();
      }
      renderPlace();
    },
    (error) => {
      place.state = "unavailable";
      place.reason = error && error.code === error.PERMISSION_DENIED
        ? I18n.t("Location access is turned off for this site.")
        : I18n.t("Your location could not be detected.");
      renderPlace();
      openNearHome();
    },
    { timeout: LOCATION_TIMEOUT_MS, maximumAge: LOCATION_MAX_AGE_MS, enableHighAccuracy: true }
  );
}

useMyLocationBtn.addEventListener("click", () => {
  if (!place.device) return;
  place.position = { ...place.device };
  place.source = "device";
  showPosition();
  renderPlace();
});

/** Without a position, open the small map on the profile's city, if there is one. */
function openNearHome() {
  const centre = place.cityCentres[place.profileCity];
  if (!pinMap || place.position || !centre) return;
  pinMap.jumpTo({ center: [centre[1], centre[0]], zoom: CITY_ZOOM });
}

/**
 * Draw the small map. The map engine and its style are loaded here, on
 * demand, so that a browser that cannot draw it (no WebGL 2) still gets a
 * working form with the city list.
 */
async function startPinMap() {
  try {
    const [engine, styleModule] = await Promise.all([
      import(new URL("vendor/maplibre-gl/maplibre-gl.esm.js", document.baseURI).href),
      import(new URL("js/mapstyle.js", document.baseURI).href),
    ]);
    maplibre = engine;
    maplibre.setWorkerUrl(new URL("vendor/maplibre-gl/maplibre-gl-worker.esm.js", document.baseURI).href);

    const basemap = await styleModule.probeBasemap();
    const land = basemap ? null
      : await fetch(new URL("data/land.geojson", document.baseURI).href)
        .then((response) => (response.ok ? response.json() : null)).catch(() => null);
    pinMapEl.hidden = false;
    pinMap = new maplibre.Map({
      container: pinMapEl,
      style: styleModule.buildStyle({
        basemap, land,
        fontsUrl: new URL("vendor/fonts/", document.baseURI).href,
        sources: {}, layers: { data: [], lines: [], labels: [] },
      }),
      bounds: GREECE_BOUNDS, fitBoundsOptions: { padding: 12 },
      minZoom: 4, maxZoom: 18, renderWorldCopies: false,
      dragRotate: false, pitchWithRotate: false, touchPitch: false,
      cooperativeGestures: true,   // the page scrolls past the map; two fingers (or Ctrl) move it
      locale: I18n.mapLocale(),    // the engine's own texts ("use two fingers…") in the page's language
    });
    pinMap.touchZoomRotate.disableRotation();
    pinMap.addControl(new maplibre.NavigationControl({ showCompass: false }), "top-right");
    pinMap.on("error", (event) => console.warn("Report map:", event?.error?.message || event));
    await new Promise((resolve, reject) => {
      pinMap.once("style.load", resolve);
      setTimeout(() => reject(new Error("the map style did not load")), 15000);
    });

    pinMarker = new maplibre.Marker({ draggable: true, color: "#004380" });
    pinMarker.on("dragend", () => setPin(pinMarker.getLngLat()));
    pinMap.on("click", (event) => setPin(event.lngLat));
    pinMap.getCanvas().style.cursor = "crosshair";
    place.map = "ready";
    if (place.position) showPosition({ animate: false }); else openNearHome();
  } catch (err) {
    console.error("Report map:", err);
    try { pinMap?.remove(); } catch { /* it never got that far */ }
    pinMap = null;
    pinMarker = null;
    place.map = "failed";
    loadCities();
  }
  renderPlace();
}

/** Fill the city list from the backend's catalogue. Only the fallback needs it. */
async function loadCities() {
  if (place.cities !== "idle") return;
  place.cities = "loading";
  try {
    const catalogue = await API.getAllergens();
    (catalogue.cities || []).forEach((city) => cityEl.append(new Option(I18n.t(city), city)));
    place.cities = cityEl.options.length > 1 ? "loaded" : "failed";
    if (place.profileCity && [...cityEl.options].some((option) => option.value === place.profileCity)) {
      cityEl.value = place.profileCity;
    }
  } catch (err) {
    console.error("Report form, city list:", err);
    place.cities = "failed";
  }
  renderPlace();
}

/** Where the profile's city is, to open the map there when there is no position. */
async function loadHome() {
  try {
    const [profile, cities] = await Promise.all([
      API.getProfile().catch(() => null),
      API.getMapReadings(0).catch(() => null),
    ]);
    place.profileCity = (profile && profile.profile && profile.profile.city) || "";
    ((cities && cities.cities) || []).forEach((city) => {
      if (city && city.city && typeof city.lat === "number" && typeof city.lon === "number") {
        place.cityCentres[city.city] = [city.lat, city.lon];
      }
    });
  } catch (err) {
    place.profileCity = "";
  }
  if (place.state === "unavailable") openNearHome();
}

cityEl.addEventListener("change", renderPlace);

// ── Sign-in gate ──────────────────────────────────────────────────────────
const reportFields = document.getElementById("reportFields");
const signInNotice = document.getElementById("signInNotice");

function showSignInNotice() {
  signInNotice.hidden = false;
  reportFields.disabled = true;
}

document.getElementById("reportSignIn").href = Session.signInUrl("report.html");
document.getElementById("reportRegister").href = Session.signInUrl("report.html", "register");
reportFields.disabled = true;
Session.current().then((user) => {
  if (user) {
    reportFields.disabled = false;
    renderWork();
    renderPlace();
    locateMe();
    startPinMap();
    loadHome();
  } else {
    showSignInNotice();
    place.state = "signed-out";
    renderPlace();
  }
});

// ── Form submission ───────────────────────────────────────────────────────
const form   = document.getElementById("reportForm");
const msgEl  = document.getElementById("formMsg");
const submitButton = form.querySelector("button[type=submit]");

/** The part of the request that says where: the exact position, else a city. */
function placePayload() {
  if (place.position) {
    return { lat: place.position.lat, lon: place.position.lon, location_source: place.source };
  }
  if (!cityFieldEl.hidden && cityEl.value) return { city: cityEl.value };
  return null;
}

const sliderValue = (row) => parseInt(row.querySelector("input[type=range]").value, 10);

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  msgEl.className = "form-msg hidden";

  const where = placePayload();
  if (!where) {
    msgEl.textContent = place.map === "failed"
      ? I18n.t("Choose your city above, so that the report can be placed.")
      : place.state === "detecting"
        ? I18n.t("Your location has not arrived yet. Allow it in your browser, or click the map above to place the pin.")
        : I18n.t("Click the map above to put the pin where you are.");
    msgEl.className = "form-msg error";
    (place.map === "failed" ? cityEl : pinMapEl).scrollIntoView({ block: "center", behavior: "smooth" });
    return;
  }

  // The daily questions of the VAS tool; the work question only for those at work.
  const vas = {};
  document.querySelectorAll(".symptom-row[data-vas]").forEach((row) => {
    if (row.dataset.vas === "work_impact" && atWork() !== true) return;
    vas[row.dataset.vas] = sliderValue(row);
  });
  const symptoms = {};
  document.querySelectorAll(".symptom-row[data-symptom]").forEach((row) => {
    symptoms[row.dataset.symptom] = sliderValue(row);
  });

  // No user_id here on purpose: the backend attributes the report to the
  // signed-in account (session cookie), so a client cannot report on another
  // participant's behalf.
  const payload = {
    ...where,
    vas,
    symptoms,
    notes: document.getElementById("notes").value.trim(),
  };
  if (atWork() !== null) payload.at_work = atWork();

  submitButton.disabled = true;
  try {
    await API.submitReport(payload);
    msgEl.textContent = I18n.t("Report submitted. Thank you! It is on the map under “Symptom reports”.");
    msgEl.className = "form-msg success";
    form.reset();
    document.querySelectorAll(".symptom-row").forEach(updateRow);
    renderWork();
    renderPlace();
  } catch (err) {
    if (err.status === 401) {
      showSignInNotice();
      msgEl.textContent = I18n.t("Your session has ended. Please sign in again; nothing was sent.");
    } else {
      msgEl.textContent = I18n.t("Error: {message}", { message: err.message });
    }
    msgEl.className = "form-msg error";
  } finally {
    submitButton.disabled = false;
  }
});
