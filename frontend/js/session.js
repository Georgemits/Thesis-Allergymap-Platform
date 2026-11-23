/**
 * session.js — who is signed in, for any page. Load after api.js.
 *
 * The server is the only authority: the session lives in an HttpOnly cookie
 * that scripts cannot read, so the page asks `GET /api/auth/me` once and
 * shares the answer. Nothing about the account is kept in localStorage.
 */
const Session = (() => {
  /** Pages a sign-in may send the visitor back to (no open redirects). */
  const RETURN_PAGES = ["index.html", "health.html", "report.html", "dashboard.html", "profile.html"];

  let pending = null;

  /**
   * The signed-in account, or null. One request per page load; pass
   * `{refresh: true}` after signing in or out.
   * @returns {Promise<?{email: string}>}
   */
  function current({ refresh = false } = {}) {
    if (!pending || refresh) {
      pending = API.me()
        .then((body) => body.user || null)
        .catch(() => null);
    }
    return pending;
  }

  /** The current page as a `next` value, e.g. "report.html". */
  function currentPage() {
    const file = window.location.pathname.split("/").pop() || "index.html";
    return file + window.location.hash;
  }

  /** URL of the sign-in page that comes back to `page` afterwards. */
  function signInUrl(page = currentPage(), mode = "") {
    const hash = mode ? `#${mode}` : "";
    return `login.html?next=${encodeURIComponent(page)}${hash}`;
  }

  /**
   * Validate a `next` value: only this app's own pages, optionally with a
   * #fragment, are accepted. Anything else (another site, a javascript: URL,
   * a path with slashes) falls back to `fallback`.
   */
  function safeNext(raw, fallback = "profile.html") {
    if (!raw) return fallback;
    const [page, fragment = ""] = String(raw).split("#");
    if (!RETURN_PAGES.includes(page)) return fallback;
    return /^[A-Za-z0-9_-]*$/.test(fragment) && fragment ? `${page}#${fragment}` : page;
  }

  let riskPending = null;

  /**
   * The signed-in participant's risk forecast (`GET /api/profiles/me/risk`),
   * or null when nobody is signed in or it could not be loaded. One request
   * per page load, shared by the alert banner and the dashboard card.
   * @returns {Promise<?Object>}
   */
  function risk() {
    if (!riskPending) {
      riskPending = current().then((user) =>
        user ? API.getRisk().catch(() => null) : null
      );
    }
    return riskPending;
  }

  /** Sign out on the server, then report the new (signed-out) state. */
  async function signOut() {
    try {
      await API.logout();
    } finally {
      pending = Promise.resolve(null);
    }
  }

  return { current, risk, signInUrl, safeNext, signOut, currentPage };
})();
