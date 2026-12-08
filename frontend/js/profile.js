/**
 * profile.js — the "My allergy data" section of myHealth (myhealth.html):
 * allergy profile, account settings, erasure. It loads the first time the
 * section is opened (js/myhealth.js).
 *
 * Everything here belongs to the signed-in account. A visitor who is not
 * signed in sees a prompt to sign in instead of the forms.
 *
 * The allergen list is fetched from `GET /api/profiles/allergens` rather than
 * written into the HTML: the backend already has to know the list (it validates
 * against it and the correlation engine scores against it), and a second copy
 * here would be a copy that eventually disagrees.
 */
(() => {
  const t = I18n.t;      // the section's texts in the page's language (js/i18n.js)
  const GROUP_LABELS = { pollen: t("Pollen"), particles: t("Dust and particles") };
  const PASSWORD_MIN = 8;

  const $ = (id) => document.getElementById(id);
  const loadingEl = $("profileLoading");
  const errorEl = $("profileError");
  const formEl = $("profileForm");
  const groupsEl = $("allergenGroups");
  const cityEl = $("profileCity");
  const updatedEl = $("profileUpdated");
  const profileMsg = $("profileMsg");
  const passwordMsg = $("passwordMsg");
  const eraseMsg = $("eraseMsg");

  /** The catalogue's words for the levels (SEVERITY_LEVELS in the backend), in the page's language. */
  const SEVERITY_NAMES = {
    "not affected": I18n.tc("severity", "not affected"),
    mild: I18n.tc("severity", "mild"),
    moderate: I18n.tc("severity", "moderate"),
    severe: I18n.tc("severity", "severe"),
  };

  /** Level -> its name; replaced by the catalogue's own list when it arrives. */
  let severityLevels = {
    0: SEVERITY_NAMES["not affected"], 1: SEVERITY_NAMES.mild,
    2: SEVERITY_NAMES.moderate, 3: SEVERITY_NAMES.severe,
  };

  function translateLevels(levels) {
    const translated = {};
    Object.keys(levels).forEach((level) => {
      translated[level] = SEVERITY_NAMES[levels[level]] || levels[level];
    });
    return translated;
  }

  /** Show a message in one of the message boxes. */
  function say(el, text, kind) {
    el.textContent = text;
    el.className = `form-msg ${kind}`;
  }

  function clear(el) {
    el.className = "form-msg hidden";
  }

  /** Escape text that goes into innerHTML. */
  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  /** A signed-out answer from the server: show the sign-in prompt. */
  function handleSignedOut(err) {
    if (err && err.status === 401) {
      showSignedOut();
      return true;
    }
    return false;
  }

  function showSignedOut() {
    $("pageLoading").hidden = true;
    $("signedInContent").hidden = true;
    $("signedOutCard").hidden = false;
  }

  // ── Allergy profile ──────────────────────────────────────────────────────
  /** One allergen row: label, typical season, and the severity chips. */
  function allergenRow(allergen, severity) {
    const options = Object.keys(severityLevels)
      .map(Number)
      .sort((a, b) => a - b)
      .map((level) => {
        const checked = level === severity ? " checked" : "";
        return (
          `<label class="severity-option">` +
          `<input type="radio" name="${escapeHtml(allergen.key)}" value="${level}"${checked} />` +
          `<span data-level="${level}">${escapeHtml(severityLevels[level])}</span>` +
          `</label>`
        );
      })
      .join("");

    return (
      `<div class="allergen-row">` +
      `<span class="allergen-meta">` +
      `<span class="allergen-label">${escapeHtml(t(allergen.label))}</span>` +
      `<span class="allergen-season">${escapeHtml(t(allergen.season))} · ${escapeHtml(t(allergen.unit))}</span>` +
      `</span>` +
      `<span class="severity-group" role="radiogroup" aria-label="${escapeHtml(t("{allergen} severity", { allergen: t(allergen.label) }))}">${options}</span>` +
      `</div>`
    );
  }

  /** Fill the city list from the catalogue and select the saved city. */
  function renderCities(cities, saved) {
    (cities || []).forEach((city) => {
      const option = document.createElement("option");
      option.value = city;
      option.textContent = t(city);
      cityEl.append(option);
    });
    cityEl.value = saved || "";
  }

  /** Render every allergen, grouped, with the saved severities pre-selected. */
  function render(allergens, saved) {
    const groups = {};
    allergens.forEach((a) => {
      (groups[a.group] = groups[a.group] || []).push(a);
    });

    groupsEl.innerHTML = Object.keys(groups)
      .map((group) => {
        const rows = groups[group]
          .map((a) => allergenRow(a, saved[a.key] || 0))
          .join("");
        const title = escapeHtml(GROUP_LABELS[group] || group);
        return `<div class="allergen-group"><h3>${title}</h3>${rows}</div>`;
      })
      .join("");

    loadingEl.classList.add("hidden");
    formEl.classList.remove("hidden");
  }

  /** Read the form back into an allergen -> severity map. */
  function collect() {
    const allergens = {};
    groupsEl.querySelectorAll(".severity-group").forEach((group) => {
      const checked = group.querySelector("input:checked");
      if (!checked) return;
      allergens[checked.name] = parseInt(checked.value, 10);
    });
    return allergens;
  }

  function formatDate(iso, withTime = true) {
    const when = new Date(iso);
    if (isNaN(when)) return "";
    return withTime
      ? when.toLocaleString(I18n.locale, { dateStyle: "medium", timeStyle: "short", hourCycle: "h23" })
      : when.toLocaleDateString(I18n.locale, { dateStyle: "long" });
  }

  /** Human-readable "last saved" line. */
  function showUpdated(iso) {
    updatedEl.textContent = iso ? t("Last saved {when}", { when: formatDate(iso) }) : "";
  }

  async function loadProfile() {
    let catalogue;
    try {
      catalogue = await API.getAllergens();
    } catch (err) {
      loadingEl.classList.add("hidden");
      errorEl.textContent = t("Could not load the allergen list: {error} " +
        "Check that the backend is running, then reload the page.", { error: err.message });
      errorEl.classList.remove("hidden");
      return;
    }

    if (catalogue.severity_levels) severityLevels = translateLevels(catalogue.severity_levels);

    // No saved profile (`profile: null`) is the normal first-visit state.
    let saved = {};
    let savedCity = "";
    try {
      const existing = await API.getProfile();
      if (existing.profile) {
        saved = existing.profile.allergens || {};
        savedCity = existing.profile.city || "";
        showUpdated(existing.profile.updated_at);
      }
    } catch (err) {
      if (handleSignedOut(err)) return;
      say(profileMsg, t("Could not load your saved profile: {error}", { error: err.message }), "error");
    }

    renderCities(catalogue.cities, savedCity);
    render(catalogue.allergens, saved);
  }

  formEl.addEventListener("submit", async (e) => {
    e.preventDefault();
    clear(profileMsg);
    try {
      const result = await API.saveProfile(collect(), cityEl.value || null);
      showUpdated(result.profile.updated_at);
      say(profileMsg, t("Profile saved."), "success");
    } catch (err) {
      if (handleSignedOut(err)) return;
      say(profileMsg, t("Could not save: {error}", { error: err.message }), "error");
    }
  });

  // ── Account: password and sign-out ───────────────────────────────────────
  $("passwordForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    clear(passwordMsg);
    const current = $("currentPassword").value;
    const fresh = $("newPassword").value;
    const repeat = $("newPassword2").value;

    let problem = "";
    if (!current) problem = t("Enter your current password.");
    else if (fresh.length < PASSWORD_MIN) problem = t("The new password needs at least {min} characters.", { min: PASSWORD_MIN });
    else if (fresh !== repeat) problem = t("The two new passwords do not match.");
    if (problem) {
      say(passwordMsg, problem, "error");
      return;
    }

    const button = form.querySelector("[type=submit]");
    button.disabled = true;
    try {
      const result = await API.changePassword(current, fresh);
      form.reset();
      $("passwordFormUser").value = $("accountEmail").textContent;
      const others = result.signed_out_elsewhere;
      say(passwordMsg,
        others ? t("Password changed. {n} other device(s) were signed out.", { n: others }) : t("Password changed."),
        "success");
    } catch (err) {
      if (handleSignedOut(err)) return;
      say(passwordMsg, err.message, "error");
    } finally {
      button.disabled = false;
    }
  });

  $("signOutBtn").addEventListener("click", async () => {
    await Session.signOut();
    window.location.href = "index.html";
  });

  // ── Erasure ──────────────────────────────────────────────────────────────
  /**
   * Turn a button into its own confirmation step.
   *
   * A second click within ten seconds runs the action. No `confirm()` dialog:
   * a native modal blocks the page and reads as a browser warning rather than
   * as part of the app.
   */
  function armButton(button, confirmLabel, action, canArm = () => true) {
    const original = button.textContent;
    let armed = false;
    let timer = null;

    button.addEventListener("click", async (event) => {
      event.preventDefault();
      if (!armed) {
        if (!canArm()) return;
        armed = true;
        button.textContent = confirmLabel;
        timer = setTimeout(() => {
          armed = false;
          button.textContent = original;
        }, 10000);
        return;
      }
      clearTimeout(timer);
      armed = false;
      button.textContent = original;
      button.disabled = true;
      try {
        await action();
      } finally {
        button.disabled = false;
      }
    });
  }

  armButton(
    $("deleteProfileBtn"),
    t("Click again to delete the profile"),
    async () => {
      clear(eraseMsg);
      try {
        await API.deleteProfile();
        groupsEl.querySelectorAll("input[value='0']").forEach((input) => {
          input.checked = true;
        });
        showUpdated(null);
        say(eraseMsg, t("Allergy profile deleted. Your account and reports are untouched."), "success");
      } catch (err) {
        if (handleSignedOut(err)) return;
        say(eraseMsg, t("Could not delete: {error}", { error: err.message }), "error");
      }
    }
  );

  $("eraseForm").addEventListener("submit", (e) => e.preventDefault());

  armButton(
    $("eraseAllBtn"),
    t("Click again to delete your account"),
    async () => {
      clear(eraseMsg);
      const password = $("erasePassword").value;
      const deleteReports = $("eraseReports").checked;
      try {
        const result = await API.eraseMe(password, deleteReports);
        const counts = result.deleted;
        say(eraseMsg, deleteReports
          ? t("Your account was deleted. {n} report(s) were deleted.", { n: counts.reports_deleted })
          : t("Your account was deleted. {n} report(s) were kept without any link to you.",
            { n: counts.reports_anonymized }), "success");
        $("eraseAllBtn").disabled = true;
        setTimeout(() => { window.location.href = "index.html"; }, 3000);
      } catch (err) {
        if (handleSignedOut(err)) return;
        say(eraseMsg, t("Could not delete the account: {error}", { error: err.message }), "error");
      }
    },
    () => {
      if ($("erasePassword").value) return true;
      say(eraseMsg, t("Enter your password to delete your account."), "error");
      $("erasePassword").focus();
      return false;
    }
  );

  // ── Start ────────────────────────────────────────────────────────────────
  async function init() {
    const here = "myhealth.html#profile";
    $("signInLink").href = Session.signInUrl(here);
    $("registerLink").href = Session.signInUrl(here, "register");

    const user = await Session.current();
    if (!user) {
      showSignedOut();
      return;
    }

    $("pageLoading").hidden = true;
    $("signedInContent").hidden = false;
    $("accountEmail").textContent = user.email;
    $("passwordFormUser").value = user.email;
    if (user.created_at) {
      $("accountSince").textContent = t("Member since {date}.", { date: formatDate(user.created_at, false) });
    }
    loadProfile();
  }

  MyHealth.onFirstShow("profile", init);
})();
