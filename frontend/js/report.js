/**
 * report.js — the symptom report form: sliders, where the report was made,
 * and submission. Loads on report.html, after api.js and session.js.
 *
 * Reporting needs an account: a visitor who is not signed in sees a prompt to
 * sign in, and the form stays disabled.
 *
 * A report is placed by the browser's position when it gives one. When it
 * does not (access refused, not supported, no answer), the participant picks
 * one of the cities the platform collects data for and the report is filed
 * there. A city can also be picked on purpose: to correct a wrong detected
 * location, or to report without sending an exact position.
 */

// ── Sliders ────────────────────────────────────────────────────────────────
// Color-code the live reading so severity is visible at a glance, not just
// as a number: 0-3 mild (success), 4-7 moderate (warn), 8-10 severe (danger).
function severityClass(value) {
  if (value <= 3) return "sev-low";
  if (value <= 7) return "sev-mid";
  return "sev-high";
}

document.querySelectorAll(".symptom-row").forEach((row) => {
  const slider = row.querySelector("input[type=range]");
  const output = row.querySelector("output");

  const update = () => {
    const value = parseInt(slider.value, 10);
    output.textContent = value;
    output.classList.remove("sev-low", "sev-mid", "sev-high");
    output.classList.add(severityClass(value));
  };

  slider.addEventListener("input", update);
  update();
});

// ── Where the report was made ──────────────────────────────────────────────
const statusEl = document.getElementById("locationStatus");
const cityEl = document.getElementById("city");
const cityHintEl = document.getElementById("cityHint");

/** How long the browser gets to answer once access is allowed. */
const LOCATION_TIMEOUT_MS = 10000;
/** A position this recent is reused instead of measured again. */
const LOCATION_MAX_AGE_MS = 5 * 60 * 1000;

/**
 * What is known about the participant's position.
 * `state`: "signed-out", "detecting", "located" or "unavailable".
 */
const place = {
  state: "detecting",
  position: null,       // {lat, lon} once the browser has answered
  reason: "",           // why there is no position, in words
  profileCity: "",      // the city saved in the allergy profile, if any
  cities: "loading",    // the city list: "loading", "loaded" or "failed"
  cityTouched: false,   // the participant changed the list themselves
};

function setStatus(text, tone) {
  statusEl.textContent = text;
  statusEl.classList.remove("success", "warn-box", "error");
  if (tone) statusEl.classList.add(tone);
}

/** Bring the status line, the hint and the city list in line with `place`. */
function renderPlace() {
  const firstOption = cityEl.options[0];
  cityEl.removeAttribute("aria-invalid");

  if (place.state === "signed-out") {
    setStatus("Your location is asked for once you are signed in.");
    return;
  }

  if (place.state === "located") {
    firstOption.textContent = "Use my detected location";
    cityEl.required = false;
    cityHintEl.textContent =
      "Leave this as it is, or pick a city: to correct a wrong location, or to report " +
      "without sending your exact position.";
    setStatus(
      cityEl.value
        ? `Your report will be filed under ${cityEl.value}, the city you picked.`
        : "Location detected. Your report will be matched with the conditions of the nearest city.",
      "success"
    );
    return;
  }

  firstOption.textContent = "Choose your city…";
  cityHintEl.textContent =
    "AllergyMap collects environmental data for these cities. Pick the one nearest to you.";

  if (place.state === "detecting") {
    cityEl.required = false;
    setStatus("Detecting your location… If your browser asks, allow it, or choose your city below.");
    return;
  }

  // No position: the city list is now the only way to place the report.
  cityEl.required = true;
  if (place.cities === "loading") {
    setStatus(`${place.reason} Loading the list of cities…`, "warn-box");
    return;
  }
  if (place.cities === "failed") {
    setStatus(
      `${place.reason} The list of cities could not be loaded either. Reload the page to try again.`,
      "error"
    );
    return;
  }
  const profileCityOffered = !place.cityTouched && !cityEl.value && place.profileCity &&
    [...cityEl.options].some((option) => option.value === place.profileCity);
  if (profileCityOffered) cityEl.value = place.profileCity;

  if (cityEl.value && !place.cityTouched) {
    setStatus(
      `${place.reason} Your report will be filed under ${cityEl.value}, the city in your ` +
      "profile. Change it below if you are somewhere else today.",
      "warn-box"
    );
  } else if (cityEl.value) {
    setStatus(`Your report will be filed under ${cityEl.value}.`, "success");
  } else {
    setStatus(
      `${place.reason} Choose the city you are in below, so that your report can be matched ` +
      "with the conditions there.",
      "warn-box"
    );
  }
}

