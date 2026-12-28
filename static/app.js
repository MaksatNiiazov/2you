(function () {
  "use strict";
  const root = document.documentElement;
  const toggle = document.getElementById("theme-toggle");
  const label = document.getElementById("theme-label");
  const sidebar = document.getElementById("app-sidebar");
  const menu = document.querySelector(".mobile-menu");
  const backdrop = document.querySelector(".nav-backdrop");
  const sidebarFocusable = () => sidebar ? Array.from(sidebar.querySelectorAll('a[href], button:not(:disabled), [tabindex]:not([tabindex="-1"])')).filter((element) => element.getClientRects().length) : [];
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
    const wasOpen = document.body.classList.contains("nav-open");
    document.body.classList.remove("nav-open");
    if (menu) {
      menu.setAttribute("aria-expanded", "false");
      menu.setAttribute("aria-label", "Открыть меню");
    }
    if (backdrop) backdrop.hidden = true;
    if (wasOpen && menu) menu.focus();
  }
  if (menu) menu.addEventListener("click", function () {
    const open = !document.body.classList.contains("nav-open");
    document.body.classList.toggle("nav-open", open);
    menu.setAttribute("aria-expanded", open ? "true" : "false");
    menu.setAttribute("aria-label", open ? "Закрыть меню" : "Открыть меню");
    if (backdrop) backdrop.hidden = !open;
    if (open && sidebar) {
      const firstLink = sidebar.querySelector("a");
      if (firstLink) firstLink.focus();
    }
  });
  if (backdrop) backdrop.addEventListener("click", closeMenu);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && document.body.classList.contains("nav-open")) {
      closeMenu();
      return;
    }
    if (event.key !== "Tab" || !document.body.classList.contains("nav-open")) return;
    const focusable = sidebarFocusable();
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });
})();

// Build labels with text nodes so product data stays plain text in search results.
window.variantBadge = function (kind, value) {
  const badge = document.createElement('span');
  badge.className = 'variant-' + kind;
  badge.textContent = value || '—';
  return badge;
};

window.variantSummary = function (item) {
  const group = document.createElement('span');
  group.className = 'variant-summary';
  if (item.color) group.append(variantBadge('color', item.color));
  const pattern = item.pattern || item.print;
  if (pattern) group.append((item.color ? ' · ' : '') + pattern);
  if (item.size) group.append(' ', variantBadge('size', item.size));
  if (!group.childNodes.length) group.textContent = 'Без дополнительных характеристик';
  return group;
};
