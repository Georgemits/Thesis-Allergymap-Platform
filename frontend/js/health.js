/**
 * health.js — the "Today" and "My symptoms" sections of myHealth (myhealth.html).
 *
 * "Today" is the health status: it reads like a lab report about the air of
 * one city today. "My symptoms" is the summary of the participant's own
 * reports. Each loads the first time its section is opened (js/myhealth.js).
 *
 * The status is one public request, GET /api/status?city=… (backend/app/services/
 * health_status.py): for every environmental factor the day's mean, the
 * published scale it is read against, the band it falls in, yesterday's
 * value, the current hour and the next three days; and, above the factors,
 * the level of the day: the highest band any factor reaches, with the factor
 * behind it named.
 *
 * What "Today" shows, top to bottom:
 *
 * 1. the level of the day, on the ladder of the five published levels, and
 *    separately for pollen and for dust and particles;
 * 2. the next three days on the same ladder;
 * 3. the "environmental panel": one line per factor with its result, its
 *    reference bands drawn as a bar with the result marked on it, its level,
 *    the current hour, the change since yesterday and the outlook;
 * 4. for a signed-in participant, their own day: the personal risk score
 *    (GET /api/profiles/me/risk, shared with the banner through session.js);
 *    for a visitor, an invitation to sign in;
 * 5. general precautions that follow from today's levels;
 * 6. how the figures are worked out, and their sources.
 *
 * "My symptoms" shows a summary of the symptoms the participant reported in
 * the last 30 days (GET /api/reports/me/summary): how many reports, the mean
 * severity, the last week against the one before, a small chart of the
 * report days and a bar per question and symptom.
 *
 * Rules the page keeps:
 * - A level is only ever a published word (AAAAI/NAB for pollen, European
 *   AQI bands for particulates) and is always shown with the number it was
 *   read from. Colours are the map's (js/scales.js): the same five colours
 *   mean the same five words on both pages.
 * - Temperature and humidity are given without a level: no allergy scale is
 *   published for them.
 * - The status describes the environment, not the reader; what a day means
 *   for one participant is the risk score, shown apart and labelled as theirs.
 * - Nothing here is medical advice, and the page says so.
 *
 * No chart library: the bars and the small symptom chart are plain elements
 * and inline SVG, so the page prints well and works if a CDN is unreachable.
 *
 * Uses api.js, session.js, scales.js, myhealth.js and navbar.js
 * (RISK_BAND_NAMES, formatForecastDay, driverLabel, midSentence).
 */
