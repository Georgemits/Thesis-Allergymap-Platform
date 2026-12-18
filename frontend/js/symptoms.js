/**
 * symptoms.js — the "My symptoms" section of myHealth (myhealth.html).
 *
 * What the Allergymap papers call the "myHealth status line graph": the
 * signed-in participant's own symptom reports over time. One row of filters
 * (the period and the question) scopes everything under it:
 *
 * - four figures: reports, highest score, days at or above the threshold, episodes;
 * - the chart: one dot per report, at the time it was made and at the score
 *   it gave, on the 0-12 scale of the report form. Scores are drawn as they
 *   were reported: two reports of one day are two dots, not their mean. The
 *   scale has no coloured classes: the Allergymap papers name mild, moderate
 *   and severe symptoms without limits for it. The dashed line is the score
 *   from which a day counts as a day with symptoms (6 of 12). A bar on the
 *   time axis marks each episode (days in a row with a report at or above
 *   the line), and a ring its highest report;
 * - the episodes in words: when the symptoms started, peaked and dropped;
 * - the same reports as a table (the chart's accessible twin);
 * - a map of where the reports of the period were made, coloured by their
 *   mean score (js/ownmap.js, which this script loads and tells what to show);
 * - a bar per question and symptom, for the same period.
 *
 * Everything shown is worked out by the backend from the participant's own
 * reports (GET /api/reports/me/summary, `app/services/symptom_summary.py`,
 * which also states the rules for an episode). This script only draws it.
 *
 * The chart is drawn here as inline SVG, at the width of its box (redrawn
 * when the box changes width), so its text stays the same size on a phone.
 * Hovering, or the arrow keys once the chart has the focus, reads one report.
 *
 * The period is the last 30 / 90 / 365 days or a from-to range of whole days
 * (Athens time). It and the question are written into the page's address
 * (sp or sf+st, and sm).
 *
 * Uses api.js, session.js and myhealth.js (the section loads the first
 * time it is opened). The map is an ES module with the map engine
 * behind it: it is loaded only once there are reports to place.
 */
