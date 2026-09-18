/**
 * api.js — thin fetch wrapper for the AllergyMap backend.
 * Exposes a global `API` object used by every page script.
 *
 * Signed-in state travels in an HttpOnly session cookie that the browser
 * attaches by itself; no script ever sees or stores it. That only works when
 * the pages and the API share one origin, which they do in both environments:
 * locally nginx proxies /api to the backend, and the deployed service answers
 * both from one host. So every URL here is relative.
 *
 * Errors are thrown as `Error` objects carrying `status` (the HTTP status) and,
 * for 429 responses, `retryAfter` (seconds), so pages can react to "not signed
 * in" (401) or "slow down" (429) specifically.
 */
const API = (() => {
  async function request(path, options = {}) {
    const { headers: extraHeaders, ...rest } = options;
    const headers = { Accept: "application/json", ...extraHeaders };
    if (rest.body !== undefined) headers["Content-Type"] = "application/json";

    let res;
    try {
      res = await fetch(path, { credentials: "same-origin", headers, ...rest });
    } catch (err) {
      const error = new Error("Could not reach the server. Check your connection and try again.");
      error.status = 0;
      throw error;
    }

    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      const error = new Error(body.error || `Request failed (HTTP ${res.status}).`);
      error.status = res.status;
      error.body = body;
      if (res.status === 429) {
        error.retryAfter = Number(res.headers.get("Retry-After")) || body.retry_after || 60;
      }
      throw error;
    }
    return body;
  }

  const post = (path, payload) =>
    request(path, { method: "POST", body: JSON.stringify(payload || {}) });

  return {
    // ── Account ────────────────────────────────────────────────────────────
    /** The signed-in account, or null. @returns {Promise<{user: ?Object}>} */
    me: () => request("/api/auth/me"),

    /** Step 1 of sign-up: checks the details and emails a 6-digit code. */
    register: (email, password) => post("/api/auth/register", { email, password }),

    /** Step 2 of sign-up: the code plus the password create the account and sign in. */
    verifyEmail: (email, code, password) =>
      post("/api/auth/verify-email", { email, code, password }),

    login: (email, password) => post("/api/auth/login", { email, password }),

    logout: () => post("/api/auth/logout"),

    /** Emails a reset code if the address has an account (the answer is the same either way). */
    forgotPassword: (email) => post("/api/auth/forgot-password", { email }),

    resetPassword: (email, code, password) =>
      post("/api/auth/reset-password", { email, code, password }),

    changePassword: (currentPassword, newPassword) =>
      post("/api/auth/change-password", {
        current_password: currentPassword,
        new_password: newPassword,
      }),

    /**
     * Erase the account (needs the password).
     * @param {string} password
     * @param {boolean} [deleteReports=false] delete the symptom reports too,
     *   instead of keeping them without a link to the account.
     */
    eraseMe: (password, deleteReports = false) =>
      request(`/api/users/me${deleteReports ? "?delete_reports=true" : ""}`, {
        method: "DELETE",
        body: JSON.stringify({ password }),
      }),

    // ── Signed-in data ─────────────────────────────────────────────────────
    /** Submit a symptom report for the signed-in account. */
    submitReport: (payload) => post("/api/reports/", payload),

    /** Read the allergy profile: `{profile: {...}}`, or `{profile: null}` when none is saved yet. */
    getProfile: () => request("/api/profiles/me"),

    /**
     * Create or replace the allergy profile.
     * @param {Object<string, number>} allergens allergen key -> severity 0-3
     */
    saveProfile: (allergens) =>
      request("/api/profiles/me", { method: "PUT", body: JSON.stringify({ allergens }) }),

    /** Delete the allergy profile, keeping the account and its reports. */
    deleteProfile: () => request("/api/profiles/me", { method: "DELETE" }),

    // ── Public data ────────────────────────────────────────────────────────
    /** The allergen catalogue + severity scale. */
    getAllergens: () => request("/api/profiles/allergens"),

    /**
     * One reading per city and allergen for the landing map.
     * @param {number} [offsetHours=0] 0 for now, 24 / 48 for the forecast.
     */
    getMapReadings: (offsetHours = 0) =>
      request(`/api/env/map?offset_hours=${encodeURIComponent(offsetHours)}`),

    /** Fetch latest env snapshot per city. */
    getLatestEnv: () => request("/api/env/latest"),

    /** Fetch time series for a city over a relative window (last `days` days). */
    getCityTimeseries: (city, days = 7) =>
      request(`/api/env/city/${encodeURIComponent(city)}?days=${days}`),

    /**
     * Fetch time series for a city over an explicit date range.
     * startDate/endDate: "YYYY-MM-DD" strings (inclusive).
     */
    getCityTimeseriesRange: (city, startDate, endDate) =>
      request(
        `/api/env/city/${encodeURIComponent(city)}` +
          `?start_date=${encodeURIComponent(startDate)}&end_date=${encodeURIComponent(endDate)}`
      ),

    /** Provider date-range limits (Google Pollen ~5-day forecast, Open-Meteo forecast/past/archive), for clamping the date picker. */
    getCapabilities: () => request("/api/env/capabilities"),

    /** Fetch recent reports for a city (no personal fields). */
    getCityReports: (city, limit = 200) =>
      request(`/api/reports?city=${encodeURIComponent(city)}&limit=${limit}`),

    /** Fetch the latest stored 7-day AI forecast for a city (all variables). */
    getPredictions: (city) =>
      request(`/api/predictions/${encodeURIComponent(city)}`),

    /** Fetch the latest stored AI forecast for a city, filtered to an explicit date range. */
    getPredictionsRange: (city, startDate, endDate) =>
      request(
        `/api/predictions/${encodeURIComponent(city)}` +
          `?start_date=${encodeURIComponent(startDate)}&end_date=${encodeURIComponent(endDate)}`
      ),

    /**
     * Trigger ML training + forecast for a city.
     * source: "csv" | "mongo"  (default "csv")
     */
    runPrediction: (city, source = "csv") =>
      post("/api/predictions/run", { city, source }),
  };
})();