(() => {
  const $ = (id) => document.getElementById(id);

  const TIME_ZONE = "Europe/Athens";
  const DEFAULT_CITY = "Athens";
  const SUMMARY_DAYS = 30;
  const GROUP_LABELS = { pollen: "Pollen", particles: "Dust and particles", weather: "Weather" };
  const SYMPTOM_LABELS = {
    sneezing: "Sneezing", runny_nose: "Runny nose", itchy_eyes: "Itchy eyes",
    cough: "Cough", skin_rash: "Skin rash", wheezing: "Wheezing",
  };
  //: The disease and work questions of the VAS tool (report.html).
  const VAS_LABELS = {
    rhinitis: "Rhinitis", asthma: "Asthma", conjunctivitis: "Conjunctivitis (eyes)",
    work_impact: "Effect on work",
  };
  //: Allergy-profile keys -> the factors of this page they stand for.
  const PROFILE_TO_FACTORS = { saharan_dust: ["dust"], particulates: ["pm10", "pm2_5"] };
  //: General precautions, the same texts as the forecast card on the dashboard.
  const TIPS = {
    pollen: [
      "Keep windows closed in the morning and early evening, when pollen peaks.",
      "Plan time outdoors for after rain, and avoid dry, windy afternoons.",
      "Shower and change clothes after being outdoors; dry laundry indoors.",
      "If your doctor has given you treatment for the season, keep it with you.",
    ],
    particles: [
      "Limit strenuous activity outdoors while the dust lasts.",
      "Keep windows closed; an air purifier helps indoors.",
      "If you have asthma, keep your reliever inhaler with you.",
    ],
  };
  //: From this level on, a group's precautions are listed ("moderate").
  const TIPS_FROM_LEVEL = 2;

  const state = { cities: [], city: null, profile: null, status: null, requestId: 0 };

  // ── Small helpers ────────────────────────────────────────────────────────
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  const tenth = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 1 });
  const whole = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 0 });
  /** A figure as text: one decimal below 100, none from there on. */
  function formatValue(value) {
    if (value === null || value === undefined) return "—";
    return (Math.abs(value) < 100 ? tenth : whole).format(value);
  }

  const longDay = new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
  const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "long", timeZone: "UTC" });
  const shortWeekday = new Intl.DateTimeFormat("en-GB", { weekday: "short", timeZone: "UTC" });
  const dayMonth = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
  const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: TIME_ZONE });
  /** A "YYYY-MM-DD" calendar day as a Date at noon UTC (the same day everywhere). */
  const dayOf = (iso) => new Date(`${iso}T12:00:00Z`);
  const fixSept = (text) => text.replace("Sept", "Sep");

  const levelTitle = (level) => (level ? Scales.levelTitle(level.name) : "");
  const levelColour = (level) => (level ? Scales.LEVEL_COLOURS[level.index] : null);

  /** A level as a chip: the map's colour as a dot, and the published word. */
  function levelChip(level) {
    if (!level) return el("span", "muted", "—");
    const chip = el("span", "level-chip");
    const dot = el("span", "level-dot");
    dot.style.background = levelColour(level);
    chip.append(dot, levelTitle(level));
    return chip;
  }

  function dayName(entry) {
    if (entry.days_ahead === 1) return "Tomorrow";
    return weekday.format(dayOf(entry.date));
  }

  const readingOf = (key) => (state.status?.readings || []).find((reading) => reading.key === key) || null;

  /** Whether a factor is one the signed-in participant declared in their profile. */
  function isMine(key) {
    const allergens = state.profile?.allergens || {};
    return Object.entries(allergens).some(([allergen, severity]) =>
      severity > 0 && (PROFILE_TO_FACTORS[allergen] || [allergen]).includes(key));
  }

  // ── 1. The level of the day ──────────────────────────────────────────────
  function renderHero(body) {
    const overall = body.overall;
    const hero = $("statusHero");
    hero.removeAttribute("aria-busy");
    const levelNode = $("heroLevel");
    levelNode.textContent = "";
    const cause = $("heroCause");

    if (!overall.level) {
      levelNode.appendChild(el("span", "hero-word is-missing", "No readings yet"));
      cause.textContent = `Nothing has been collected for ${body.city} for today yet; the collector's next pass fills it in.`;
      hero.style.removeProperty("--hero-colour");
    } else {
      hero.style.setProperty("--hero-colour", levelColour(overall.level));
      levelNode.append(el("span", "hero-swatch"), el("span", "hero-word", levelTitle(overall.level)));
      const driver = readingOf(overall.driver);
      if (overall.level.index === 0) {
        cause.textContent = "No allergen or pollutant reaches the low band today.";
      } else {
        cause.textContent = "";
        cause.append("Set by ", el("strong", null, midSentence(overall.label)),
          `: today's mean is ${formatValue(overall.value)} ${driver?.unit || ""}.`);
      }
      if (overall.coverage === "partial") {
        cause.append(" Some factors have no value for today yet, so the level may still rise.");
      }
    }

    const ladder = $("levelLadder");
    ladder.textContent = "";
    body.levels.forEach((name, index) => {
      const step = el("li", "ladder-step");
      const block = el("span", "ladder-block");
      block.style.background = Scales.LEVEL_COLOURS[index];
      step.append(block, el("span", "ladder-name", Scales.levelTitle(name)));
      if (overall.level && overall.level.index === index) {
        step.classList.add("is-current");
        step.setAttribute("aria-current", "true");
      }
      ladder.appendChild(step);
    });

    const groups = $("heroGroups");
    groups.textContent = "";
    ["pollen", "particles"].forEach((group) => {
      const top = overall.groups?.[group];
      const term = el("dt", null, GROUP_LABELS[group]);
      const detail = el("dd");
      if (!top) {
        detail.appendChild(el("span", "muted", "no readings yet"));
      } else {
        const driver = readingOf(top.driver);
        detail.append(levelChip(top.level),
          el("span", "group-cause", `${top.label} · ${formatValue(top.value)} ${driver?.unit || ""}`));
      }
      groups.append(term, detail);
    });
  }

  // ── 2. The next three days ───────────────────────────────────────────────
  function renderOutlook(body) {
    const list = $("outlookDays");
    list.textContent = "";
    body.outlook.forEach((entry) => {
      const tile = el("li", "outlook-day");
      const head = el("div", "outlook-head");
      head.append(el("span", "outlook-name", dayName(entry)),
        el("span", "outlook-date", fixSept(dayMonth.format(dayOf(entry.date)))));
      tile.appendChild(head);
      if (!entry.level) {
        tile.classList.add("is-missing");
        tile.appendChild(el("p", "outlook-cause", "No forecast stored yet"));
      } else {
        tile.style.setProperty("--day-colour", levelColour(entry.level));
        tile.appendChild(el("p", "outlook-level", levelTitle(entry.level)));
        const driver = readingOf(entry.driver);
        tile.appendChild(el("p", "outlook-cause", entry.level.index === 0
          ? "Nothing reaches the low band"
          : `${entry.label} · ${formatValue(entry.value)} ${driver?.unit || ""}`));
      }
      list.appendChild(tile);
    });
  }

  // ── 3. The environmental panel ───────────────────────────────────────────
  /**
   * Where a value sits on a bar whose bands are drawn equally wide, 0 to 1:
   * the band's position plus how far through the band the value is. The top
   * band has no upper edge, so it is drawn up to twice its lower one.
   */
  function positionOnBands(edges, value) {
    const count = edges.length + 1;
    let index = 0;
    while (index < edges.length && value >= edges[index]) index += 1;
    const lower = index === 0 ? 0 : edges[index - 1];
    const upper = index < edges.length ? edges[index] : edges[edges.length - 1] * 2;
    const within = upper > lower ? Math.max(0, Math.min(1, (value - lower) / (upper - lower))) : 0;
    return (index + within) / count;
  }

  function bandsCell(reading) {
    const cell = el("td", "bands-cell");
    if (!reading.scale) {
      cell.appendChild(el("span", "muted bands-none", "no published scale"));
      return cell;
    }
    const scale = Scales.build(reading.scale);
    const bar = el("div", "band-bar");
    scale.colours.forEach((colour) => {
      const band = el("span", "band");
      band.style.background = colour;
      bar.appendChild(band);
    });
    const described = scale.names.map((name, index) => `${name} ${scale.ranges[index]}`).join(", ");
    bar.setAttribute("role", "img");
    if (reading.value === null || reading.value === undefined) {
      bar.setAttribute("aria-label", `Bands in ${reading.unit}: ${described}. No result today.`);
    } else {
      const marker = el("span", "band-marker");
      marker.style.left = `${(positionOnBands(scale.edges, reading.value) * 100).toFixed(1)}%`;
      bar.appendChild(marker);
      bar.setAttribute("aria-label", `${formatValue(reading.value)} ${reading.unit} on bands of ${described}.`);
    }
    const ticks = el("div", "band-ticks");
    ticks.setAttribute("aria-hidden", "true");
    scale.edges.forEach((edge, index) => {
      const tick = el("span", null, whole.format(edge));
      tick.style.left = `${((index + 1) / scale.count) * 100}%`;
      ticks.appendChild(tick);
    });
    cell.append(bar, ticks);
    return cell;
  }

  function changeCell(reading) {
    const cell = el("td", "num change-cell");
    cell.dataset.label = "Since yesterday";
    const change = reading.change;
    if (change === null || change === undefined) {
      cell.appendChild(el("span", "muted", "—"));
    } else if (change === 0) {
      cell.appendChild(el("span", "muted", "no change"));
    } else {
      const up = change > 0;
      const arrow = el("span", `change-arrow ${up ? "is-up" : "is-down"}`, up ? "▲" : "▼");
      arrow.setAttribute("aria-hidden", "true");
      cell.append(arrow, " ", formatValue(Math.abs(change)));
      cell.setAttribute("aria-label", `${up ? "up" : "down"} ${formatValue(Math.abs(change))} ${reading.unit} since yesterday`);
    }
    return cell;
  }

  function outlookCell(reading) {
    const cell = el("td", "next-cell");
    cell.dataset.label = "Next 3 days";
    const row = el("div", "next-days");
    reading.outlook.forEach((entry) => {
      const day = shortWeekday.format(dayOf(entry.date));
      const item = el("span", "next-day");
      const text = entry.value === null || entry.value === undefined
        ? "no forecast" : `${formatValue(entry.value)} ${reading.unit}${entry.level ? `, ${entry.level.name}` : ""}`;
      item.title = `${weekday.format(dayOf(entry.date))}: ${text}`;
      item.setAttribute("aria-label", item.title);
      if (reading.scale) {
        const block = el("span", "next-block");
        if (entry.level) block.style.background = levelColour(entry.level);
        else block.classList.add("is-missing");
        item.append(block, el("span", "next-label", day));
      } else {
        item.classList.add("is-plain");
        item.append(el("span", "next-figure", entry.value === null || entry.value === undefined ? "—" : formatValue(entry.value)),
          el("span", "next-label", day));
      }
      row.appendChild(item);
    });
    cell.appendChild(row);
    return cell;
  }

  function renderPanel(body) {
    const tbody = $("labRows");
    tbody.textContent = "";
    let lastGroup = null;
    body.readings.forEach((reading) => {
      if (reading.group !== lastGroup) {
        const groupRow = el("tr", "group-row");
        const th = el("th", null, GROUP_LABELS[reading.group] || reading.group);
        th.colSpan = 7;
        th.scope = "colgroup";
        groupRow.appendChild(th);
        tbody.appendChild(groupRow);
        lastGroup = reading.group;
      }
      const row = el("tr");
      const name = el("th", "factor-cell", reading.label);
      name.scope = "row";
      // The factor behind the level of the day is said to be, in words.
      if (body.overall.driver === reading.key && body.overall.level?.index > 0) {
        row.classList.add("is-driver");
        name.appendChild(el("span", "driver-tag", "sets today's level"));
      }

      const result = el("td", "num result-cell");
      if (reading.value === null || reading.value === undefined) {
        result.appendChild(el("span", "muted", "no data"));
      } else {
        result.append(el("span", "result-number", formatValue(reading.value)), " ", el("small", null, reading.unit));
      }

      const level = el("td", "level-cell");
      level.appendChild(reading.scale ? levelChip(reading.level) : el("span", "muted", "—"));

      // The labels are for the phone layout, where a row is a card and the
      // column headings are not above the figures any more (css).
      const current = el("td", "num hour-cell");
      current.dataset.label = "This hour";
      if (reading.current === null || reading.current === undefined) current.appendChild(el("span", "muted", "—"));
      else current.append(formatValue(reading.current));

      row.append(name, result, bandsCell(reading), level, current, changeCell(reading), outlookCell(reading));
      tbody.appendChild(row);
    });

    const at = body.current_at ? clock.format(new Date(body.current_at)) : null;
    $("panelNote").textContent =
      "Result today: the mean of the day's hourly values, forecast hours included, in the factor's own unit. " +
      (at ? `This hour: the value at ${at} (Athens time). ` : "This hour: no value in the last three hours. ") +
      "Since yesterday: today's mean minus yesterday's. The marker on the bands shows where today's result falls; " +
      "the bands are drawn equally wide, so the bar shows the band and not the distance.";
  }

  // ── 5. Precautions ───────────────────────────────────────────────────────
  function renderGuidance(body) {
    const box = $("guidanceBody");
    box.textContent = "";
    const peak = (group, pick) => {
      let best = null;
      body.readings.forEach((reading) => {
        if (reading.group !== group || !reading.scale) return;
        const level = pick(reading);
        if (level && (!best || level.index > best.index)) best = level;
      });
      return best;
    };
    const subjects = { pollen: "Pollen is", particles: "Dust and particles are" };
    let listed = 0;
    ["pollen", "particles"].forEach((group) => {
      const today = peak(group, (reading) => reading.level);
      const tomorrow = peak(group, (reading) => reading.outlook[0]?.level);
      let heading = null;
      if (today && today.index >= TIPS_FROM_LEVEL) {
        heading = `${subjects[group]} ${today.name} today`;
      } else if (tomorrow && tomorrow.index >= TIPS_FROM_LEVEL) {
        heading = `${subjects[group]} expected to be ${tomorrow.name} tomorrow`;
      }
      if (!heading) return;
      listed += 1;
      const block = el("div", "guidance-block");
      block.appendChild(el("h3", "subhead", heading));
      const list = el("ul", "guidance-list");
      TIPS[group].forEach((tip) => list.appendChild(el("li", null, tip)));
      block.appendChild(list);
      box.appendChild(block);
    });
    if (!listed) {
      box.appendChild(el("p", "guidance-none", body.overall.level
        ? "No allergen or pollutant is at a moderate level or above today or tomorrow, so no general precautions are listed. If you have symptoms anyway, report them: your own reports are what personalises your forecast."
        : "There are no readings for today yet, so nothing can be said about precautions."));
    }
  }

  // ── 6. Method ────────────────────────────────────────────────────────────
  function renderMethod(body) {
    $("methodNote").textContent = body.note || "";
    const sources = $("methodSources");
    sources.textContent = "";
    (body.sources || []).forEach((source) => sources.appendChild(el("li", null, source)));
  }

  function renderStatus(body) {
    state.status = body;
    document.querySelector(".health-page").classList.remove("is-unavailable");
    const day = fixSept(longDay.format(dayOf(body.date)));
    $("statusTitle").textContent = `Health status: ${body.city}`;
    $("statusSub").textContent = `${day}. Model estimates for the city, read against published scales.`;
    renderHero(body);
    renderOutlook(body);
    renderPanel(body);
    renderGuidance(body);
    renderMethod(body);
  }

  function showError(message) {
    const box = $("statusError");
    box.textContent = message || "";
    box.hidden = !message;
  }

  async function loadStatus() {
    const requestId = ++state.requestId;
    showError("");
    document.querySelector(".health-page").classList.add("is-refreshing");
    try {
      const body = await API.getStatus(state.city);
      if (requestId !== state.requestId) return;
      renderStatus(body);
    } catch (err) {
      if (requestId !== state.requestId) return;
      $("statusHero").removeAttribute("aria-busy");
      if (err.status === 404) {
        showError("The health status needs the updated backend, which this server does not run yet: rebuild the backend container.");
      } else if (err.status === 400 && Array.isArray(err.body?.cities) && !state.cities.length) {
        // The catalogue could not be loaded, but this answer lists the cities.
        setCities(err.body.cities);
        state.city = chooseCity(null);
        syncCity();
        loadStatus();
        return;
      } else {
        showError(`Could not load the status: ${err.message}`);
      }
      // Nothing to report: only the headline card stays, saying so.
      document.querySelector(".health-page").classList.add("is-unavailable");
      $("statusSub").textContent = "No readings to show.";
      $("heroLevel").textContent = "";
      $("heroLevel").appendChild(el("span", "hero-word is-missing", "Unavailable"));
      $("heroCause").textContent = "";
      $("levelLadder").textContent = "";
      $("heroGroups").textContent = "";
      $("statusHero").style.removeProperty("--hero-colour");
    } finally {
      if (requestId === state.requestId) document.querySelector(".health-page").classList.remove("is-refreshing");
    }
  }

  // ── 4. The participant's own day ─────────────────────────────────────────
  function bandClass(band) {
    return band ? `band-${band.replace(" ", "-")}` : "band-none";
  }

  function riskBlock(risk) {
    const block = el("div", "personal-block");
    block.appendChild(el("h3", "subhead", "Your risk"));
    const text = (message, href, label) => {
      block.appendChild(el("p", "personal-text", message));
      if (href) {
        const link = el("a", "btn-secondary btn-small", label);
        link.href = href;
        block.appendChild(link);
      }
      return block;
    };
    if (!risk) return text("Your forecast could not be loaded right now. Try again in a moment.");
    if (risk.status === "no_profile") {
      return text("Fill in your allergy profile to get a risk score for your own allergens.", "#profile", "Set up your profile");
    }
    if (risk.status === "no_city") {
      return text("Choose your city in your profile, so the forecast knows where you are.", "#profile", "Choose your city");
    }
    if (risk.status === "no_data" || !risk.days?.length) {
      return text(`No environmental data has been collected for ${risk.city} for these days yet.`);
    }

    const today = risk.days[0];
    if (today.score === null || today.score === undefined) {
      block.appendChild(el("p", "personal-text", `No score for today yet in ${risk.city}.`));
    } else {
      const line = el("p", "risk-line");
      const score = el("span", "risk-score mono", String(today.score));
      score.setAttribute("aria-label", `Risk ${today.score} of 100`);
      line.append(score, el("span", "risk-of", "/100"), " ",
        el("span", `risk-chip ${bandClass(today.band)}`, RISK_BAND_NAMES[today.band] || today.band));
      block.appendChild(line);
      const cause = today.driver ? driverLabel(today) : "";
      block.appendChild(el("p", "personal-text",
        `Today in ${risk.city}${cause ? `, mainly from ${midSentence(cause)}` : ""}. ` +
        (risk.method === "personal" ? "Personalised from your own reports." : "Based on the allergy profile you declared.")));
    }

    const days = el("ol", "forecast-days forecast-days-compact");
    risk.days.slice(1).forEach((day) => {
      const tile = el("li", `day-tile ${day.score === null || day.score === undefined ? "band-none" : bandClass(day.band)}`);
      tile.appendChild(el("span", "day-name", day.days_ahead === 1 ? "Tomorrow"
        : formatForecastDay(day.date, { weekday: "short", day: "numeric", month: "short" })));
      if (day.score === null || day.score === undefined) {
        tile.appendChild(el("span", "day-empty", "No data yet"));
      } else {
        const score = el("span", "risk-score mono", String(day.score));
        score.setAttribute("aria-label", `Risk ${day.score} of 100`);
        tile.append(score, el("span", "risk-chip", RISK_BAND_NAMES[day.band] || day.band));
      }
      days.appendChild(tile);
    });
    block.appendChild(days);
    const link = el("a", "text-link", "The full forecast, and how it is worked out");
    link.href = "#forecast";
    block.appendChild(link);
    return block;
  }

  /** The reports' overall severity over the window, one dot per report day. */
  function severityChart(summary) {
    const width = 320;
    const height = 84;
    const pad = { left: 22, right: 6, top: 8, bottom: 16 };
    const svgNs = "http://www.w3.org/2000/svg";
    const make = (tag, attributes) => {
      const node = document.createElementNS(svgNs, tag);
      Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, value));
      return node;
    };
    const from = dayOf(summary.from).getTime();
    const to = dayOf(summary.to).getTime();
    const top = summary.scale_max || 12;
    const x = (iso) => pad.left + ((dayOf(iso).getTime() - from) / Math.max(1, to - from)) * (width - pad.left - pad.right);
    const y = (value) => pad.top + (1 - value / top) * (height - pad.top - pad.bottom);

    const svg = make("svg", { viewBox: `0 0 ${width} ${height}`, class: "severity-chart", role: "img" });
    svg.setAttribute("aria-label",
      `Overall severity of your reports on ${summary.report_days} days between ${fixSept(dayMonth.format(dayOf(summary.from)))} and ` +
      `${fixSept(dayMonth.format(dayOf(summary.to)))}: mean ${formatValue(summary.overall.mean)}, highest ${formatValue(summary.overall.max)} of ${top}.`);
    [0, top / 2, top].forEach((tick) => {
      svg.appendChild(make("line", { x1: pad.left, x2: width - pad.right, y1: y(tick), y2: y(tick), class: "chart-grid" }));
      const label = make("text", { x: pad.left - 5, y: y(tick) + 3, class: "chart-tick", "text-anchor": "end" });
      label.textContent = String(tick);
      svg.appendChild(label);
    });
    const points = summary.series.filter((point) => point.overall !== null && point.overall !== undefined);
    if (points.length > 1) {
      svg.appendChild(make("polyline", {
        points: points.map((point) => `${x(point.date).toFixed(1)},${y(point.overall).toFixed(1)}`).join(" "),
        class: "chart-line",
      }));
    }
    points.forEach((point) => {
      const dot = make("circle", { cx: x(point.date).toFixed(1), cy: y(point.overall).toFixed(1), r: 2.6, class: "chart-dot" });
      const title = document.createElementNS(svgNs, "title");
      title.textContent = `${fixSept(dayMonth.format(dayOf(point.date)))}: ${formatValue(point.overall)} of ${top}`;
      dot.appendChild(title);
      svg.appendChild(dot);
    });
    const start = make("text", { x: pad.left, y: height - 3, class: "chart-tick" });
    start.textContent = fixSept(dayMonth.format(dayOf(summary.from)));
    const end = make("text", { x: width - pad.right, y: height - 3, class: "chart-tick", "text-anchor": "end" });
    end.textContent = "today";
    svg.append(start, end);
    return svg;
  }

  /** One headline figure: a label, the figure (or a word) and a line under it. */
  function figure(label, value, note, isText = false) {
    const item = el("div", "figure");
    item.append(el("dt", null, label), el("dd", isText ? "figure-value is-text" : "figure-value", value));
    if (note) item.appendChild(el("dd", "figure-note", note));
    return item;
  }

  function symptomsBlock(summary) {
    const block = el("div", "personal-block");
    block.appendChild(el("h3", "subhead", `Your symptoms, last ${summary?.days || SUMMARY_DAYS} days`));
    const reportLink = () => {
      const link = el("a", "btn-secondary btn-small", "Report today's symptoms");
      link.href = "report.html";
      return link;
    };
    if (!summary) {
      block.append(el("p", "personal-text", "Your reports could not be loaded right now."), reportLink());
      return block;
    }
    if (!summary.reports) {
      block.append(el("p", "personal-text",
        "No symptom reports in this period. A report takes a minute, and ten report days are what the forecast needs to learn what affects you."),
      reportLink());
      return block;
    }

    const top = summary.scale_max || 12;
    const figures = el("dl", "figures");
    figures.appendChild(figure("Reports", String(summary.reports),
      `on ${summary.report_days} day${summary.report_days === 1 ? "" : "s"}`));
    figures.appendChild(figure("Mean severity", `${formatValue(summary.overall.mean)} / ${top}`,
      `highest ${formatValue(summary.overall.max)}`));
    const week = summary.overall.last_7_days;
    const change = summary.overall.change;
    let weekNote = "no reports in the 7 days before";
    if (change !== null && change !== undefined) {
      weekNote = change === 0 ? "the same as the 7 days before"
        : `${change > 0 ? "▲" : "▼"} ${formatValue(Math.abs(change))} against the 7 days before`;
    }
    figures.appendChild(figure("Last 7 days", week === null || week === undefined ? "no reports" : `${formatValue(week)} / ${top}`,
      week === null || week === undefined ? "" : weekNote));
    if (summary.top_symptom) {
      figures.appendChild(figure("Strongest symptom", SYMPTOM_LABELS[summary.top_symptom] || summary.top_symptom,
        `mean ${formatValue(summary.symptoms[summary.top_symptom].mean)} / ${top}`, true));
    }
    block.appendChild(figures);
    block.appendChild(severityChart(summary));

    const bars = el("ul", "symptom-bars");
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
      const value = el("span", "symptom-value", stats.mean === null || stats.mean === undefined ? "—" : formatValue(stats.mean));
      value.title = stats.max === null || stats.max === undefined ? "" : `highest ${formatValue(stats.max)}`;
      row.append(el("span", "symptom-name", VAS_LABELS[key] || SYMPTOM_LABELS[key] || key), track, value);
      bars.appendChild(row);
    });
    block.appendChild(bars);
    block.appendChild(el("p", "fine-print", `Bars: mean score of each question and symptom, 0 to ${top}; the tick is the highest score reported.`));
    block.appendChild(reportLink());
    return block;
  }

  /** For a visitor: what signing in adds to a section, and the way in. */
  function invitation(box, message, section) {
    box.textContent = "";
    box.appendChild(el("p", "personal-text", message));
    const buttons = el("div", "button-row");
    const signIn = el("a", "btn-primary", "Sign in");
    signIn.href = Session.signInUrl(`myhealth.html#${section}`);
    const register = el("a", "btn-secondary", "Create an account");
    register.href = Session.signInUrl(`myhealth.html#${section}`, "register");
    buttons.append(signIn, register);
    box.appendChild(buttons);
  }

  /** "Today": the participant's own risk, under the status of the city. */
  async function loadPersonal(user) {
    const box = $("personalBody");
    if (!user) {
      invitation(box, "Sign in to add your own day to this page: your personal risk for today and the next days, worked out from the allergens you declared.", "today");
      return;
    }
    const risk = await Session.risk();
    box.textContent = "";
    box.appendChild(riskBlock(risk));
    box.appendChild(el("p", "fine-print",
      "Your risk is a score from 0 to 100 for your own allergens (50 or more is a high-risk day); it is not the level of the day above, which is the same for everyone. Only you can see this section."));
  }

  /** "My symptoms": the summary of the participant's own reports. */
  async function loadSymptoms() {
    const box = $("symptomsBody");
    const user = await Session.current();
    if (!user) {
      invitation(box, "Sign in to see the symptoms you reported: how many reports, how strong, and whether the last week was better or worse than the one before.", "symptoms");
      return;
    }
    const summary = await API.getMySummary(SUMMARY_DAYS).catch(() => null);
    box.textContent = "";
    box.appendChild(symptomsBlock(summary));
  }

  // ── City ─────────────────────────────────────────────────────────────────
  function setCities(cities) {
    state.cities = cities || [];
    const select = $("citySelect");
    select.textContent = "";
    state.cities.forEach((city) => {
      const option = el("option", null, city);
      option.value = city;
      select.appendChild(option);
    });
    select.disabled = !state.cities.length;
  }

  /** The city to open on: the URL's, else the profile's, else Athens. */
  function chooseCity(requested) {
    const known = (city) => city && state.cities.includes(city);
    if (known(requested)) return requested;
    if (known(state.profile?.city)) return state.profile.city;
    if (known(DEFAULT_CITY) || !state.cities.length) return DEFAULT_CITY;
    return state.cities[0];
  }

  function syncCity() {
    $("citySelect").value = state.city;
    const params = new URLSearchParams(window.location.search);
    params.set("city", state.city);
    // The #fragment is the open section (js/myhealth.js): keep it.
    history.replaceState(null, "", `${window.location.pathname}?${params}${window.location.hash}`);
  }

  $("citySelect").addEventListener("change", (event) => {
    state.city = event.target.value;
    syncCity();
    loadStatus();
  });
  $("printBtn").addEventListener("click", () => window.print());

  async function init() {
    const params = new URLSearchParams(window.location.search);
    const [catalogue, user] = await Promise.all([API.getAllergens().catch(() => null), Session.current()]);
    if (user) {
      state.profile = await API.getProfile().then((body) => body.profile).catch(() => null);
    }
    setCities(catalogue?.cities);
    state.city = chooseCity(params.get("city"));
    syncCity();
    // The status is public and the personal part is not: neither waits for the other.
    loadPersonal(user).catch((err) => {
      console.error("Health page, personal section:", err);
      $("personalBody").textContent = "Your own day could not be loaded. Reload the page to try again.";
    });
    await loadStatus();
  }

  MyHealth.onFirstShow("today", () => init().catch((err) => {
    console.error("Health page:", err);
    showError("The page could not be loaded. Reload it; if it persists, the app may have been updated while this page was open.");
  }));
  MyHealth.onFirstShow("symptoms", () => loadSymptoms().catch((err) => {
    console.error("Health page, symptoms section:", err);
    $("symptomsBody").textContent = "Your reports could not be loaded. Reload the page to try again.";
  }));
})();
