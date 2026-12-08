/**
 * correlations.js — the "Symptoms and environment" card of myHealth, in the
 * section of the same name.
 *
 * Shows the results of the correlation engine (backend/README.md, "Correlation
 * engine"), in three parts that always describe the same reports and period:
 *
 * 1. How closely each environmental factor moves with one reported symptom,
 *    across all participants (`GET /api/correlations`), for the reports made
 *    in one city (`?city=`), or for the signed-in participant's own reports
 *    (`GET /api/correlations/me`). Every report is matched with the conditions
 *    in its city at the time it was made, or a chosen number of hours earlier.
 * 2. The same coefficients at every delay the engine tries, side by side
 *    (`/lags`), so a delay is compared with the others and not picked alone.
 * 3. The average symptom score when one factor was low, medium or high, split
 *    by temperature or humidity (`/combinations`): what a single coefficient
 *    cannot show, such as pollen mattering mostly on warm days.
 *
 * The engine refuses to give a coefficient from fewer than 20 matched
 * reports, so early in a deployment the card mostly explains how many reports
 * there are and how many are needed; it never fills the gap with anything.
 * Parts 2 and 3 appear only when part 1 has a table.
 *
 * Like forecast.js it draws no Chart.js chart and still works if the chart
 * library fails to load. Everything is a table of numbers; the small bars
 * only repeat the number next to them, so nothing is shown by colour alone.
 * While new numbers load, the old ones stay in place, dimmed.
 *
 * Uses api.js, session.js and myhealth.js (the card loads the first time its
 * section is opened).
 */
