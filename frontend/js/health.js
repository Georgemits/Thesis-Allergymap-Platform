/**
 * health.js — the "Today" section of myHealth (myhealth.html).
 *
 * "Today" is the health status: it reads like a lab report about the air of
 * one city today. It loads the first time the section is opened
 * (js/myhealth.js).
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
 * (riskBandName, formatForecastDay, driverLabel, midSentence).
 */
(() => {
  const $ = (id) => document.getElementById(id);

  const TIME_ZONE = "Europe/Athens";
  const DEFAULT_CITY = "Athens";
  const GROUP_LABELS = { pollen: I18n.t("Pollen"), particles: I18n.t("Dust and particles"), weather: I18n.t("Weather") };
  //: Allergy-profile keys -> the factors of this page they stand for.
  const PROFILE_TO_FACTORS = { saharan_dust: ["dust"], particulates: ["pm10", "pm2_5"] };
  //: General precautions, the same texts as the forecast card on the dashboard.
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

  const tenth = new Intl.NumberFormat(I18n.locale, { maximumFractionDigits: 1 });
  const whole = new Intl.NumberFormat(I18n.locale, { maximumFractionDigits: 0 });
  /** A figure as text: one decimal below 100, none from there on. */
  function formatValue(value) {
    if (value === null || value === undefined) return "—";
    return (Math.abs(value) < 100 ? tenth : whole).format(value);
  }

  const longDay = new Intl.DateTimeFormat(I18n.locale, { weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
  const weekday = new Intl.DateTimeFormat(I18n.locale, { weekday: "long", timeZone: "UTC" });
  const shortWeekday = new Intl.DateTimeFormat(I18n.locale, { weekday: "short", timeZone: "UTC" });
  const dayMonth = new Intl.DateTimeFormat(I18n.locale, { day: "numeric", month: "short", timeZone: "UTC" });
  const clock = new Intl.DateTimeFormat(I18n.locale, { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: TIME_ZONE });
  /** A "YYYY-MM-DD" calendar day as a Date at noon UTC (the same day everywhere). */
  const dayOf = (iso) => new Date(`${iso}T12:00:00Z`);
  const fixSept = (text) => text.replace("Sept", "Sep");

  const levelTitle = (level) => (level ? Scales.levelTitle(level.name) : "");
  /** A level's name as it reads inside a sentence ("very high"). */
  const levelWord = (name) => midSentence(Scales.levelTitle(name));
  /** A collected city's name in the page's language (the backend names the cities in English). */
  const cityName = (name) => I18n.t(name);

  /**
   * The status's texts in the page's language. The backend names the factors
   * and writes its notes in English; keys, groups and level names stay as sent.
   */
  function translateStatus(body) {
    const name = (entry) => { if (entry?.label) entry.label = I18n.t(entry.label); };
    (body.readings || []).forEach((reading) => { name(reading); reading.unit = I18n.t(reading.unit); });
    name(body.overall);
    Object.values(body.overall?.groups || {}).forEach(name);
    (body.outlook || []).forEach(name);
    if (body.note) body.note = I18n.t(body.note);
    body.sources = (body.sources || []).map((source) => I18n.t(source));
    return body;
  }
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
    if (entry.days_ahead === 1) return I18n.t("Tomorrow");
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
      levelNode.appendChild(el("span", "hero-word is-missing", I18n.t("No readings yet")));
      cause.textContent = I18n.t("Nothing has been collected for {city} for today yet; the collector's next pass fills it in.",
        { city: cityName(body.city) });
      hero.style.removeProperty("--hero-colour");
    } else {
      hero.style.setProperty("--hero-colour", levelColour(overall.level));
      levelNode.append(el("span", "hero-swatch"), el("span", "hero-word", levelTitle(overall.level)));
      const driver = readingOf(overall.driver);
      if (overall.level.index === 0) {
        cause.textContent = I18n.t("No allergen or pollutant reaches the low band today.");
      } else {
        cause.textContent = "";
        cause.append(I18n.t("Set by "), el("strong", null, midSentence(overall.label)),
          I18n.t(": today's mean is {value} {unit}.", { value: formatValue(overall.value), unit: driver?.unit || "" }));
      }
      if (overall.coverage === "partial") {
        cause.append(I18n.t(" Some factors have no value for today yet, so the level may still rise."));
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
        detail.appendChild(el("span", "muted", I18n.t("no readings yet")));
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
        tile.appendChild(el("p", "outlook-cause", I18n.t("No forecast stored yet")));
      } else {
        tile.style.setProperty("--day-colour", levelColour(entry.level));
        tile.appendChild(el("p", "outlook-level", levelTitle(entry.level)));
        const driver = readingOf(entry.driver);
        tile.appendChild(el("p", "outlook-cause", entry.level.index === 0
          ? I18n.t("Nothing reaches the low band")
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
      cell.appendChild(el("span", "muted bands-none", I18n.t("no published scale")));
      return cell;
    }
    const scale = Scales.build(reading.scale);
    const bar = el("div", "band-bar");
    scale.colours.forEach((colour) => {
      const band = el("span", "band");
      band.style.background = colour;
      bar.appendChild(band);
    });
    const described = scale.names.map((name, index) => `${levelWord(name)} ${scale.ranges[index]}`).join(", ");
    bar.setAttribute("role", "img");
    if (reading.value === null || reading.value === undefined) {
      bar.setAttribute("aria-label", I18n.t("Bands in {unit}: {bands}. No result today.", { unit: reading.unit, bands: described }));
    } else {
      const marker = el("span", "band-marker");
      marker.style.left = `${(positionOnBands(scale.edges, reading.value) * 100).toFixed(1)}%`;
      bar.appendChild(marker);
      bar.setAttribute("aria-label", I18n.t("{value} {unit} on bands of {bands}.", { value: formatValue(reading.value), unit: reading.unit, bands: described }));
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
    cell.dataset.label = I18n.t("Since yesterday");
    const change = reading.change;
    if (change === null || change === undefined) {
      cell.appendChild(el("span", "muted", "—"));
    } else if (change === 0) {
      cell.appendChild(el("span", "muted", I18n.t("no change")));
    } else {
      const up = change > 0;
      const arrow = el("span", `change-arrow ${up ? "is-up" : "is-down"}`, up ? "▲" : "▼");
      arrow.setAttribute("aria-hidden", "true");
      cell.append(arrow, " ", formatValue(Math.abs(change)));
      const figures = { value: formatValue(Math.abs(change)), unit: reading.unit };
      cell.setAttribute("aria-label", up ? I18n.t("up {value} {unit} since yesterday", figures)
        : I18n.t("down {value} {unit} since yesterday", figures));
    }
    return cell;
  }

  function outlookCell(reading) {
    const cell = el("td", "next-cell");
    cell.dataset.label = I18n.t("Next 3 days");
    const row = el("div", "next-days");
    reading.outlook.forEach((entry) => {
      const day = shortWeekday.format(dayOf(entry.date));
      const item = el("span", "next-day");
      const text = entry.value === null || entry.value === undefined
        ? I18n.t("no forecast") : `${formatValue(entry.value)} ${reading.unit}${entry.level ? `, ${levelWord(entry.level.name)}` : ""}`;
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
        name.appendChild(el("span", "driver-tag", I18n.t("sets today's level")));
      }

      const result = el("td", "num result-cell");
      if (reading.value === null || reading.value === undefined) {
        result.appendChild(el("span", "muted", I18n.t("no data")));
      } else {
        result.append(el("span", "result-number", formatValue(reading.value)), " ", el("small", null, reading.unit));
      }

      const level = el("td", "level-cell");
      level.appendChild(reading.scale ? levelChip(reading.level) : el("span", "muted", "—"));

      // The labels are for the phone layout, where a row is a card and the
      // column headings are not above the figures any more (css).
      const current = el("td", "num hour-cell");
      current.dataset.label = I18n.t("This hour");
      if (reading.current === null || reading.current === undefined) current.appendChild(el("span", "muted", "—"));
      else current.append(formatValue(reading.current));

      row.append(name, result, bandsCell(reading), level, current, changeCell(reading), outlookCell(reading));
      tbody.appendChild(row);
    });

    const at = body.current_at ? clock.format(new Date(body.current_at)) : null;
    $("panelNote").textContent = [
      I18n.t("Result today: the mean of the day's hourly values, forecast hours included, in the factor's own unit."),
      at ? I18n.t("This hour: the value at {time} (Athens time).", { time: at })
        : I18n.t("This hour: no value in the last three hours."),
      I18n.t("Since yesterday: today's mean minus yesterday's. The marker on the bands shows where today's result falls; " +
        "the bands are drawn equally wide, so the bar shows the band and not the distance."),
    ].join(" ");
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
    // One whole sentence per group and day: Greek says the level in another place.
    const headings = {
      pollen: {
        today: I18n.key("Pollen is {level} today"),
        tomorrow: I18n.key("Pollen is expected to be {level} tomorrow"),
      },
      particles: {
        today: I18n.key("Dust and particles are {level} today"),
        tomorrow: I18n.key("Dust and particles are expected to be {level} tomorrow"),
      },
    };
    let listed = 0;
    ["pollen", "particles"].forEach((group) => {
      const today = peak(group, (reading) => reading.level);
      const tomorrow = peak(group, (reading) => reading.outlook[0]?.level);
      let heading = null;
      if (today && today.index >= TIPS_FROM_LEVEL) {
        heading = I18n.t(headings[group].today, { level: levelWord(today.name) });
      } else if (tomorrow && tomorrow.index >= TIPS_FROM_LEVEL) {
        heading = I18n.t(headings[group].tomorrow, { level: levelWord(tomorrow.name) });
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
        ? I18n.t("No allergen or pollutant is at a moderate level or above today or tomorrow, so no general precautions are listed. If you have symptoms anyway, report them: your own reports are what personalises your forecast.")
        : I18n.t("There are no readings for today yet, so nothing can be said about precautions.")));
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
    translateStatus(body);
    state.status = body;
    document.querySelector(".health-page").classList.remove("is-unavailable");
    const day = fixSept(longDay.format(dayOf(body.date)));
    $("statusTitle").textContent = I18n.t("Health status: {city}", { city: cityName(body.city) });
    $("statusSub").textContent = I18n.t("{day}. Model estimates for the city, read against published scales.", { day });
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
        showError(I18n.t("The health status needs the updated backend, which this server does not run yet: rebuild the backend container."));
      } else if (err.status === 400 && Array.isArray(err.body?.cities) && !state.cities.length) {
        // The catalogue could not be loaded, but this answer lists the cities.
        setCities(err.body.cities);
        state.city = chooseCity(null);
        syncCity();
        loadStatus();
        return;
      } else {
        showError(I18n.t("Could not load the status: {message}", { message: err.message }));
      }
      // Nothing to report: only the headline card stays, saying so.
      document.querySelector(".health-page").classList.add("is-unavailable");
      $("statusSub").textContent = I18n.t("No readings to show.");
      $("heroLevel").textContent = "";
      $("heroLevel").appendChild(el("span", "hero-word is-missing", I18n.t("Unavailable")));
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
    block.appendChild(el("h3", "subhead", I18n.t("Your risk")));
    const text = (message, href, label) => {
      block.appendChild(el("p", "personal-text", message));
      if (href) {
        const link = el("a", "btn-secondary btn-small", label);
        link.href = href;
        block.appendChild(link);
      }
      return block;
    };
    if (!risk) return text(I18n.t("Your forecast could not be loaded right now. Try again in a moment."));
    if (risk.status === "no_profile") {
      return text(I18n.t("Fill in your allergy profile to get a risk score for your own allergens."), "#profile", I18n.t("Set up your profile"));
    }
    if (risk.status === "no_city") {
      return text(I18n.t("Choose your city in your profile, so the forecast knows where you are."), "#profile", I18n.t("Choose your city"));
    }
    if (risk.status === "no_data" || !risk.days?.length) {
      return text(I18n.t("No environmental data has been collected for {city} for these days yet.", { city: cityName(risk.city) }));
    }

    const today = risk.days[0];
    if (today.score === null || today.score === undefined) {
      block.appendChild(el("p", "personal-text", I18n.t("No score for today yet in {city}.", { city: cityName(risk.city) })));
    } else {
      const line = el("p", "risk-line");
      const score = el("span", "risk-score mono", String(today.score));
      score.setAttribute("aria-label", I18n.t("Risk {score} of 100", { score: today.score }));
      line.append(score, el("span", "risk-of", "/100"), " ",
        el("span", `risk-chip ${bandClass(today.band)}`, riskBandName(today.band)));
      block.appendChild(line);
      const cause = today.driver ? driverLabel(today) : "";
      // "in Athens" is one text: Greek puts the city's own article with it.
      const where = I18n.t(`in ${risk.city}`);
      block.appendChild(el("p", "personal-text",
        (cause ? I18n.t("Today {where}, mainly from {cause}.", { where, cause: midSentence(cause) })
          : I18n.t("Today {where}.", { where })) + " " +
        (risk.method === "personal" ? I18n.t("Personalised from your own reports.")
          : I18n.t("Based on the allergy profile you declared."))));
    }

    const days = el("ol", "forecast-days forecast-days-compact");
    risk.days.slice(1).forEach((day) => {
      const tile = el("li", `day-tile ${day.score === null || day.score === undefined ? "band-none" : bandClass(day.band)}`);
      tile.appendChild(el("span", "day-name", day.days_ahead === 1 ? I18n.t("Tomorrow")
        : formatForecastDay(day.date, { weekday: "short", day: "numeric", month: "short" })));
      if (day.score === null || day.score === undefined) {
        tile.appendChild(el("span", "day-empty", I18n.t("No data yet")));
      } else {
        const score = el("span", "risk-score mono", String(day.score));
        score.setAttribute("aria-label", I18n.t("Risk {score} of 100", { score: day.score }));
        tile.append(score, el("span", "risk-chip", riskBandName(day.band)));
      }
      days.appendChild(tile);
    });
    block.appendChild(days);
    const link = el("a", "text-link", I18n.t("The full forecast, and how it is worked out"));
    link.href = "#forecast";
    block.appendChild(link);
    return block;
  }

  /** For a visitor: what signing in adds to a section, and the way in. */
  function invitation(box, message, section) {
    box.textContent = "";
    box.appendChild(el("p", "personal-text", message));
    const buttons = el("div", "button-row");
    const signIn = el("a", "btn-primary", I18n.t("Sign in"));
    signIn.href = Session.signInUrl(`myhealth.html#${section}`);
    const register = el("a", "btn-secondary", I18n.t("Create an account"));
    register.href = Session.signInUrl(`myhealth.html#${section}`, "register");
    buttons.append(signIn, register);
    box.appendChild(buttons);
  }

  /** "Today": the participant's own risk, under the status of the city. */
  async function loadPersonal(user) {
    const box = $("personalBody");
    if (!user) {
      invitation(box, I18n.t("Sign in to add your own day to this page: your personal risk for today and the next days, worked out from the allergens you declared."), "today");
      return;
    }
    const risk = await Session.risk();
    box.textContent = "";
    box.appendChild(riskBlock(risk));
    box.appendChild(el("p", "fine-print",
      I18n.t("Your risk is a score from 0 to 100 for your own allergens (50 or more is a high-risk day); it is not the level of the day above, which is the same for everyone. Only you can see this section.")));
  }


  // ── City ─────────────────────────────────────────────────────────────────
  function setCities(cities) {
    state.cities = cities || [];
    const select = $("citySelect");
    select.textContent = "";
    state.cities.forEach((city) => {
      const option = el("option", null, cityName(city));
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
      $("personalBody").textContent = I18n.t("Your own day could not be loaded. Reload the page to try again.");
    });
    await loadStatus();
  }

  MyHealth.onFirstShow("today", () => init().catch((err) => {
    console.error("Health page:", err);
    showError(I18n.t("The page could not be loaded. Reload it; if it persists, the app may have been updated while this page was open."));
  }));
})();
