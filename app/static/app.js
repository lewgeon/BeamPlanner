(() => {
  const body = document.body;
  const workspace = body.dataset.workspace;
  let cursor = Number(body.dataset.notificationCursor || 0);
  const badge = document.getElementById("unread-count");
  const list = document.getElementById("notification-list");
  const pollStatus = document.getElementById("poll-status");

  function addNotification(item) {
    if (!list) return;
    const li = document.createElement("li");
    const title = document.createElement("strong");
    title.textContent = item.title;
    const time = document.createElement("span");
    time.className = "muted";
    time.textContent = " · " + item.created_at;
    const text = document.createElement("p");
    text.textContent = item.body;
    li.append(title, time, text);
    list.prepend(li);
  }

  async function poll() {
    try {
      const response = await fetch(
        "/api/notifications?workspace=" + encodeURIComponent(workspace) + "&since=" + cursor,
        { headers: { Accept: "application/json" } }
      );
      if (!response.ok) throw new Error("HTTP " + response.status);
      const data = await response.json();
      if (data.error) throw new Error(data.error);
      if (badge) badge.textContent = String(data.unread);
      if (data.items.length) {
        data.items.forEach(addNotification);
        cursor = data.cursor;
        body.dataset.notificationCursor = String(cursor);
        if ("Notification" in window && Notification.permission === "granted") {
          const last = data.items[data.items.length - 1];
          new Notification(last.title, { body: last.body });
        }
      }
      if (pollStatus) pollStatus.textContent = "最近轮询成功 " + new Date().toLocaleTimeString();
    } catch (error) {
      if (pollStatus) pollStatus.textContent = "轮询失败/退避：" + error.message;
    }
  }

  const enable = document.getElementById("enable-notifications");
  if (enable) {
    enable.addEventListener("click", async () => {
      if ("Notification" in window) {
        await Notification.requestPermission();
      }
    });
  }

  poll();
  window.setInterval(poll, 30000);
})();