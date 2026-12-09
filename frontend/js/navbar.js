/**
 * navbar.js — the site header, drawn by one script on every page.
 *
 * Each page carries only a placeholder and says which page it is:
 *
 *     <header class="site-header" id="siteHeader" data-page="map"></header>
 *     <script src="js/navbar.js"></script>
 *
 * The script tag comes straight after the placeholder, so the header is
 * filled in before the rest of the page is parsed and nothing jumps. One
 * place to change the menu, instead of the same block copied into every page.
 *
 * The header has two tiers, as clinical sites do:
 *
 * - a slim strip that says what this is (a research platform, information
 *   and not medical advice), with the language switch (EN | GR) at its
 *   right end;
 * - the main bar: the brand, the pages (Map, myHealth), the one action the
 *   platform asks of a participant ("Report symptoms") as a button, and the
 *   account ("Sign in", or "Sign out" once the server confirms a session;
 *   the account's email is shown in myHealth, under "My allergy data", not
 *   here).
 *
 * Under the header come the banners every page must show: that a demo
 * account's symptom data is simulated, and that a high-risk day is coming.
 *
 * Every text here goes through js/i18n.js, which every page loads in its
 * <head>, as `I18n.site.t`: the header and its banners are in the
 * participant's language on every page, also on a page whose own text is
 * not translated.
 *
 * Uses session.js when the page loads it (the account area and the banners
 * wait for DOMContentLoaded, by which time it is there). Also defines the
 * small helpers the pages share: riskBandName,
 * formatForecastDay, driverLabel, midSentence.
 */

/** The pages of the main menu, in order: [data-page value, file, label]. */
const NAV_PAGES = [
  ["map", "index.html", I18n.key("Map")],
  ["myhealth", "myhealth.html", I18n.key("myHealth")],
  ["news", "news.html", I18n.key("News")],
];

/** The brand mark: a map pin carrying a cross (drawn here, not an image file). */
const BRAND_MARK =
  '<svg class="brand-mark" viewBox="0 0 32 32" width="34" height="34" aria-hidden="true" focusable="false">' +
  '<path class="brand-mark-pin" d="M16 1.5C9.6 1.5 4.5 6.6 4.5 13c0 7.9 9.5 16.3 10.7 17.3a1.2 1.2 0 0 0 1.6 0C18 29.3 27.5 20.9 27.5 13 27.5 6.6 22.4 1.5 16 1.5z"/>' +
  '<path class="brand-mark-cross" d="M14.3 7.5h3.4v3.8h3.8v3.4h-3.8v3.8h-3.4v-3.8h-3.8v-3.4h3.8z"/>' +
  "</svg>";

/**
 * The language switch: one button per language, the current one pressed.
 * Each button is written in its own language ("GR", read out as "Ελληνικά").
 */
function languageSwitch() {
  const buttons = I18n.languages.map(({ code, short, name }) =>
    `<button type="button" class="lang-option" data-lang="${code}" lang="${code}" ` +
      `aria-pressed="${code === I18n.lang}" title="${name}">` +
      `<span aria-hidden="true">${short}</span><span class="visually-hidden">${name} (${short})</span></button>`);
  return `<div class="lang-switch" role="group" aria-label="${I18n.site.t("Language")}">${buttons.join("")}</div>`;
}

function renderHeader() {
  const header = document.getElementById("siteHeader");
  if (!header) return;
  const t = I18n.site.t;
  const page = header.dataset.page || "";
  const current = (name) => (name === page ? ' aria-current="page"' : "");
  const links = NAV_PAGES
    .map(([name, file, label]) => `<li><a href="${file}"${current(name)}>${t(label)}</a></li>`)
    .join("");

  // The header is in the chosen language on every page, also on a page
  // whose own text is not translated: it says so for itself.
  header.lang = I18n.lang;
  header.innerHTML =
    '<div class="utility-bar">' +
      '<div class="utility-inner">' +
        `<p class="utility-note"><span class="utility-tag">${t("Research platform")}</span>` +
          `<span class="utility-wide">${t("University of Patras · Information only, not medical advice")}</span>` +
          `<span class="utility-narrow">${t("Not medical advice")}</span></p>` +
        languageSwitch() +
      "</div>" +
    "</div>" +
    '<div class="main-bar">' +
      `<a class="brand" href="index.html" aria-label="${t("AllergyMap: the map")}">` +
        BRAND_MARK +
        '<span class="brand-text"><span class="brand-name">AllergyMap</span>' +
        `<span class="brand-tagline">${t("Allergy and air monitoring Greece")}</span></span>` +
      "</a>" +
      `<button type="button" class="nav-toggle" aria-label="${t("Menu")}" aria-expanded="false" aria-controls="siteNav">` +
        "<span></span><span></span><span></span>" +
      "</button>" +
      `<nav class="site-nav" id="siteNav" aria-label="${I18n.site.tc("navigation", "Main")}">` +
        `<ul class="nav-links">${links}</ul>` +
        '<div class="nav-actions">' +
          `<a class="nav-cta" href="report.html"${current("report")}>${t("Report symptoms")}</a>` +
          `<a class="nav-account" id="navAccount" href="login.html"${current("login")}>${t("Sign in")}</a>` +
        "</div>" +
      "</nav>" +
    "</div>";

  header.querySelectorAll(".lang-option").forEach((button) => {
    button.addEventListener("click", () => I18n.set(button.dataset.lang));
  });

  const toggle = header.querySelector(".nav-toggle");
  const nav = header.querySelector(".site-nav");
  const setOpen = (open) => {
    nav.classList.toggle("open", open);
    toggle.setAttribute("aria-expanded", String(open));
  };
  toggle.addEventListener("click", () => setOpen(!nav.classList.contains("open")));
  // Collapse the menu after following a link, and on Escape (mobile).
  nav.querySelectorAll("a").forEach((a) => a.addEventListener("click", () => setOpen(false)));
  header.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && nav.classList.contains("open")) {
      setOpen(false);
      toggle.focus();
    }
  });
}

