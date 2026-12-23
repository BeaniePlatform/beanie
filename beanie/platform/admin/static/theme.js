// Applies the saved theme before the page is painted, so it does not flash,
// and keeps the theme toggle button's accessible label in sync.
(function () {
  try {
    var saved = localStorage.getItem("beanie-admin-theme");
    if (saved === "light" || saved === "dark") {
      document.documentElement.setAttribute("data-theme", saved);
    }
  } catch (error) {
    // storage may be blocked; the system theme is used then
  }

  function currentTheme() {
    var explicit = document.documentElement.getAttribute("data-theme");
    if (explicit === "light" || explicit === "dark") {
      return explicit;
    }
    if (
      window.matchMedia &&
      window.matchMedia("(prefers-color-scheme: dark)").matches
    ) {
      return "dark";
    }
    return "light";
  }

  function syncThemeToggle() {
    var btn = document.getElementById("theme-toggle");
    if (!btn) {
      return;
    }
    var label =
      currentTheme() === "dark"
        ? "Switch to light mode"
        : "Switch to dark mode";
    btn.setAttribute("aria-label", label);
    btn.setAttribute("title", label);
  }

  window.beanieSyncThemeToggle = syncThemeToggle;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", syncThemeToggle);
  } else {
    syncThemeToggle();
  }

  if (window.matchMedia) {
    var mq = window.matchMedia("(prefers-color-scheme: dark)");
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", syncThemeToggle);
    }
  }
})();
