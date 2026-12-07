/**
 * auth.js — the sign-in page (login.html): sign in, create an account with an
 * emailed code, reset a forgotten password.
 *
 * Views, one visible at a time:
 *   signin, register  -- the two tabs
 *   verify            -- enter the code emailed after "Create account"
 *   forgot, reset     -- ask for a reset code, then choose a new password
 *   signedin          -- shown when the visitor is already signed in
 *
 * The password typed on "Create account" is kept only in this page's memory
 * and sent again together with the code: the server creates the account from
 * the password that arrives *with* the code (see backend/app/routes/auth.py).
 * It is never written to storage.
 *
 * The page's own text is translated by `I18n.apply()` before this script
 * runs (login.html); what this script writes goes through `I18n.t`.
 */
(() => {
  const t = I18n.t;
  const key = I18n.key;        // a text kept in a table here, translated where it is shown
  const params = new URLSearchParams(window.location.search);
  const next = Session.safeNext(params.get("next"));

  const $ = (id) => document.getElementById(id);
  const titleEl = $("authTitle");
  const subtitleEl = $("authSubtitle");
  const tabsEl = $("authTabs");
  const messageEl = $("authMessage");

  const VIEWS = {
    signin: {
      el: $("viewSignin"), tab: $("tabSignin"),
      title: key("Sign in"),
      subtitle: key("Welcome back. Sign in to report symptoms and keep your allergy profile."),
      focus: "signinEmail",
    },
    register: {
      el: $("viewRegister"), tab: $("tabRegister"),
      title: key("Create your account"),
      subtitle: key("It takes a minute: your email, a password, and a code we send you."),
      focus: "registerEmail",
    },
    verify: {
      el: $("viewVerify"),
      title: key("Check your email"),
      subtitle: key("Enter the code to finish creating your account."),
      focus: "verifyCode",
    },
    forgot: {
      el: $("viewForgot"),
      title: key("Reset your password"),
      subtitle: key("Enter the email you signed up with and we will send you a code."),
      focus: "forgotEmail",
    },
    reset: {
      el: $("viewReset"),
      title: key("Choose a new password"),
      subtitle: key("Enter the code from the email and your new password."),
      focus: "resetCode",
    },
    signedin: {
      el: $("viewSignedIn"),
      title: key("You are signed in"),
      subtitle: key("Carry on where you were, or sign out on this device."),
      focus: "continueLink",
    },
  };

  const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
  const PASSWORD_MIN = 8;
  const PASSWORD_MAX = 128;

  /** What the current multi-step flow needs to remember (memory only). */
  const pending = { email: "", password: "" };
  const resendTimers = {};
  let currentView = "signin";

  // ── Messages ─────────────────────────────────────────────────────────────
  function say(text, kind = "error") {
    messageEl.textContent = text;
    messageEl.className = `form-msg ${kind}`;
  }

  function clearMessage() {
    messageEl.textContent = "";
    messageEl.className = "form-msg hidden";
  }

  /**
   * A server without an email service (MAIL_BACKEND=console, the default for
   * a local copy) writes codes to its log and answers `delivery: "log"`. Say
   * so, instead of promising an email that will never arrive.
   */
  function noteCodeDelivery(response) {
    if (response && response.delivery === "log") {
      say(t("This copy of AllergyMap has no email service set up, so codes are not emailed: " +
            "they are written to the server log (with Docker: docker compose logs backend)."), "info");
    }
  }

  function fieldError(input, text) {
    const group = input.closest(".form-group");
    let note = group.querySelector(".field-error");
    if (!note) {
      note = document.createElement("p");
      note.className = "field-error";
      note.id = `${input.id}Error`;
      group.appendChild(note);
    }
    note.textContent = text;
    input.setAttribute("aria-invalid", "true");
    const described = (input.getAttribute("aria-describedby") || "").split(" ").filter(Boolean);
    if (!described.includes(note.id)) {
      input.setAttribute("aria-describedby", [...described, note.id].join(" "));
    }
  }

  function clearFieldErrors(form) {
    form.querySelectorAll(".field-error").forEach((note) => note.remove());
    form.querySelectorAll("[aria-invalid]").forEach((input) => {
      input.removeAttribute("aria-invalid");
      const described = (input.getAttribute("aria-describedby") || "")
        .split(" ").filter((id) => id && id !== `${input.id}Error`);
      if (described.length) input.setAttribute("aria-describedby", described.join(" "));
      else input.removeAttribute("aria-describedby");
    });
  }

  /** Check the fields named in `checks`; mark the first problems and focus the first. */
  function validate(form, checks) {
    clearFieldErrors(form);
    let first = null;
    checks.forEach(([input, problem]) => {
      if (problem) {
        fieldError(input, problem);
        first = first || input;
      }
    });
    if (first) first.focus();
    return !first;
  }

  const emailProblem = (value) =>
    !value ? t("Enter your email address.") :
      !EMAIL_PATTERN.test(value) ? t("Enter a valid email address, like name@example.com.") : "";

  const passwordProblem = (value) =>
    !value ? t("Enter a password.") :
      value.length < PASSWORD_MIN ? t("Use at least {n} characters.", { n: PASSWORD_MIN }) :
        value.length > PASSWORD_MAX ? t("Use at most {n} characters.", { n: PASSWORD_MAX }) : "";

  const codeOf = (value) => value.replace(/[\s-]/g, "");
  const codeProblem = (value) =>
    /^\d{6}$/.test(codeOf(value)) ? "" : t("Enter the 6-digit code from the email.");

  // ── Views ────────────────────────────────────────────────────────────────
  function show(name, { keepMessage = false, focus = true } = {}) {
    const view = VIEWS[name];
    if (!view) return;
    currentView = name;
    Object.values(VIEWS).forEach((v) => { v.el.hidden = v !== view; });

    const isTab = Boolean(view.tab);
    tabsEl.hidden = !isTab;
    [VIEWS.signin, VIEWS.register].forEach((v) => {
      const selected = v === view;
      v.tab.setAttribute("aria-selected", String(selected));
      v.tab.tabIndex = selected ? 0 : -1;
    });

    titleEl.textContent = t(view.title);
    subtitleEl.textContent = t(view.subtitle);
    document.title = `AllergyMap — ${t(view.title)}`;
    if (!keepMessage) clearMessage();
    if (focus) $(view.focus)?.focus();

    const hash = name === "signin" ? "" : `#${name}`;
    if (["signin", "register", "forgot"].includes(name) && window.location.hash !== hash) {
      history.replaceState(null, "", window.location.pathname + window.location.search + hash);
    }
  }

  document.querySelectorAll("[data-go]").forEach((link) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      const target = link.dataset.go;
      if (target === "register" && pending.email) $("registerEmail").value = pending.email;
      if (target === "forgot") $("forgotEmail").value = $("signinEmail").value.trim() || pending.email;
      show(target);
    });
  });

  // Tabs: click and arrow keys (WAI-ARIA tabs pattern).
  [VIEWS.signin.tab, VIEWS.register.tab].forEach((tab) => {
    tab.addEventListener("click", () => show(tab.dataset.view));
    tab.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      const other = tab === VIEWS.signin.tab ? VIEWS.register.tab : VIEWS.signin.tab;
      other.focus();
      show(other.dataset.view, { focus: false });
    });
  });

  // Show / hide password.
  document.querySelectorAll(".password-toggle").forEach((button) => {
    button.addEventListener("click", () => {
      const input = $(button.getAttribute("aria-controls"));
      const reveal = input.type === "password";
      input.type = reveal ? "text" : "password";
      button.textContent = reveal ? t("Hide") : t("Show");
      button.setAttribute("aria-pressed", String(reveal));
      button.setAttribute("aria-label", reveal ? t("Hide password") : t("Show password"));
    });
  });

  // ── Busy state and resend countdown ──────────────────────────────────────
  async function busy(form, work) {
    const buttons = form.querySelectorAll("button");
    buttons.forEach((b) => { b.disabled = true; });
    form.setAttribute("aria-busy", "true");
    try {
      return await work();
    } finally {
      form.removeAttribute("aria-busy");
      buttons.forEach((b) => { b.disabled = false; });
      Object.keys(resendTimers).forEach((id) => refreshResend(id));
    }
  }

  function startResendCountdown(buttonId, seconds) {
    const until = Date.now() + seconds * 1000;
    clearInterval(resendTimers[buttonId]?.interval);
    resendTimers[buttonId] = { until };
    refreshResend(buttonId);
    resendTimers[buttonId].interval = setInterval(() => refreshResend(buttonId), 1000);
  }

  function refreshResend(buttonId) {
    const button = $(buttonId);
    const timer = resendTimers[buttonId];
    if (!button || !timer) return;
    const left = Math.ceil((timer.until - Date.now()) / 1000);
    if (left > 0) {
      button.disabled = true;
      button.textContent = t("Resend code in {seconds} s", { seconds: left });
    } else {
      clearInterval(timer.interval);
      delete resendTimers[buttonId];
      button.disabled = false;
      button.textContent = t("Resend code");
    }
  }

  function describeError(err) {
    if (err.status === 429) {
      return err.message || t("Too many attempts. Please wait a little and try again.");
    }
    return err.message;
  }

  function finishSignIn(message) {
    say(message, "success");
    setTimeout(() => { window.location.href = next; }, 700);
  }

  // ── Sign in ──────────────────────────────────────────────────────────────
  VIEWS.signin.el.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const emailInput = $("signinEmail");
    const passwordInput = $("signinPassword");
    const email = emailInput.value.trim();
    const password = passwordInput.value;
    if (!validate(form, [
      [emailInput, emailProblem(email)],
      [passwordInput, password ? "" : t("Enter your password.")],
    ])) return;

    clearMessage();
    await busy(form, async () => {
      try {
        await API.login(email, password);
        await Session.current({ refresh: true });
        finishSignIn(t("Signed in. Taking you back…"));
      } catch (err) {
        say(describeError(err));
        if (err.status === 401) {
          passwordInput.value = "";
          passwordInput.focus();
        }
      }
    });
  });

  // ── Create account ───────────────────────────────────────────────────────
  async function requestSignUpCode() {
    const response = await API.register(pending.email, pending.password);
    startResendCountdown("verifyResend", response.resend_after_seconds || 60);
    return response;
  }

  VIEWS.register.el.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const emailInput = $("registerEmail");
    const passwordInput = $("registerPassword");
    const repeatInput = $("registerPassword2");
    const email = emailInput.value.trim();
    const password = passwordInput.value;
    const repeat = repeatInput.value;
    if (!validate(form, [
      [emailInput, emailProblem(email)],
      [passwordInput, passwordProblem(password)],
      [repeatInput, !passwordProblem(password) && repeat !== password
        ? t("The two passwords do not match.") : ""],
    ])) return;

    clearMessage();
    await busy(form, async () => {
      pending.email = email;
      pending.password = password;
      try {
        const response = await requestSignUpCode();
        $("verifyEmailShown").textContent = email;
        $("verifyCode").value = "";
        show("verify");
        noteCodeDelivery(response);
      } catch (err) {
        say(describeError(err));
      }
    });
  });

  $("verifyResend").addEventListener("click", async () => {
    const form = VIEWS.verify.el;
    await busy(form, async () => {
      try {
        const response = await requestSignUpCode();
        say(t("If the address can be used, a new code is on its way. Only the newest code works."), "success");
        noteCodeDelivery(response);
      } catch (err) {
        say(describeError(err));
      }
    });
  });

  VIEWS.verify.el.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const codeInput = $("verifyCode");
    if (!pending.password) {
      // The page was reloaded between the two steps: start again.
      show("register");
      say(t("Please enter your details again, then use the code from your email."));
      return;
    }
    if (!validate(form, [[codeInput, codeProblem(codeInput.value)]])) return;

    clearMessage();
    await busy(form, async () => {
      try {
        await API.verifyEmail(pending.email, codeOf(codeInput.value), pending.password);
        pending.password = "";
        await Session.current({ refresh: true });
        finishSignIn(t("Your account is ready and you are signed in."));
      } catch (err) {
        say(describeError(err));
        if (err.status === 409) {
          $("signinEmail").value = pending.email;
          show("signin", { keepMessage: true });
        } else {
          codeInput.select();
        }
      }
    });
  });

  // ── Forgot / reset password ──────────────────────────────────────────────
  async function requestResetCode() {
    const response = await API.forgotPassword(pending.email);
    startResendCountdown("resetResend", response.resend_after_seconds || 60);
    return response;
  }

  VIEWS.forgot.el.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const emailInput = $("forgotEmail");
    const email = emailInput.value.trim();
    if (!validate(form, [[emailInput, emailProblem(email)]])) return;

    clearMessage();
    await busy(form, async () => {
      pending.email = email;
      try {
        const response = await requestResetCode();
        $("resetEmailShown").textContent = email;
        ["resetCode", "resetPassword", "resetPassword2"].forEach((id) => { $(id).value = ""; });
        show("reset");
        noteCodeDelivery(response);
      } catch (err) {
        say(describeError(err));
      }
    });
  });

  $("resetResend").addEventListener("click", async () => {
    await busy(VIEWS.reset.el, async () => {
      try {
        const response = await requestResetCode();
        say(t("If the address has an account, a new code is on its way. Only the newest code works."), "success");
        noteCodeDelivery(response);
      } catch (err) {
        say(describeError(err));
      }
    });
  });

  VIEWS.reset.el.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const codeInput = $("resetCode");
    const passwordInput = $("resetPassword");
    const repeatInput = $("resetPassword2");
    const password = passwordInput.value;
    if (!validate(form, [
      [codeInput, codeProblem(codeInput.value)],
      [passwordInput, passwordProblem(password)],
      [repeatInput, !passwordProblem(password) && repeatInput.value !== password
        ? t("The two passwords do not match.") : ""],
    ])) return;

    clearMessage();
    await busy(form, async () => {
      try {
        await API.resetPassword(pending.email, codeOf(codeInput.value), password);
        await Session.current({ refresh: true });
        finishSignIn(t("Password changed. You are signed in."));
      } catch (err) {
        say(describeError(err));
      }
    });
  });

  // ── Signed-in view ───────────────────────────────────────────────────────
  $("signOutBtn").addEventListener("click", async () => {
    await Session.signOut();
    window.location.href = "login.html";
  });

  async function init() {
    $("continueLink").href = next;
    const initial = window.location.hash.replace("#", "");
    show(["register", "forgot"].includes(initial) ? initial : "signin", { focus: false });

    const user = await Session.current();
    if (user) {
      $("signedInEmail").textContent = user.email;
      show("signedin", { focus: false });
    } else if (params.get("next")) {
      say(t("Please sign in or create an account to continue."), "info");
    }
  }

  init();
})();
