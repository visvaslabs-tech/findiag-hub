/* Findiag hub: counts minutes a signed-in person is actively using the page.
   Sends one tiny request per minute, only while the tab is visible and the
   person moved, typed or scrolled in the last minute. Sends the page path
   only (no query string), never what's on the page or what they type.
   Add to signed-in pages:  <script src="/static/heartbeat.js" defer></script>
   If the page uses a CSRF header, set window.FINDIAG_HUB_CSRF = "<token>". */
(function () {
  var lastActive = Date.now(), first = true;
  ["mousemove", "keydown", "scroll", "touchstart", "click"].forEach(function (e) {
    window.addEventListener(e, function () { lastActive = Date.now(); }, { passive: true });
  });
  function beat() {
    if (document.visibilityState !== "visible") return;
    if (!first && Date.now() - lastActive > 60000) return;
    var headers = { "Content-Type": "application/json" };
    if (window.FINDIAG_HUB_CSRF) headers["X-CSRFToken"] = headers["X-CSRF"] = window.FINDIAG_HUB_CSRF;
    fetch("/hub/beat", { method: "POST", credentials: "same-origin", headers: headers,
      body: JSON.stringify({ page: location.pathname, first: first }) }).catch(function () {});
    first = false;
  }
  setTimeout(beat, 5000);
  setInterval(beat, 60000);
})();
