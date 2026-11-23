// Set BEAM_TEST_USERNAME and BEAM_TEST_PASSWORD to a business account in the seeded local demo.
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

const base = new URL(process.argv[2] || "http://127.0.0.1:8017/");

async function login(page) {
  const username = process.env.BEAM_TEST_USERNAME;
  const password = process.env.BEAM_TEST_PASSWORD;
  if (!username || !password) throw new Error("Set BEAM_TEST_USERNAME and BEAM_TEST_PASSWORD for the seeded workspace.");
  const loginURL = new URL("/login", base);
  await page.goto(loginURL.href);
  assert.equal(page.url(), loginURL.href, "Expected the local login page");
  const form = page.locator('form[method="post"][action="/actions/login"]');
  await form.waitFor();
  let response;
  try {
    await form.locator('[name="username"]').fill(username);
    await form.locator('[name="password"]').fill(password);
    [response] = await Promise.all([
      page.waitForResponse(r => r.url() === new URL("/actions/login", base).href && r.request().method() === "POST"),
      form.getByRole("button", {name: "登录", exact: true}).click(),
    ]);
  } catch {
    // Playwright's diagnostic call log can include the argument passed to fill().
    throw new Error("Could not submit the workbench login form.");
  }
  assert.equal(response.status(), 303, "The supplied test credentials were not accepted");
  assert.equal(response.headers().location, "/", "Use a business account with a personal password and a workspace");
  await page.waitForURL(url => url.origin === base.origin && url.pathname === "/");
}

async function checkCatalogue(page) {
  const documents = [];
  page.on("request", request => {
    if (request.resourceType() === "document" && request.frame() === page.mainFrame()) documents.push(request.url());
  });
  await page.goto(base.href);
  const version = await page.locator("#catalog-results").getAttribute("data-catalog");
  assert.ok(version, "Load the seeded annual catalogue first");
  const account = page.getByRole("link", {name: /账号设置/});
  async function accountView() {
    const accountURL = new URL(await account.getAttribute("href"), base);
    return new URL(accountURL.searchParams.get("return_to"), base).searchParams;
  }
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
  assert.equal((await accountView()).get("month"), second);
  assert.equal(new URL(page.url()).searchParams.get("view"), "windows");

  const search = page.locator(".cat-search input[type=search]");
  await search.fill("no-matching-target");
  await search.press("Enter");
  await page.waitForFunction(() => document.querySelector("#catalog-results").textContent.includes("没有符合条件的记录"));
  assert.equal(new URL(page.url()).searchParams.get("q"), "no-matching-target");
  await page.goBack();
  await page.waitForFunction(() => !new URL(location.href).searchParams.has("q") &&
    document.querySelector(".cat-search input[type=search]").value === "");
  assert.equal((await accountView()).get("q"), null);
  await page.goForward();
  await page.waitForFunction(() => document.querySelector(".cat-search input[type=search]").value === "no-matching-target");
  assert.equal((await accountView()).get("q"), "no-matching-target");
  await page.locator(".cat-clear").click();
  await page.waitForFunction(() => document.querySelector("#catalog-results").dataset.month === "");
  await page.locator('[data-focus-key="next"]').click();
  await page.waitForFunction(() => new URL(location.href).searchParams.get("page") === "2");
  assert.equal(await page.locator("#catalog-results").getAttribute("data-catalog"), version);
  assert.equal(await page.evaluate(() => originalNav === document.querySelector("#primary-nav") &&
    originalYear === document.querySelector("#window-year")), true);
  assert.equal(documents.length, 1, "filter actions and history must preserve the document");
  await account.click();
  await page.getByRole("link", {name: "返回工作台"}).click();
  const returned = new URL(page.url()).searchParams;
  assert.equal(returned.get("page"), "2", "Return to the same result page after changing filters");
  assert.equal(returned.get("catalog"), version);
}

