/* Keep the inbox, published schedule and month navigator within their current workspace. */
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
            for (const link of links) {
              if (link === selected) link.setAttribute("aria-current", "true");
              else link.removeAttribute("aria-current");
            }
          } else {
            const scrollTop = inbox.querySelector(".op-mailbox nav").scrollTop;
            replaceRegion(inbox, next);
            next.querySelector(".op-mailbox nav").scrollTop = scrollTop;
          }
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
    bind({
      links: ".op-month-step, #sec-history a, #sec-items .op-text-link",
      region: "#schedule-view",
      accepts,
      async load(url, signal) {
        const view = document.getElementById("schedule-view");
        const version = url.searchParams.get("version");
        const monthOnly = version && version === view.dataset.version && document.getElementById("sec-calendar");
        const id = monthOnly ? "sec-calendar" : "schedule-view";
        const next = await fragment(url, signal, id, {region: monthOnly ? "calendar" : "schedule"});
        return () => {
          replaceRegion(document.getElementById(id), next);
          syncFlash(url);
        };
      },
    });
  }
})();
