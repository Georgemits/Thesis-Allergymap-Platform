/**
 * mapbar.js — the bar over the map: where, what, when.
 *
 * One bar in the middle of the map says what it shows and changes it, the
 * way a travel site asks for a trip. Each of its three fields opens a panel
 * under the bar:
 *
 * - Where: all of Greece (as the map opens), a prefecture or one of the
 *   collected cities, with a search field;
 * - What: the allergens, one, some or all together, the particles and the
 *   weather; for the symptom reports, the question they are read by;
 * - When: a calendar. One click is one day, a second click makes it a range.
 *
 * A choice takes effect at once, so the map behind the panel always shows
 * what the bar says. This module draws the bar and reports what was chosen;
 * what a choice means is decided by js/map.js, which owns the map and calls
 * `update()` with the new state.
 */

const DAY_MS = 86400000;
const noon = (day) => new Date(`${day}T12:00:00Z`);
const dayText = (date) => date.toISOString().slice(0, 10);
const addDays = (day, days) => dayText(new Date(noon(day).getTime() + days * DAY_MS));
const monthOf = (day) => day.slice(0, 7);
function addMonths(month, count) {
  const date = noon(`${month}-01`);
  date.setUTCMonth(date.getUTCMonth() + count);
  return monthOf(dayText(date));
}
/** Without accents and in lower case, so that "αττικη" finds "Αττική". */
const plain = (text) => String(text || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();

const monthFormat = new Intl.DateTimeFormat(I18n.locale, { timeZone: "UTC", month: "long", year: "numeric" });
const weekdayFormat = new Intl.DateTimeFormat(I18n.locale, { timeZone: "UTC", weekday: "short" });
const fullDayFormat = new Intl.DateTimeFormat(I18n.locale, { timeZone: "UTC", weekday: "long", day: "numeric", month: "long", year: "numeric" });
//: A Monday, to name the days of the week from.
const A_MONDAY = "2026-01-05";
//: Two months beside each other where the bar has the room (px), one elsewhere.
const TWO_MONTHS_FROM = 620;
const KEY_STEPS = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}
function buttonOf(className, text) {
  const button = el("button", className, text);
  button.type = "button";
  return button;
}

export class MapBar {
  /**
   * @param {Object} options
   * @param {function(string): HTMLElement} options.$ element by id
   * @param {function(string): void} options.onPlace a place's key ("" for all of Greece)
   * @param {function(string): void} options.onVariable the key of a pressed chip
   * @param {function(string, ?string): void} options.onDays first and last day ("YYYY-MM-DD"; null for one day)
   */
  constructor({ $, onPlace, onVariable, onDays }) {
    this.$ = $;
    this.onPlace = onPlace;
    this.onVariable = onVariable;
    this.onDays = onDays;
    this.root = $("mapBar");
    this.places = [];
    this.place = "";
    this.days = { from: null, to: null, min: null, max: null, has: () => false };
    this.months = 1;
    this.month = null;           // the first month on the calendar, "YYYY-MM"
    this.firstDay = null;        // the day just chosen, while a second one may make it a range
    this.fields = [...this.root.querySelectorAll("[data-field]")];
    this._listen();
  }