(() => {
  const $ = (id) => document.getElementById(id);
  if (!$("tab-symptoms")) return;

  const TIME_ZONE = "Europe/Athens";
  const MINUTES_PER_DAY = 1440;
  //: The periods offered as buttons, in days back from today (today included).
  const PRESET_DAYS = [30, 90, 365];
  const DEFAULT_DAYS = 30;
  //: The longest from-to range the backend serves.
  const MAX_RANGE_DAYS = 366;
  const DEFAULT_MEASURE = "overall";
  const SVG_NS = "http://www.w3.org/2000/svg";

  //: The chart's geometry, in CSS pixels.
  const CHART = {
    height: 290,
    heightNarrow: 240,
    narrowBelow: 520,                                  // box width under which the chart is "narrow"
    pad: { left: 30, right: 14, top: 26, bottom: 34 },
    scoreStep: 3,                                      // a hairline and a number every so many points
    dotRadius: 4,
    minDotRadius: 1.6,
    ringedFrom: 3.5,                                   // dots this large get the white ring
    peakRing: 4,                                       // how far the peak's ring stands off its dot
    episodeBar: 4,                                     // thickness of the bar on the time axis
    minTickGap: 64,                                    // least distance between two date labels
    dayTickSteps: [1, 2, 3, 5, 7, 10, 14, 21, 28],
    monthTicksFrom: 100,                               // periods this long are labelled by month
    edgeGuard: 22,                                     // labels this close to an edge are anchored to it
  };

  const SYMPTOM_LABELS = {
    sneezing: I18n.t("Sneezing"), runny_nose: I18n.t("Runny nose"), itchy_eyes: I18n.t("Itchy eyes"),
    cough: I18n.t("Cough"), skin_rash: I18n.t("Skin rash"), wheezing: I18n.t("Wheezing"),
  };
  //: The disease and work questions of the VAS tool (report.html).
  const VAS_LABELS = {
    rhinitis: I18n.t("Rhinitis"), asthma: I18n.t("Asthma"), conjunctivitis: I18n.t("Conjunctivitis (eyes)"),
    work_impact: I18n.t("Effect on work"),
  };

  const state = {
    period: "days",        // "days": the last `days` | "range": the days `from`..`to`
    days: DEFAULT_DAYS,
    from: null,            // "YYYY-MM-DD", Athens time
    to: null,
    measure: DEFAULT_MEASURE,
    summary: null,
    requestId: 0,
    chartWidth: 0,
    ownMap: null,          // the map of where the reports were made: a promise of js/ownmap.js's OwnMap
  };

  // ── Small helpers ────────────────────────────────────────────────────────
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  function make(tag, attributes = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, value));
    return node;
  }

  const tenth = new Intl.NumberFormat(I18n.locale, { maximumFractionDigits: 1 });
  const whole = new Intl.NumberFormat(I18n.locale, { maximumFractionDigits: 0 });
  const formatScore = (value) => (value === null || value === undefined ? "—" : tenth.format(value));
  /** "1 day", "12 days"; "1 episode", "3 episodes". */
  const daysText = (n) => I18n.tn("{n} day", "{n} days", n);
  const episodesText = (n) => I18n.tn("{n} episode", "{n} episodes", n);

  /** A "YYYY-MM-DD" calendar day as a Date at noon UTC (the same day everywhere). */
  const dayOf = (iso) => new Date(`${iso}T12:00:00Z`);
  const isDay = (text) => /^\d{4}-\d{2}-\d{2}$/.test(text || "") && !Number.isNaN(dayOf(text).getTime());
  const daysBetween = (first, last) => Math.round((dayOf(last) - dayOf(first)) / 86400000);
  function shiftDay(iso, days) {
    const d = dayOf(iso);
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
  }
  const athensDay = new Intl.DateTimeFormat("en-CA", { timeZone: TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit" });
  const today = () => athensDay.format(new Date());

  const fixSept = (text) => text.replace("Sept", "Sep");
  const formats = {
    dayMonth: new Intl.DateTimeFormat(I18n.locale, { day: "numeric", month: "short", timeZone: "UTC" }),
    dayMonthYear: new Intl.DateTimeFormat(I18n.locale, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }),
    weekdayDay: new Intl.DateTimeFormat(I18n.locale, { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" }),
    full: new Intl.DateTimeFormat(I18n.locale, { weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }),
    month: new Intl.DateTimeFormat(I18n.locale, { month: "short", timeZone: "UTC" }),
    monthYear: new Intl.DateTimeFormat(I18n.locale, { month: "short", year: "numeric", timeZone: "UTC" }),
  };
  const format = (kind, iso) => fixSept(formats[kind].format(dayOf(iso)));
  /** "2 Nov to 1 Dec 2026"; the first year only when the two differ. */
  function formatSpan(first, last) {
    if (first === last) return format("dayMonthYear", first);
    const sameYear = first.slice(0, 4) === last.slice(0, 4);
    return I18n.t("{from} to {to}", { from: format(sameYear ? "dayMonth" : "dayMonthYear", first), to: format("dayMonthYear", last) });
  }

  // ── The period and the question ──────────────────────────────────────────
  /**
   * Make `from`..`to` a range the backend serves: both set, in order, not in
   * the future, not too long. The end the participant did not touch gives way.
   * @param {"from"|"to"} [edited]
   */
  function keepRangeValid(edited = "to") {
    const last = today();
    if (!isDay(state.to)) state.to = last;
    if (!isDay(state.from)) state.from = shiftDay(state.to, -(DEFAULT_DAYS - 1));
    if (state.to > last) state.to = last;
    if (state.from > last) state.from = last;
    if (state.from > state.to) {
      if (edited === "from") state.to = state.from; else state.from = state.to;
    }
    if (daysBetween(state.from, state.to) + 1 > MAX_RANGE_DAYS) {
      if (edited === "from") state.to = shiftDay(state.from, MAX_RANGE_DAYS - 1);
      else state.from = shiftDay(state.to, -(MAX_RANGE_DAYS - 1));
    }
  }

  function readUrl() {
    const params = new URLSearchParams(window.location.search);
    if (PRESET_DAYS.includes(Number(params.get("sp")))) state.days = Number(params.get("sp"));
    if (isDay(params.get("sf")) || isDay(params.get("st"))) {
      state.period = "range";
      state.from = isDay(params.get("sf")) ? params.get("sf") : params.get("st");
      state.to = isDay(params.get("st")) ? params.get("st") : params.get("sf");
      keepRangeValid();
    }
    if (params.get("sm")) state.measure = params.get("sm");   // checked against the answer's questions
  }

  function writeUrl() {
    const params = new URLSearchParams(window.location.search);
    ["sp", "sf", "st", "sm"].forEach((key) => params.delete(key));
    if (state.period === "range") { params.set("sf", state.from); params.set("st", state.to); }
    else if (state.days !== DEFAULT_DAYS) params.set("sp", String(state.days));
    if (state.measure !== DEFAULT_MEASURE) params.set("sm", state.measure);
    const query = params.toString();
    // The #fragment is the open section (js/myhealth.js): keep it.
    history.replaceState(null, "", `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`);
  }

  // ── Loading ──────────────────────────────────────────────────────────────
  function showGate(message, withSignIn = false) {
    const gate = $("symptomsGate");
    gate.textContent = "";
    gate.appendChild(el("p", "personal-text", message));
    if (withSignIn) {
      const buttons = el("div", "button-row");
      const signIn = el("a", "btn-primary", I18n.t("Sign in"));
      signIn.href = Session.signInUrl("myhealth.html#symptoms");
      const register = el("a", "btn-secondary", I18n.t("Create an account"));
      register.href = Session.signInUrl("myhealth.html#symptoms", "register");
      buttons.append(signIn, register);
      gate.appendChild(buttons);
    }
    gate.hidden = false;
    $("symptomsContent").hidden = true;
  }

  async function load() {
    const requestId = ++state.requestId;
    const content = $("symptomsContent");
    // While the new period loads, the old one stays on screen, dimmed.
    content.classList.add("is-refreshing");
    try {
      const summary = await API.getMySummary(
        state.period === "range" ? { from: state.from, to: state.to } : { days: state.days });
      if (requestId !== state.requestId) return;
      if (!Array.isArray(summary.readings)) {
        // A backend from before each report had its own reading (it sent one mean per day).
        showGate(I18n.t("Your symptoms need the updated backend, which this server does not run yet: rebuild the backend container."));
        return;
      }
      // The names of the questions arrive in English: once into the page's language.
      summary.measures.forEach((measure) => { measure.label = I18n.t(measure.label); });
      state.summary = summary;
      if (!summary.measures.some((measure) => measure.key === state.measure)) state.measure = DEFAULT_MEASURE;
      $("symptomsGate").hidden = true;
      content.hidden = false;
      render();
    } catch (err) {
      if (requestId !== state.requestId) return;
      if (err.status === 401) {
        showGate(I18n.t("Your session has ended. Sign in again to see your symptoms."), true);
        return;
      }
      console.error("My symptoms:", err);
      if (state.summary) $("timelineSub").textContent = I18n.t("This period could not be loaded: {message}", { message: err.message });
      else showGate(I18n.t("Your reports could not be loaded. Reload the page to try again."));
    } finally {
      if (requestId === state.requestId) content.classList.remove("is-refreshing");
    }
  }

  function changed() {
    writeUrl();
    renderControls();
    load();
  }

  // ── Drawing: the controls ────────────────────────────────────────────────
  function renderControls() {
    const range = state.period === "range";
    $("symPeriod").querySelectorAll("button[data-days]").forEach((button) => {
      button.setAttribute("aria-pressed", String(!range && Number(button.dataset.days) === state.days));
    });
    $("symPeriod").querySelector('button[data-period="range"]').setAttribute("aria-pressed", String(range));
    $("symDates").hidden = !range;
    if (range) {
      const last = today();
      // Either end may be moved past the other; the other then follows it.
      $("symFrom").value = state.from;
      $("symFrom").max = last;
      $("symTo").value = state.to;
      $("symTo").max = last;
    }
  }

  function renderMeasures() {
    const box = $("symMeasure");
    box.textContent = "";
    state.summary.measures.forEach((measure) => {
      const button = el("button", null, measure.label);
      button.type = "button";
      button.dataset.measure = measure.key;
      button.setAttribute("aria-pressed", String(measure.key === state.measure));
      box.appendChild(button);
    });
  }

  // ── Drawing: figures, episodes, table, bars ──────────────────────────────
  /**
   * The points of the chosen question: the reports that answer it, oldest
   * first, each with its own score. `dayPart` is how far into its day a
   * report was made (0 at midnight, towards 1 at the next).
   */
  function pointsOf(summary, measure) {
    return summary.readings
      .filter((reading) => reading[measure] !== null && reading[measure] !== undefined)
      .map((reading) => {
        const [hours, minutes] = reading.time.split(":").map(Number);
        return { date: reading.date, time: reading.time, value: reading[measure],
          dayPart: (hours * 60 + minutes) / MINUTES_PER_DAY };
      });
  }

  /** "Tue 15 Dec, 21:40": when a report was made. */
  const whenOf = (point, kind = "weekdayDay") => `${format(kind, point.date)}, ${point.time}`;

  function figure(label, value, note) {
    const item = el("div", "figure");
    item.append(el("dt", null, label), el("dd", "figure-value", value));
    if (note) item.appendChild(el("dd", "figure-note", note));
    return item;
  }

  function renderFigures(summary, points) {
    const top = summary.scale_max;
    const episodes = summary.episodes[state.measure] || [];
    // The highest score reported, and the latest report that gave it.
    const highest = points.reduce((best, point) => (!best || point.value >= best.value ? point : best), null);
    const scoredDays = new Set(points.map((point) => point.date)).size;
    const box = $("symFigures");
    box.textContent = "";
    box.appendChild(figure(I18n.t("Reports"), whole.format(summary.reports), I18n.tn("on {n} day", "on {n} days", summary.report_days)));
    box.appendChild(figure(I18n.t("Highest score"), `${formatScore(highest ? highest.value : null)} / ${top}`,
      highest ? format("weekdayDay", highest.date) : ""));
    box.appendChild(figure(I18n.t("Days at {threshold} or more", { threshold: summary.threshold }),
      whole.format(summary.symptom_days[state.measure] || 0),
      I18n.tn("of {n} day with a score", "of {n} days with a score", scoredDays)));
    const longest = episodes.reduce((most, episode) => Math.max(most, episode.days), 0);
    box.appendChild(figure(I18n.t("Episodes"), whole.format(episodes.length), episodes.length ? I18n.tn("the longest {n} day", "the longest {n} days", longest) : ""));
  }

  function subtitle(summary) {
    const label = summary.measures.find((measure) => measure.key === state.measure).label;
    return `${label}, ${formatSpan(summary.from, summary.to)} (${daysText(summary.days)}).`;
  }

  /** How an episode ended, in words. */
  function endingOf(episode, summary) {
    if (episode.dropped) return I18n.t("Dropped {day}", { day: format("weekdayDay", episode.dropped) });
    if (episode.ongoing) return summary.to === today() ? I18n.t("Not over yet") : I18n.t("Not over by the end of the period");
    return I18n.t("No report after {day}", { day: format("weekdayDay", episode.last) });
  }

  function renderEpisodes(summary) {
    const episodes = summary.episodes[state.measure] || [];
    const list = $("episodeList");
    list.textContent = "";
    $("episodesTitle").textContent = episodes.length
      ? I18n.t("When your symptoms started, peaked and dropped: {episodes}", { episodes: episodesText(episodes.length) })
      : I18n.t("When your symptoms started, peaked and dropped");
    $("episodesEmpty").hidden = episodes.length > 0;
    $("episodesEmpty").textContent = I18n.t("No day at {threshold} or more in this period, so no episode.", { threshold: summary.threshold });
    episodes.forEach((episode) => {
      const item = el("li", "episode");
      const steps = el("div", "episode-steps");
      // An episode on the first day of the period may be older than the period shows.
      [[episode.start === summary.from ? I18n.t("Started on or before") : I18n.t("Started"), format("weekdayDay", episode.start)],
        [I18n.t("Peaked"), I18n.t("{day}, at {score} / {max}",
          { day: format("weekdayDay", episode.peak.date), score: formatScore(episode.peak.score), max: summary.scale_max })],
      ].forEach(([word, when]) => {
        const step = el("span", "episode-step");
        step.append(el("span", "episode-word", word), ` ${when}`);
        steps.appendChild(step);
      });
      steps.appendChild(el("span", episode.dropped ? "episode-step" : "episode-step is-open", endingOf(episode, summary)));
      item.append(steps, el("span", "episode-length",
        daysText(episode.days) + (episode.report_days < episode.days
          ? I18n.t(", {n} with a report", { n: whole.format(episode.report_days) }) : "")));
      list.appendChild(item);
    });
    $("episodeNote").textContent = I18n.t(
      "An episode is days in a row at {threshold} or more of {max}. It starts on the first such day, " +
      "peaks on its highest day and has dropped on the first later day with a report below that score. Days without a report " +
      "do not end it, unless more than {gap} pass in a row: then it is closed with no drop on record.",
      { threshold: summary.threshold, max: summary.scale_max, gap: summary.episode_gap_days }) +
      I18n.t(" A day with several reports counts by the highest of them.");
  }

  function renderTable(summary) {
    const head = $("timelineTable").tHead.rows[0];
    head.textContent = "";
    [I18n.t("Day"), I18n.tc("of day", "Time"), ...summary.measures.map((measure) => measure.label)].forEach((title, index) => {
      const cell = el("th", index ? "is-number" : null, title);
      cell.scope = "col";
      head.appendChild(cell);
    });
    const body = $("timelineTable").tBodies[0];
    body.textContent = "";
    summary.readings.forEach((reading) => {
      const row = el("tr");
      const day = el("th", null, format("weekdayDay", reading.date));
      day.scope = "row";
      row.append(day, el("td", "is-number", reading.time),
        ...summary.measures.map((measure) => el("td", "is-number", formatScore(reading[measure.key]))));
      body.appendChild(row);
    });
  }

  function renderBars(summary) {
    const top = summary.scale_max;
    const bars = $("symptomBars");
    bars.textContent = "";
    // The disease questions first (only once a report has answered them),
    // then the six symptoms.
    const answered = Object.keys(VAS_LABELS)
      .filter((key) => summary.vas && summary.vas[key] && summary.vas[key].n > 0)
      .map((key) => [key, summary.vas[key]]);
    [...answered, ...Object.entries(summary.symptoms)].forEach(([key, stats]) => {
      const row = el("li", "symptom-bar-row");
      const track = el("span", "symptom-track");
      track.setAttribute("aria-hidden", "true");
      const fill = el("span", "symptom-fill");
      fill.style.width = `${Math.max(0, Math.min(100, ((stats.mean || 0) / top) * 100))}%`;
      track.appendChild(fill);
      if (stats.max) {
        const peak = el("span", "symptom-peak");
        peak.style.left = `${Math.max(0, Math.min(100, (stats.max / top) * 100))}%`;
        track.appendChild(peak);
      }
      const value = el("span", "symptom-value", formatScore(stats.mean));
      value.title = stats.max === null || stats.max === undefined ? "" : I18n.t("highest {score}", { score: formatScore(stats.max) });
      row.append(el("span", "symptom-name", VAS_LABELS[key] || SYMPTOM_LABELS[key] || key), track, value);
      bars.appendChild(row);
    });
    const strongest = summary.top_symptom;
    $("barsNote").textContent =
      I18n.t("Bars: mean score of each question and symptom in this period, 0 to {top}; the tick is the highest score reported.", { top }) +
      (strongest ? I18n.t(" Strongest symptom: {name}, mean {score} / {top}.",
        { name: SYMPTOM_LABELS[strongest] || strongest, score: formatScore(summary.symptoms[strongest].mean), top }) : "");
  }

  // ── Drawing: the chart ───────────────────────────────────────────────────
  /** Where the date labels go: every so many days, or at the months' first days. */
  function dateTicks(summary, pxPerDay) {
    const ticks = [];
    if (summary.days >= CHART.monthTicksFrom) {
      const every = Math.max(1, Math.ceil(CHART.minTickGap / (30 * pxPerDay)));
      let months = 0;
      for (let i = 0; i < summary.days; i += 1) {
        const iso = shiftDay(summary.from, i);
        if (!iso.endsWith("-01")) continue;
        if (months % every === 0) {
          ticks.push({ iso, label: format(iso.slice(5, 7) === "01" || !ticks.length ? "monthYear" : "month", iso) });
        }
        months += 1;
      }
      return ticks;
    }
    const step = CHART.dayTickSteps.find((days) => days * pxPerDay >= CHART.minTickGap)
      || CHART.dayTickSteps[CHART.dayTickSteps.length - 1];
    for (let i = 0; i < summary.days; i += step) {
      const iso = shiftDay(summary.from, i);
      ticks.push({ iso, label: format("dayMonth", iso) });
    }
    return ticks;
  }

  /**
   * The reports that mark an episode: the first at or above the line on its
   * first day, the one that gave its highest score, and the first of the day
   * the symptoms had dropped on.
   */
  function marksOf(episode, points, threshold) {
    return {
      start: points.find((point) => point.date === episode.start && point.value >= threshold),
      peak: points.find((point) => point.date === episode.peak.date && point.value === episode.peak.score),
      dropped: episode.dropped ? points.find((point) => point.date === episode.dropped) : undefined,
    };
  }

  /** What a report is to the episodes, in words (for the readout). */
  function roleOf(point, episodes, marks, threshold) {
    for (const [index, episode] of episodes.entries()) {
      const mark = marks[index];
      if (point === mark.dropped) return I18n.t("Symptoms dropped: the episode is over");
      if (point.date < episode.start || point.date > episode.last || point.value < threshold) continue;
      if (point === mark.start && point === mark.peak) return I18n.t("The start and peak of an episode");
      if (point === mark.start) return I18n.t("The start of an episode");
      if (point === mark.peak) return I18n.t("The peak of an episode");
      return I18n.t("In an episode");
    }
    return "";
  }

  function readoutText(point, summary, role) {
    return I18n.t("{when}: {score} of {max}.",
      { when: whenOf(point, "full"), score: formatScore(point.value), max: summary.scale_max }) + (role ? ` ${role}.` : "");
  }

  function renderChart() {
    const box = $("timeline");
    const summary = state.summary;
    if (!summary) return;
    const points = pointsOf(summary, state.measure);
    const episodes = summary.episodes[state.measure] || [];
    box.textContent = "";
    state.chartWidth = Math.floor(box.clientWidth);
    if (!points.length) {
      box.appendChild(el("p", "timeline-empty", summary.reports
        ? I18n.t("No report of this period answers this question. The form has asked it since December 2026.")
        : I18n.t("No reports in this period.")));
      return;
    }

    const width = Math.max(260, state.chartWidth);
    const height = width < CHART.narrowBelow ? CHART.heightNarrow : CHART.height;
    const { pad } = CHART;
    const plot = { width: width - pad.left - pad.right, height: height - pad.top - pad.bottom };
    const top = summary.scale_max;
    // Time runs from the first midnight of the period to the last: a day is a
    // stretch of the axis, and a report sits in it at the time it was made.
    const pxPerDay = plot.width / summary.days;
    const xDay = (iso) => pad.left + daysBetween(summary.from, iso) * pxPerDay;
    const x = (point) => xDay(point.date) + point.dayPart * pxPerDay;
    const y = (value) => pad.top + (1 - value / top) * plot.height;
    const baseline = pad.top + plot.height;
    const marks = episodes.map((episode) => marksOf(episode, points, summary.threshold));

    const svg = make("svg", { width, height, viewBox: `0 0 ${width} ${height}`, class: "timeline-chart", role: "group", tabindex: "0" });
    const label = summary.measures.find((measure) => measure.key === state.measure).label;
    svg.setAttribute("aria-label", I18n.t(
      "{label}: {reports}, {span}; {episodes}. Use the left and right arrow keys to read a report. " +
      "The same reports are in the table under the chart.",
      { label, reports: I18n.tn("{n} report", "{n} reports", points.length), span: formatSpan(summary.from, summary.to),
        episodes: episodesText(episodes.length) }));

    // The scale: a hairline and a number every few points. It has no classes.
    for (let value = 0; value <= top; value += CHART.scoreStep) {
      if (value !== summary.threshold) {
        svg.appendChild(make("line", { x1: pad.left, x2: pad.left + plot.width, y1: y(value), y2: y(value), class: "chart-grid" }));
      }
      const tick = make("text", { x: pad.left - 7, y: y(value) + 4, class: "timeline-tick", "text-anchor": "end" });
      tick.textContent = String(value);
      svg.appendChild(tick);
    }
    // The dates, each at the start of its day.
    dateTicks(summary, pxPerDay).forEach((tick) => {
      const at = xDay(tick.iso);
      svg.appendChild(make("line", { x1: at, x2: at, y1: baseline, y2: baseline + 4, class: "chart-grid" }));
      const anchor = at > width - pad.right - CHART.edgeGuard ? "end" : at < pad.left + CHART.edgeGuard ? "start" : "middle";
      const text = make("text", { x: at, y: baseline + 20, class: "timeline-tick", "text-anchor": anchor });
      text.textContent = tick.label;
      svg.appendChild(text);
    });

    // The episodes: a light span over their days and a bar on the time axis.
    episodes.forEach((episode) => {
      const from = xDay(episode.start);
      const span = Math.max(2, xDay(episode.last) + pxPerDay - from);
      svg.appendChild(make("rect", { x: from, width: span, y: pad.top, height: plot.height, class: "timeline-episode" }));
      svg.appendChild(make("rect", {
        x: from, width: span, y: baseline - CHART.episodeBar / 2, height: CHART.episodeBar,
        rx: CHART.episodeBar / 2, class: "timeline-episode-bar",
      }));
    });
    // From this score up a day is a day with symptoms.
    svg.appendChild(make("line", {
      x1: pad.left, x2: pad.left + plot.width, y1: y(summary.threshold), y2: y(summary.threshold), class: "timeline-threshold",
    }));

    // The line joins the reports; it breaks where too many days passed without one.
    let run = [];
    const flush = () => {
      if (run.length > 1) {
        svg.appendChild(make("polyline", {
          points: run.map((point) => `${x(point).toFixed(1)},${y(point.value).toFixed(1)}`).join(" "), class: "timeline-line",
        }));
      }
      run = [];
    };
    points.forEach((point, index) => {
      if (index && daysBetween(points[index - 1].date, point.date) - 1 > summary.episode_gap_days) flush();
      run.push(point);
    });
    flush();

    const radius = Math.max(CHART.minDotRadius, Math.min(CHART.dotRadius, pxPerDay * 0.42));
    points.forEach((point) => {
      svg.appendChild(make("circle", {
        cx: x(point).toFixed(1), cy: y(point.value).toFixed(1), r: radius,
        class: radius >= CHART.ringedFrom ? "timeline-dot is-ringed" : "timeline-dot",
      }));
    });
    // The highest report of each episode: a ring, and its score written above it.
    marks.forEach(({ peak }) => {
      if (!peak) return;
      const cx = x(peak);
      const cy = y(peak.value);
      svg.appendChild(make("circle", { cx: cx.toFixed(1), cy: cy.toFixed(1), r: radius + CHART.peakRing, class: "timeline-peak" }));
      const anchor = cx > width - pad.right - CHART.edgeGuard ? "end" : cx < pad.left + CHART.edgeGuard ? "start" : "middle";
      const text = make("text", { x: cx, y: cy - radius - CHART.peakRing - 5, class: "timeline-label", "text-anchor": anchor });
      text.textContent = formatScore(peak.value);
      svg.appendChild(text);
    });

    // Reading one report: a hairline at the nearest one, and a note.
    const cross = make("line", { y1: pad.top, y2: baseline, class: "timeline-cross" });
    const focus = make("circle", { r: radius + 3, class: "timeline-focus" });
    cross.style.display = "none";
    focus.style.display = "none";
    svg.append(cross, focus);
    const note = el("div", "timeline-readout");
    note.hidden = true;
    const spoken = el("p", "visually-hidden");
    spoken.setAttribute("role", "status");
    let current = -1;

    function show(index, announce = false) {
      current = index;
      const point = points[index];
      const cx = x(point);
      cross.setAttribute("x1", cx);
      cross.setAttribute("x2", cx);
      focus.setAttribute("cx", cx);
      focus.setAttribute("cy", y(point.value));
      cross.style.display = "";
      focus.style.display = "";
      const role = roleOf(point, episodes, marks, summary.threshold);
      note.textContent = "";
      note.append(
        el("span", "timeline-readout-value", `${formatScore(point.value)} / ${top}`),
        el("span", "timeline-readout-day", whenOf(point)));
      if (role) note.appendChild(el("span", "timeline-readout-note", role));
      note.hidden = false;
      // Beside the report, on the side that has room; never over its dot.
      const onLeft = cx > width / 2;
      note.style.left = onLeft ? "" : `${Math.round(cx + 14)}px`;
      note.style.right = onLeft ? `${Math.round(width - cx + 14)}px` : "";
      note.style.top = `${Math.round(Math.max(4, Math.min(height - 96, y(point.value) - 30)))}px`;
      if (announce) spoken.textContent = readoutText(point, summary, role);
    }
    function hide() {
      current = -1;
      cross.style.display = "none";
      focus.style.display = "none";
      note.hidden = true;
    }
    /** The report nearest the pointer: two of one day can share a place on the time axis. */
    function nearest(clientX, clientY) {
      const frame = svg.getBoundingClientRect();
      const distance = (point) => Math.hypot(x(point) - (clientX - frame.left), y(point.value) - (clientY - frame.top));
      let best = 0;
      points.forEach((point, index) => {
        if (distance(point) < distance(points[best])) best = index;
      });
      return best;
    }
    svg.addEventListener("pointermove", (event) => show(nearest(event.clientX, event.clientY)));
    svg.addEventListener("pointerdown", (event) => show(nearest(event.clientX, event.clientY)));
    svg.addEventListener("pointerleave", () => { if (document.activeElement !== svg) hide(); });
    svg.addEventListener("blur", hide);
    svg.addEventListener("keydown", (event) => {
      const moves = { ArrowLeft: current < 0 ? points.length - 1 : current - 1, ArrowRight: current < 0 ? 0 : current + 1,
        Home: 0, End: points.length - 1 };
      if (event.key === "Escape") { hide(); return; }
      if (!(event.key in moves)) return;
      event.preventDefault();
      show(Math.max(0, Math.min(points.length - 1, moves[event.key])), true);
    });

    box.append(svg, note, spoken);
  }

  function renderLegend(summary) {
    const list = $("timelineLegend");
    list.textContent = "";
    const item = (keyClass, text) => {
      const row = el("li");
      const key = el("span", `legend-key ${keyClass}`);
      key.setAttribute("aria-hidden", "true");
      row.append(key, el("span", null, text));
      list.appendChild(row);
    };
    item("is-line", I18n.t("Your score in each report"));
    item("is-threshold", I18n.t("{threshold} or more: a day with symptoms", { threshold: summary.threshold }));
    item("is-episode", I18n.t("An episode"));
    item("is-peak", I18n.t("Its highest score"));
    $("legendNote").textContent = I18n.tn("The line breaks where more than {n} day passed without a report.",
      "The line breaks where more than {n} days passed without a report.", summary.episode_gap_days);
  }

  // ── The map: where the reports of the period were made ───────────────────
  /**
   * Tell the map which period and question to show: the ones of the chart.
   * The map's module, and the map engine with it, are fetched the first
   * time there is something to place.
   */
  function renderMap() {
    if (!state.ownMap) {
      state.ownMap = import(new URL("js/ownmap.js", document.baseURI).href)
        .then((module) => new module.OwnMap({ $, formatSpan, formatDay: (iso) => format("weekdayDay", iso) }));
    }
    // What is asked for now, read before the module arrives: a later change asks again.
    const what = {
      query: state.period === "range" ? { from: state.from, to: state.to } : { days: state.days },
      key: state.period === "range" ? `${state.from}..${state.to}` : `days:${state.days}`,
      measure: state.measure,
    };
    state.ownMap.then((ownMap) => ownMap.show(what)).catch((err) => {
      console.error("My map:", err);
      $("ownMapStatus").textContent = I18n.t("The map could not be loaded. Reload the page to try again.");
      $("ownMapStatus").hidden = false;
    });
  }

  function render() {
    const summary = state.summary;
    renderControls();
    renderMeasures();
    const points = pointsOf(summary, state.measure);
    const empty = !summary.reports;
    $("timelineSub").textContent = subtitle(summary);
    $("symptomsEmpty").hidden = !empty;
    ["symFigures", "timeline", "timelineLegendBox", "episodesBox", "timelineTableBox", "ownMapCard", "barsCard"].forEach((id) => {
      $(id).hidden = empty;
    });
    if (empty) return;
    renderFigures(summary, points);
    renderChart();
    renderLegend(summary);
    renderEpisodes(summary);
    renderTable(summary);
    renderMap();
    renderBars(summary);
  }

  // ── Events ───────────────────────────────────────────────────────────────
  $("symPeriod").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-days], button[data-period]");
    if (!button) return;
    if (button.dataset.period === "range") {
      if (state.period === "range") return;
      state.period = "range";
      // Open on the days that were on screen.
      if (state.summary) { state.from = state.summary.from; state.to = state.summary.to; }
      keepRangeValid();
    } else {
      state.period = "days";
      state.days = Number(button.dataset.days);
    }
    changed();
  });
  const onDate = (edited) => (event) => {
    if (!isDay(event.target.value)) return;      // cleared, or still being typed
    state[edited] = event.target.value;
    keepRangeValid(edited);
    changed();
  };
  $("symFrom").addEventListener("change", onDate("from"));
  $("symTo").addEventListener("change", onDate("to"));
  $("symMeasure").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-measure]");
    if (!button || button.dataset.measure === state.measure) return;
    state.measure = button.dataset.measure;
    writeUrl();
    render();                                    // the answer on screen has every question
  });
  // The chart is drawn at the width of its box: draw it again when that changes.
  if (typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => {
      const box = $("timeline");
      if (state.summary && !box.hidden && box.clientWidth && Math.floor(box.clientWidth) !== state.chartWidth) renderChart();
    }).observe($("timeline"));
  }

  async function init() {
    readUrl();
    renderControls();
    await load();
  }

  MyHealth.onFirstShow("symptoms", () => init().catch((err) => {
    console.error("My symptoms:", err);
    showGate(I18n.t("Your reports could not be loaded. Reload the page to try again."));
  }));
})();
