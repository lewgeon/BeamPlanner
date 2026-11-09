/* Shared by the workbench and administration, before either shell is painted. */
(() => {
  const key = "beamplanner.navLayout";
  const root = document.documentElement;
  function savedLayout() {
    try { return localStorage.getItem(key) === "side" ? "side" : "top"; }
    catch { return "top"; }
  }
  root.dataset.navLayout = savedLayout();
  document.addEventListener("DOMContentLoaded", () => {
    const toggle = document.getElementById("layout-toggle");
    if (!toggle) return;
    function show(layout) {
      const side = layout === "side";
      root.dataset.navLayout = side ? "side" : "top";
      toggle.setAttribute("aria-pressed", String(side));
      toggle.title = side ? "切换为顶部导航" : "切换为侧栏导航";
      toggle.setAttribute("aria-label", toggle.title);
    }
    show(root.dataset.navLayout);
    toggle.hidden = false;
    toggle.addEventListener("click", () => {
      show(root.dataset.navLayout === "side" ? "top" : "side");
      try { localStorage.setItem(key, root.dataset.navLayout); }
      catch { /* The current window can still use its chosen layout. */ }
    });
    window.addEventListener("storage", event => {
      if (event.key === key || event.key === null) show(savedLayout());
    });
    window.addEventListener("pageshow", event => {
      if (event.persisted) show(savedLayout());
    });
  });
})();