/** Ask the browser for the current position (only once signed in). */
function locateMe() {
  if (!navigator.geolocation) {
    place.state = "unavailable";
    place.reason = "This browser cannot share a location.";
    renderPlace();
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      place.position = {
        lat: Number(pos.coords.latitude.toFixed(6)),
        lon: Number(pos.coords.longitude.toFixed(6)),
      };
      place.state = "located";
      renderPlace();
    },
    (error) => {
      place.state = "unavailable";
      place.reason = error && error.code === error.PERMISSION_DENIED
        ? "Location access is turned off for this site."
        : "Your location could not be detected.";
      renderPlace();
    },
    { timeout: LOCATION_TIMEOUT_MS, maximumAge: LOCATION_MAX_AGE_MS }
  );
}

/** Fill the city list from the backend's catalogue (the cities it collects data for). */
async function loadCities() {
  try {
    const catalogue = await API.getAllergens();
    (catalogue.cities || []).forEach((city) => cityEl.append(new Option(city, city)));
    place.cities = cityEl.options.length > 1 ? "loaded" : "failed";
  } catch (err) {
    console.error("Report form, city list:", err);
    place.cities = "failed";
  }
  renderPlace();
}

/** Remember the city of the allergy profile, to offer it when there is no position. */
async function loadProfileCity() {
  try {
    const body = await API.getProfile();
    place.profileCity = (body.profile && body.profile.city) || "";
  } catch (err) {
    place.profileCity = "";   // no profile, or it could not be read: nothing to offer
  }
  renderPlace();
}

cityEl.addEventListener("change", () => {
  place.cityTouched = true;
  renderPlace();
});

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
    renderPlace();
    locateMe();
    loadCities();
    loadProfileCity();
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

/** The part of the request that says where: a chosen city wins over the position. */
function placePayload() {
  if (cityEl.value) return { city: cityEl.value };
  if (place.position) return { lat: place.position.lat, lon: place.position.lon };
  return null;
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  msgEl.className = "form-msg hidden";

  const where = placePayload();
  if (!where) {
    msgEl.textContent = place.state === "detecting"
      ? "Your location has not arrived yet. Allow it in your browser, or choose your city above."
      : "Choose your city above, so that the report can be matched with the conditions there.";
    msgEl.className = "form-msg error";
    cityEl.setAttribute("aria-invalid", "true");
    cityEl.focus();
    return;
  }

  const symptoms = {};
  document.querySelectorAll(".symptom-row").forEach((row) => {
    const key   = row.dataset.symptom;
    const value = parseInt(row.querySelector("input[type=range]").value, 10);
    symptoms[key] = value;
  });

  // No user_id here on purpose: the backend attributes the report to the
  // signed-in account (session cookie), so a client cannot report on another
  // participant's behalf.
  const payload = {
    ...where,
    symptoms,
    notes: document.getElementById("notes").value.trim(),
  };

  submitButton.disabled = true;
  try {
    const result = await API.submitReport(payload);
    msgEl.textContent = result.city
      ? `Report submitted for ${result.city}. Thank you!`
      : "Report submitted successfully. Thank you!";
    msgEl.className = "form-msg success";
    form.reset();
    place.cityTouched = false;
    renderPlace();
    document.querySelectorAll(".symptom-row output").forEach((o) => {
      o.textContent = "0";
      o.classList.remove("sev-mid", "sev-high");
      o.classList.add("sev-low");
    });
  } catch (err) {
    if (err.status === 401) {
      showSignInNotice();
      msgEl.textContent = "Your session has ended. Please sign in again; nothing was sent.";
    } else {
      msgEl.textContent = `Error: ${err.message}`;
    }
    msgEl.className = "form-msg error";
  } finally {
    submitButton.disabled = false;
  }
});
