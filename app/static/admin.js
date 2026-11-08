/* Filter the account list while keeping unsaved account details in place. */
(() => {
  const nav = window.BeamLocalNav;
  if (!nav || location.pathname !== "/admin" || !document.getElementById("admin-accounts")) return;
  nav.bind({
    links: "#admin-accounts a",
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
      return () => nav.replaceRegion(document.getElementById("admin-accounts"), next);
    },
  });
})();