(() => {
  const card = document.getElementById("correlations");
  if (!card) return;

  const t = I18n.t;      // the card's texts in the page's language (js/i18n.js)
  /** A name the backend sends in English (a factor, a unit), in the page's language. */
  const named = (text) => (text ? t(text) : "");

  const els = {
    symptom: document.getElementById("corrSymptom"),
    scope: document.getElementById("corrScope"),
    lag: document.getElementById("corrLag"),
    days: document.getElementById("corrDays"),
    results: document.getElementById("corrResults"),
    extras: document.getElementById("corrExtras"),
    lags: document.getElementById("corrLags"),
    comboFactor: document.getElementById("comboFactor"),
    comboModifier: document.getElementById("comboModifier"),
    combo: document.getElementById("corrCombo"),
  };

  /** Same names as the report form (report.html). */
  const SYMPTOM_LABELS = {
    overall_severity: t("Overall severity"),
    rhinitis: t("Rhinitis symptoms"),
    asthma: t("Asthma symptoms"),
    conjunctivitis: t("Conjunctivitis (eyes) symptoms"),
    sneezing: t("Sneezing"),
    runny_nose: t("Runny nose"),
    itchy_eyes: t("Itchy eyes"),
    cough: t("Cough"),
    skin_rash: t("Skin rash"),
    wheezing: t("Wheezing"),
  };

  /** The backend's words for |coefficient| (app/services/statistics.describe_strength). */
  const STRENGTH_LABELS = {
    negligible: t("Negligible"), weak: t("Weak"), moderate: I18n.tc("strength", "Moderate"), strong: t("Strong"),
  };

  /** Column headings of the delay comparison (the engine's LAG_CANDIDATES). */
  const LAG_HEADINGS = {
    0: t("At report time"), 3: t("3 h earlier"), 6: t("6 h earlier"), 12: t("12 h earlier"), 24: t("24 h earlier"),
  };

  const BANDS = ["low", "medium", "high"];
  const BAND_LABELS = { low: I18n.tc("band", "Low"), medium: I18n.tc("band", "Medium"), high: I18n.tc("band", "High") };

  /** The engine's minimum (MIN_SAMPLES); each result also carries it as `min_samples`. */
  const DEFAULT_MIN_PAIRS = 20;

  /** Symptom scores run from 0 to this (the report form's sliders). */
  const SCORE_MAX = 12;

  /** Only the latest request may render, so a slow answer never overwrites a newer one. */
  let latest = 0;
  let comboLatest = 0;

  /**
   * The last delay scan and the settings it belongs to. The scan does not
   * depend on the delay chosen under Conditions, so changing only that
   * redraws the table (another column shaded) without asking again.
   */
  let lagScan = { key: "", body: null };

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function show(html) {
    els.results.innerHTML = html;
  }

  function noteHtml(text) {
    return `<p class="forecast-note">${escapeHtml(text)}</p>`;
  }

  function note(text, linkHref, linkText) {
    show(
      noteHtml(text) +
      (linkHref ? `<a class="text-link" href="${escapeHtml(linkHref)}">${escapeHtml(linkText)}</a>` : "")
    );
  }

  /** Dim a part of the card while its numbers reload, keeping what it shows. */
  function setBusy(element, busy) {
    if (!element) return;
    if (busy) element.setAttribute("aria-busy", "true");
    else element.removeAttribute("aria-busy");
  }

  function settings() {
    return {
      symptom: els.symptom.value,
      scope: els.scope.value,
      lagHours: Number(els.lag.value),
      days: Number(els.days.value),
    };
  }

  const fixed = I18n.fixed;      // "0.42", in Greek "0,42"

  /** "+0.42", "-0.13". */
  function signed(value) {
    return (value > 0 ? "+" : "") + fixed(value, 2);
  }

  /** A p value as text ("0.012", "< 0.001"); the caller escapes it where it goes into markup. */
  function pText(p) {
    return p < 0.001 ? `< ${fixed(0.001, 3)}` : fixed(p, 3);
  }

  function formatP(p) {
    return escapeHtml(pText(p));
  }

  function minPairs(analysis) {
    const first = (analysis.results || [])[0];
    return (first && first.min_samples) || DEFAULT_MIN_PAIRS;
  }

  function scopeName(scope) {
    if (scope === "all") return t("all participants");
    if (scope === "me") return t("your reports");
    // "in Athens" is one text: Greek puts the city's own article with it.
    return t("reports made {where}", { where: t(`in ${scope}`) });
  }

  function lagName(hours) {
    return hours === 0 ? t("conditions at the time of each report") : t("conditions {hours} hours earlier", { hours });
  }

  function symptomName(symptom) {
    return SYMPTOM_LABELS[symptom] || symptom;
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

  /** The coefficient the card leads with: Spearman's, or Pearson's without it. */
  function coefficient(result) {
    if (!result || !hasCoefficient(result)) return null;
    return result.spearman !== null ? result.spearman : result.pearson;
  }

  function factorName(result) {
    const unit = result.unit ? ` <small>${escapeHtml(named(result.unit))}</small>` : "";
    return `${escapeHtml(named(result.label))}${unit}`;
  }

  // ── Part 1: every factor against the symptom ─────────────────────────────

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
      lines.push(t("Not enough matched reports: {list}.", {
        list: thin.map((x) => `${escapeHtml(named(x.label))} (${t("{n} of {needed}",
          { n: x.n, needed: x.min_samples || DEFAULT_MIN_PAIRS })})`).join(", "),
      }));
    }
    if (flat.length) {
      lines.push(t("Did not vary in this period, so no correlation: {list}.",
        { list: flat.map((x) => escapeHtml(named(x.label))).join(", ") }));
    }
    return lines.map((line) => `<p class="corr-thin">${line}</p>`).join("");
  }

  function table(analysis, current) {
    const results = analysis.results || [];
    const computed = results.filter(hasCoefficient);
    const summary = t("{symptom} · {scope} · {pairs} reports matched · {lag} · last {days} days", {
      symptom: escapeHtml(symptomName(current.symptom)), scope: escapeHtml(scopeName(current.scope)),
      pairs: analysis.pairs, lag: escapeHtml(lagName(current.lagHours)), days: current.days,
    });
    if (!computed.length) {
      return (
        `<p id="corrSummary" class="corr-summary">${summary}</p>` +
        noteHtml(t("No factor could be analysed with these settings.")) +
        leftOut(results)
      );
    }
    const tests = computed.length;
    return (
      `<p id="corrSummary" class="corr-summary">${summary}</p>` +
      `<div class="table-scroll"><table class="readings-table corr-table" aria-describedby="corrSummary">` +
      `<thead><tr><th scope="col">${escapeHtml(t("Factor"))}</th>` +
      `<th scope="col" class="num" title="${escapeHtml(t("Spearman's rank correlation"))}">Spearman ρ</th>` +
      `<th scope="col" class="num" title="${escapeHtml(t("Pearson's correlation"))}">Pearson r</th>` +
      `<th scope="col" class="num">p</th>` +
      `<th scope="col">${escapeHtml(t("Strength"))}</th>` +
      `<th scope="col" class="num" title="${escapeHtml(t("Reports matched with a value of this factor"))}">${escapeHtml(t("Reports"))}</th>` +
      `</tr></thead><tbody>${computed.map(row).join("")}</tbody></table></div>` +
      leftOut(results) +
      `<p class="fine-print">${I18n.tn(
        "Both coefficients run from -1 to +1: a positive value means the " +
        "symptom was stronger when the factor was higher. p is the chance of a correlation at least " +
        "this strong if there were none. One correlation was " +
        "computed at once, and about 1 in 20 can reach p &lt; 0.05 by chance alone. A correlation does " +
        "not show that a factor causes symptoms. Environmental values are model estimates " +
        "(CAMS via Open-Meteo) for the nearest of the ten cities; a factor needs at least " +
        "{needed} matched reports.",
        "Both coefficients run from -1 to +1: a positive value means the " +
        "symptom was stronger when the factor was higher. p is the chance of a correlation at least " +
        "this strong if there were none. {n} correlations were " +
        "computed at once, and about 1 in 20 can reach p &lt; 0.05 by chance alone. A correlation does " +
        "not show that a factor causes symptoms. Environmental values are model estimates " +
        "(CAMS via Open-Meteo) for the nearest of the ten cities; a factor needs at least " +
        "{needed} matched reports.",
        tests, { needed: minPairs(analysis) })}</p>`
    );
  }

  /**
   * Draw the population or city view.
   * @returns {Object[]} the factors that got a coefficient (none when only a note is shown)
   */
  function renderPublic(body, current) {
    const needed = minPairs(body);
    const where = current.scope === "all" ? null : t(`in ${current.scope}`);
    if (!body.reports_considered) {
      note(where ? t("No symptom reports made {where} in the last {days} days yet.", { where, days: current.days })
        : t("No symptom reports in the last {days} days yet.", { days: current.days }));
      return [];
    }
    if (body.pairs < needed) {
      const figures = { pairs: body.pairs, considered: body.reports_considered, days: current.days, needed };
      note(where
        ? t("{pairs} of the {considered} reports made {where} in the last {days} " +
          "days could be matched with environmental data. A correlation needs at least {needed}.", { ...figures, where })
        : t("{pairs} of the {considered} reports in the last {days} " +
          "days could be matched with environmental data. A correlation needs at least {needed}.", figures));
      return [];
    }
    show(table(body, current));
    return (body.results || []).filter(hasCoefficient);
  }

  /**
   * Draw the signed-in participant's own view.
   * @returns {Object[]} the factors that got a coefficient (none when only a note is shown)
   */
  function renderMine(body, current) {
    const analysis = body.personal || {};
    const needed = minPairs(analysis);
    const noAllergens = !(body.allergens || []).length;
    const profileNote = noAllergens
      ? `<p class="fine-print">${t("You have not declared any allergens, so only temperature and " +
        'humidity are analysed. <a class="text-link" href="#profile">Add them in your profile</a>.')}</p>`
      : "";

    if (!body.my_reports) {
      show(
        noteHtml(t("You have no symptom reports in the last {days} days. " +
          "Your own correlations appear once {needed} of your reports can be matched with " +
          "environmental data.", { days: current.days, needed })) +
        `<a class="text-link" href="report.html">${escapeHtml(t("Report today's symptoms"))}</a>` +
        profileNote
      );
      return [];
    }
    if (analysis.pairs < needed) {
      show(
        noteHtml(t("{pairs} of your {reports} reports in the last " +
          "{days} days could be matched with environmental data. Your own correlations " +
          "need at least {needed}.", { pairs: analysis.pairs, reports: body.my_reports, days: current.days, needed })) +
        `<a class="text-link" href="report.html">${escapeHtml(t("Report today's symptoms"))}</a>` +
        profileNote
      );
      return [];
    }
    show(table(analysis, current) + profileNote);
    return (analysis.results || []).filter(hasCoefficient);
  }

  // ── Part 2: the same coefficients at every delay ─────────────────────────

  function lagHeading(hours) {
    return LAG_HEADINGS[hours] || t("{hours} h earlier", { hours });
  }

  /** What one cell of the delay table says on hover: the figures behind it. */
  function lagCellHint(result, scan) {
    const where = lagHeading(scan.lag_hours).toLowerCase();
    if (!result) return t("No value {where}.", { where });
    const label = named(result.label);
    if (result.insufficient_data) {
      return t("{label}, {where}: {n} of the {needed} matched reports a coefficient needs.",
        { label, where, n: result.n, needed: result.min_samples || DEFAULT_MIN_PAIRS });
    }
    if (!hasCoefficient(result)) return t("{label}, {where}: the factor did not vary.", { label, where });
    const parts = [];
    if (result.spearman !== null) parts.push(`Spearman ρ ${signed(result.spearman)}`);
    if (result.pearson !== null) parts.push(`Pearson r ${signed(result.pearson)}`);
    if (result.p_value !== null) parts.push(`p ${pText(result.p_value)}`);
    parts.push(reportCount(result.n));
    return `${label}, ${where}: ${parts.join(", ")}.`;
  }

  function lagTable(body, current) {
    const scans = body.scans || [];
    const byVariable = new Map();
    scans.forEach((scan) => {
      (scan.results || []).forEach((result) => {
        if (!byVariable.has(result.variable)) {
          byVariable.set(result.variable, { result, values: {}, details: {} });
        }
        const entry = byVariable.get(result.variable);
        entry.values[scan.lag_hours] = coefficient(result);
        entry.details[scan.lag_hours] = result;
      });
    });

    const rows = [...byVariable.values()]
      .map((entry) => {
        const known = scans.map((scan) => entry.values[scan.lag_hours]).filter((v) => v !== null && v !== undefined);
        return { ...entry, peak: known.length ? Math.max(...known.map(Math.abs)) : null, count: known.length };
      })
      .filter((entry) => entry.peak !== null)
      .sort((a, b) => b.peak - a.peak);

    if (!rows.length) {
      return noteHtml(t("No factor has enough matched reports at any of these delays."));
    }

    const isCurrent = (scan) => scan.lag_hours === current.lagHours;
    const mark = (scan) => (isCurrent(scan) ? " is-current" : "");
    const head = scans.map((scan) =>
      `<th scope="col" class="num${mark(scan)}">${escapeHtml(lagHeading(scan.lag_hours))}</th>`
    ).join("");
    const bodyRows = rows.map((entry) => {
      const cells = scans.map((scan) => {
        const value = entry.values[scan.lag_hours];
        const hint = escapeHtml(lagCellHint(entry.details[scan.lag_hours], scan));
        if (value === null || value === undefined) {
          return `<td class="num${mark(scan)}" title="${hint}"><span class="muted">—</span></td>`;
        }
        // Compared as displayed (two decimals), so two values that look the
        // same are never marked differently.
        const strongest = Number(entry.peak.toFixed(2)) > 0 &&
          Math.abs(value).toFixed(2) === entry.peak.toFixed(2);
        const text = strongest ? `<strong class="corr-peak">${signed(value)}</strong>` : signed(value);
        return `<td class="num${mark(scan)}" title="${hint}">${text}</td>`;
      }).join("");
      return `<tr><th scope="row">${factorName(entry.result)}</th>${cells}</tr>`;
    }).join("");
    const matched = scans.map((scan) => `<td class="num${mark(scan)}">${scan.pairs}</td>`).join("");
    const total = rows.reduce((sum, entry) => sum + entry.count, 0);

    return (
      `<p id="corrLagsSummary" class="corr-summary">${t("Spearman ρ · {symptom} · {scope} · last {days} days", {
        symptom: escapeHtml(symptomName(current.symptom)), scope: escapeHtml(scopeName(current.scope)), days: current.days,
      })}</p>` +
      `<div class="table-scroll"><table class="readings-table corr-lags" aria-describedby="corrLagsSummary">` +
      `<thead><tr><th scope="col">${escapeHtml(t("Factor"))}</th>${head}</tr></thead>` +
      `<tbody>${bodyRows}</tbody>` +
      `<tfoot><tr><th scope="row">${escapeHtml(t("Reports matched"))}</th>${matched}</tr></tfoot></table></div>` +
      `<p class="fine-print">${escapeHtml(t("The shaded column is the delay chosen under Conditions; choose another " +
        "there to see its p values. The strongest value of each row (the one furthest from zero) is " +
        "underlined. The table holds {total} coefficients, and with {delays} delays for every " +
        "factor one of them is always the strongest: a delay means something only when it stands out " +
        "clearly from the others. A dash means too few matched reports, or a factor that did not vary.",
        { total, delays: scans.length }))}</p>`
    );
  }

  async function loadLags(current, ticket) {
    const key = [current.symptom, current.scope, current.days].join("|");
    if (lagScan.key === key && lagScan.body) {
      els.lags.innerHTML = lagTable(lagScan.body, current);
      setBusy(els.lags, false);
      return;
    }
    setBusy(els.lags, true);
    try {
      const body = await API.getCorrelationLags({
        symptom: current.symptom,
        days: current.days,
        city: current.scope === "all" || current.scope === "me" ? "" : current.scope,
        mine: current.scope === "me",
      });
      if (ticket !== latest) return;
      lagScan = { key, body };
      els.lags.innerHTML = lagTable(body, current);
    } catch (err) {
      if (ticket !== latest) return;
      console.error("Correlations card, delays:", err);
      els.lags.innerHTML = noteHtml(t("The comparison of delays could not be loaded right now."));
    } finally {
      if (ticket === latest) setBusy(els.lags, false);
    }
  }

  // ── Part 3: one factor, split by temperature or humidity ─────────────────

  /** "21.3", "0.08", "140": enough digits to tell the cut points apart. */
  function formatCut(value) {
    const size = Math.abs(value);
    if (size >= 100) return fixed(value, 0);
    if (size >= 10) return fixed(value, 1);
    const digits = (String(Number(value.toFixed(2))).split(".")[1] || "").length;    // no trailing zeros: "0.08", "5"
    return fixed(value, digits);
  }

  function bandRange(band, cuts, unit) {
    const low = formatCut(cuts[0]);
    const high = formatCut(cuts[1]);
    if (band === "low") return t("up to {value} {unit}", { value: low, unit: named(unit) });
    if (band === "medium") return t("{low} to {high} {unit}", { low, high, unit: named(unit) });
    return t("above {value} {unit}", { value: high, unit: named(unit) });
  }

  function reportCount(n) {
    return n === 1 ? t("{n} report", { n }) : t("{n} reports", { n });
  }

  function comboCell(cell, minimum, where) {
    const hint = escapeHtml(where);
    if (cell.mean_severity === null || cell.mean_severity === undefined) {
      const why = cell.n ? t("{reports}, needs {minimum}", { reports: reportCount(cell.n), minimum }) : t("no reports");
      return `<td title="${hint}"><span class="combo-cell"><span class="combo-mean muted">—</span>` +
        `<span class="combo-n">${why}</span></span></td>`;
    }
    const width = Math.max(0, Math.min(100, (cell.mean_severity / SCORE_MAX) * 100));
    return (
      `<td title="${hint}"><span class="combo-cell">` +
      `<span class="combo-mean">${fixed(cell.mean_severity, 1)}</span>` +
      `<span class="combo-bar" aria-hidden="true"><span style="width:${width.toFixed(1)}%"></span></span>` +
      `<span class="combo-n">${reportCount(cell.n)}</span></span></td>`
    );
  }

  function comboTable(body, current) {
    if (!body.available) {
      const pair = t("{factor} and {modifier}",
        { factor: named(body.variable_label), modifier: midSentence(named(body.modifier_label)) });
      return noteHtml(body.n < 3
        ? t("{pair}: too few reports have both values to split them into low, medium and high.", { pair })
        : t("{pair} cannot be split into low, medium and high here: in the {reports} " +
          "with both values, one of the two barely varied.", { pair, reports: reportCount(body.n) }));
    }
    const variable = escapeHtml(named(body.variable_label));
    const modifier = escapeHtml(named(body.modifier_label));

    const cellAt = (variableBand, modifierBand) => (body.cells || []).find(
      (cell) => cell.variable_band === variableBand && cell.modifier_band === modifierBand
    ) || { n: 0, mean_severity: null };

    const head = BANDS.map((band) =>
      `<th scope="col">${modifier}: ${BAND_LABELS[band].toLowerCase()}` +
      `<small>${escapeHtml(bandRange(band, body.modifier_cuts, body.modifier_unit))}</small></th>`
    ).join("");
    const rows = BANDS.map((variableBand) =>
      `<tr><th scope="row">${variable}: ${BAND_LABELS[variableBand].toLowerCase()}` +
      `<small>${escapeHtml(bandRange(variableBand, body.variable_cuts, body.variable_unit))}</small></th>` +
      BANDS.map((modifierBand) => comboCell(
        cellAt(variableBand, modifierBand), body.min_cell_samples,
        `${named(body.variable_label)} ${bandRange(variableBand, body.variable_cuts, body.variable_unit)}, ` +
        `${midSentence(named(body.modifier_label))} ${bandRange(modifierBand, body.modifier_cuts, body.modifier_unit)}`
      )).join("") +
      `</tr>`
    ).join("");

    return (
      `<p id="corrComboSummary" class="corr-summary">${t("Average {symptom} (0 to {max}) · {scope} · {reports} · {lag} · last {days} days", {
        symptom: escapeHtml(symptomName(current.symptom).toLowerCase()), max: SCORE_MAX,
        scope: escapeHtml(scopeName(current.scope)), reports: reportCount(body.n),
        lag: escapeHtml(lagName(current.lagHours)), days: current.days,
      })}</p>` +
      `<div class="table-scroll"><table class="readings-table combo-table" aria-describedby="corrComboSummary">` +
      `<thead><tr><td></td>${head}</tr></thead><tbody>${rows}</tbody></table></div>` +
      `<p class="fine-print">${escapeHtml(t("Low, medium and high are the lower, middle and upper third of the values " +
        "in these reports, not clinical limits. Each bar repeats the average beside it on the 0 to " +
        "{max} scale. A cell needs at least {minimum} reports to show an average, " +
        "and with few reports in a cell a difference between cells can be chance.",
        { max: SCORE_MAX, minimum: body.min_cell_samples }))}</p>`
    );
  }

  /** Offer the factors of the table above, strongest first; weather is the other axis. */
  function fillFactors(factors) {
    const choices = factors.filter((factor) => factor.group !== "weather");
    const previous = els.comboFactor.value;
    els.comboFactor.replaceChildren(
      ...choices.map((factor) => new Option(named(factor.label), factor.variable))
    );
    if (choices.some((factor) => factor.variable === previous)) els.comboFactor.value = previous;
    els.comboFactor.disabled = !choices.length;
    els.comboModifier.disabled = !choices.length;
    return choices.length > 0;
  }

  async function loadCombo(current) {
    const ticket = ++comboLatest;
    if (!els.comboFactor.value) {
      els.combo.innerHTML = noteHtml(
        t("No allergen or particle has enough matched reports here, so there is nothing to combine yet.")
      );
      setBusy(els.combo, false);
      return;
    }
    setBusy(els.combo, true);
    try {
      const body = await API.getCorrelationCombinations({
        variable: els.comboFactor.value,
        modifier: els.comboModifier.value,
        symptom: current.symptom,
        lagHours: current.lagHours,
        days: current.days,
        city: current.scope === "all" || current.scope === "me" ? "" : current.scope,
        mine: current.scope === "me",
      });
      if (ticket !== comboLatest) return;
      els.combo.innerHTML = comboTable(body, current);
    } catch (err) {
      if (ticket !== comboLatest) return;
      console.error("Correlations card, combinations:", err);
      els.combo.innerHTML = noteHtml(t("The combination table could not be loaded right now."));
    } finally {
      if (ticket === comboLatest) setBusy(els.combo, false);
    }
  }

  /** Show parts 2 and 3 for the factors of the table above, or hide them. */
  function showExtras(factors, current, ticket) {
    if (!els.extras) return;
    if (!factors.length) {
      comboLatest += 1;   // drop a combination request still on its way
      els.extras.hidden = true;
      return;
    }
    if (els.extras.hidden) {
      // Coming back from "nothing to show": what is still in there belongs
      // to other settings.
      els.lags.innerHTML = noteHtml(t("Loading…"));
      els.combo.innerHTML = noteHtml(t("Loading…"));
      els.extras.hidden = false;
    }
    fillFactors(factors);
    loadLags(current, ticket);
    loadCombo(current);
  }

  // ── Loading ──────────────────────────────────────────────────────────────

  async function load() {
    const current = settings();
    const ticket = ++latest;
    setBusy(els.results, true);
    try {
      const options = { symptom: current.symptom, lagHours: current.lagHours, days: current.days };
      const body = current.scope === "me"
        ? await API.getMyCorrelations(options)
        : await API.getCorrelations({ ...options, city: current.scope === "all" ? "" : current.scope });
      if (ticket !== latest) return;
      const factors = current.scope === "me" ? renderMine(body, current) : renderPublic(body, current);
      showExtras(factors, current, ticket);
    } catch (err) {
      if (ticket !== latest) return;
      console.error("Correlations card:", err);
      showExtras([], current, ticket);
      if (err.status === 401) {
        note(t("Your session has ended. Sign in again to see your own correlations."),
          Session.signInUrl("myhealth.html#causes"), t("Sign in"));
      } else {
        note(t("The correlations could not be loaded right now. Try again in a moment."));
      }
    } finally {
      if (ticket === latest) setBusy(els.results, false);
    }
  }

  /** Offer "Only my reports" to a signed-in participant, and start there. */
  async function init() {
    const user = await Session.current();
    if (user) {
      // Right after "All participants" (the city options sit in an optgroup).
      els.scope.options[0].after(new Option(t("Only my reports"), "me"));
      els.scope.value = "me";
    }
    [els.symptom, els.scope, els.lag, els.days].forEach((el) => el.addEventListener("change", load));
    if (els.extras) {
      [els.comboFactor, els.comboModifier].forEach((el) =>
        el.addEventListener("change", () => loadCombo(settings())));
    }
    await load();
  }

  MyHealth.onFirstShow("causes", () => init().catch((err) => {
    console.error("Correlations card:", err);
    note(t("The correlations could not be loaded. Reload the page and try again."));
  }));
})();
