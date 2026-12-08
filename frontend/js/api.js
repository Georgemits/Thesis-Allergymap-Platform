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
 * in" (401) or "slow down" (429) specifically. The backend writes its error
 * messages in English; here they are put into the language of the page's
 * text (`I18n.message`, js/i18n.js), so that every page shows them translated.
 *
 * Every request names the participant's language in the standard
 * `Accept-Language` header (the choice of the EN | GR switch, not the
 * browser's own list). The backend needs it for the one thing it writes
 * itself and no page can translate afterwards: the emails.
 */
const API = (() => {
  async function request(path, options = {}) {
    const { headers: extraHeaders, ...rest } = options;
    const headers = { Accept: "application/json", "Accept-Language": I18n.lang, ...extraHeaders };
    if (rest.body !== undefined) headers["Content-Type"] = "application/json";

    let res;
    try {
      res = await fetch(path, { credentials: "same-origin", headers, ...rest });
    } catch (err) {
      const error = new Error(I18n.message("Could not reach the server. Check your connection and try again."));
      error.status = 0;
      throw error;
    }

    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      const error = new Error(I18n.message(body.error || `Request failed (HTTP ${res.status}).`));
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

  /** "?a=1&b=2" from the parameters that are set, or "" when none are. */
  function query(params) {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== "") search.set(key, value);
    });
    const text = search.toString();
    return text ? `?${text}` : "";
  }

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
     * @param {?string} [city] the participant's city; null or "" clears it
     */
    saveProfile: (allergens, city = null) =>
      request("/api/profiles/me", {
        method: "PUT",
        body: JSON.stringify(city ? { allergens, city } : { allergens }),
      }),

    /**
     * The personal risk forecast: today and the next 3 days, the first alert,
     * and what the personal model has learned (see backend/README.md).
     * @param {string} [city] a city other than the profile's
     */
    getRisk: (city = "") =>
      request(`/api/profiles/me/risk${city ? `?city=${encodeURIComponent(city)}` : ""}`),

    /** Delete the allergy profile, keeping the account and its reports. */
    deleteProfile: () => request("/api/profiles/me", { method: "DELETE" }),

    /**
     * Correlations from the signed-in participant's own reports, for the
     * allergens in their profile plus temperature and humidity; the response
     * also carries the same variables across all participants (`population`).
     * @param {{symptom?: string, lagHours?: number, days?: number}} [options]
     */
    getMyCorrelations: ({ symptom, lagHours, days } = {}) =>
      request(`/api/correlations/me${query({ symptom, lag_hours: lagHours, days })}`),

    /**
     * The signed-in participant's own symptom reports over a period,
     * summarised: how many, the mean and highest scores, the last 7 days
     * against the 7 before, each symptom's mean, one point per report day
     * for every question, and when the symptoms started, peaked and dropped
     * (`episodes`). For "My symptoms" in myHealth.
     * @param {{days?: number, from?: string, to?: string}} [period] the last
     *   `days` days (1 to 365, default 30), or the whole days `from`..`to`
     *   ("YYYY-MM-DD", Athens time, both included, at most 366).
     */
    getMySummary: ({ days, from, to } = {}) => request(`/api/reports/me/summary${query({ days, from, to })}`),

    /**
     * Where the signed-in participant had their symptoms: their own reports
     * of a period put into areas, each with its number of reports and their
     * mean and highest score, the days it has reports on and how many of
     * them were days with symptoms. The areas follow `zoom`, down to about
     * 56 m. For the map of "My symptoms" in myHealth.
     * @param {{days?: number, from?: string, to?: string, measure?: string, zoom?: number}} [options]
     *   the period as for `getMySummary`; `measure`: "overall" (default),
     *   "rhinitis", "asthma" or "conjunctivitis"; `zoom`: the map's zoom.
     */
    getMyMap: ({ days, from, to, measure, zoom } = {}) =>
      request(`/api/reports/me/map${query({ days, from, to, measure, zoom })}`),

    // ── Public data ────────────────────────────────────────────────────────
    /** The allergen catalogue + severity scale, and the collected cities. */
    getAllergens: () => request("/api/profiles/allergens"),

    /**
     * The environmental health status of one collected city today: every
     * factor's daily mean read against its published scale, the highest
     * level reached and what drives it, yesterday's value and the next three
     * days. Public, like the map. A 400 answer lists the cities in
     * `error.body.cities`.
     * @param {string} city one of the collected cities
     */
    getStatus: (city) => request(`/api/status${query({ city })}`),

    /**
     * One reading per city and allergen for the landing map's city markers.
     * @param {number} [offsetHours=0] 0 for now, up to 96 for the forecast.
     */
    getMapReadings: (offsetHours = 0) =>
      request(`/api/env/map?offset_hours=${encodeURIComponent(offsetHours)}`),

    // ── Greece-wide grid (the map) ─────────────────────────────────────────
    /**
     * The grid definition: cells, the variables with the scale each is read
     * on, the three map categories, the prefectures, and which hours and
     * days are stored for each variable.
     */
    getGridDefinition: () => request("/api/env/grid"),

    /**
     * The hours (or days) stored for one variable, oldest first.
     * @param {string} variable e.g. "olive_pollen"
     * @param {"hourly"|"daily"} [kind="hourly"]
     */
    getGridTimes: (variable, kind = "hourly") =>
      request(`/api/env/grid/times${query({ variable, kind })}`),

    /**
     * One hourly frame: the variable's value at one hour, in every cell
     * (`values`) and in every prefecture (`region_values`).
     * @param {string} variable
     * @param {?string} [at] ISO-8601 instant; the latest frame at or before it
     *   (within 3 hours) is served. Omit for now.
     */
    getGridHourly: (variable, at = null) =>
      request(`/api/env/grid/hourly${query({ variable, at })}`),

    /**
     * One daily frame: the day's mean or maximum, in every cell and in
     * every prefecture. With `to`, one frame for the whole range of days
     * `date`..`to`: the mean of the daily means, or the highest daily
     * maximum; its `days` says how many of the days asked for are stored.
     * @param {string} variable
     * @param {?string} [date] "YYYY-MM-DD" in Europe/Athens; omit for today.
     * @param {"mean"|"max"} [stat="mean"]
     * @param {?string} [to] last day of a range, "YYYY-MM-DD"; omit for one day.
     */
    getGridDaily: (variable, date = null, stat = "mean", to = null) =>
      request(`/api/env/grid/daily${query({ variable, date, stat, to })}`),

    /**
     * Every variable at one point (the cell it falls in), with the published
     * level of each value and the nearest collected city.
     * @param {number} lat
     * @param {number} lon
     * @param {?string} [at] ISO-8601 instant; omit for now.
     */
    getGridPoint: (lat, lon, at = null) =>
      request(`/api/env/grid/point${query({ lat, lon, at })}`),

    /**
     * Every variable over one prefecture (νομός): its mean over the
     * prefecture's land and its highest cell, with the published level of
     * the mean.
     * @param {string|number} id the prefecture's code ("EL300") or its index
     *   in the definition's `regions.items`
     * @param {{at?: ?string, date?: ?string, to?: ?string}} [when] `at`: an
     *   ISO-8601 instant, for one hour (omit all for now); `date`:
     *   "YYYY-MM-DD" in Europe/Athens, for the daily means of that day;
     *   `date` with `to`: for the mean of the days `date`..`to`.
     */
    getGridRegion: (id, { at = null, date = null, to = null } = {}) =>
      request(`/api/env/grid/region${query({ id, at, date, to })}`),

    // ── Measuring stations (measured values beside the model field) ────────
    /**
     * Every station that measures one variable, with its latest hourly mean
     * at or before `at` (within 3 hours) and the model's value for the grid
     * cell the station stands in. 400 when no station measures the
     * variable (pollen is not measured hourly anywhere in Greece), 503
     * before the first station has been collected.
     * @param {string} variable e.g. "pm10"
     * @param {?string} [at] ISO-8601 instant; omit for the current hour.
     */
    getStations: (variable, at = null) =>
      request(`/api/env/stations${query({ variable, at })}`),

    /**
     * One station: its metadata and an hourly series of measured and model
     * values, oldest first.
     * @param {string} id e.g. "openaq:2162"
     * @param {string} variable
     * @param {number} [hours=168] 24 to 720
     */
    getStation: (id, variable, hours = 168) =>
      request(`/api/env/stations/${encodeURIComponent(id)}${query({ variable, hours })}`),

    /**
     * How the model compares with the stations over the last `days` days:
     * bias, MAE, RMSE and Pearson r per station and overall.
     * @param {string} variable
     * @param {number} [days=30] 1 to 180
     */
    getStationEvaluation: (variable, days = 30) =>
      request(`/api/env/stations/evaluation${query({ variable, days })}`),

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

    /**
     * The crowdsensing map: symptom reports put into cells, each with how
     * many reports it holds (density) and their mean score (intensity).
     * @param {{hours?: number, from?: string, to?: string, measure?: string, zoom?: number, bbox?: number[], simulated?: boolean}} [options]
     *   The period is either the last `hours`, or the whole days `from`..`to`
     *   ("YYYY-MM-DD", Athens time, both included). `bbox`: [west, south,
     *   east, north]; `simulated`: include the simulated crowd.
     */
    getCrowdMap: ({ hours, from, to, measure, zoom, bbox, simulated } = {}) =>
      request(`/api/reports/crowd${query({
        hours, from, to, measure, zoom,
        bbox: bbox ? bbox.map((value) => value.toFixed(4)).join(",") : undefined,
        simulated: simulated ? 1 : undefined,
      })}`),

    /** Every measure for the cell of the crowdsensing map a position falls in. */
    getCrowdCell: ({ lat, lon, hours, from, to, zoom, simulated } = {}) =>
      request(`/api/reports/crowd/cell${query({
        lat: lat.toFixed(5), lon: lon.toFixed(5), hours, from, to, zoom, simulated: simulated ? 1 : undefined,
      })}`),

    /**
     * The range of hours the collection holds (`collected.from` / `collected.to`,
     * which the dashboard's date pickers offer), and the providers' own limits.
     */
    getCapabilities: () => request("/api/env/capabilities"),

    /**
     * Every environmental variable against one symptom, across all
     * participants' reports (backend README, "Correlation engine").
     * @param {{symptom?: string, city?: string, lagHours?: number, days?: number}} [options]
     *   `city`: only the reports made in that city, judged from their coordinates.
     */
    getCorrelations: ({ symptom, city, lagHours, days } = {}) =>
      request(`/api/correlations${query({ symptom, city, lag_hours: lagHours, days })}`),

    /**
     * The same analysis repeated with the conditions 0, 3, 6, 12 and 24 hours
     * before each report: one summary per delay, in `scans`.
     * @param {{symptom?: string, city?: string, days?: number, mine?: boolean}} [options]
     *   `mine`: only the signed-in participant's reports and the factors in
     *   their profile (needs a session; `city` is then ignored).
     */
    getCorrelationLags: ({ symptom, city, days, mine = false } = {}) =>
      request(
        `/api/correlations${mine ? "/me" : ""}/lags` +
          query({ symptom, city: mine ? "" : city, days })
      ),

    /**
     * Average symptom score per band (low / medium / high) of one factor and
     * per band of temperature or humidity: nine cells.
     * @param {{variable: string, modifier?: string, symptom?: string, city?: string,
     *          lagHours?: number, days?: number, mine?: boolean}} options
     *   `mine`: only the signed-in participant's reports (needs a session).
     */
    getCorrelationCombinations: ({ variable, modifier, symptom, city, lagHours, days, mine = false } = {}) =>
      request(
        `/api/correlations${mine ? "/me" : ""}/combinations` +
          query({ variable, modifier, symptom, city: mine ? "" : city, lag_hours: lagHours, days })
      ),

    /**
     * Recent reports made in a city, newest first, without personal fields.
     * A report belongs to the city nearest to its coordinates.
     * @param {string} city one of the collected cities
     * @param {{days?: number, limit?: number}} [options] the last `days` days
     *   (the backend's default is 30), at most `limit` reports (default 100, max 500)
     */
    getCityReports: (city, { days, limit } = {}) =>
      request(`/api/reports${query({ city, days, limit })}`),
  };
})();
