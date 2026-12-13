"use strict";
/* Runs in <head>, before the page paints, so a saved or system theme never
   flashes the wrong colours. The toggle itself lives in ui.js. */
(function () {
  var root = document.documentElement, saved = null;
  try { saved = localStorage.getItem("stegatrack.theme"); } catch (e) { /* private mode */ }
  var dark = saved ? saved === "dark" : !(window.matchMedia && matchMedia("(prefers-color-scheme: light)").matches);
  root.setAttribute("data-theme", dark ? "dark" : "light");
  root.classList.add("js");
})();