  _listen() {
    const { $, root } = this;
    this.fields.forEach((field) => field.addEventListener("click", () => {
      if (field.getAttribute("aria-expanded") === "true") this.close(); else this.open(field.dataset.field);
    }));
    root.querySelectorAll("[data-next]").forEach((button) => {
      button.addEventListener("click", () => this.open(button.dataset.next));
    });
    document.addEventListener("pointerdown", (event) => { if (!root.contains(event.target)) this.close(); });
    root.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !this.opened) return;
      event.stopPropagation();       // it closes the panel, not the details of the selected place
      const field = this.opened;
      this.close();
      this._field(field).focus();
    });

    $("placeSearch").addEventListener("input", () => this._renderPlaces());
    $("placeSearch").addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();        // the key must not also press the field that gets the focus
      $("placeList").querySelector("button")?.click();
    });
    $("placeList").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-place]");
      if (!button) return;
      this.close();
      this._field("where").focus();
      this.onPlace(button.dataset.place);
    });
    $("variableChoices").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-variable]");
      if (button) this.onVariable(button.dataset.variable);
    });

    $("calendarBack").addEventListener("click", () => this._turn(-1));
    $("calendarForward").addEventListener("click", () => this._turn(1));
    const months = $("calendarMonths");
    months.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-day]");
      if (button) this._pickDay(button.dataset.day);
    });
    months.addEventListener("pointerover", (event) => {
      this._markDays(event.target.closest("button[data-day]")?.dataset.day);
    });
    months.addEventListener("pointerleave", () => this._markDays());
    months.addEventListener("keydown", (event) => this._moveFocus(event));
  }

  _field(name) {
    return this.fields.find((field) => field.dataset.field === name);
  }

  // ── Opening and closing ───────────────────────────────────────────────────
  open(name) {
    this.close();
    this.opened = name;
    const field = this._field(name);
    field.setAttribute("aria-expanded", "true");
    const panel = this.$(field.getAttribute("aria-controls"));
    panel.hidden = false;
    if (name === "where") {
      this.$("placeSearch").value = "";
      this._renderPlaces();
      this.$("placeSearch").focus({ preventScroll: true });
    }
    if (name === "when") {
      this.firstDay = null;
      this.months = this.root.clientWidth >= TWO_MONTHS_FROM ? 2 : 1;
      // The chosen day is on the right when there is an earlier month to show on the left.
      const { from, to, max, min } = this.days;
      const last = monthOf(to || from || max || dayText(new Date()));
      this.month = min && monthOf(min) < last ? addMonths(last, 1 - this.months) : last;
      this._renderCalendar();
    }
  }

  close() {
    if (!this.opened) return;
    const field = this._field(this.opened);
    field.setAttribute("aria-expanded", "false");
    this.$(field.getAttribute("aria-controls")).hidden = true;
    this.opened = null;
  }

  /**
   * Show the state of the map.
   * @param {Object} state
   * @param {string} state.where @param {string} state.what @param {string} state.when the fields' texts
   * @param {string} state.place the chosen place's key
   * @param {Array<{title: string, note: string, chips: Array<{key: string, label: string,
   *   title: string, pressed: boolean, empty: boolean}>}>} state.choices the groups of "What"
   * @param {{from: ?string, to: ?string, min: ?string, max: ?string,
   *   has: function(string): boolean}} state.days the chosen and the stored days
   */
  update({ where, what, when, place, choices, days }) {
    const { $ } = this;
    [["barWhere", where], ["barWhat", what], ["barWhen", when]].forEach(([id, text]) => {
      $(id).textContent = text;
      $(id).title = text;
    });
    this.place = place;
    this._renderChoices(choices);
    const bounds = `${days.min}|${days.max}|${days.signature}`;
    const changed = bounds !== this.bounds;
    this.bounds = bounds;
    this.days = days;
    if (this.opened === "when") { if (changed) this._renderCalendar(); else this._markDays(); }
  }

  // ── Where ─────────────────────────────────────────────────────────────────
  /** @param {Array<{key: string, name: string, other: string, group: string}>} places */
  setPlaces(places) {
    this.places = places;
  }

  _renderPlaces() {
    const list = this.$("placeList");
    const wanted = plain(this.$("placeSearch").value.trim());
    const found = this.places.filter((place) => !wanted || plain(`${place.name} ${place.other}`).includes(wanted));
    list.textContent = "";
    let group = null;
    found.forEach((place) => {
      if (place.group && place.group !== group) list.appendChild(el("li", "place-group", place.group));
      group = place.group;
      const button = buttonOf("place-option", place.name);
      button.dataset.place = place.key;
      button.setAttribute("aria-pressed", String(place.key === this.place));
      if (place.other) button.append(" ", el("small", null, place.other));
      const item = el("li");
      item.appendChild(button);
      list.appendChild(item);
    });
    if (!found.length) list.appendChild(el("li", "place-none", I18n.t("No prefecture or city with this name.")));
    list.scrollTop = 0;
  }

  // ── What ──────────────────────────────────────────────────────────────────
  /** Built once and then only updated, so that the chip just pressed keeps the keyboard focus. */
  _renderChoices(choices) {
    const box = this.$("variableChoices");
    const signature = JSON.stringify(choices.map((group) => group.chips.map((chip) => [chip.key, chip.empty, chip.title])));
    if (signature !== this.choicesSignature) {
      this.choicesSignature = signature;
      box.textContent = "";
      choices.forEach((group) => {
        const row = el("div", "choice-group");
        row.setAttribute("role", "group");
        row.setAttribute("aria-label", group.title);
        const chips = el("div", "variable-chips");
        group.chips.forEach((chip) => {
          const button = buttonOf(chip.empty ? "variable-chip is-empty" : "variable-chip", chip.label);
          button.dataset.variable = chip.key;
          button.title = chip.title;
          chips.appendChild(button);
        });
        row.append(el("p", "card-title", group.title), chips);
        if (group.note) row.appendChild(el("p", "panel-note", group.note));
        box.appendChild(row);
      });
    }
    choices.forEach((group) => group.chips.forEach((chip) => {
      box.querySelector(`[data-variable="${chip.key}"]`).setAttribute("aria-pressed", String(chip.pressed));
    }));
  }

  // ── When ──────────────────────────────────────────────────────────────────
  _turn(months) {
    this.month = addMonths(this.month, months);
    this._renderCalendar();
  }

  _pickDay(day) {
    const first = this.firstDay;
    if (first && day !== first) {
      this.firstDay = null;
      const [from, to] = first < day ? [first, day] : [day, first];
      this.close();
      this._field("when").focus();
      this.onDays(from, to);
      return;
    }
    if (first) {                    // the same day again: one day it is
      this.close();
      this._field("when").focus();
      return;
    }
    this.firstDay = day;
    this.onDays(day, null);
    this._renderHint();
  }

  _renderHint() {
    this.$("calendarHint").textContent = this.firstDay
      ? I18n.t("The map shows this day. Click a second day for a range.")
      : I18n.t("Click a day. A second click makes it a range of days.");
  }

  _renderCalendar() {
    const { $, days } = this;
    const box = $("calendarMonths");
    box.textContent = "";
    for (let index = 0; index < this.months; index += 1) box.appendChild(this._monthTable(addMonths(this.month, index)));
    $("calendarBack").disabled = !days.min || this.month <= monthOf(days.min);
    $("calendarForward").disabled = !days.max || addMonths(this.month, this.months - 1) >= monthOf(days.max);
    this._markDays();
    this._renderHint();
  }

  _monthTable(month) {
    const table = el("table", "calendar-month");
    table.appendChild(el("caption", null, monthFormat.format(noon(`${month}-01`))));
    const head = el("tr");
    for (let index = 0; index < 7; index += 1) {
      const cell = el("th", null, weekdayFormat.format(noon(addDays(A_MONDAY, index))));
      cell.scope = "col";
      head.appendChild(cell);
    }
    const thead = el("thead");
    thead.appendChild(head);
    const body = el("tbody");
    const first = `${month}-01`;
    let day = addDays(first, -((noon(first).getUTCDay() + 6) % 7));      // the Monday of its week
    while (monthOf(day) <= month) {
      const row = el("tr");
      for (let index = 0; index < 7; index += 1, day = addDays(day, 1)) {
        const cell = el("td");
        if (monthOf(day) === month) {
          const button = buttonOf("calendar-day", String(Number(day.slice(8))));
          button.dataset.day = day;
          button.disabled = !this.days.has(day);
          button.tabIndex = -1;
          cell.appendChild(button);
        }
        row.appendChild(cell);
      }
      body.appendChild(row);
    }
    table.append(thead, body);
    return table;
  }

  /** Colour the chosen days; `under` is the day under the pointer, which may become the other end. */
  _markDays(under = null) {
    const { from } = this.days;
    let first = this.firstDay || from;
    let last = this.firstDay ? under || first : this.days.to || from;
    if (first && last < first) [first, last] = [last, first];
    const today = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Athens" }).format(new Date());
    const buttons = [...this.$("calendarMonths").querySelectorAll("button[data-day]")];
    buttons.forEach((button) => {
      const { day } = button.dataset;
      const chosen = Boolean(first) && day >= first && day <= last;
      button.classList.toggle("is-chosen", chosen);
      button.classList.toggle("is-end", chosen && (day === first || day === last));
      button.classList.toggle("is-today", day === today);
      button.setAttribute("aria-pressed", String(chosen));
      button.setAttribute("aria-label", fullDayFormat.format(noon(day)) + (day === today ? I18n.t(", today") : ""));
      button.tabIndex = -1;
    });
    // One day takes the Tab key; the arrows move between the days.
    const open = buttons.filter((button) => !button.disabled);
    const entry = open.find((button) => button.dataset.day === (this.firstDay || this.days.to || from)) || open[0];
    if (entry) entry.tabIndex = 0;
  }

  _moveFocus(event) {
    const step = KEY_STEPS[event.key];
    const current = event.target.closest("button[data-day]");
    if (!step || !current) return;
    event.preventDefault();
    let day = addDays(current.dataset.day, step);
    while (day >= this.days.min && day <= this.days.max && !this.days.has(day)) day = addDays(day, step);
    if (!this.days.has(day)) return;
    if (monthOf(day) < this.month) this._turn(-1);
    else if (monthOf(day) > addMonths(this.month, this.months - 1)) this._turn(1);
    this.$("calendarMonths").querySelector(`[data-day="${day}"]`)?.focus();
    this._markDays(day);
  }
}
