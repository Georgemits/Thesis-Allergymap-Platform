/**
 * i18n.js — the two languages of the site: English and Greek.
 *
 * Loaded in the <head> of every page, before anything is drawn, together
 * with the Greek texts of the page (js/lang/). Exposes a global `I18n`.
 *
 * How a text gets its Greek
 * -------------------------
 * English is the language the pages and scripts are written in. Greek is
 * looked up by the English text itself:
 *
 *     I18n.t("Sign out")                               -> "Αποσύνδεση"
 *     I18n.t("Use at least {n} characters.", { n: 8 }) -> "Χρησιμοποιήστε τουλάχιστον 8 χαρακτήρες."
 *
 * so the code reads as before, and a text without Greek simply stays
 * English instead of showing a key. The Greek texts are plain tables
 * (js/lang/el*.js); `backend/tests/test_frontend_i18n.py` reads the pages,
 * the scripts and the tables and fails when a marked text has no Greek.
 *
 * - **In a script**: `I18n.t(text, values)`. `I18n.tn(one, many, n, values)`
 *   picks the singular or the plural for a number; `I18n.tc(context, text)`
 *   is for a word whose Greek depends on where it stands ("Low" on a slider
 *   of symptoms is not "Low" of a risk); `I18n.key(text)` marks a text that
 *   is kept in a table and translated later, where it is shown.
 * - **In a page**: `data-i18n` on an element whose content is text only
 *   (its value, when set, is the context); `data-i18n-attr="aria-label
 *   placeholder"` for attributes; `data-i18n-html="name"` on an element with
 *   markup inside (a link, a <strong> a script fills in), whose Greek is the
 *   entry "@name" and carries the same markup. `I18n.apply()` translates the
 *   page; each page calls it once, after its markup and before its scripts,
 *   so that no script ever sees or caches an untranslated element.
 * - **What the backend says** (its error messages) arrives in English and is
 *   put through `I18n.message()`. The messages a participant can meet are in
 *   a table of their own (`I18n.addMessages`), those with a value in them as
 *   a pattern ("... try again in {minutes} minutes.").
 *
 * A page whose own text has no Greek yet does not call `I18n.apply()`, and
 * stays English as a whole: there `I18n.t` and the rest answer in English,
 * so that a script two pages share never puts a Greek word into an English
 * page. Only the site's frame, the header and the banners under it, is in
 * the chosen language on every page: `js/navbar.js` uses `I18n.site.t`,
 * which translates whether the page is translated or not.
 *
 * Which language
 * --------------
 * The participant's own choice if they made one (the EN | GR switch of the
 * header, kept in this browser), otherwise the browser's first language:
 * Greek for a Greek browser, English for every other. `?lang=el` or
 * `?lang=en` in a page's address sets the choice, for a link that should
 * open in one language. Changing the language loads the page again: every
 * script then draws in the new language, with no second code path.
 */
