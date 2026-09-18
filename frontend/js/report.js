/**
 * report.js — Handles geolocation, slider updates, and form submission.
 * Loads on report.html, after api.js and session.js.
 *
 * Reporting needs an account: a visitor who is not signed in sees a prompt to
 * sign in, and the form stays disabled.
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

// ── Geolocation ───────────────────────────────────────────────────────────
const statusEl = document.getElementById("locationStatus");
const latInput  = document.getElementById("lat");
const lonInput  = document.getElementById("lon");

/** Ask the browser for the current position (only once signed in). */
function locateMe() {
  if (!navigator.geolocation) {
    statusEl.textContent = "Geolocation not supported. Please enter city manually.";
    return;
  }
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      latInput.value = pos.coords.latitude.toFixed(6);
      lonInput.value = pos.coords.longitude.toFixed(6);
      statusEl.textContent = `Location set: ${latInput.value}, ${lonInput.value}`;
      statusEl.classList.add("success");
    },
    () => {
      statusEl.textContent = "Could not detect location. Please enter city manually.";
      statusEl.classList.add("warn-box");
    }
  );
}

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
    locateMe();
  } else {
    showSignInNotice();
    statusEl.textContent = "Your location is asked for once you are signed in.";
  }
});

// ── Form submission ───────────────────────────────────────────────────────
const form   = document.getElementById("reportForm");
const msgEl  = document.getElementById("formMsg");

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  msgEl.className = "form-msg hidden";

  const lat = parseFloat(latInput.value);
  const lon = parseFloat(lonInput.value);

  if (isNaN(lat) || isNaN(lon)) {
    msgEl.textContent = "Location is required. Please allow geolocation or type a city.";
    msgEl.className = "form-msg error";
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
    lat,
    lon,
    city: document.getElementById("city").value.trim(),
    symptoms,
    notes: document.getElementById("notes").value.trim(),
  };

  try {
    await API.submitReport(payload);
    msgEl.textContent = "Report submitted successfully. Thank you!";
    msgEl.className = "form-msg success";
    form.reset();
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
  }
});
