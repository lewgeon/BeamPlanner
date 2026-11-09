/* Native fragment links and forms remain usable without this enhancement. */
(() => {
  "use strict";
  document.addEventListener("click", event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey || typeof HTMLDialogElement === "undefined" ||
        typeof HTMLDialogElement.prototype.showModal !== "function") return;
    const trigger = event.target.closest("[data-confirm-link]");
    if (!trigger) return;
    const card = document.getElementById(decodeURIComponent(trigger.hash.slice(1)));
    if (!card) return;
    event.preventDefault();
    const dialog = document.createElement("dialog");
    dialog.className = "admin-dialog";
    dialog.setAttribute("aria-labelledby", card.id + "-title");
    dialog.setAttribute("aria-describedby", card.id + "-detail");
    card.replaceWith(dialog);
    dialog.append(card);
    const cancel = card.querySelector("[data-confirm-cancel]");
    dialog.addEventListener("click", cancelEvent => {
      if (cancelEvent.target.closest("[data-confirm-cancel]")) {
        cancelEvent.preventDefault();
        dialog.close();
      }
    });
    dialog.addEventListener("close", () => {
      dialog.replaceWith(card);
      trigger.focus({preventScroll: true});
    }, {once: true});
    dialog.showModal();
    cancel.focus({preventScroll: true});
  });

  // On a rapid second press, some browsers extend selection into the changing roster.
  document.addEventListener("mousedown", event => {
    if (event.detail > 1 && event.target.closest(".admin-workspace > summary")) event.preventDefault();
  });

  const nav = window.BeamLocalNav;
  if (!nav || location.pathname !== "/admin" || !document.getElementById("admin-accounts")) return;
  nav.bind({
    links: ".admin-filters a, #admin-accounts .admin-empty a",
    region: "#admin-accounts",
    accepts(url) {
      return url.pathname === "/admin" && ["users", null].includes(url.searchParams.get("view"));
    },
    async load(url, signal) {
      const response = await fetch(url, {signal, cache: "no-store"});
      if (!response.ok) throw Error("Account list unavailable");
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const next = page.getElementById("admin-accounts");
      if (!next) throw Error("Unexpected account view");
      const settings = page.querySelector(".admin-session a.topbar__user");
      return () => {
        const currentSettings = document.querySelector(".admin-session a.topbar__user");
        if (currentSettings && settings) currentSettings.href = settings.href;
        const filter = document.querySelector('[action="/actions/admin_create_user"] [name="status_filter"]');
        if (filter) filter.value = url.searchParams.get("status") || "all";
        nav.replaceRegion(document.getElementById("admin-accounts"), next);
      };
    },
  });
})();