const I18n = (() => {
  const DEFAULT = "en";
  /** The languages of the site: the code, the locale for dates and numbers, and how the switch names them. */
  const LANGUAGES = [
    { code: "en", locale: "en-GB", short: "EN", name: "English" },
    { code: "el", locale: "el-GR", short: "GR", name: "Ελληνικά" },
  ];
  const STORAGE_KEY = "allergymap_lang";
  const known = (code) => LANGUAGES.some((language) => language.code === code);

  let applied = false;     // whether this page's own text is translated: it called apply()
  const catalogues = {};   // language -> { English text -> translation }
  const messages = {};     // language -> { backend message -> translation }
  const patterns = {};     // language -> [{ expression, names, translation }], backend messages with values in them

  function stored() {
    try {
      const code = localStorage.getItem(STORAGE_KEY);
      return known(code) ? code : null;
    } catch {
      return null;           // storage is unavailable (private mode, blocked)
    }
  }

  function remember(code) {
    try {
      localStorage.setItem(STORAGE_KEY, code);
    } catch {
      /* nothing to remember it in: the choice lasts for this page */
    }
  }

  /** The browser's first language: Greek, or else English. */
  function fromBrowser() {
    const first = (navigator.languages && navigator.languages[0]) || navigator.language || "";
    return first.toLowerCase().startsWith("el") ? "el" : DEFAULT;
  }

  function fromAddress() {
    const code = new URLSearchParams(window.location.search).get("lang");
    if (!known(code)) return null;
    remember(code);
    return code;
  }

  const lang = fromAddress() || stored() || fromBrowser();
  const locale = LANGUAGES.find((language) => language.code === lang).locale;
  const numberFormat = new Intl.NumberFormat(locale);
  const englishNumbers = new Intl.NumberFormat(LANGUAGES[0].locale);

  /** Put `values` into the `{name}` places of a text. */
  function fill(text, values) {
    if (!values) return text;
    return text.replace(/\{(\w+)\}/g, (place, name) => (values[name] === undefined ? place : String(values[name])));
  }

  /** The translation of a text as the tables have it: the pages' own texts first, then the backend's messages. */
  function lookup(text) {
    if (lang === DEFAULT) return undefined;
    const own = (catalogues[lang] || {})[text];
    return own === undefined ? (messages[lang] || {})[text] : own;
  }

  /**
   * The functions that translate, for the text inside a page (`always` false:
   * they translate once the page called `apply()`) and for the site's frame
   * (`always` true: on every page).
   */
  function translators(always) {
    const find = (text) => (always || applied ? lookup(text) : undefined);

    /** A text in the page's language; the English text itself when there is no translation. */
    function t(text, values) {
      const found = find(text);
      return fill(found === undefined ? text : found, values);
    }

    /** A text whose translation depends on its context: looked up as "text|context", then as the text alone. */
    function tc(context, text, values) {
      const found = find(`${text}|${context}`);
      return found === undefined ? t(text, values) : fill(found, values);
    }

    /** The singular or the plural of a text, for a number, which fills its `{n}` place. */
    function tn(one, many, n, values) {
      return t(n === 1 ? one : many, { n: (always || applied ? numberFormat : englishNumbers).format(n), ...values });
    }

    return { t, tc, tn };
  }
  const { t, tc, tn } = translators(false);
  const site = translators(true);

  /**
   * A message the backend wrote, in the page's language. Its messages are
   * English sentences; the ones a participant can meet are in the table of
   * messages, those with a value in them as a pattern ("... in {minutes}
   * minutes."). A message the tables do not know is shown as it came, and
   * so is every message on a page whose own text is not translated.
   */
  function message(text) {
    if (lang === DEFAULT || !applied || typeof text !== "string") return text;
    const exact = lookup(text);
    if (exact !== undefined) return exact;
    for (const pattern of patterns[lang] || []) {
      const match = pattern.expression.exec(text);
      if (match) {
        const values = {};
        pattern.names.forEach((name, index) => { values[name] = match[index + 1]; });
        return fill(pattern.translation, values);
      }
    }
    return text;
  }

  /** Register the translations of the pages' and scripts' own texts (js/lang/*.js). */
  function add(code, entries) {
    catalogues[code] = Object.assign(catalogues[code] || {}, entries);
  }

  /**
   * Register the translations of backend messages. A message with `{name}`
   * places stands for every message of that shape: the value the backend
   * wrote there is carried into the translation.
   */
  function addMessages(code, entries) {
    messages[code] = Object.assign(messages[code] || {}, entries);
    patterns[code] = patterns[code] || [];
    Object.entries(entries).forEach(([text, translation]) => {
      const names = [...text.matchAll(/\{(\w+)\}/g)].map((match) => match[1]);
      if (!names.length) return;
      const source = text.replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\w+\}/g, "(.+?)");
      patterns[code].push({ expression: new RegExp(`^${source}$`), names, translation });
    });
  }

  const collapse = (text) => text.replace(/\s+/g, " ").trim();

  /**
   * Translate the page as it was written: every element marked `data-i18n`,
   * `data-i18n-attr` or `data-i18n-html` under `root`. Also tells the
   * browser which language the page is in (for hyphenation, capital letters
   * and screen readers). In English nothing is changed.
   */
  function apply(root = document) {
    applied = true;
    document.documentElement.lang = lang;
    if (lang === DEFAULT) return;
    root.querySelectorAll("[data-i18n]").forEach((element) => {
      const text = collapse(element.textContent);
      const context = element.getAttribute("data-i18n");
      if (text) element.textContent = context ? tc(context, text) : t(text);
    });
    root.querySelectorAll("[data-i18n-attr]").forEach((element) => {
      element.getAttribute("data-i18n-attr").split(/\s+/).filter(Boolean).forEach((name) => {
        const value = element.getAttribute(name);
        if (value) element.setAttribute(name, t(collapse(value)));
      });
    });
    root.querySelectorAll("[data-i18n-html]").forEach((element) => {
      const found = lookup(`@${element.getAttribute("data-i18n-html")}`);
      if (found !== undefined) element.innerHTML = found;     // our own table, never a visitor's text
    });
  }

  /** Change the language: remember the choice and load the page again in it. */
  function set(code) {
    if (!known(code) || code === lang) return;
    remember(code);
    const address = new URL(window.location.href);
    address.searchParams.delete("lang");          // or the address would overrule the choice
    // The same address with a #fragment would only jump inside the page, not load it again.
    if (address.toString() === window.location.href) window.location.reload();
    else window.location.replace(address.toString());
  }

  /**
   * The map engine's own texts (zoom buttons, "use two fingers to move the
   * map") in the page's language, as MapLibre's `locale` option takes them.
   * Empty in English: the engine's own texts are English.
   */
  function mapLocale() {
    const entries = {};
    Object.entries(catalogues[lang] || {}).forEach(([key, value]) => {
      if (lang !== DEFAULT && applied && key.startsWith("MapLibre:")) entries[key.slice("MapLibre:".length)] = value;
    });
    return entries;
  }

  /** The decimal mark of the page's own text: "." in English, "," in Greek. */
  const decimalMarks = {};
  function decimalMark() {
    const where = applied ? locale : LANGUAGES[0].locale;
    if (!decimalMarks[where]) decimalMarks[where] = (1.5).toLocaleString(where).charAt(1);
    return decimalMarks[where];
  }

  return {
    lang, locale, languages: LANGUAGES,
    t, tc, tn, site, message, add, addMessages, apply, set, mapLocale,
    key: (text) => text,
    /** The locale of dates and numbers inside the page's own text: English where that text is not translated. */
    pageLocale: () => (applied ? locale : LANGUAGES[0].locale),
    /** The language of the page's own text: the chosen one, or English where that text is not translated. */
    pageLang: () => (applied ? lang : DEFAULT),
    /** A number as the page's language writes it. */
    number: (value) => numberFormat.format(value),
    /**
     * A number with a set count of decimals, as the page's own text writes it:
     * "0.42", in Greek "0,42". Rounded as `toFixed` rounds, so the English is
     * what the scripts wrote before there were languages.
     */
    fixed: (value, digits) => value.toFixed(digits).replace(".", decimalMark()),
  };
})();
