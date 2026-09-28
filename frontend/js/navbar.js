/**
 * navbar.js — shared mobile nav toggle + account area.
 * Included on every page, alongside the identical <nav class="navbar"> markup
 * block (see frontend/README.md) and the single .navbar style block in
 * css/style.css. Uses session.js when the page loads it.
 */
document.addEventListener("DOMContentLoaded", () => {
  const toggle = document.querySelector(".navbar-toggle");
  const links = document.querySelector(".navbar-links");
  if (!toggle || !links) return;

  toggle.addEventListener("click", () => {
    const isOpen = links.classList.toggle("open");
    toggle.setAttribute("aria-expanded", String(isOpen));
  });

  // Collapse the menu after following a link (mobile UX).
  links.querySelectorAll("a").forEach((a) => {
    a.addEventListener("click", () => {
      links.classList.remove("open");
      toggle.setAttribute("aria-expanded", "false");
    });
  });
});

// Account area: "Sign in" for visitors; the account's email and a
// "Sign out" button once the server confirms a session.
document.addEventListener("DOMContentLoaded", async () => {
  const account = document.getElementById("navAccount");
  if (!account || typeof Session === "undefined") return;

  const onLoginPage = /login\.html$/.test(window.location.pathname);
  if (!onLoginPage) account.href = Session.signInUrl();

  const user = await Session.current();
  if (!user) return;

  account.textContent = user.email;
  account.title = `Signed in as ${user.email}`;
  account.href = "profile.html#account";
  account.classList.add("nav-account");

  const signOut = document.createElement("button");
  signOut.type = "button";
  signOut.className = "nav-signout";
  signOut.textContent = "Sign out";
  signOut.addEventListener("click", async () => {
    signOut.disabled = true;
    await Session.signOut();
    window.location.href = "index.html";
  });
  account.insertAdjacentElement("afterend", signOut);
});

// ── Banners under the navbar ────────────────────────────────────────────────
// Two things every page must say, whichever page the participant is on:
// that a demo account's symptom data is simulated (always, not dismissible),
// and that a high-risk day is coming (item #10, the in-app alert).

/** Names of the risk bands, as the backend sends them (app/services/risk.py). */
const RISK_BAND_NAMES = { low: "Low", moderate: "Moderate", high: "High", "very high": "Very high" };

/** "Wednesday 30 September" for an ISO date, read as a local calendar day. */
function formatForecastDay(iso, options = { weekday: "long", day: "numeric", month: "long" }) {
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(year, month - 1, day).toLocaleDateString("en-GB", options);
}

/** The allergen label behind a day's score, from the day's own factors. */
function driverLabel(day) {
  const factor = (day.factors || []).find((f) => f.allergen === day.driver);
  return factor ? factor.label : "";
}

function insertBanner(banner) {
  const navbar = document.querySelector(".navbar");
  if (!navbar) return;
  const existing = document.querySelectorAll(".site-banner");
  const anchor = existing.length ? existing[existing.length - 1] : navbar;
  anchor.insertAdjacentElement("afterend", banner);
}

function demoBanner() {
  const banner = document.createElement("div");
  banner.className = "site-banner demo-banner";
  banner.setAttribute("role", "note");
  // One span, so the banner's flex gap does not split the sentence apart.
  banner.innerHTML =
    "<span><strong>Demo account.</strong> The symptom reports of this account are " +
    "<strong>simulated</strong>, to show how the forecast learns; the pollen, " +
    "dust and weather data are real.</span>";
  return banner;
}

function alertBanner(alert, city) {
  const key = `allergymap_alert_dismissed_${alert.date}`;
  try {
    if (sessionStorage.getItem(key)) return null;
  } catch {
    /* storage unavailable: show the banner every time */
  }
  const banner = document.createElement("div");
  banner.className = `site-banner alert-banner band-${alert.band.replace(" ", "-")}`;
  banner.setAttribute("role", "status");

  const text = document.createElement("span");
  const headline = document.createElement("strong");
  headline.textContent =
    `${RISK_BAND_NAMES[alert.band] || alert.band} allergy risk on ${formatForecastDay(alert.date)}`;
  const cause = driverLabel(alert);
  text.append(
    headline,
    (city ? ` in ${city}` : "") + (cause ? `, mainly from ${cause.toLowerCase()}. ` : ". ")
  );

  const link = document.createElement("a");
  link.href = "dashboard.html#forecast";
  link.textContent = "See your forecast";

  const close = document.createElement("button");
  close.type = "button";
  close.className = "banner-close";
  close.setAttribute("aria-label", "Dismiss this alert");
  close.textContent = "×";
  close.addEventListener("click", () => {
    banner.remove();
    try {
      sessionStorage.setItem(key, "1");
    } catch {
      /* nothing to remember it in */
    }
  });

  banner.append(text, link, close);
  return banner;
}

document.addEventListener("DOMContentLoaded", async () => {
  if (typeof Session === "undefined") return;
  const user = await Session.current();
  if (!user) return;
  if (user.demo) insertBanner(demoBanner());

  const risk = await Session.risk();
  if (risk && risk.alert) {
    const banner = alertBanner(risk.alert, risk.city);
    if (banner) insertBanner(banner);
  }
});
