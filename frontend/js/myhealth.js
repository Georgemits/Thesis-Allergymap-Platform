/**
 * myhealth.js — the sections (tabs) of the myHealth page (myhealth.html).
 *
 * myHealth gathers what used to be three pages (Health status, Dashboard,
 * My profile) into one, as the Allergymap papers describe their "myHealth
 * platform": the participant's health status, their own symptoms and their
 * allergy data in one place. It is a participant's own page: it opens only
 * for someone who is signed in. A visitor is told what the page is and shown
 * the way to an account (Sign up, Sign in), and nothing else: no section is
 * opened, so no data is asked for.
 *
 * The page has five sections, shown one at a time:
 *
 *   today        the environmental health status of a city      (js/health.js)
 *   symptoms     the participant's own symptom reports           (js/symptoms.js)
 *   causes       the personal forecast and the correlations      (js/forecast.js, js/correlations.js)
 *   environment  a city's pollen, air and weather over time      (js/dashboard.js)
 *   profile      the allergy profile and the account             (js/profile.js)
 *
 * This script only switches between them. Each section's own script hands it
 * a function with `MyHealth.onFirstShow(name, start)`, and that function runs
 * the first time the section is opened: a section nobody opens asks the
 * server for nothing, and a chart is never drawn into a hidden box.
 *
 * The open section is the page's #fragment (myhealth.html#symptoms), so it
 * can be linked to and survives a reload. A fragment that names an element
 * inside a section (#forecast, #account) opens that section and scrolls to
 * the element; this is how links to the old pages' anchors keep working.
 *
 * The markup follows the WAI-ARIA tabs pattern: a tablist of buttons, arrow
 * keys to move between them, and tab panels labelled by their button.
 *
 * Uses session.js. Load after it and before the sections' scripts.
 */
