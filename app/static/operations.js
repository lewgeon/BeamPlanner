/* Keep the inbox and the published schedule within their current workspace. */
(() => {
  "use strict";

  if (!window.BeamLocalNav) return;
  const {bind, replaceRegion} = window.BeamLocalNav;
  const workspace = document.body.dataset.workspace;
  const tab = document.body.dataset.page;
  const initial = new URL(location.href);
  const flash = document.querySelector(".content__inner > .flash");
  const initialSearch = url => url.pathname === initial.pathname && url.search === initial.search;

  function accepts(url) {
    return initialSearch(url) || (url.pathname === "/" && url.searchParams.get("tab") === tab &&
      url.searchParams.get("workspace") === workspace &&
      url.searchParams.get("preview") === initial.searchParams.get("preview"));
  }

  async function fragment(url, signal, id, params) {
    const endpoint = new URL("/api/operations/" + tab, location.origin);
    endpoint.search = url.search;
    endpoint.searchParams.set("workspace", workspace);
    for (const [key, value] of Object.entries(params)) {
      if (value) endpoint.searchParams.set(key, value);
    }
    const response = await fetch(endpoint, {signal, cache: "no-store"});
    if (!response.ok) throw Error("View unavailable");
    const doc = new DOMParser().parseFromString(await response.text(), "text/html");
    const next = doc.getElementById(id);
    if (!next) throw Error("Invalid view");
    return next;
  }

  function syncFlash(url) {
    if (flash) flash.hidden = !initialSearch(url);
  }

  if (tab === "events") {
    const firstEvent = document.getElementById("event-inbox").dataset.event;
    bind({
      links: ".op-message, #notification-list a",
      region: "#sec-selected",
      accepts,
      async load(url, signal) {
        const inbox = document.getElementById("event-inbox");
        const event = url.searchParams.get("event") || (initialSearch(url) ? firstEvent : "");
        const links = Array.from(inbox.querySelectorAll(".op-message"));
        const selected = links.find(link => link.dataset.event === event);
        const id = selected ? "sec-selected" : "event-inbox";
        const next = await fragment(url, signal, id, {event, region: selected ? "inspector" : "inbox"});
        return () => {
          if (selected) {
            replaceRegion(document.getElementById(id), next);
            inbox.dataset.event = event;
            inbox.dataset.eventsReturn = selected.href.split("#")[0];
            for (const link of links) {
              if (link === selected) link.setAttribute("aria-current", "true");
              else link.removeAttribute("aria-current");
            }
          } else {
            const scrollTop = inbox.querySelector(".op-mailbox nav").scrollTop;
            replaceRegion(inbox, next);
            next.querySelector(".op-mailbox nav").scrollTop = scrollTop;
          }
          document.dispatchEvent(new Event("beam:workbench-view"));
          syncFlash(url);
        };
      },
      after({trigger}) {
        const inspector = document.getElementById("sec-selected");
        const heading = inspector.getBoundingClientRect();
        if (trigger?.closest("#notification-list") || heading.top >= innerHeight || heading.top < 0) {
          inspector.tabIndex = -1;
          inspector.focus({preventScroll: true});
          inspector.scrollIntoView({block: "start"});
        }
      },
    });
  } else if (tab === "schedule") {
    const oldDay = /^#day-(\d{4}-\d{2}-\d{2})$/.exec(initial.hash);
    if (oldDay && initial.searchParams.has("agenda_month") && !initial.searchParams.has("agenda_day")) {
      initial.searchParams.set("agenda_day", oldDay[1]);
      location.replace(initial);
      return;
    }
    const tooltip = window.BeamTimeTooltip;
    let hoveredDay = null;
    let gapTimer;

    function clearDay() {
      clearTimeout(gapTimer);
      gapTimer = undefined;
      hoveredDay = null;
      tooltip.hide();
    }

    function showDay(day, x, y) {
      clearTimeout(gapTimer);
      gapTimer = undefined;
      if (hoveredDay === day) return;
      hoveredDay = day;
      tooltip.show(day.getAttribute("aria-label"), "", x, y);
    }

    document.addEventListener("pointermove", event => {
      const day = event.target.closest("a.op-day");
      if (day) showDay(day, event.clientX, event.clientY);
      else if (hoveredDay && gapTimer === undefined) gapTimer = setTimeout(clearDay, 160);
    });
    document.addEventListener("pointerout", event => {
      const grid = event.target.closest(".op-year-grid");
      if (grid && !grid.contains(event.relatedTarget)) clearDay();
    });
    document.addEventListener("focusin", event => {
      if (event.target.matches("a.op-day:focus-visible")) {
        const {left, top, width, height} = event.target.getBoundingClientRect();
        showDay(event.target, left + width / 2, top + height / 2);
      }
    });
    document.addEventListener("focusout", event => {
      if (event.target.matches("a.op-day")) clearDay();
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape") clearDay();
      const step = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7}[event.key];
      if (!step || !event.target.matches("a.op-day")) return;
      const days = [...document.querySelectorAll("a.op-day")];
      const next = days[days.indexOf(event.target) + step];
      if (!next) return;
      event.preventDefault();
      event.target.tabIndex = -1;
      next.tabIndex = 0;
      next.focus();
    });
    window.addEventListener("scroll", clearDay, {capture: true, passive: true});
    window.addEventListener("resize", clearDay);
    window.addEventListener("blur", clearDay);
    bind({
      links: "#sec-calendar a, #sec-history a, #sec-items .op-text-link",
      region: "#schedule-view",
      accepts,
      async load(url, signal) {
        const id = "schedule-view";
        const next = await fragment(url, signal, id, {});
        return () => {
          clearDay();
          replaceRegion(document.getElementById(id), next);
          document.dispatchEvent(new Event("beam:workbench-view"));
          syncFlash(url);
        };
      },
      after({trigger}) {
        if (trigger?.matches("a[data-focus-key='today']")) {
          const today = document.getElementById("calendar-today");
          today.focus({preventScroll: true});
          today.scrollIntoView({block: "nearest"});
        } else if (trigger?.matches("a.op-day")) {
          const agenda = document.getElementById("sec-items");
          agenda.focus({preventScroll: true});
          agenda.scrollIntoView({block: "start"});
        }
      },
    });
  }
})();
