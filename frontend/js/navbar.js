/**
 * navbar.js — shared mobile nav toggle + account area.
 * Included on every page, alongside the identical <nav class="navbar"> markup
 * block (see frontend/README.md) and the single .navbar style block in
 * css/style.css. Uses session.js when the page loads it.
 */
document.addEventListener("DOMContentLoaded", () => {
  const toggle = document.querySelector(".navbar-toggle");
  const links = document.querySelector(".navbar-links");
  if (!toggle || !links) return;

  toggle.addEventListener("click", () => {
    const isOpen = links.classList.toggle("open");
    toggle.setAttribute("aria-expanded", String(isOpen));
  });

  // Collapse the menu after following a link (mobile UX).
  links.querySelectorAll("a").forEach((a) => {
    a.addEventListener("click", () => {
      links.classList.remove("open");
      toggle.setAttribute("aria-expanded", "false");
    });
  });
});

// Account area: "Sign in" for visitors; the account's email and a
// "Sign out" button once the server confirms a session.
document.addEventListener("DOMContentLoaded", async () => {
  const account = document.getElementById("navAccount");
  if (!account || typeof Session === "undefined") return;

  const onLoginPage = /login\.html$/.test(window.location.pathname);
  if (!onLoginPage) account.href = Session.signInUrl();

  const user = await Session.current();
  if (!user) return;

  account.textContent = user.email;
  account.title = `Signed in as ${user.email}`;
  account.href = "profile.html#account";
  account.classList.add("nav-account");

  const signOut = document.createElement("button");
  signOut.type = "button";
  signOut.className = "nav-signout";
  signOut.textContent = "Sign out";
  signOut.addEventListener("click", async () => {
    signOut.disabled = true;
    await Session.signOut();
    window.location.href = "index.html";
  });
  account.insertAdjacentElement("afterend", signOut);
});