const MyHealth = (() => {
  const DEFAULT_TAB = "today";
  //: How long a link to an element inside a section waits for the element
  //: to appear: this many tries, this far apart.
  const SCROLL_TRIES = 20;
  const SCROLL_RETRY_MS = 150;
  const list = document.getElementById("myhealthTabs");
  const buttons = list ? Array.from(list.querySelectorAll('[role="tab"]')) : [];
  const names = buttons.map((button) => button.dataset.tab);
  const panelOf = (name) => document.getElementById(`tab-${name}`);

  /** name -> the functions to run when the section is first opened. */
  const starters = {};
  const started = new Set();
  let active = null;
  //: Whether the sections are open to the reader: set once the sign-in is known.
  let signedIn = false;

  function start(name) {
    if (started.has(name)) return;
    started.add(name);
    (starters[name] || []).forEach((run) => {
      // One section failing to start must not take the others with it.
      try {
        const result = run();
        if (result && typeof result.catch === "function") {
          result.catch((err) => console.error(`myHealth, section "${name}":`, err));
        }
      } catch (err) {
        console.error(`myHealth, section "${name}":`, err);
      }
    });
  }

  /**
   * Have `run` called the first time the section `name` is opened (at once,
   * if it is open already).
   * @param {string} name one of the section names above
   * @param {function(): (void|Promise)} run
   */
  function onFirstShow(name, run) {
    (starters[name] = starters[name] || []).push(run);
    if (started.has(name)) run();
  }

  /**
   * Open a section.
   * @param {string} name
   * @param {{focus?: boolean, remember?: boolean}} [options] `focus`: move
   *   the keyboard focus to the section's tab; `remember`: write the section
   *   into the page's address.
   */
  function show(name, { focus = false, remember = true } = {}) {
    if (!names.includes(name)) name = DEFAULT_TAB;
    buttons.forEach((button) => {
      const selected = button.dataset.tab === name;
      button.setAttribute("aria-selected", String(selected));
      button.tabIndex = selected ? 0 : -1;
      const panel = panelOf(button.dataset.tab);
      if (panel) panel.hidden = !selected;
      if (selected && focus) button.focus();
      // Keep the open tab in view when the strip scrolls sideways (phones).
      if (selected && button.scrollIntoView) button.scrollIntoView({ block: "nearest", inline: "nearest" });
    });
    active = name;
    if (remember && window.location.hash !== `#${name}`) {
      history.replaceState(null, "", `${window.location.pathname}${window.location.search}#${name}`);
    }
    start(name);
  }

  /**
   * What a #fragment asks for: a section by its name, or the section an
   * element with that id sits in.
   * @returns {?{name: string, target: ?Element}}
   */
  function read(hash) {
    const id = decodeURIComponent((hash || "").replace(/^#/, ""));
    if (!id) return null;
    if (names.includes(id)) return { name: id, target: null };
    const target = document.getElementById(id);
    const panel = target ? target.closest('[role="tabpanel"]') : null;
    if (!panel) return null;
    return { name: panel.id.replace(/^tab-/, ""), target };
  }

  /**
   * Scroll to an element of the open section. A section fills in after it
   * opens (it waits for the server), so an element that is not laid out yet
   * is tried again for a few seconds.
   */
  function scrollTo(target, tries = SCROLL_TRIES) {
    if (target.offsetParent !== null || tries <= 0) {
      target.scrollIntoView({ block: "start" });
      return;
    }
    setTimeout(() => scrollTo(target, tries - 1), SCROLL_RETRY_MS);
  }

  /**
   * For a visitor: what the page is, and the way to an account. Both links
   * come back to the section that was asked for.
   */
  function showVisitor() {
    const here = Session.currentPage();
    document.getElementById("gateSignUp").href = Session.signInUrl(here, "register");
    document.getElementById("gateSignIn").href = Session.signInUrl(here);
    document.getElementById("myhealthChecking").hidden = true;
    document.getElementById("myhealthVisitor").hidden = false;
  }

  function follow(hash, options) {
    const wanted = read(hash);
    if (!wanted) return false;
    // An element's fragment stays in the address as it is, so that the link
    // that led here still reads the same.
    show(wanted.name, { ...options, remember: !wanted.target });
    if (wanted.target) scrollTo(wanted.target);
    return true;
  }

  if (list) {
    list.addEventListener("click", (event) => {
      const button = event.target.closest('[role="tab"]');
      if (button) show(button.dataset.tab);
    });
    list.addEventListener("keydown", (event) => {
      const index = buttons.indexOf(document.activeElement);
      if (index < 0) return;
      const moves = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: buttons.length - 1 };
      if (!(event.key in moves)) return;
      event.preventDefault();
      const next = buttons[(moves[event.key] + buttons.length) % buttons.length];
      show(next.dataset.tab, { focus: true });
    });
    // A link inside the page (or the back button) that names another section.
    // Such a link can sit far down a section: the section it opens is shown
    // from its top, not from wherever the page happened to be scrolled to.
    window.addEventListener("hashchange", () => {
      if (!signedIn) {
        // A visitor's links come back to the section the address now names.
        if (!document.getElementById("myhealthVisitor").hidden) showVisitor();
        return;
      }
      const wanted = read(window.location.hash);
      if (!follow(window.location.hash) || wanted.target) return;
      if (list.getBoundingClientRect().top < 0) window.scrollTo({ top: 0 });
    });
    // The sections' scripts come after this one: once they have all handed
    // in their functions and the sign-in is known, open the first section,
    // or show a visitor the way to an account.
    document.addEventListener("DOMContentLoaded", async () => {
      const user = await Session.current();
      if (!user) {
        showVisitor();
        return;
      }
      signedIn = true;
      document.getElementById("myhealthGate").hidden = true;
      list.hidden = false;
      if (!follow(window.location.hash)) show(DEFAULT_TAB, { remember: false });
    });
  }

  return { onFirstShow, show, active: () => active };
})();