async function checkLayout(page) {
  await page.evaluate(() => window.scrollTo(0, 0));
  const identity = page.locator(".topbar__user span");
  const name = await identity.textContent();
  await identity.evaluate(el => { el.textContent = "台站联合观测值班组".repeat(6); });
  for (const width of [1441, 1321, 1161, 991, 860, 390, 320]) {
    await page.setViewportSize({width, height: 900});
    const obstructed = await page.locator(".topbar :is(a,button,select):visible").evaluateAll(controls =>
      controls.filter(control => {
        const rect = control.getBoundingClientRect();
        return !control.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
      }).map(control => control.textContent.trim()));
    assert.deepEqual(obstructed, [], "Top navigation targets must remain reachable at " + width);
    if (width >= 1321) assert.ok(await page.locator("#layout-toggle span").isVisible(),
      "Keep the layout control labelled when there is room for both navigation and station selection");
    const drawings = await page.locator("#primary-nav svg").evaluateAll(icons => icons.map(icon => {
      const ink = icon.getBBox();
      const box = icon.getBoundingClientRect();
      const target = icon.closest("a").getBoundingClientRect();
      return ink.width >= 16 && ink.height >= 16 && box.width >= 16 && box.width <= 17 &&
        box.height === box.width && target.height >= 40;
    }));
    assert.deepEqual(drawings, [true, true, true, true], "Check all four icon footprints at " + width);
  }
  await identity.evaluate((el, text) => { el.textContent = text; }, name);
  await page.setViewportSize({width: 1440, height: 900});
  await page.mouse.move(0, 200);
  const tools = await page.locator(".layout-toggle, .topbar__user, .session-exit").evaluateAll(controls =>
    controls.map(control => {
      const style = getComputedStyle(control);
      return [style.backgroundColor, style.fontSize, style.gap, control.querySelector("svg").getBoundingClientRect().width];
    }));
  assert.equal(tools.length, 3);
  assert.deepEqual(tools[0], tools[1]);
  assert.deepEqual(tools[1], tools[2]);
  assert.equal(tools[0][0], "rgba(0, 0, 0, 0)", "Resting toolbar actions share the shell background");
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

async function checkDayProposals(page, day, coarseStart, localNavigation = false) {
  await page.goto(base.href);
  const result = page.locator("#catalog-results");
  assert.equal(await result.locator('a[href*="tab=proposal"]').count(), 0);
  const picker = page.locator(".cat-coverage-picker");
  const target = await picker.locator("option").filter({hasText: "Ryugu"}).getAttribute("value");
  await picker.locator('select[name="target"]').selectOption(target);
  await picker.locator('input[name="day"]').fill(day);
  await picker.getByRole("button", {name: "查看覆盖"}).click();
  const generate = result.getByRole("button", {name: "生成当天候选方案"});
  await generate.click();
  if (localNavigation) {
    await page.evaluate(() => { window.dayNavigation = true; });
    await result.locator('[data-focus-key="view-windows"]').click();
    await page.waitForURL(url => url.searchParams.get("view") === "windows");
    await result.locator('[data-focus-key="view-proposals"]').click();
    await page.waitForURL(url => url.searchParams.get("view") === "proposals");
    assert.equal(await page.evaluate(() => window.dayNavigation), true);
  }
  await result.locator('.cat-open a').first().click();
  const periods = page.locator(".op-window");
  assert.ok((await periods.textContent()).includes(coarseStart));
  assert.match(await periods.textContent(), /设备准备（UTC）.*积分观测（UTC）.*所需设备占用（UTC）/);
  const proposalURL = page.url();
  await page.getByRole("button", {name: "生成日程变更预览"}).click();
  await page.waitForURL(url => url.searchParams.has("preview"));
  const preview = page.locator("#sec-preview");
  for (const label of ["发布截止（UTC）", "观测窗口结束（UTC）", "预览有效至（UTC）"]) {
    assert.equal(await preview.getByText(label, {exact: true}).isVisible(), true);
  }
  assert.equal(await preview.getByRole("button", {name: "确认并发布新版本"}).isEnabled(), true);
  if (localNavigation) {
    await preview.getByRole("button", {name: "确认并发布新版本"}).click();
    await page.waitForURL(url => url.searchParams.has("version"));
    const version = new URL(page.url()).searchParams.get("version");
    await page.goto(proposalURL);
    const decision = page.locator(".op-decision");
    assert.match(await decision.textContent(), /该方案已在当前日程中/);
    assert.equal(await decision.getByRole("button", {name: "生成日程变更预览"}).isDisabled(), true);
    await decision.getByRole("link", {name: "查看已排日程"}).click();
    await page.waitForURL(url => url.searchParams.get("version") === version && url.hash === "#day-" + day);
    assert.equal(await page.locator("#day-" + day).getByRole("link", {name: "Ryugu"}).count(), 1);
  }
}

async function checkEventWindow(page, noJs) {
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(new URL("/?tab=events", base).href);
  const link = page.locator(".op-message").filter({hasText: "2027 XA1"});
  await page.evaluate(() => { window.initialEventList = document.querySelector(".op-mailbox"); });
  await link.click();
  await page.getByRole("heading", {name: "2027 XA1"}).waitFor();
  assert.equal(await page.evaluate(() => window.initialEventList === document.querySelector(".op-mailbox")), true);

  async function checkSections(view) {
    const source = view.getByRole("region", {name: "来源名义窗口"});
    assert.match(await source.textContent(), /2027-03-12 18:00:00 – 2027-03-12 22:00:00/);
    assert.match(await source.textContent(), /纬度 40.0 °，经度 116.0 °，海拔 100.0 m/);
    const assessment = view.getByRole("region", {name: "本站评估"});
    assert.match(await assessment.textContent(), /参考站址与当前站址一致/);
    assert.match(await assessment.textContent(), /已生成候选方案/);
  }

  await checkSections(page);
  await page.setViewportSize({width: 390, height: 780});
  await checkSections(page);
  const fits = await page.locator(".op-event-section").evaluateAll(nodes => nodes.every(node => node.scrollWidth <= node.clientWidth));
  assert.equal(fits, true);
  await noJs.goto(page.url());
  await checkSections(noJs);

  await page.locator(".op-option").filter({hasText: "300 s"}).click();
  const periods = page.locator(".op-window");
  assert.match(await periods.textContent(), /设备准备（UTC）2027-03-12 17:52:00 – 2027-03-12 18:00:00/);
  assert.match(await periods.textContent(), /所需设备占用（UTC）2027-03-12 17:52:00 – 2027-03-12 18:05:00/);
  assert.match(await periods.textContent(), /事件来源名义窗口（UTC）2027-03-12 18:00:00 – 2027-03-12 22:00:00/);
  const timeFits = await periods.evaluate(node => node.scrollWidth <= node.clientWidth);
  assert.equal(timeFits, true);
  await page.setViewportSize({width: 1440, height: 900});
  assert.equal(await periods.evaluate(node => node.scrollWidth <= node.clientWidth), true);
}

async function main() {
  const browser = await chromium.launch({executablePath: process.env.BEAM_CHROMIUM || undefined});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await login(page);
    await checkCatalogue(page);
    await checkHistory(page);
    await checkLayout(page);
    await checkNarrowUnread(page);
    await page.setViewportSize({width: 390, height: 780});
    await checkDayProposals(page, "2027-01-16", "2027-01-15 23:00:00", true);
    assert.deepEqual(errors, []);

    const noJs = await browser.newPage({javaScriptEnabled: false});
    await login(noJs);
    await noJs.goto(base.href);
    assert.equal(await noJs.locator("#layout-toggle").isVisible(), false);
    await noJs.locator('[data-focus-key="view-windows"]').click();
    assert.match(await noJs.locator("#catalog-results th:nth-child(3)").textContent(), /距离/);
    await checkDayProposals(noJs, "2027-01-17", "2027-01-16 23:00:00");
    await checkEventWindow(page, noJs);
    console.log("Verified catalogue, day proposal previews and event window views with and without JS.");
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
