(() => {
  "use strict";
  const results = document.getElementById("catalog-results");
  if (!results || !window.BeamLocalNav) return;
  const catalog = results.dataset.catalog;
  const workspace = document.body.dataset.workspace;
  if (!catalog || !workspace) return;
  const months = document.querySelectorAll(".cat-month");
  const initial = new URL(location.href);
  const initialNotice = document.querySelector(".content__inner > .flash");

  BeamLocalNav.bind({
    links: ".cat-month, #catalog-results a",
    forms: ".cat-search",
    region: "#catalog-results",
    accepts(url) {
      // The landing URL can omit the selected version and workspace. Keep the initially
      // displayed snapshot pinned when traversing history back to that URL.
      if (url.pathname === initial.pathname && url.search === initial.search) return true;
      const q = url.searchParams;
      return url.pathname === "/" && q.get("tab") === "catalog" &&
        q.get("workspace") === workspace && q.get("catalog") === catalog &&
        (q.get("target") || "") === results.dataset.target && (q.get("day") || "") === results.dataset.day;
    },
    async load(url, signal) {
      const endpoint = new URL("/api/catalog/results", location.origin);
      endpoint.search = url.search;
      endpoint.searchParams.set("workspace", workspace);
      endpoint.searchParams.set("catalog", catalog);
      const response = await fetch(endpoint, {signal, cache: "no-store"});
      if (!response.ok) throw Error("Catalogue unavailable");
      const doc = new DOMParser().parseFromString(await response.text(), "text/html");
      const next = doc.getElementById("catalog-results");
      if (!next || next.dataset.catalog !== catalog) throw Error("Unexpected catalogue");
      return () => {
        BeamLocalNav.replaceRegion(document.getElementById("catalog-results"), next);
        if (initialNotice) initialNotice.hidden = url.search !== initial.search;
        for (const link of months) {
          const target = new URL(next.dataset.monthLink, location.origin);
          target.searchParams.set("month", link.dataset.month);
          target.hash = "window-year";
          link.href = target;
          if (link.dataset.month === next.dataset.month) link.setAttribute("aria-current", "true");
          else link.removeAttribute("aria-current");
        }
      };
    },
  });
})();
