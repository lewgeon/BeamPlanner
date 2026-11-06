/* Apply the saved layout before the first stylesheet is painted. */
(() => {
  let layout = "top";
  try {
    if (localStorage.getItem("beamplanner.navLayout") === "side") layout = "side";
  } catch {
    // Storage can be disabled by the browser.
  }
  document.documentElement.dataset.navLayout = layout;
})();