renderHeader();

// Account area: a "Sign in" link for visitors, replaced by a "Sign out"
// button once the server confirms a session.
document.addEventListener("DOMContentLoaded", async () => {
  const account = document.getElementById("navAccount");
  if (!account || typeof Session === "undefined") return;

  const onLoginPage = /login\.html$/.test(window.location.pathname);
  if (!onLoginPage) account.href = Session.signInUrl();

  const user = await Session.current();
  if (!user) return;

  const signOut = document.createElement("button");
  signOut.type = "button";
  signOut.className = "nav-account nav-signout";
  signOut.textContent = I18n.site.t("Sign out");
  signOut.addEventListener("click", async () => {
    signOut.disabled = true;
    await Session.signOut();
    window.location.href = "index.html";
  });
  account.replaceWith(signOut);
});

// ── Banners under the header ────────────────────────────────────────────────
// Two things every page must say, whichever page the participant is on:
// that a demo account's symptom data is simulated (always, not dismissible),
// and that a high-risk day is coming (item #10, the in-app alert).

/** The headline of the alert for each band; `{day}` is the day it is about. */
const ALERT_HEADLINES = {
  low: I18n.key("Low allergy risk on {day}"),
  moderate: I18n.key("Moderate allergy risk on {day}"),
  high: I18n.key("High allergy risk on {day}"),
  "very high": I18n.key("Very high allergy risk on {day}"),
};

/** "Wednesday 30 September" for an ISO date, read as a local calendar day, in the language of the page's text. */
function formatForecastDay(iso, options = { weekday: "long", day: "numeric", month: "long" },
  locale = I18n.pageLocale()) {
  const [year, month, day] = iso.split("-").map(Number);
  return new Date(year, month - 1, day).toLocaleDateString(locale, options);
}

/**
 * The name of a risk band as a page shows it ("Very high"), in the language
 * of the page's text. Asked for when it is shown, not kept in a table: this
 * script runs before the page is translated.
 */
function riskBandName(band) {
  switch (band) {
    case "low": return I18n.tc("risk", "Low");
    case "moderate": return I18n.tc("risk", "Moderate");
    case "high": return I18n.tc("risk", "High");
    case "very high": return I18n.tc("risk", "Very high");
    default: return band;
  }
}

/** The allergen label behind a day's score, from the day's own factors, in the language of the page's text. */
function driverLabel(day) {
  const factor = (day.factors || []).find((f) => f.allergen === day.driver);
  return factor ? I18n.t(factor.label) : "";
}

/** First words that keep their capital inside a sentence. */
const PROPER_FIRST_WORDS = new Set(["Saharan"]);

/**
 * A factor's label as it reads inside a sentence: "Olive pollen" becomes
 * "olive pollen", while an abbreviation or a name at the start keeps its
 * capitals ("PM2.5", "Saharan dust"). Only the first letter can change.
 * The same holds for the Greek labels ("Γύρη ελιάς" becomes "γύρη ελιάς").
 */
function midSentence(label) {
  if (!label) return "";
  const first = label.split(/\s+/)[0];
  if (/\d/.test(first) || first === first.toUpperCase() || PROPER_FIRST_WORDS.has(first)) return label;
  return label.charAt(0).toLowerCase() + label.slice(1);
}

function insertBanner(banner) {
  const header = document.querySelector(".site-header");
  if (!header) return;
  const existing = document.querySelectorAll(".site-banner");
  const anchor = existing.length ? existing[existing.length - 1] : header;
  anchor.insertAdjacentElement("afterend", banner);
}

function demoBanner() {
  const banner = document.createElement("div");
  banner.className = "site-banner demo-banner";
  banner.setAttribute("role", "note");
  // One span, so the banner's flex gap does not split the sentence apart.
  banner.innerHTML = `<span>${I18n.site.t(
    "<strong>Demo account.</strong> The symptom reports of this account are " +
    "<strong>simulated</strong>, to show how the forecast learns; the pollen, " +
    "dust and weather data are real.")}</span>`;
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
  headline.textContent = I18n.site.t(ALERT_HEADLINES[alert.band] || I18n.key("Allergy risk on {day}"),
    { day: formatForecastDay(alert.date, undefined, I18n.locale) });
  // Where and from what, as whole phrases: Greek says "in Athens" with the
  // city's own article, and the cause in its own form.
  const where = city ? ` ${I18n.site.t(`in ${city}`)}` : "";
  const cause = midSentence(I18n.site.t(driverLabel(alert)));
  text.append(headline, `${where}${cause ? I18n.site.t(", mainly from {cause}.", { cause }) : "."} `);

  const link = document.createElement("a");
  link.href = "myhealth.html#forecast";
  link.textContent = I18n.site.t("See your forecast");

  const close = document.createElement("button");
  close.type = "button";
  close.className = "banner-close";
  close.setAttribute("aria-label", I18n.site.t("Dismiss this alert"));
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
