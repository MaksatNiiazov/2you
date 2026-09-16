(function () {
  "use strict";
  const root = document.documentElement;
  const toggle = document.getElementById("theme-toggle");
  const label = document.getElementById("theme-label");
  const sidebar = document.getElementById("app-sidebar");
  const menu = document.querySelector(".mobile-menu");
  const backdrop = document.querySelector(".nav-backdrop");
  function setTheme(value) {
    root.setAttribute("data-theme", value);
    if (toggle) toggle.setAttribute("aria-pressed", value === "dark" ? "true" : "false");
    if (label) label.textContent = value === "dark" ? "Тема: Темная" : "Тема: Светлая";
  }
  let saved = "light";
  try { saved = localStorage.getItem("theme") === "dark" ? "dark" : "light"; } catch (_) {}
  setTheme(saved);
  if (toggle) toggle.addEventListener("click", function () {
    const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    try { localStorage.setItem("theme", next); } catch (_) {}
    setTheme(next);
  });
  function closeMenu() {
    document.body.classList.remove("nav-open");
    if (menu) menu.setAttribute("aria-expanded", "false");
    if (backdrop) backdrop.hidden = true;
  }
  if (menu) menu.addEventListener("click", function () {
    const open = !document.body.classList.contains("nav-open");
    document.body.classList.toggle("nav-open", open);
    menu.setAttribute("aria-expanded", open ? "true" : "false");
    if (backdrop) backdrop.hidden = !open;
    if (open && sidebar) {
      const firstLink = sidebar.querySelector("a");
      if (firstLink) firstLink.focus();
    }
  });
  if (backdrop) backdrop.addEventListener("click", closeMenu);
  document.addEventListener("keydown", function (event) { if (event.key === "Escape") closeMenu(); });
})();
