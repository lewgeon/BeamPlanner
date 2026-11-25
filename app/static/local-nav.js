/* Progressive enhancement for GET views that can update part of the current page. */
(() => {
  "use strict";

  // Keep a keyboard user on the same logical control when its containing region changes.
  function replaceRegion(current, next) {
    const focused = document.activeElement;
    const hadFocus = current.contains(focused);
    current.replaceWith(next);
    if (!hadFocus) return;
    const successor = Array.from(next.querySelectorAll("a, button, input, select, textarea, canvas[data-focus-key]")).find(el => {
      if (focused.dataset.focusKey) return el.dataset.focusKey === focused.dataset.focusKey;
      if (focused.name) return el.tagName === focused.tagName && el.name === focused.name && el.type === focused.type;
      return el.href && el.href === focused.href;
    });
    if (!successor) next.tabIndex = -1;
    (successor || next).focus({preventScroll: true});
    if (successor?.matches('input[type="search"],input[type="text"]') && successor.value === focused.value) {
      successor.setSelectionRange(focused.selectionStart, focused.selectionEnd);
    }
  }

  function bind({links, forms, region, accepts, load, after}) {
    if (!window.fetch || !window.AbortController || !history.pushState) return;
    const key = url => url.pathname + url.search;
    let rendered = key(location);
    const initialView = rendered;
    const account = document.querySelector("[data-account-view-fields] .topbar__user[href]");
    const initialAccount = account && new URL(account.href);
    function updateAccountReturn(url) {
      if (!account) return;
      if (key(url) === initialView) {
        account.href = initialAccount.href;
        return;
      }
      const origin = new URL("/", location.origin);
      origin.searchParams.set("workspace", document.body.dataset.workspace);
      origin.searchParams.set("tab", document.body.dataset.page);
      const fields = document.body.dataset.accountViewFields.split(" ").filter(Boolean);
      for (const field of fields) {
        if (url.searchParams.has(field)) origin.searchParams.set(field, url.searchParams.get(field));
      }
      const target = new URL(initialAccount);
      target.searchParams.set("return_to", key(origin));
      account.href = target.href;
    }
    let pending;
    // Keep each history entry's last viewed position, including scrolling after
    // a filter was opened. Native hash links retain their normal scroll behaviour.
    let sequence = Number(history.state?.beamEntry) || 0;
    const positions = new Map();
    function rememberPosition() {
      if (key(location) !== rendered) return;
      let id = history.state?.beamEntry;
      if (id == null) {
        id = ++sequence;
        history.replaceState({...history.state, beamEntry: id}, "");
      }
      positions.set(id, [window.scrollX, window.scrollY]);
    }
    rememberPosition();
    window.addEventListener("scroll", rememberPosition, {passive: true});

    async function visit(url, pop = false, restore = null, trigger = null) {
      pending?.abort();
      pending = null;
      if (key(url) === rendered) {
        // Back changes the address before its fragment arrives. Re-submitting the
        // still visible view cancels that fetch and restores its URL immediately.
        if (!pop && key(location) !== rendered) {
          const position = [window.scrollX, window.scrollY];
          history.pushState({beamEntry: ++sequence, beamScroll: position}, "", url);
          positions.set(sequence, position);
        }
        if (!pop && after) after({url, trigger});
        return;
      }
      const controller = new AbortController();
      pending = controller;
      const current = document.querySelector(region);
      const clearBusy = () => current?.removeAttribute("aria-busy");
      current?.setAttribute("aria-busy", "true");
      controller.signal.addEventListener("abort", clearBusy, {once: true});
      try {
        // The page-specific loader parses and validates the response. Only the latest
        // request is allowed to commit it, even when an earlier response arrives last.
        const commit = await load(url, controller.signal);
        if (controller.signal.aborted) return;
        const position = restore || [window.scrollX, window.scrollY];
        if (!pop) {
          rememberPosition();
          history.pushState({beamEntry: ++sequence, beamScroll: position}, "", url);
          positions.set(sequence, position);
        }
        commit();
        rendered = key(url);
        updateAccountReturn(url);
        window.scrollTo(position[0], position[1]);
        if (!pop && after) after({url, trigger});
      } catch (error) {
        if (!controller.signal.aborted) {
          if (pop || location.href === url.href) location.replace(url);
          else location.assign(url);
        }
      } finally {
        if (pending === controller) {
          clearBusy();
          pending = null;
        }
      }
    }

    document.addEventListener("click", event => {
      if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
          event.shiftKey || event.altKey) return;
      const link = event.target.closest(links);
      if (!link || link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
      if (link.getAttribute("href")?.startsWith("#")) return;
      const url = new URL(link.href);
      if (url.origin !== location.origin || !accepts(url)) return;
      if (key(url) === rendered) {
        pending?.abort();
        if (key(location) === rendered && (!url.hash || url.hash === location.hash)) {
          event.preventDefault();
          if (after) after({url, trigger: link});
        }
        return;
      }
      event.preventDefault();
      visit(url, false, null, link);
    });

    if (forms) document.addEventListener("submit", event => {
      const form = event.target;
      const target = form.getAttribute("target");
      if (event.defaultPrevented || !form.matches(forms) || form.method !== "get" ||
          (target && target !== "_self")) return;
      const url = new URL(form.action);
      url.search = new URLSearchParams(new FormData(form, event.submitter)).toString();
      if (url.origin !== location.origin || !accepts(url)) return;
      event.preventDefault();
      visit(url, false, null, form);
    });

    window.addEventListener("popstate", event => {
      const url = new URL(location.href);
      if (accepts(url)) visit(url, true, positions.get(event.state?.beamEntry) || event.state?.beamScroll);
      else if (key(url) !== rendered) location.reload();
    });
    document.addEventListener("beam:planning-open", event => {
      if (key(new URL(event.detail)) !== rendered) event.preventDefault();
      else pending?.abort();
    });
    window.addEventListener("pagehide", () => pending?.abort());
    return url => visit(url);
  }

  window.BeamLocalNav = {bind, replaceRegion};
})();
