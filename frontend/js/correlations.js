/**
 * correlations.js — the "Symptoms and environment" card on the dashboard.
 *
 * Shows the results of the correlation engine (backend/README.md, "Correlation
 * engine"): how closely each environmental factor moves with one reported
 * symptom, across all participants (`GET /api/correlations`), for the reports
 * made in one city (`?city=`), or for the signed-in participant's own reports
 * (`GET /api/correlations/me`). Every report is matched with the conditions
 * in its city at the time it was made, or a chosen number of hours earlier.
 *
 * The engine refuses to give a coefficient from fewer than 20 matched
 * reports, so early in a deployment the card mostly explains how many reports
 * there are and how many are needed; it never fills the gap with anything.
 *
 * Like forecast.js it draws no Chart.js chart and still works if the chart
 * library fails to load. The coefficients are a table; the small bar in it
 * only repeats the number next to it (right of the centre line for a
 * positive value, left for a negative one), so nothing is shown by colour.
 *
 * Uses api.js and session.js.
 */
(() => {
  const card = document.getElementById("correlations");
  if (!card) return;

  const els = {
    symptom: document.getElementById("corrSymptom"),
    scope: document.getElementById("corrScope"),
    lag: document.getElementById("corrLag"),
    days: document.getElementById("corrDays"),
    results: document.getElementById("corrResults"),
  };

  /** Same names as the report form (report.html). */
  const SYMPTOM_LABELS = {
    overall_severity: "Overall severity",
    sneezing: "Sneezing",
    runny_nose: "Runny nose",
    itchy_eyes: "Itchy eyes",
    cough: "Cough",
    skin_rash: "Skin rash",
    wheezing: "Wheezing",
  };

  /** The backend's words for |coefficient| (app/services/statistics.describe_strength). */
  const STRENGTH_LABELS = {
    negligible: "Negligible", weak: "Weak", moderate: "Moderate", strong: "Strong",
  };

  /** The engine's minimum (MIN_SAMPLES); each result also carries it as `min_samples`. */
  const DEFAULT_MIN_PAIRS = 20;

  /** Only the latest request may render, so a slow answer never overwrites a newer one. */
  let latest = 0;

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function show(html) {
    els.results.innerHTML = html;
  }

  function note(text, linkHref, linkText) {
    show(
      `<p class="forecast-note">${escapeHtml(text)}</p>` +
      (linkHref ? `<a class="text-link" href="${escapeHtml(linkHref)}">${escapeHtml(linkText)}</a>` : "")
    );
  }

  function settings() {
    return {
      symptom: els.symptom.value,
      scope: els.scope.value,
      lagHours: Number(els.lag.value),
      days: Number(els.days.value),
    };
  }

  /** "+0.42", "-0.13". */
  function signed(value) {
    return (value > 0 ? "+" : "") + value.toFixed(2);
  }

  function formatP(p) {
    return p < 0.001 ? "&lt; 0.001" : p.toFixed(3);
  }

  function minPairs(analysis) {
    const first = (analysis.results || [])[0];
    return (first && first.min_samples) || DEFAULT_MIN_PAIRS;
  }

  function scopeName(scope) {
    if (scope === "all") return "all participants";
    if (scope === "me") return "your reports";
    return `reports made in ${scope}`;
  }

  function lagName(hours) {
    return hours === 0 ? "conditions at the time of each report" : `conditions ${hours} hours earlier`;
  }

  function bar(value) {
    const width = Math.min(50, Math.abs(value) * 50);
    const side = value >= 0 ? "left" : "right";
    return (
      `<span class="corr-bar" aria-hidden="true">` +
      `<span style="${side}:50%;width:${width.toFixed(1)}%"></span></span>`
    );
  }

  /** Whether the engine computed a coefficient (a factor that never varied has none). */
  function hasCoefficient(result) {
    return !result.insufficient_data && (result.spearman !== null || result.pearson !== null);
  }

  function factorName(result) {
    const unit = result.unit ? ` <small>${escapeHtml(result.unit)}</small>` : "";
    return `${escapeHtml(result.label)}${unit}`;
  }

  function row(result) {
    const rho = result.spearman;
    const r = result.pearson;
    const main = rho !== null ? rho : r;
    return (
      `<tr><th scope="row">${factorName(result)}</th>` +
      `<td class="num corr-value">${bar(main)}${rho !== null ? signed(rho) : ""}</td>` +
      `<td class="num">${r !== null ? signed(r) : ""}</td>` +
      `<td class="num">${result.p_value !== null ? formatP(result.p_value) : ""}</td>` +
      `<td><span class="strength">${escapeHtml(STRENGTH_LABELS[result.strength] || result.strength)}</span></td>` +
      `<td class="num">${result.n}</td></tr>`
    );
  }

  /** One line naming the factors left out of the table, and why. */
  function leftOut(results) {
    const flat = results.filter((x) => !x.insufficient_data && !hasCoefficient(x));
    const thin = results.filter((x) => x.insufficient_data);
    const lines = [];
    if (thin.length) {
      lines.push(
        `Not enough matched reports: ` +
        thin.map((x) => `${escapeHtml(x.label)} (${x.n} of ${x.min_samples || DEFAULT_MIN_PAIRS})`).join(", ") + "."
      );
    }
    if (flat.length) {
      lines.push(`Did not vary in this period, so no correlation: ${flat.map((x) => escapeHtml(x.label)).join(", ")}.`);
    }
    return lines.map((line) => `<p class="corr-thin">${line}</p>`).join("");
  }

  function table(analysis, current) {
    const results = analysis.results || [];
    const computed = results.filter(hasCoefficient);
    const summary =
      `${escapeHtml(SYMPTOM_LABELS[current.symptom] || current.symptom)} · ` +
      `${escapeHtml(scopeName(current.scope))} · ${analysis.pairs} reports matched · ` +
      `${escapeHtml(lagName(current.lagHours))} · last ${current.days} days`;
    if (!computed.length) {
      return (
        `<p id="corrSummary" class="corr-summary">${summary}</p>` +
        `<p class="forecast-note">No factor could be analysed with these settings.</p>` +
        leftOut(results)
      );
    }
    const tests = computed.length;
    return (
      `<p id="corrSummary" class="corr-summary">${summary}</p>` +
      `<div class="table-scroll"><table class="readings-table corr-table" aria-describedby="corrSummary">` +
      `<thead><tr><th scope="col">Factor</th>` +
      `<th scope="col" class="num" title="Spearman's rank correlation">Spearman ρ</th>` +
      `<th scope="col" class="num" title="Pearson's correlation">Pearson r</th>` +
      `<th scope="col" class="num">p</th>` +
      `<th scope="col">Strength</th>` +
      `<th scope="col" class="num" title="Reports matched with a value of this factor">Reports</th>` +
      `</tr></thead><tbody>${computed.map(row).join("")}</tbody></table></div>` +
      leftOut(results) +
      `<p class="fine-print">Both coefficients run from -1 to +1: a positive value means the ` +
      `symptom was stronger when the factor was higher. p is the chance of a correlation at least ` +
      `this strong if there were none. ${tests === 1 ? "One correlation was" : `${tests} correlations were`} ` +
      `computed at once, and about 1 in 20 can reach p &lt; 0.05 by chance alone. A correlation does ` +
      `not show that a factor causes symptoms. Environmental values are model estimates ` +
      `(CAMS via Open-Meteo) for the nearest of the ten cities; a factor needs at least ` +
      `${minPairs(analysis)} matched reports.</p>`
    );
  }

  function renderPublic(body, current) {
    const needed = minPairs(body);
    const where = current.scope === "all" ? "" : ` made in ${current.scope}`;
    if (!body.reports_considered) {
      note(`No symptom reports${where} in the last ${current.days} days yet.`);
    } else if (body.pairs < needed) {
      note(
        `${body.pairs} of the ${body.reports_considered} reports${where} in the last ${current.days} ` +
        `days could be matched with environmental data. A correlation needs at least ${needed}.`
      );
    } else {
      show(table(body, current));
    }
  }

  function renderMine(body, current) {
    const analysis = body.personal || {};
    const needed = minPairs(analysis);
    const noAllergens = !(body.allergens || []).length;
    const profileNote = noAllergens
      ? `<p class="fine-print">You have not declared any allergens, so only temperature and ` +
        `humidity are analysed. <a class="text-link" href="profile.html">Add them in your profile</a>.</p>`
      : "";

    if (!body.my_reports) {
      show(
        `<p class="forecast-note">You have no symptom reports in the last ${current.days} days. ` +
        `Your own correlations appear once ${needed} of your reports can be matched with ` +
        `environmental data.</p><a class="text-link" href="report.html">Report today's symptoms</a>` +
        profileNote
      );
    } else if (analysis.pairs < needed) {
      show(
        `<p class="forecast-note">${analysis.pairs} of your ${body.my_reports} reports in the last ` +
        `${current.days} days could be matched with environmental data. Your own correlations ` +
        `need at least ${needed}.</p><a class="text-link" href="report.html">Report today's symptoms</a>` +
        profileNote
      );
    } else {
      show(table(analysis, current) + profileNote);
    }
  }

  async function load() {
    const current = settings();
    const ticket = ++latest;
    els.results.setAttribute("aria-busy", "true");
    show(`<p class="forecast-note">Loading…</p>`);
    try {
      const options = { symptom: current.symptom, lagHours: current.lagHours, days: current.days };
      const body = current.scope === "me"
        ? await API.getMyCorrelations(options)
        : await API.getCorrelations({ ...options, city: current.scope === "all" ? "" : current.scope });
      if (ticket !== latest) return;
      if (current.scope === "me") renderMine(body, current);
      else renderPublic(body, current);
    } catch (err) {
      if (ticket !== latest) return;
      console.error("Correlations card:", err);
      if (err.status === 401) {
        note("Your session has ended. Sign in again to see your own correlations.",
          Session.signInUrl("dashboard.html"), "Sign in");
      } else {
        note("The correlations could not be loaded right now. Try again in a moment.");
      }
    } finally {
      if (ticket === latest) els.results.removeAttribute("aria-busy");
    }
  }

  /** Offer "Only my reports" to a signed-in participant, and start there. */
  async function init() {
    const user = await Session.current();
    if (user) {
      // Right after "All participants" (the city options sit in an optgroup).
      els.scope.options[0].after(new Option("Only my reports", "me"));
      els.scope.value = "me";
    }
    [els.symptom, els.scope, els.lag, els.days].forEach((el) => el.addEventListener("change", load));
    await load();
  }

  init().catch((err) => {
    console.error("Correlations card:", err);
    note("The correlations could not be loaded. Reload the page and try again.");
  });
})();
