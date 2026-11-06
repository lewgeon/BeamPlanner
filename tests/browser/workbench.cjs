// Run against a seeded local demo. Playwright and Chromium are development tools only.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const base = new URL(process.argv[2] || "http://127.0.0.1:8017/");

async function checkCatalogue(page) {
  const documents = [];
  page.on("request", request => {
    if (request.resourceType() === "document" && request.frame() === page.mainFrame()) documents.push(request.url());
  });
  await page.goto(base.href);
  const version = await page.locator("#catalog-results").getAttribute("data-catalog");
  assert.ok(version, "Load the seeded annual catalogue first");
  await page.evaluate(() => {
    window.originalNav = document.querySelector("#primary-nav");
    window.originalYear = document.querySelector("#window-year");
  });
  await page.locator('[data-focus-key="view-windows"]').click();
  await page.waitForFunction(() => location.search.includes("view=windows") &&
    document.querySelector("#catalog-results th:nth-child(3)").textContent.includes("距离"));
  assert.equal(await page.evaluate(() => document.activeElement.dataset.focusKey), "view-windows");

  const monthLinks = page.locator(".cat-month");
  const first = await monthLinks.first().getAttribute("data-month");
  const second = await monthLinks.nth(1).getAttribute("data-month");
  // Give the first request a head start, then make its reply arrive after the second.
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const endpoint = "**/api/catalog/results?**";
  await page.route(endpoint, async route => {
    const response = await route.fetch();
    if (new URL(route.request().url()).searchParams.get("month") === first) await gate;
    await route.fulfill({response});
  });
  const started = page.waitForRequest(r => r.url().includes("/api/catalog/results?") &&
    new URL(r.url()).searchParams.get("month") === first);
  await monthLinks.first().click();
  await started;
  await monthLinks.nth(1).click();
  await page.waitForFunction(m => document.querySelector("#catalog-results").dataset.month === m, second);
  release();
  await page.unrouteAll({behavior: "wait"});
  assert.equal(await page.locator(".cat-month[aria-current]").getAttribute("data-month"), second);
  assert.equal(new URL(page.url()).searchParams.get("view"), "windows");

  const search = page.locator(".cat-search input[type=search]");
  await search.fill("no-matching-target");
  await search.press("Enter");
  await page.waitForFunction(() => document.querySelector("#catalog-results").textContent.includes("没有符合条件的记录"));
  assert.equal(new URL(page.url()).searchParams.get("q"), "no-matching-target");
  await page.goBack();
  await page.waitForFunction(() => !new URL(location.href).searchParams.has("q") &&
    document.querySelector(".cat-search input[type=search]").value === "");
  await page.goForward();
  await page.waitForFunction(() => document.querySelector(".cat-search input[type=search]").value === "no-matching-target");
  await page.locator(".cat-clear").click();
  await page.waitForFunction(() => document.querySelector("#catalog-results").dataset.month === "");
  await page.locator('[data-focus-key="next"]').click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get("page") === "2");
  assert.equal(await page.locator("#catalog-results").getAttribute("data-catalog"), version);
  assert.equal(await page.evaluate(() => originalNav === document.querySelector("#primary-nav") &&
    originalYear === document.querySelector("#window-year")), true);
  assert.equal(documents.length, 1, "filter actions and history must preserve the document");
}

async function checkLayout(page) {
  const toggle = page.locator("#layout-toggle");
  await toggle.focus();
  await page.keyboard.press("Space");
  assert.equal(await toggle.getAttribute("aria-pressed"), "true");
  await page.locator('#primary-nav [data-tab=equipment]').click();
  assert.equal(await toggle.getAttribute("aria-pressed"), "true");
  for (const width of [1440, 1024, 860, 859, 390]) {
    await page.setViewportSize({width, height: 900});
    assert.equal(await toggle.isVisible(), width >= 860);
    const links = page.locator("#primary-nav a");
    const first = await links.first().boundingBox();
    const next = await links.nth(1).boundingBox();
    assert.ok(width >= 860 ? next.y > first.y : next.x > first.x && next.y === first.y);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    const gap = await page.locator(".fields__row").filter({hasText: "工作频率"}).evaluate(row => {
      const label = document.createRange();
      label.selectNodeContents(row.querySelector("dt"));
      return row.querySelector("dd").getBoundingClientRect().left - label.getBoundingClientRect().right;
    });
    assert.ok(gap >= 0 && gap < 64, "Keep frequency and its value together: " + gap);
  }
}

async function checkHistory(page) {
  await page.setViewportSize({width: 1280, height: 500});
  await page.goto(new URL("/?tab=catalog&catalog=missing-version", base).href);
  const flash = page.locator(".flash");
  assert.equal(await flash.isVisible(), true);
  await page.locator('[data-focus-key="view-windows"]').click();
  await page.waitForURL(url => url.searchParams.get("view") === "windows");
  assert.equal(await flash.isVisible(), false);
  await page.evaluate(() => window.scrollTo(0, 600));
  await page.waitForFunction(() => scrollY === 600);
  await page.goBack();
  await flash.waitFor();
  await page.goForward();
  await page.waitForFunction(() => scrollY === 600 && document.querySelector(".flash").hidden);

  // Submit the still visible results while Back is waiting for its response.
  const search = page.locator('.cat-search input[type="search"]');
  await search.fill("first");
  await search.press("Enter");
  await page.waitForURL(url => url.searchParams.get("q") === "first");
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const endpoint = "**/api/catalog/results?**";
  await page.route(endpoint, async route => {
    const response = await route.fetch();
    await gate;
    await route.fulfill({response});
  });
  const started = page.waitForRequest(r => r.url().includes("/api/catalog/results?"));
  await page.evaluate(() => history.back());
  await started;
  await search.press("Enter");
  await page.waitForURL(url => url.searchParams.get("q") === "first");
  release();
  await page.unrouteAll({behavior: "wait"});
  assert.equal(await search.inputValue(), "first");
  assert.equal(await page.locator(".empty-state__title").textContent(), "没有符合条件的记录");
}

async function checkNarrowUnread(page) {
  await page.route("**/api/notifications?**", route => route.fulfill({
    json: {items: [], unread: 18, cursor: 0},
  }));
  await page.goto(base.href);
  await page.locator("#unread-count").waitFor();
  for (const width of [320, 390, 401]) {
    await page.setViewportSize({width, height: 780});
    const fits = await page.locator("#primary-nav a").evaluateAll(links => links.every(link => {
      const box = link.getBoundingClientRect();
      return [...link.querySelectorAll(".nav-item__label,.nav-item__badge")].every(el => {
        const r = el.getBoundingClientRect();
        return r.left >= box.left - 1 && r.right <= box.right + 1;
      });
    }));
    assert.ok(fits, "Unread count or label outside the navigation target at " + width);
  }
}

async function main() {
  const browser = await chromium.launch({executablePath: process.env.BEAM_CHROMIUM || undefined});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await checkCatalogue(page);
    await checkHistory(page);
    await checkLayout(page);
    await checkNarrowUnread(page);
    assert.deepEqual(errors, []);

    const noJs = await browser.newPage({javaScriptEnabled: false});
    await noJs.goto(base.href);
    assert.equal(await noJs.locator("#layout-toggle").isVisible(), false);
    await noJs.locator('[data-focus-key="view-windows"]').click();
    assert.match(await noJs.locator("#catalog-results th:nth-child(3)").textContent(), /距离/);
    console.log("Verified catalogue history, race handling, focus, layout, field geometry and non-JS navigation.");
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
