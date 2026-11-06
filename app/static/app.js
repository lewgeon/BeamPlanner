/* 工作台布局、主题、通知轮询及表单交互。 */
(() => {
  "use strict";

  const LAYOUT_KEY = "beamplanner.navLayout";
  const THEME_KEY = "beamplanner.theme";

  // 显式清除主题的取值（C-THEME-MECH@1）。
  const CLEAR_THEME_VALUES = ["", "default", "reset"];

  // 密度映射：C-THEME-MECH@1 允许“body 属性或 JS 内置映射”二选一。
  // 这里以内置映射兜底，同时在 body 提供 data-theme-density-map 时优先使用它，
  // 以便后续新增主题时无需改动脚本。
  const DENSITY_BY_THEME = { console: "comfortable", dense: "compact" };

  const body = document.body;
  const root = document.documentElement;

  // ---------------------------------------------------------------------------
  // localStorage 安全访问：隐私模式或存储被禁用时静默降级，不影响页面其它功能。
  // ---------------------------------------------------------------------------
  function storageGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (error) {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (error) {
      /* 存储不可用时忽略；页面仍按内存态运行 */
    }
  }

  function storageRemove(key) {
    try {
      window.localStorage.removeItem(key);
    } catch (error) {
      /* 忽略 */
    }
  }

  // ---------------------------------------------------------------------------
  // 主题应用（C-THEME-MECH@1）
  //
  //   1. `?theme=<允许键>`  → 写入本地存储并应用（同步 data-density）
  //   2. `?theme=`/`default`/`reset` → 清除本地存储并回到默认主题
  //   3. `?theme=<未知键>`  → 不改写、不写入（保留服务端渲染值）
  //   4. 无 theme 参数        → 本地存储值合法时应用，否则保留服务端渲染值
  //
  // 首屏主题由服务端渲染，脚本只做二次确认。
  // ---------------------------------------------------------------------------
  function allowedThemes() {
    return String(body.dataset.themes || "")
      .split(/\s+/)
      .filter(Boolean);
  }

  function defaultTheme() {
    // 默认主题键由 body 暴露，避免在脚本里重复主题注册表。
    return String(body.dataset.themeDefault || root.dataset.theme || "");
  }

  function densityFor(theme) {
    const raw = body.dataset.themeDensityMap;
    if (raw) {
      // 支持 "console=comfortable,dense=compact" 或 "console:comfortable dense:compact"。
      const map = {};
      raw.split(/[,;\s]+/).forEach((pair) => {
        const separator = pair.indexOf("=") >= 0 ? "=" : ":";
        const index = pair.indexOf(separator);
        if (index > 0) {
          map[pair.slice(0, index)] = pair.slice(index + 1);
        }
      });
      if (map[theme]) return map[theme];
    }
    return DENSITY_BY_THEME[theme] || "";
  }

  function applyTheme(theme) {
    if (!theme) return;
    root.dataset.theme = theme;
    const density = densityFor(theme);
    if (density) {
      root.dataset.density = density;
    }
  }

  function readThemeParam() {
    try {
      const params = new URLSearchParams(window.location.search || "");
      // `has` 用于区分“无参数”（null）与 `?theme=`（空字符串，清除语义）。
      return params.has("theme") ? params.get("theme") : null;
    } catch (error) {
      return null;
    }
  }

  function initTheme() {
    const raw = readThemeParam();
    const allowed = allowedThemes();

    if (raw === null) {
      // 无参数：仅在本地值合法时应用，否则保留服务端渲染值。
      const stored = storageGet(THEME_KEY);
      if (stored && allowed.indexOf(stored) !== -1) {
        applyTheme(stored);
      }
      return;
    }

    const value = raw || "";
    if (CLEAR_THEME_VALUES.indexOf(value) !== -1) {
      storageRemove(THEME_KEY);
      applyTheme(defaultTheme());
      return;
    }

    if (allowed.indexOf(value) !== -1) {
      storageSet(THEME_KEY, value);
      applyTheme(value);
      return;
    }

    // 未知主题键：服务端已回退默认主题，前端不改写也不写入本地存储。
  }

  function initLayout() {
    const toggle = document.getElementById("layout-toggle");
    if (!toggle) return;

    function show(layout) {
      const side = layout === "side";
      root.dataset.navLayout = side ? "side" : "top";
      const label = side ? "切换为顶部导航" : "切换为侧栏导航";
      toggle.setAttribute("aria-pressed", String(side));
      toggle.setAttribute("aria-label", label);
      toggle.title = label;
    }

    show(root.dataset.navLayout);
    toggle.hidden = false;
    toggle.addEventListener("click", () => {
      const next = root.dataset.navLayout === "side" ? "top" : "side";
      show(next);
      storageSet(LAYOUT_KEY, next);
    });
    window.addEventListener("storage", event => {
      if (event.key === LAYOUT_KEY || event.key === null) show(event.newValue);
    });
    window.addEventListener("pageshow", event => {
      if (event.persisted) show(storageGet(LAYOUT_KEY));
    });
  }

  // ---------------------------------------------------------------------------
  // 未读角标（C-JS@1 第 4 条）
  //   - 服务端在未读为 0 时不渲染 #unread-count，轮询转为正数时需要由脚本补建；
  //   - 回到 0 时清空文本并 hidden，但不删除节点（保持 getElementById 稳定）。
  // ---------------------------------------------------------------------------
  function findEventsNavItem() {
    return document.querySelector('.nav-item[data-tab="events"]');
  }

  function ensureBadge() {
    let badge = document.getElementById("unread-count");
    if (badge) return badge;

    const item = findEventsNavItem();
    if (!item) return null;

    badge = document.createElement("span");
    badge.className = "nav-item__badge";
    badge.id = "unread-count";
    badge.hidden = true;
    item.appendChild(badge);
    return badge;
  }

  function setUnread(value) {
    const numeric = Number(value);
    if (!Number.isFinite(numeric) || numeric < 0) return;

    const count = Math.floor(numeric);
    const readButton = document.getElementById("mark-read");
    const readThrough = document.getElementById("read-through");
    if (readButton) readButton.disabled = count === 0;
    if (readThrough) readThrough.value = String(cursor);
    let badge = document.getElementById("unread-count");
    if (!badge && count > 0) {
      badge = ensureBadge();
    }
    if (!badge) return;

    if (count > 0) {
      badge.hidden = false;
      badge.textContent = String(count);
      badge.setAttribute("aria-label", "未读通知 " + count + " 条");
    } else {
      badge.textContent = "";
      badge.hidden = true;
      badge.setAttribute("aria-label", "未读通知 0 条");
    }
  }

  // ---------------------------------------------------------------------------
  // 站内通知列表：新条目插入顶部，DOM 结构与 components.notification_item 对齐。
  // ---------------------------------------------------------------------------
  function addNotification(item) {
    const list = document.getElementById("notification-list");
    if (!list || !item || typeof item !== "object") return;

    // 移除服务端渲染的“当前没有新通知”占位，避免与新条目并存。
    const placeholders = list.querySelectorAll("li.notification-item.empty-state");
    for (let index = 0; index < placeholders.length; index += 1) {
      placeholders[index].remove();
    }

    const row = document.createElement("li");
    row.className = "notification-item";

    const title = document.createElement("strong");
    title.className = "notification-item__title";
    const titleText = item.title ? String(item.title) : "—";
    if (item.event_id) {
      const link = document.createElement("a");
      const query = new URLSearchParams({workspace: body.dataset.workspace, tab: "events", event: item.event_id});
      link.href = "/?" + query + "#sec-selected";
      link.textContent = titleText;
      title.appendChild(link);
    } else {
      title.textContent = titleText;
    }
    row.appendChild(title);

    if (item.created_at) {
      const meta = document.createElement("span");
      meta.className = "notification-item__meta muted";
      const created = new Date(item.created_at);
      meta.textContent = Number.isNaN(created.valueOf()) ? item.created_at : created.toISOString().slice(0, 16).replace("T", " ") + " UTC";
      row.appendChild(meta);
    }

    const text = document.createElement("p");
    text.className = "notification-item__body";
    text.textContent = item.body ? String(item.body) : "—";
    row.appendChild(text);

    list.insertBefore(row, list.firstChild);
  }

  // ---------------------------------------------------------------------------
  // 通知轮询：立即执行一次 + 每 30 秒一次；任一依赖元素缺失时静默跳过。
  // ---------------------------------------------------------------------------
  let cursor = Number(body.dataset.notificationCursor || 0);
  if (!Number.isFinite(cursor)) {
    cursor = 0;
  }

  function setPollStatus(message) {
    const status = document.getElementById("poll-status");
    if (status) {
      status.textContent = message;
    }
  }

  let polling = false;
  async function poll() {
    if (polling) return;
    polling = true;
    try {
      const workspace = body.dataset.workspace || "";
      const response = await fetch(
        "/api/notifications?workspace=" +
          encodeURIComponent(workspace) +
          "&since=" +
          encodeURIComponent(String(cursor)),
        { headers: { Accept: "application/json" } }
      );
      if (!response.ok) {
        throw new Error("HTTP " + response.status);
      }

      const data = await response.json();
      if (!data || data.error) {
        throw new Error((data && data.error) || "响应无效");
      }

      // 游标只前进不回退，避免重复拉取已消费的通知。
      const nextCursor = Number(data.cursor);
      if (Number.isFinite(nextCursor) && nextCursor >= cursor) {
        cursor = nextCursor;
        body.dataset.notificationCursor = String(cursor);
      }

      setUnread(data.unread);

      const items = Array.isArray(data.items) ? data.items : [];
      if (items.length) {
        items.forEach(addNotification);

        if ("Notification" in window && window.Notification.permission === "granted") {
          const latest = items[items.length - 1];
          try {
            new window.Notification(String(latest.title || "新通知"), {
              body: String(latest.body || ""),
            });
          } catch (error) {
            /* 系统通知失败不影响站内提示 */
          }
        }
      }

      setPollStatus("上次同步 " + new Date().toISOString().slice(11, 19) + " UTC");
    } catch (error) {
      setPollStatus("同步失败，30 秒后重试");
    } finally {
      polling = false;
    }
  }

  // ---------------------------------------------------------------------------
  // 系统通知授权：#enable-notifications → Notification.requestPermission()
  // ---------------------------------------------------------------------------
  function initNotificationsButton() {
    const enable = document.getElementById("enable-notifications");
    if (!enable) return;

    if (!("Notification" in window)) {
      enable.disabled = true;
      enable.textContent = "当前浏览器不支持系统通知";
      enable.setAttribute("title", "站内通知仍会在本页自动更新");
      return;
    }

    function updatePermission(permission) {
      if (permission === "granted" || permission === "denied") {
        enable.disabled = true;
        enable.textContent = permission === "granted" ? "桌面通知已开启" : "桌面通知已被浏览器阻止";
      }
    }
    updatePermission(window.Notification.permission);
    enable.addEventListener("click", async () => {
      try {
        const result = window.Notification.requestPermission();
        // 旧实现的 requestPermission 走回调而非 Promise，这里两种都兼容。
        const permission =
          result && typeof result.then === "function" ? await result : result;

        updatePermission(permission);
      } catch (error) {
        enable.textContent = "系统通知授权失败（站内提示仍可用）";
      }
    });
  }

  const survey = document.querySelector('form[action="/actions/survey"]');
  const versionLink = document.querySelector('a[href="#catalog-versions"]');
  if (versionLink) versionLink.addEventListener("click", () => {
    document.getElementById("catalog-versions").open = true;
  });
  if (survey) {
    const submit = survey.querySelector('button[type="submit"]');
    const label = submit.textContent;
    const initiallyDisabled = submit.disabled;
    survey.addEventListener("submit", () => {
      submit.disabled = true;
      submit.textContent = "正在生成目录…";
    });
    window.addEventListener("pageshow", () => {
      submit.disabled = initiallyDisabled;
      submit.textContent = label;
    });
  }
  initTheme();
  initLayout();
  initNotificationsButton();
  poll();
  window.setInterval(poll, 30000);
})();
