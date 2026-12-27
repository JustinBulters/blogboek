"use strict";
/* Loaded in the head without defer: the theme must be set before the first paint, or a dark page flashes white. */
(() => {
  const root = document.documentElement, device = matchMedia("(prefers-color-scheme: dark)");
  const saved = () => { try { return localStorage.getItem("thema"); } catch { return null; } };
  const apply = () => {
    root.dataset.thema = ["licht", "donker"].includes(saved()) ? saved() : device.matches ? "donker" : "licht";
    for (const button of document.querySelectorAll("[data-thema-knop]")) {
      const name = root.dataset.thema === "donker" ? "Lichte weergave" : "Donkere weergave";
      button.setAttribute("aria-label", name);
      button.title = name;
      button.hidden = false;
    }
  };
  apply();
  device.addEventListener("change", apply);
  addEventListener("storage", apply);
  document.addEventListener("DOMContentLoaded", apply);
  document.addEventListener("click", event => {
    if (!event.target.closest("[data-thema-knop]")) return;
    const next = root.dataset.thema === "donker" ? "licht" : "donker";
    try { localStorage.setItem("thema", next); } catch { /* private mode: only this page */ }
    root.dataset.thema = next; apply();
  });
})();
