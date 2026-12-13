// The remembered theme, applied before the page is painted (src/theme.ts keeps it afterwards).
// A file of its own, not a script in index.html: the site's Content-Security-Policy runs no
// inline scripts. Without it a visitor who chose light on a phone set to dark (or the other way)
// would see the other theme flash on every load.
(function () {
  var colours = { light: "#b4cee5", dark: "#081120" };
  var theme = null;
  try {
    theme = localStorage.getItem("kingshot-web-theme");
  } catch (error) {
    // Private mode: the system decides.
  }
  if (theme !== "light" && theme !== "dark") return;
  document.documentElement.setAttribute("data-theme", theme);
  var metas = document.querySelectorAll('meta[name="theme-color"]');
  for (var i = 0; i < metas.length; i++) metas[i].setAttribute("content", colours[theme]);
})();
