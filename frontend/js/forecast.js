/**
 * forecast.js — the "Your forecast" card of myHealth, in its "Symptoms and
 * environment" section (items #6, #8, #9).
 *
 * Shows the signed-in participant's risk for today and the next three days,
 * from `GET /api/profiles/me/risk`, and says how it was worked out: from the
 * declared allergy profile alone, or personalised by what the participant's
 * own reports have taught the model. It never draws a chart, so it does not
 * depend on Chart.js and still works if the chart library fails to load.
 *
 * Uses navbar.js (formatForecastDay, driverLabel, midSentence,
 * riskBandName), api.js, session.js and myhealth.js (the card loads the
 * first time its section is opened).
 */
(() => {
  const card = document.getElementById("forecast");
  if (!card) return;

  const WEATHER_LABELS = { temperature: I18n.t("Temperature"), humidity: I18n.t("Humidity") };
  const EFFECT_TEXT = {
    raises: I18n.t("raises your risk"),
    lowers: I18n.t("lowers your risk"),
    "no clear effect": I18n.t("no clear effect"),
  };
  //: The alert's headline for each band; `{day}` is the day it is about.
  const ALERT_TITLES = {
    low: I18n.key("Low risk on {day}"),
    moderate: I18n.key("Moderate risk on {day}"),
    high: I18n.key("High risk on {day}"),
    "very high": I18n.key("Very high risk on {day}"),
  };
  const PARTICLE_ALLERGENS = ["saharan_dust", "particulates"];
  const TIPS = {
    pollen: [
      I18n.t("Keep windows closed in the morning and early evening, when pollen peaks."),
      I18n.t("Plan time outdoors for after rain, and avoid dry, windy afternoons."),
      I18n.t("Shower and change clothes after being outdoors; dry laundry indoors."),
      I18n.t("If your doctor has given you treatment for the season, keep it with you."),
    ],
    particles: [
      I18n.t("Limit strenuous activity outdoors while the dust lasts."),
      I18n.t("Keep windows closed; an air purifier helps indoors."),
      I18n.t("If you have asthma, keep your reliever inhaler with you."),
    ],
  };

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function show(html) {
    card.innerHTML = `<h2>${escapeHtml(I18n.t("Your forecast"))}</h2>${html}`;
  }

  function notice(text, linkHref, linkText) {
    show(
      `<p class="forecast-note">${escapeHtml(text)}</p>` +
      (linkHref
        ? `<a class="btn-primary" href="${escapeHtml(linkHref)}">${escapeHtml(linkText)}</a>`
        : "")
    );
  }

  function dayName(day) {
    if (day.days_ahead === 0) return I18n.t("Today");
    if (day.days_ahead === 1) return I18n.t("Tomorrow");
    return formatForecastDay(day.date, { weekday: "short", day: "numeric", month: "short" });
  }

  function bandClass(band) {
    return band ? `band-${band.replace(" ", "-")}` : "band-none";
  }

  function tile(day) {
    if (day.score === null || day.score === undefined) {
      return (
        `<li class="day-tile band-none">` +
        `<span class="day-name">${escapeHtml(dayName(day))}</span>` +
        `<span class="day-empty">${escapeHtml(I18n.t("No data yet"))}</span></li>`
      );
    }
    const cause = day.driver ? driverLabel(day) : "";
    return (
      `<li class="day-tile ${bandClass(day.band)}">` +
      `<span class="day-name">${escapeHtml(dayName(day))}</span>` +
      `<span class="risk-score mono" aria-label="${escapeHtml(I18n.t("Risk {score} of 100", { score: day.score }))}">${day.score}</span>` +
      `<span class="risk-chip">${escapeHtml(riskBandName(day.band))}</span>` +
      `<span class="day-cause">${escapeHtml(cause || I18n.t("Nothing notable"))}</span>` +
      (day.coverage === "partial" ? `<span class="day-partial">${escapeHtml(I18n.t("partial data"))}</span>` : "") +
      `</li>`
    );
  }

  /** allergen key -> label in the page's language, from the factors every day carries. */
  function labelsOf(days) {
    const labels = { ...WEATHER_LABELS };
    days.forEach((d) => (d.factors || []).forEach((f) => { labels[f.allergen] = I18n.t(f.label); }));
    return labels;
  }

  function methodBlock(body) {
    const model = body.model || {};
    const labels = labelsOf(body.days);
    if (body.method === "personal") {
      const weight = Math.round((model.weight || 0) * 100);
      const effects = (model.effects || [])
        .map((e) =>
          `<li class="effect effect-${e.direction.replace(/ /g, "-")}">` +
          `<span>${escapeHtml(labels[e.factor] || e.factor)}</span>` +
          `<span class="effect-text">${escapeHtml(EFFECT_TEXT[e.direction] || e.direction)}</span></li>`)
        .join("");
      const pending = (model.not_yet_learned || []).map((a) => labels[a] || a);
      return (
        `<div class="forecast-method">` +
        `<p>${I18n.t("<strong>Personalised from your reports.</strong> The model has learned from " +
          "{days} days of your symptom reports and now sets {weight}% of each score; " +
          "the rest comes from the allergy profile you declared.", { days: model.report_days, weight })}</p>` +
        `<h3 class="subhead">${escapeHtml(I18n.t("What your reports show"))}</h3><ul class="effects">${effects}</ul>` +
        (pending.length
          ? `<p class="fine-print">${I18n.t("Not learned yet, because it has not been in season while " +
            "you reported: {factors}. Your declared severity is used for it.", { factors: escapeHtml(pending.join(", ")) })}</p>`
          : "") +
        `</div>`
      );
    }
    const days = model.report_days || 0;
    const needed = model.needed_days || 10;
    const why = model.status === "needs_good_and_bad_days"
      ? I18n.t(" It also needs both good and bad days to compare: {bad} of your {days} days were bad.", { bad: model.bad_days, days })
      : "";
    return (
      `<div class="forecast-method">` +
      `<p>${I18n.t("<strong>Based on the allergy profile you declared.</strong> After {needed} days of " +
        "symptom reports, AllergyMap learns what actually affects you and personalises this " +
        "forecast.", { needed })}${escapeHtml(why)}</p>` +
      `<div class="learning" role="progressbar" aria-valuemin="0" aria-valuemax="${needed}" ` +
      `aria-valuenow="${Math.min(days, needed)}" aria-label="${escapeHtml(I18n.t("Report days so far"))}">` +
      `<span style="width:${Math.min(100, (100 * days) / needed)}%"></span></div>` +
      `<p class="fine-print">${escapeHtml(I18n.t("{done} of {needed} report days so far.", { done: Math.min(days, needed), needed }))} ` +
      `<a class="text-link" href="report.html">${escapeHtml(I18n.t("Report today's symptoms"))}</a></p>` +
      `</div>`
    );
  }

  function tipsBlock(body) {
    const risky = body.days.filter((d) => d.days_ahead >= 1 && d.score >= 50);
    if (!risky.length) return "";
    const kinds = new Set(risky.map((d) =>
      PARTICLE_ALLERGENS.includes(d.driver) ? "particles" : "pollen"));
    const tips = [...kinds].flatMap((k) => TIPS[k]);
    return (
      `<div class="forecast-tips"><h3 class="subhead">${escapeHtml(I18n.t("To prepare"))}</h3>` +
      `<ul>${tips.map((t) => `<li>${escapeHtml(t)}</li>`).join("")}</ul></div>`
    );
  }

  function render(body) {
    const alert = body.alert
      ? `<p class="risk-alert ${bandClass(body.alert.band)}"><strong>` +
        `${escapeHtml(I18n.t(ALERT_TITLES[body.alert.band] || I18n.key("Risk on {day}"),
          { day: formatForecastDay(body.alert.date) }))}</strong>` +
        (body.alert.driver
          ? escapeHtml(I18n.t(", mainly from {cause}", { cause: midSentence(driverLabel(body.alert)) })) : "") +
        `.</p>`
      : "";
    show(
      `<p class="forecast-sub">${escapeHtml(I18n.t("{city} · today and the next 3 days", { city: I18n.t(body.city) }))}</p>` +
      alert +
      `<ol class="forecast-days">${body.days.map(tile).join("")}</ol>` +
      methodBlock(body) +
      tipsBlock(body) +
      `<p class="fine-print">${escapeHtml(I18n.t("Scores run from 0 to 100; 50 or more is a high-risk day. " +
        "Estimated from environmental models (CAMS via Open-Meteo, Google Pollen) and your own " +
        "reports. Not medical advice."))}</p>`
    );
  }

  async function load() {
    const user = await Session.current();
    if (!user) {
      notice(I18n.t("Sign in and fill in your allergy profile to see your own risk for the next days."),
        Session.signInUrl("myhealth.html#causes"), I18n.t("Sign in"));
      return;
    }
    const body = await Session.risk();
    if (!body) {
      notice(I18n.t("Your forecast could not be loaded right now. Try again in a moment."));
    } else if (body.status === "no_profile") {
      notice(I18n.t("Fill in your allergy profile to see your risk for the next days."),
        "#profile", I18n.t("Set up your profile"));
    } else if (body.status === "no_city") {
      notice(I18n.t("Choose your city in your profile, so the forecast knows where you are."),
        "#profile", I18n.t("Choose your city"));
    } else if (body.status === "no_data") {
      notice(I18n.t("No environmental data has been collected for {city} for these days yet.", { city: I18n.t(body.city) }));
    } else {
      render(body);
    }
  }

  // Never leave the card on "Loading…": any failure becomes a message.
  MyHealth.onFirstShow("causes", () => load().catch((err) => {
    console.error("Forecast card:", err);
    notice(I18n.t("Your forecast could not be loaded. Reload the page; if it persists, " +
      "the app may have been updated while this page was open."));
  }));
})();
