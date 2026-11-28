// Ferry: the table picker of a capture, and keeping the scroll when a plan saves and reloads.
(() => {
  "use strict";
  const key = `ferry-scroll:${location.pathname}${location.search}`;
  try {
    const saved = sessionStorage.getItem(key);
    if (saved) {
      sessionStorage.removeItem(key);
      addEventListener("DOMContentLoaded", () => scrollTo(0, Number(saved)));
    }
  } catch { /* storage may be blocked */ }
  document.addEventListener("htmx:beforeRequest", (e) => {
    if (!e.target.closest("[data-keep-scroll]")) return;
    try { sessionStorage.setItem(key, String(scrollY)); } catch { /* ignore */ }
  });

  const picker = document.querySelector("[data-picker]");
  if (!picker) return;
  const boxes = [...picker.querySelectorAll('input[name="table"]')];
  const all = picker.querySelector("[data-picker-all]");
  const count = picker.querySelector("[data-picker-count]");
  const shown = () => boxes.filter((b) => !b.closest("li").hidden);
  const refresh = () => {
    const visible = shown();
    const on = visible.filter((b) => b.checked).length;
    count.textContent = `${boxes.filter((b) => b.checked).length} selected`;
    all.checked = visible.length > 0 && on === visible.length;
    all.indeterminate = on > 0 && on < visible.length;
  };
  all.addEventListener("change", () => {
    shown().forEach((b) => (b.checked = all.checked));
    refresh();
  });
  boxes.forEach((b) => b.addEventListener("change", refresh));
  picker.querySelector("[data-picker-filter]").addEventListener("input", (e) => {
    const q = e.target.value.trim().toLowerCase();
    boxes.forEach((b) => (b.closest("li").hidden = q !== "" && !b.value.toLowerCase().includes(q)));
    refresh();
  });
})();
