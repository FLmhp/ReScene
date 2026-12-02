/* Runs before the stylesheet so a saved choice never flashes the wrong theme.
   It also arms the hero entrance and the moments' no-script fallback before first paint. */
(function () {
  var key = "rescene-theme";
  var saved = null;
  try {
    var value = localStorage.getItem(key);
    if (value === "light" || value === "dark") saved = value;
  } catch {}
  var theme = saved || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  var root = document.documentElement;
  root.dataset.siteTheme = theme;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  root.classList.add("js");
  root.classList.add("m-enter");
  root.classList.add("mo-js");
  setTimeout(function () {
    root.classList.add("m-enter-done");
  }, 700);
  setTimeout(function () {
    root.classList.add("mo-safe");
  }, 2500);
})();
