/**
 * moved.js — sends an old address on to the page that replaced it.
 *
 * Health status, Dashboard and My profile became sections of myHealth
 * (myhealth.html). Their old files remain as one-line pages that load this
 * script, so that a bookmark or a link from before still arrives:
 *
 *     <html lang="en" data-moved-to="myhealth.html" data-section="today">
 *
 * The query string is kept (health.html?city=Patras), and so is a #fragment
 * (dashboard.html#forecast); without a fragment the page's section is opened.
 */
(() => {
  const { movedTo, section } = document.documentElement.dataset;
  if (!movedTo) return;
  const fragment = window.location.hash || (section ? `#${section}` : "");
  window.location.replace(movedTo + window.location.search + fragment);
})();
