/* Keep the planning steps above the catalogue that started them. */
(() => {
  "use strict";
  if (!window.HTMLDialogElement || !HTMLDialogElement.prototype.showModal || !window.fetch) return;

  const headers = {"X-Beam-Planning": "1"};
  const writes = new Set(["/actions/generate_day_proposals", "/actions/preview", "/actions/reject",
    "/actions/explain_proposal"]);
  let dialog = document.querySelector(".planning-panel");
  const serverOpened = Boolean(dialog);
  let origin = null;
  let scroll = null;
  let pending = null;
  let writing = false;

  function show(next) {
    if (dialog && dialog !== next) {
      dialog.replaceChildren(...next.childNodes);
      dialog.scrollTop = 0;
      dialog.querySelector("h1").focus({preventScroll: true});
      return;
    }
    dialog = next;
    dialog.removeAttribute("open");
    if (dialog.ownerDocument !== document || !dialog.isConnected) {
      document.querySelector(".content__inner").append(dialog);
    }
    dialog.showModal();
  }

  function dismiss() {
    pending?.abort();
    dialog?.close();
    dialog?.remove();
    dialog = null;
    if (scroll) window.scrollTo(...scroll);
  }

  function close() {
    if (writing) return;
    const navigation = history.state?.beamPlanning;
    if (origin && navigation?.origin === origin && navigation.depth > 0) {
      history.go(-navigation.depth);
    } else if (origin) {
      dismiss();
    } else {
      location.assign((dialog.querySelector(".planning-close") || dialog.querySelector(".planning-back")).href);
    }
  }

  function status(message) {
    const feedback = dialog?.querySelector(".planning-feedback");
    if (!feedback) return;
    feedback.hidden = !message;
    feedback.textContent = message;
  }

  async function fragment(response) {
    if (!response.ok) throw new Error("Planning request failed");
    const html = await response.text();
    return new DOMParser().parseFromString(html, "text/html").querySelector("dialog.planning-panel");
  }

  function retainBackground(url) {
    return document.dispatchEvent(new CustomEvent("beam:planning-open", {detail: url, cancelable: true}));
  }

  function record(url, replace = false) {
    const depth = (history.state?.beamPlanning?.depth || 0) + (replace ? 0 : 1);
    const state = {beamPlanning: {origin, depth}};
    if (replace) history.replaceState(state, "", url);
    else history.pushState(state, "", url);
  }

  async function visit(url, fromHistory = false) {
    pending?.abort();
    const request = new AbortController();
    pending = request;
    dialog?.setAttribute("aria-busy", "true");
    status("正在载入…");
    try {
      const response = await fetch(url, {headers, signal: request.signal});
      const next = await fragment(response);
      if (request.signal.aborted) return;
      if (!next) {
        location.replace(response.url || url);
        return;
      }
      if (!fromHistory) record(url);
      show(next);
    } catch (error) {
      if (!request.signal.aborted) {
        if (fromHistory) location.replace(url);
        else location.assign(url);
      }
    } finally {
      if (pending === request) {
        pending = null;
        dialog?.removeAttribute("aria-busy");
        status("");
      }
    }
  }

  if (dialog) {
    if (!history.state?.beamPlanning) history.replaceState({beamPlanning: {origin: null, depth: 0}}, "");
    show(dialog);
  }
  document.addEventListener("cancel", event => {
    if (event.target !== dialog) return;
    event.preventDefault();
    close();
  }, true);

  document.addEventListener("click", event => {
    const link = event.target.closest("a");
    if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey) return;
    if (dialog?.contains(link) && link.matches(".planning-close")) {
      event.preventDefault();
      close();
    } else if (dialog?.contains(link) && link.hasAttribute("data-planning-step")) {
      event.preventDefault();
      if (!writing) visit(link.href);
    }
  });

  window.addEventListener("popstate", event => {
    const navigation = event.state?.beamPlanning;
    if (navigation) {
      event.stopImmediatePropagation();
      if (navigation.origin && !retainBackground(navigation.origin)) {
        location.reload();
        return;
      }
      origin = navigation.origin;
      visit(location.href, true);
    } else if (dialog) {
      if (serverOpened) {
        event.stopImmediatePropagation();
        location.reload();
      } else {
        dismiss();
        if (location.href === origin) event.stopImmediatePropagation();
      }
    }
  }, true);

  document.addEventListener("submit", async event => {
    const form = event.target;
    const opening = form.id === "catalog-day-plan" && !dialog;
    if (!(opening || dialog?.contains(form)) || form.method !== "post") return;
    if (writing || pending) {
      event.preventDefault();
      return;
    }
    const action = new URL(form.action);
    if (!writes.has(action.pathname)) return;
    event.preventDefault();
    const submit = event.submitter;
    const body = new URLSearchParams(new FormData(form, submit));
    const source = location.href;
    if (opening) {
      if (!retainBackground(source)) return;
      origin = source;
      scroll = [window.scrollX, window.scrollY];
    }
    const feedback = opening && document.getElementById("catalog-plan-feedback");
    if (feedback) feedback.hidden = true;
    const label = submit?.textContent;
    writing = true;
    if (opening && submit) {
      submit.setAttribute("aria-busy", "true");
      submit.textContent = "正在规划…";
    } else if (submit) submit.disabled = true;
    status("正在处理…");
    try {
      const response = await fetch(action, {method: "POST", headers, body});
      if (opening && feedback && response.status === 403) {
        feedback.textContent = "规划请求未获授权。请刷新年度目录，核对当前登录和工作区权限。";
        feedback.hidden = false;
        return;
      }
      const next = await fragment(response);
      if (source !== location.href || (opening ? !form.isConnected : !dialog?.contains(form))) return;
      if (opening && !retainBackground(source)) return;
      if (!next) {
        location.assign(response.url);
        return;
      }
      record(response.url, !opening && action.pathname !== "/actions/preview");
      show(next);
    } catch (error) {
      if (feedback && form.isConnected) {
        feedback.textContent = "未收到规划结果，请重试。";
        feedback.hidden = false;
      } else if (dialog?.contains(form)) status("未收到操作结果。请刷新当前步骤核对后再试。");
    } finally {
      if (opening && submit) {
        submit.removeAttribute("aria-busy");
        submit.textContent = label;
      } else if (submit) submit.disabled = false;
      writing = false;
    }
  });
})();
