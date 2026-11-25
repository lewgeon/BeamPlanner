(() => {
  "use strict";
  let navigateBrowser;
  function rememberDisclosure(details, catalog, keyPart) {
    const {viewScope, workspace} = document.body.dataset;
    const key = ["beamplanner.catalog-disclosure", viewScope, workspace, catalog, keyPart].join(":");
    try {
      const saved = sessionStorage.getItem(key);
      if (saved !== null) details.open = saved === "open";
      if (location.hash === "#" + details.id) details.open = true;
      details.addEventListener("toggle", () => sessionStorage.setItem(key, details.open ? "open" : "closed"));
    } catch (error) {
      // The native disclosure still opens when storage is disabled.
    }
  }

  function rememberCatalogModes() {
    const browser = document.getElementById("catalog-browser");
    const modes = [...browser.querySelectorAll("[data-catalog-mode]")];
    if (!modes.length) return;
    const {workspace, viewScope} = document.body.dataset;
    const prefix = ["beamplanner.catalog-mode", viewScope, workspace, browser.dataset.catalog].join(":");
    const current = modes.find(link => link.hasAttribute("aria-current")).dataset.catalogMode;
    const path = browser.dataset.catalogReturn;
    const key = mode => prefix + ":" + mode;
    try {
      const valid = current === "target" || Boolean(document.getElementById("cat-date-results"));
      if (valid) sessionStorage.setItem(key(current), path);
      for (const link of modes) {
        const saved = sessionStorage.getItem(key(link.dataset.catalogMode));
        if (saved) link.href = saved;
      }
    } catch (error) {
      // Section links remain usable without session storage.
    }
  }

  function setupBrowserView(signal) {
    const details = document.querySelector(".cat-window-list");
    if (details) rememberDisclosure(details, details.closest("#catalog-browser").dataset.catalog,
      "windows:" + details.dataset.windowTarget);
    rememberCatalogModes();
    const chart = document.getElementById("catalog-chart");
    if (chart) {
      const series = JSON.parse(chart.dataset.series);
      const scheduled = new Set(JSON.parse(chart.dataset.scheduled));
      const first = Date.parse(chart.dataset.start + "T00:00:00Z");
      const dayMs = 86400000;
      const secondsPerDay = 86400;
      const width = chart.width / series.length;
      const pad = chart.dataset.monthUrl ? 0 : width * .13;
      const highlight = chart.parentElement.querySelector(".cat-chart-highlight");
      const live = document.getElementById("cat-chart-live");
      const tooltip = window.BeamTimeTooltip;
      const drawing = chart.getContext("2d");
      const isoDay = column => new Date(first + column * dayMs).toISOString().slice(0, 10);
      let column = 0;

      function clock(seconds) {
        const whole = Math.floor(seconds);
        const values = [Math.floor(whole / 3600), Math.floor(whole / 60) % 60];
        if (whole % 60) values.push(whole % 60);
        return values.map(value => String(value).padStart(2, "0")).join(":");
      }
      const interval = ([start, end]) => clock(start) + "–" + clock(end);
      const locate = event => {
        const box = chart.getBoundingClientRect();
        const x = (event.clientX - box.left) / box.width * chart.width;
        const day = Math.max(0, Math.min(series.length - 1, Math.floor(x / width)));
        return {day, x, seconds: (event.clientY - box.top) / box.height * secondsPerDay};
      };
      function show(day, [start, end], text) {
        const box = chart.getBoundingClientRect();
        const left = (day * width + pad) / chart.width;
        const top = start / secondsPerDay;
        highlight.style.left = left * 100 + "%";
        highlight.style.top = top * 100 + "%";
        highlight.style.width = (width - 2 * pad) / chart.width * 100 + "%";
        highlight.style.height = (end - start) / secondsPerDay * 100 + "%";
        highlight.hidden = false;
        const heading = isoDay(day) + " UTC" + (scheduled.has(day) ? " · 有已排观测" : "");
        tooltip.show(heading, text, box.left + (day + .5) * box.width / series.length,
          box.top + top * box.height);
      }
      function hide() {
        highlight.hidden = true;
        tooltip.hide();
      }
      function inspect(day) {
        const windows = series[day];
        const text = windows.map(interval).join(" · ");
        live.textContent = isoDay(day) + " UTC，" + (text || "当天没有可见窗口")
          + (scheduled.has(day) ? "，有已排观测" : "");
        if (windows.length) show(day, windows[0], text);
        else hide();
      }
      function openMonth(day) {
        const destination = new URL(chart.dataset.monthUrl, location.origin);
        destination.searchParams.set("chart_month", isoDay(day).slice(0, 7));
        destination.hash = "window-year";
        if (navigateBrowser) navigateBrowser(destination);
        else location.assign(destination);
      }

      drawing.fillStyle = getComputedStyle(chart).getPropertyValue("--chart-window");
      series.forEach((windows, day) => {
        for (const [start, end] of windows) {
          drawing.fillRect(day * width + pad, start / secondsPerDay * chart.height, width - 2 * pad,
            (end - start) / secondsPerDay * chart.height);
        }
      });
      function showHit(event) {
        const {day, x, seconds} = locate(event);
        const inBar = x >= day * width + pad && x < (day + 1) * width - pad;
        const window = inBar && series[day].find(([start, end]) => start <= seconds && seconds < end);
        if (window) show(day, window, interval(window));
        else hide();
      }
      chart.addEventListener("pointermove", showHit);
      chart.addEventListener("pointerleave", hide);
      chart.addEventListener("blur", hide);
      window.addEventListener("scroll", hide, {capture: true, passive: true, signal});
      window.addEventListener("resize", hide, {signal});
      chart.addEventListener("click", event => {
        if (chart.dataset.monthUrl) openMonth(locate(event).day);
        else showHit(event);
      });
      chart.addEventListener("keydown", event => {
        if (event.key === "Escape") hide();
        if (!["ArrowLeft", "ArrowRight", "Enter"].includes(event.key)) return;
        event.preventDefault();
        if (event.key === "Enter" && chart.dataset.monthUrl) {
          openMonth(column);
          return;
        }
        const step = {ArrowLeft: -1, ArrowRight: 1, Enter: 0}[event.key];
        column = Math.min(series.length - 1, Math.max(0, column + step));
        inspect(column);
      });
    }

    const dateResults = document.getElementById("cat-date-results");
    if (dateResults) {
      function arrangeDailyLabels() {
        for (const axis of dateResults.querySelectorAll(".cat-daily-axis")) {
          const labels = [...axis.querySelectorAll(".cat-daily-time")]
            .map(label => ({label, box: label.getBoundingClientRect()}))
            .sort((a, b) => a.box.left - b.box.left);
          const ends = [];
          for (const {label, box} of labels) {
            let lane = ends.findIndex(end => end + 4 <= box.left);
            if (lane === -1) lane = ends.length;
            ends[lane] = box.right;
            label.style.setProperty("--label-lane", lane);
          }
          axis.style.setProperty("--label-lanes", ends.length);
        }
      }
      const input = document.querySelector(".cat-date-picker input[name='day']");
      input.addEventListener("input", () => {
        dateResults.hidden = input.value.trim() !== dateResults.dataset.day;
        if (!dateResults.hidden) arrangeDailyLabels();
      });
      window.addEventListener("resize", () => {
        if (!dateResults.hidden) arrangeDailyLabels();
      }, {signal});
      arrangeDailyLabels();
    }

    const targetSearch = document.querySelector(".cat-target-search input");
    if (targetSearch) {
      const targets = document.querySelectorAll(".cat-target-link");
      const empty = document.querySelector(".cat-target-empty");
      targetSearch.addEventListener("input", () => {
        const query = targetSearch.value.trim().toLowerCase();
        for (const target of targets) target.hidden = !target.dataset.search.toLowerCase().includes(query);
        empty.hidden = [...targets].some(target => !target.hidden);
      });
    }
  }

  const records = document.querySelector(".cat-records");
  if (records) {
    for (const details of records.querySelectorAll("details")) {
      rememberDisclosure(details, records.dataset.catalog, details.id);
    }
  }
  const browser = document.getElementById("catalog-browser");
  if (browser && window.BeamLocalNav) {
    const catalogue = browser.dataset.catalog;
    const workspace = document.body.dataset.workspace;
    const initial = new URL(location.href);
    const notice = document.querySelector(".content__inner > .flash");
    let listeners = new AbortController();
    setupBrowserView(listeners.signal);
    if (document.querySelector(".planning-panel")) return;
    navigateBrowser = BeamLocalNav.bind({
      links: "#catalog-browser a",
      forms: "#catalog-browser form",
      region: "#catalog-browser",
      accepts(url) {
        const query = url.searchParams;
        if (query.get("view") === "proposals" && query.get("target") && query.get("day")) return false;
        return url.pathname === "/" && (url.search === initial.search ||
          (query.get("tab") === "catalog" && query.get("workspace") === workspace && query.get("catalog") === catalogue));
      },
      async load(url, signal) {
        const endpoint = new URL("/api/catalog/results", location.origin);
        endpoint.search = url.search;
        endpoint.searchParams.set("workspace", workspace);
        endpoint.searchParams.set("catalog", catalogue);
        endpoint.searchParams.set("region", "browser");
        const response = await fetch(endpoint, {signal, cache:"no-store"});
        if (!response.ok) throw Error("Catalogue unavailable");
        const next = new DOMParser().parseFromString(await response.text(),"text/html").getElementById("catalog-browser");
        if (!next || next.dataset.catalog !== catalogue) throw Error("Unexpected catalogue");
        return () => {
          listeners.abort();
          BeamTimeTooltip.hide();
          BeamLocalNav.replaceRegion(document.getElementById("catalog-browser"), next);
          listeners = new AbortController();
          setupBrowserView(listeners.signal);
          document.dispatchEvent(new Event("beam:workbench-view"));
          if (notice) notice.hidden = url.search !== initial.search;
        };
      },
      after() {
        document.querySelector(".cat-date-picker input[aria-invalid]")?.focus({preventScroll:true});
      },
    });
    return;
  }

  const results = document.getElementById("catalog-results");
  if (!results || !window.BeamLocalNav || document.getElementById("catalog-target-error")) return;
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
        document.dispatchEvent(new Event("beam:workbench-view"));
      };
    },
  });
})();
