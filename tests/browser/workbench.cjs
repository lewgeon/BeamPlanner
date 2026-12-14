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
  await page.goto(new URL("/?tab=catalog&view=proposals&track=utility", base).href);
  const version = await page.locator("#catalog-results").getAttribute("data-catalog");
  assert.ok(version, "Load the seeded annual catalogue first");
  assert.equal(await page.getByRole("navigation", {name: "方案分轨"}).count(), 0);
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
    document.querySelector("#catalog-results").textContent.includes("按月或按日查看窗口"));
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
  assert.equal(await page.locator(".cat-pager").count(), 0);
  await monthLinks.first().click();
  await page.waitForFunction(m => document.querySelector("#catalog-results").dataset.month === m, first);
  const headerOffset = () => page.locator("#catalog-results thead").evaluate(head =>
    head.getBoundingClientRect().top - head.closest("#catalog-results").getBoundingClientRect().top);
  const before = await headerOffset();
  await page.locator('[data-focus-key="view-proposals"]').click();
  await page.waitForFunction(() => document.querySelector("#catalog-results thead").textContent.includes("预测信噪比"));
  assert.ok(Math.abs(await headerOffset() - before) <= 1);
  assert.equal(new URL(page.url()).searchParams.has("track"), false);
  await page.locator('[data-focus-key="view-windows"]').click();
  await page.waitForFunction(() => document.querySelector("#catalog-results thead").textContent.includes("最近距离"));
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
  await page.getByRole("link", {name:"设备能力", exact:true}).click();
  await page.getByRole("link", {name:"年度机会目录", exact:true}).click();
  assert.equal(new URL(page.url()).searchParams.get("page"), "2");
  assert.equal(new URL(page.url()).searchParams.get("catalog"), version);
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
  await page.goto(new URL("/?tab=catalog&catalog=missing-version&view=windows", base).href);
  const flash = page.locator(".flash");
  assert.equal(await flash.isVisible(), true);
  await page.locator(".cat-month").first().click();
  await page.waitForURL(url => url.searchParams.has("month"));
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

async function checkDayProposals(page, day, sourceStart, completeFlow = false) {
  await page.goto(base.href);
  const panel = page.getByRole("dialog");
  const result = page.locator("#catalog-results");
  assert.equal(await result.locator('a[href*="tab=proposal"]').count(), 0);
  await page.getByRole("link", {name: "按日期查窗口"}).click();
  const picker = page.locator(".cat-date-picker");
  await picker.getByRole("textbox").fill(day);
  await picker.getByRole("button", {name: "查看当天窗口"}).click();
  const trigger = page.locator('#cat-date-results[data-day="' + day + '"]').getByRole("button", {name: "规划 Ryugu"});
  await trigger.waitFor();
  if (completeFlow) await page.waitForFunction(() => !document.querySelector("#catalog-browser[aria-busy]"));
  const documents = [];
  if (completeFlow) {
    await page.evaluate(() => { window.catalogueBeforePlanning = document.getElementById("catalog-browser"); });
    page.on("request", request => {
      if (request.resourceType() === "document" && request.frame() === page.mainFrame()) documents.push(request.url());
    });
    const endpoint = "**/*view=proposals*";
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    await page.route(endpoint, async route => { await gate; await route.continue(); }, {times: 1});
    let resumeFilter;
    const filterGate = new Promise(resolve => { resumeFilter = resolve; });
    await page.route("**/api/catalog/results?**", async route => {
      await filterGate;
      await route.continue();
    }, {times: 1});
    const filter = page.waitForRequest(r => r.url().includes("/api/catalog/results") && r.url().includes("mode=target"));
    await page.getByRole("link", {name: "按目标查窗口"}).click();
    await filter;
    await trigger.click();
    await page.locator(".cat-plan-link[aria-busy=true]").waitFor();
    assert.equal(await panel.count(), 0);
    resumeFilter();
    release();
  } else {
    await trigger.click();
  }
  await panel.getByRole("heading", {name: "当天候选方案"}).waitFor();
  if (completeFlow) {
    assert.equal(await panel.locator(".planning-close").evaluate(el => el.matches(":focus-visible")), false);
  }
  await panel.getByRole("link", {name: "关闭规划"}).click();
  await panel.waitFor({state: "detached"});
  assert.equal(await picker.getByRole("textbox").inputValue(), day);
  if (completeFlow) {
    assert.deepEqual(documents, []);
    assert.equal(await page.locator("#catalog-browser").evaluate(el => el.matches(":focus-visible")), false);
    assert.ok(await page.evaluate(() => window.catalogueBeforePlanning === document.getElementById("catalog-browser")));
    await trigger.focus();
    await trigger.press("Enter");
    await panel.getByRole("heading", {name: "当天候选方案"}).waitFor();
    await page.keyboard.press("Tab");
    assert.equal(await panel.locator(".planning-close").evaluate(el => el.matches(":focus-visible")), true);
    await page.keyboard.press("Escape");
    await panel.waitFor({state: "detached"});
    assert.equal(await trigger.evaluate(el => el === document.activeElement), true);
  }
  await trigger.click();
  await result.locator("tbody tr").first().waitFor();
  assert.equal(await panel.getByRole("heading", {name: "当天候选方案"}).count(), 1);
  assert.equal(await result.locator("tbody tr").count(), 6);
  assert.deepEqual(await result.getByRole("columnheader").allTextContents(), [
    "观测时段（UTC）", "时长 / s", "日程", "预测信噪比 / dB", "G / nats", "效用 U", "窗口排序依据",
  ]);
  assert.match(await result.locator("tbody tr").first().locator("td").nth(3).innerText(), /^-?\d+\.\d{2}$/);
  assert.equal(await panel.getByRole("navigation", {name: "方案分轨"}).count(), 0);
  if (completeFlow) {
    assert.equal(await panel.evaluate(el => el.matches(":modal")), true);
    assert.equal(await page.evaluate(() => document.activeElement.id), "planning-title");
    const visible = await result.locator("tbody tr").first().evaluate(row => {
      const [period, duration, occupancy] = row.cells;
      return period.getBoundingClientRect().right <= duration.getBoundingClientRect().left &&
        occupancy.getBoundingClientRect().right <= row.closest(".day-plan-table").getBoundingClientRect().right &&
        [...row.cells].every(el => getComputedStyle(el).textAlign === "left");
    });
    assert.ok(visible, "The narrow table shows the clickable period, duration, and schedule status.");
    const screenshotDir = process.env.BEAM_SCREENSHOT_DIR;
    if (screenshotDir) {
      await page.screenshot({path: require("node:path").join(screenshotDir, "planning-candidates-narrow.png")});
      await page.setViewportSize({width: 1440, height: 900});
      await page.screenshot({path: require("node:path").join(screenshotDir, "planning-candidates-wide.png")});
    }
  }
  await result.locator('.cat-open a').first().click();
  const periods = page.locator(".op-window");
  assert.ok((await periods.textContent()).includes(sourceStart));
  assert.match(await periods.textContent(), /设备准备（UTC）.*积分观测（UTC）.*所需设备占用（UTC）/);
  await panel.getByText("质量、收益与成本依据", {exact: true}).click();
  assert.equal(await panel.getByText("预测质量未达标", {exact: true}).isVisible(), true);
  await panel.getByText("质量、收益与成本依据", {exact: true}).click();
  await panel.getByText("查看设备日程", {exact: true}).click();
  const agenda = panel.locator(".op-agenda-disclosure");
  assert.equal(await agenda.evaluate(el => el.open), true);
  assert.match(await agenda.innerText(), /UTC · 已发布日程/);
  if (completeFlow) assert.match(await agenda.innerText(), /2027-01-15 至 2027-01-16/);
  assert.equal(page.context().pages().length, 1);
  await agenda.locator("summary").click();
  if (completeFlow && process.env.BEAM_SCREENSHOT_DIR) {
    await page.screenshot({path: require("node:path").join(process.env.BEAM_SCREENSHOT_DIR, "planning-detail-wide.png")});
  }
  const proposalURL = page.url();
  await page.getByRole("button", {name: "生成日程变更预览"}).click();
  await page.waitForURL(url => url.searchParams.has("preview"));
  const preview = page.locator("#sec-preview");
  for (const label of ["发布截止（UTC）", "观测窗口结束（UTC）", "预览有效至（UTC）"]) {
    assert.equal(await preview.getByText(label, {exact: true}).isVisible(), true);
  }
  assert.equal(await preview.getByRole("button", {name: "确认并发布新版本"}).isEnabled(), true);
  assert.equal(await page.locator("#schedule-view").count(), 0);
  assert.equal(await page.locator('#primary-nav [aria-current="page"]').getAttribute("data-tab"), "catalog");
  if (completeFlow) {
    if (process.env.BEAM_SCREENSHOT_DIR) {
      await page.screenshot({path: require("node:path").join(process.env.BEAM_SCREENSHOT_DIR, "planning-preview-wide.png")});
    }
    await panel.getByRole("link", {name: "返回方案"}).click();
    await panel.getByRole("heading", {name: "核对观测方案"}).waitFor();
    await panel.getByRole("link", {name: "返回当天候选方案"}).click();
    await panel.getByRole("heading", {name: "当天候选方案"}).waitFor();
    assert.equal(await result.locator("tbody tr").count(), 6);
    await page.goBack();
    await panel.getByRole("heading", {name: "核对观测方案"}).waitFor();
    await page.keyboard.press("Escape");
    await panel.waitFor({state: "detached"});
    assert.equal(new URL(page.url()).searchParams.get("mode"), "day");
    assert.equal(await picker.getByRole("textbox").inputValue(), day);
    await trigger.click();
    await result.locator(".cat-open a").first().click();
    await page.getByRole("button", {name: "生成日程变更预览"}).click();
    await preview.getByRole("button", {name: "拒绝此次变更"}).click();
    await panel.getByText("已拒绝此次变更，未发布新的日程版本。", {exact: true}).waitFor();
    assert.equal(await page.locator("#sec-preview, #schedule-view").count(), 0);
    await panel.getByRole("button", {name: "生成日程变更预览"}).click();
    await preview.getByRole("button", {name: "确认并发布新版本"}).waitFor();
    assert.deepEqual(documents, []);
    assert.ok(await page.evaluate(() => window.catalogueBeforePlanning === document.getElementById("catalog-browser")));
    await preview.getByRole("button", {name: "确认并发布新版本"}).click();
    await page.waitForURL(url => url.searchParams.has("version"));
    assert.equal(await page.locator("#sec-items").getByRole("link", {name: "Ryugu"}).count(), 1);
    assert.equal(await panel.count(), 0);
    await page.goto(proposalURL);
    const decision = page.locator(".op-decision");
    assert.match(await decision.textContent(), /该方案已在当前日程中/);
    assert.equal(await decision.getByRole("button", {name: "生成日程变更预览"}).isDisabled(), true);
    await page.getByText("查看设备日程", {exact: true}).click();
    assert.match(await panel.locator(".op-agenda-disclosure").innerText(), /Ryugu.*本方案/s);
    await panel.getByRole("link", {name: "返回当天候选方案"}).click();
    await result.locator("tbody tr").first().waitFor();
    assert.equal(await result.getByText("已排", {exact: true}).count(), 1);
    assert.equal(await result.getByText("冲突", {exact: true}).count(), 2);
    await result.locator("tr").filter({hasText:"冲突"}).getByRole("link").first().click();
    await panel.getByText("设备占用与「Ryugu」重叠。已拒绝该时段，请为同一目标另选空档。", {exact: true}).waitFor();
    assert.equal(await panel.getByRole("button", {name: "生成日程变更预览"}).isDisabled(), true);
    await page.goto(new URL("/?tab=catalog&mode=target", base).href);
    const scheduledDates = page.locator(".cat-scheduled-dates");
    await scheduledDates.locator("summary").click();
    await scheduledDates.getByRole("link", {name: day + "，1 项已排观测"}).click();
    const dailySchedule = page.locator('#cat-date-results[data-day="' + day + '"] .cat-day-agenda');
    await dailySchedule.locator("summary").click();
    await dailySchedule.getByText("Ryugu", {exact: true}).waitFor();
  }
}

async function checkTargetPlanningReturn(page) {
  await page.goto(base.href);
  const search = page.getByRole("searchbox", {name: "名称或编号"});
  await search.fill("Ryugu");
  await search.press("Enter");
  await page.waitForURL(url => url.searchParams.get("q") === "Ryugu");
  await page.getByRole("heading", {name: "Ryugu", exact: true}).waitFor();
  const month = page.getByRole("navigation", {name: "窗口图时间尺度"}).getByRole("link", {name: "按月"});
  if (await month.count()) await month.click();
  await page.waitForURL(url => url.searchParams.has("chart_month"));
  const query = new URL(page.url()).searchParams;
  const disclosure = page.locator(".cat-window-list");
  if (!(await disclosure.evaluate(el => el.open))) await disclosure.locator("summary").click();
  await disclosure.locator(".cat-plan-link").first().click();
  const panel = page.getByRole("dialog");
  await panel.getByRole("link", {name: "关闭规划"}).click();
  await panel.waitFor({state: "detached"});
  assert.equal(await search.inputValue(), "Ryugu");
  assert.equal(await disclosure.evaluate(el => el.open), true);
  assert.equal(new URL(page.url()).searchParams.get("catalog"), query.get("catalog"));
  assert.equal(new URL(page.url()).searchParams.get("chart_month"), query.get("chart_month"));
  assert.equal(await page.getByRole("dialog").count(), 0);
  await disclosure.locator(".cat-plan-link").first().click();
  await panel.getByRole("heading", {name: "当天候选方案"}).waitFor();
  await page.reload();
  await panel.getByRole("heading", {name: "当天候选方案"}).waitFor();
  await page.goBack();
  await panel.waitFor({state: "detached"});
  assert.equal(await search.inputValue(), "Ryugu");
}

async function checkPlanningDuringHistory(page) {
  await page.goto(base.href);
  await page.getByRole("link", {name: "按日期查窗口"}).click();
  const picker = page.locator(".cat-date-picker");
  for (const date of ["2027-01-16", "2027-01-17"]) {
    await picker.getByRole("textbox").fill(date);
    await picker.getByRole("button", {name: "查看当天窗口"}).click();
    await page.locator('#cat-date-results[data-day="' + date + '"]').waitFor();
    await page.waitForFunction(() => !document.querySelector("#catalog-browser[aria-busy]"));
  }
  let resume;
  const gate = new Promise(resolve => { resume = resolve; });
  await page.route("**/api/catalog/results?**", async route => { await gate; await route.continue(); }, {times: 1});
  const returning = page.waitForRequest(r => r.url().includes("/api/catalog/results") && r.url().includes("day=2027-01-16"));
  await page.goBack();
  await returning;
  await page.locator('#cat-date-results[data-day="2027-01-17"]').getByRole("button", {name: "规划 Ryugu"}).click();
  assert.equal(await page.getByRole("dialog").count(), 0);
  resume();
  await page.locator('#cat-date-results[data-day="2027-01-16"]').waitFor();
}

async function checkCoverageForm(page) {
  await page.goto(base.href);
  await page.getByRole("link", {name:"按日期查窗口"}).click();
  const picker = page.locator(".cat-date-picker");
  const day = picker.getByRole("textbox");
  await day.fill("");
  await picker.getByRole("button", {name:"查看当天窗口"}).click();
  assert.equal(await picker.locator("#cat-date-error").textContent(), "请输入观测日期。");
  await day.fill("2027-02-30");
  await picker.getByRole("button", {name:"查看当天窗口"}).click();
  await page.waitForURL(url => url.searchParams.get("day") === "2027-02-30");
  assert.match(await picker.locator("#cat-date-error").textContent(), /有效的 UTC 日期/);
  assert.equal(await day.inputValue(), "2027-02-30");
  await day.fill("2027-01-16");
  await picker.getByRole("button", {name:"查看当天窗口"}).click();
  await page.locator('#cat-date-results[data-day="2027-01-16"]').waitFor();
  assert.equal(await picker.locator("#cat-date-error").count(), 0);
  assert.match(await page.locator("#cat-date-results h2").textContent(), /个可见目标/);
}

async function checkPrototypeViews(page) {
  await page.goto(base.href);
  await page.getByRole("navigation", {name:"选择目标"}).getByRole("link", {name:/Eros/}).click();
  await page.getByRole("heading", {name:"Eros", exact:true}).waitFor();
  assert.equal(await page.locator(".cat-window-list").count(), 0);
  assert.ok(await page.locator(".cat-window-table tbody tr").count() > 15);
  await page.getByRole("navigation", {name:"选择目标"}).getByRole("link", {name:/Ryugu/}).click();
  await page.getByRole("heading", {name:"Ryugu", exact:true}).waitFor();
  const summary = await page.locator(".cat-target-coverage").innerText();
  assert.match(summary, /365 个可见日/);
  assert.match(summary, /全年可用/);
  assert.match(summary, /2027-01-01 至 2027-12-31/);
  const disclosure = page.locator(".cat-window-list");
  assert.equal(await disclosure.evaluate(el => el.open), false);
  await disclosure.locator("summary").click();
  const firstWindow = disclosure.locator("tbody .table__mono").first();
  assert.match(await firstWindow.innerText(), /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}–/);
  assert.equal(await firstWindow.locator("small").count(), 0);
  const tableHead = disclosure.getByRole("columnheader", {name:/可见窗口/});
  assert.equal(await tableHead.evaluate(el => getComputedStyle(el).backgroundColor), "rgb(255, 255, 255)");
  await page.evaluate(() => { window.catalogueDocument = document; });
  const scale = page.getByRole("navigation", {name:"窗口图时间尺度"});
  await scale.getByRole("link", {name:"按月"}).click();
  await page.waitForURL(url => url.searchParams.has("chart_month"));
  assert.ok(await page.evaluate(() => window.catalogueDocument === document));
  const canvas = page.locator("#catalog-chart");
  assert.equal(await canvas.getAttribute("data-month-url"), "");
  await scale.getByRole("link", {name:"全年", exact:true}).click();
  await page.waitForURL(url => !url.searchParams.has("chart_month"));
  await canvas.focus();
  await canvas.press("Enter");
  await page.waitForURL(url => url.searchParams.has("chart_month"));
  assert.ok(await page.evaluate(() => window.catalogueDocument === document && document.activeElement.id === "catalog-chart"));
  const month = new URL(page.url()).searchParams.get("chart_month");
  await page.getByRole("link", {name:"下个月"}).click();
  await page.waitForURL(url => url.searchParams.get("chart_month") !== month);
  const nextMonth = new URL(page.url()).searchParams.get("chart_month");
  assert.equal(await disclosure.evaluate(el => el.open), true);
  await page.getByRole("link", {name:"设备日程", exact:true}).click();
  await page.getByRole("link", {name:"年度机会目录", exact:true}).click();
  assert.equal(new URL(page.url()).searchParams.get("chart_month"), nextMonth);
  await page.getByRole("heading", {name:"Ryugu", exact:true}).waitFor();
  assert.equal(await disclosure.evaluate(el => el.open), true);
  await disclosure.locator("summary").click();
  await page.getByRole("link", {name:"设备日程", exact:true}).click();
  await page.getByRole("link", {name:"年度机会目录", exact:true}).click();
  assert.equal(await disclosure.evaluate(el => el.open), false);
  await page.getByRole("link", {name:"按日期查窗口"}).click();
  await page.locator(".cat-date-picker input[name=day]").fill("2027-01-16");
  await page.getByRole("button", {name:"查看当天窗口"}).click();
  const row = page.locator(".cat-timeline-row").filter({hasText:"Ryugu"});
  await row.waitFor();
  await page.getByRole("link", {name:"按目标查窗口"}).click();
  await page.getByRole("heading", {name:"Ryugu", exact:true}).waitFor();
  await page.getByRole("link", {name:"按日期查窗口"}).click();
  await row.waitFor();
  assert.equal(await page.locator(".cat-date-picker input[name=day]").inputValue(), "2027-01-16");
  await page.locator(".cat-date-picker input[name=day]").fill("2027-02-30");
  await page.getByRole("button", {name:"查看当天窗口"}).click();
  await page.locator("#cat-date-error").waitFor();
  await page.getByRole("link", {name:"设备能力", exact:true}).click();
  await page.getByRole("link", {name:"年度机会目录", exact:true}).click();
  await row.waitFor();
  assert.equal(await page.locator(".cat-date-picker input[name=day]").inputValue(), "2027-01-16");
  const disclosureTitle = page.locator("#catalog-coverage summary");
  await disclosureTitle.scrollIntoViewIfNeeded();
  const summaryBox = await disclosureTitle.boundingBox();
  await page.mouse.click(summaryBox.x + 75, summaryBox.y + summaryBox.height / 2, {clickCount:2});
  assert.equal(await page.evaluate(() => getSelection().toString()), "");
  assert.equal(await row.locator(".cat-daily-track").count(), 1);
  assert.equal(await row.locator(".cat-daily-segment").count(), 2);
  for (const width of [1440, 390, 320]) {
    await page.setViewportSize({width, height:900});
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    const aligned = await row.evaluate(el => {
      const positions = [...el.querySelectorAll(".cat-daily-time")].map(time => {
        const range = document.createRange();
        range.setStart(time.firstChild, 2);
        range.setEnd(time.firstChild, 3);
        const box = range.getBoundingClientRect();
        return box.left + box.width / 2;
      });
      const endpoints = [...el.querySelectorAll(".cat-daily-segment")].flatMap(bar => {
        const box = bar.getBoundingClientRect();
        return [box.left, box.right];
      });
      return positions.every((position, i) => Math.abs(position - endpoints[i]) < .6);
    });
    assert.ok(aligned, "Daily endpoints aligned at " + width);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
}

async function checkScheduleYear(page) {
  await page.setViewportSize({width:1920, height:1000});
  await page.goto(new URL("/?tab=schedule&agenda_day=2027-01-16&agenda_layout=numbered", base).href);
  const calendar = page.locator("#sec-calendar");
  const square = await calendar.locator('[data-day="2027-01-16"]').boundingBox();
  assert.ok(Math.abs(square.width - square.height) <= 1, "Numbered calendar cells must remain square on wide screens");
  assert.ok(square.width <= 30);
  const swatch = calendar.locator(".op-legend .op-level-0");
  const swatchBox = await swatch.boundingBox();
  assert.equal(swatchBox.width, swatchBox.height);
  const swatchFill = () => swatch.evaluate(el => getComputedStyle(el).backgroundColor);
  const idleFill = await swatchFill();
  await swatch.hover();
  assert.equal(await swatchFill(), idleFill);
  assert.notEqual(await swatch.evaluate(el => getComputedStyle(el).cursor), "pointer");
  const agenda = page.locator("#sec-items");
  assert.deepEqual(await agenda.getByRole("columnheader").allTextContents(), ["任务", "起止（UTC）", "类型", "锁定状态"]);
  assert.equal(await agenda.getByRole("columnheader").first().evaluate(el => getComputedStyle(el).backgroundColor), "rgb(255, 255, 255)");
  assert.ok(await agenda.getByRole("link", {name:"Ryugu"}).isVisible());
  assert.equal(await agenda.locator(".op-agenda-kind").first().textContent(), "观测");
  assert.match(await agenda.locator(".table__mono").first().textContent(), /^\d\d:\d\d:\d\d–\d\d:\d\d:\d\d$/);
  assert.doesNotMatch(await page.locator("#sec-history").innerText(), /sch-/);
  assert.deepEqual(await agenda.locator("tbody tr").first().locator("td").evaluateAll(
    cells => cells.map(cell => getComputedStyle(cell).textAlign)), ["left", "left", "right", "right"]);
  for (const width of [390, 320]) {
    await page.setViewportSize({width, height:900});
    const fits = await calendar.locator(".op-mini-month").first().evaluate(month => {
      const bounds = month.getBoundingClientRect();
      const cells = [...month.querySelectorAll("a.op-day")].map(cell => cell.getBoundingClientRect());
      return cells.every((cell, index) => cell.right <= bounds.right + .5 &&
        (cells[index + 1]?.top !== cell.top || cell.right <= cells[index + 1].left));
    });
    assert.ok(fits, "Numbered calendar days overlap at " + width);
  }
  await page.setViewportSize({width:1440, height:900});
  await calendar.getByRole("link", {name:"按月矩阵"}).click();
  await page.locator("#sec-calendar.op-matrix").waitFor();
  const day = calendar.locator('[data-day="2027-01-16"]');
  await day.click();
  await page.waitForURL(url => url.searchParams.get("remember") === "day");
  await page.waitForFunction(() => document.activeElement.id === "sec-items");
  assert.equal(await day.getAttribute("aria-current"), "date");
  assert.equal(await day.evaluate(el => getComputedStyle(el).outlineColor), "rgb(25, 56, 75)");
  await calendar.getByRole("link", {name:"下一年"}).click();
  await page.waitForURL(url => url.searchParams.get("agenda_year") === "2028");
  assert.equal(await calendar.locator('[aria-current="date"]').count(), 0);
  assert.match(await page.locator("#sec-items h2").textContent(), /^2027-01-16 UTC/);
  await page.getByRole("link", {name:"年度机会目录", exact:true}).click();
  await page.getByRole("link", {name:"设备日程", exact:true}).click();
  assert.match(await calendar.locator(".op-year-controls").textContent(), /2028 年/);
  await calendar.getByRole("link", {name:"上一年"}).click();
  await page.waitForURL(url => url.searchParams.get("agenda_year") === "2027");
  assert.equal(await day.getAttribute("aria-current"), "date");
  await day.hover();
  assert.match(await page.locator(".workbench-tip").textContent(), /2027-01-16 UTC/);
  const reopened = await page.context().newPage();
  await reopened.goto(new URL("/?tab=schedule", base).href);
  assert.equal(await reopened.locator(".op-matrix [aria-current=date]").getAttribute("data-day"), "2027-01-16");
  await reopened.close();
  if (process.env.BEAM_SCREENSHOT_DIR) {
    await page.mouse.move(0, 0);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({path: require("node:path").join(process.env.BEAM_SCREENSHOT_DIR, "schedule-matrix.png"), fullPage:true});
  }
  await calendar.getByRole("link", {name:"回到今天"}).click();
  await page.waitForFunction(() => document.activeElement.id === "calendar-today");
  assert.equal(await page.evaluate(() => document.activeElement.id), "calendar-today");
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
    const assessment = view.getByRole("region", {name: "本站评估"});
    assert.match(await assessment.textContent(), /本站窗口（UTC）2027-03-12 18:00:00–22:00:00/);
    assert.match(await assessment.textContent(), /最大仰角58.4°/);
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
  await periods.waitFor();
  const eventId = new URL(page.url()).searchParams.get("from_event");
  assert.ok(eventId);
  await page.getByRole("heading", {name: "能力适配"}).waitFor();
  await page.getByRole("heading", {name: "预测质量与成本"}).waitFor();
  assert.equal(await page.getByText("仅名义/假设下可能适配", {exact: true}).count(), 0);
  assert.match(await periods.textContent(), /设备准备（UTC）2027-03-12 17:52:00–18:00:00/);
  assert.match(await periods.textContent(), /所需设备占用（UTC）2027-03-12 17:52:00–18:05:00/);
  assert.match(await periods.textContent(), /方案计算窗口（UTC）2027-03-12 18:00:00–22:00:00/);
  const timeFits = await periods.evaluate(node => node.scrollWidth <= node.clientWidth);
  assert.equal(timeFits, true);
  await page.setViewportSize({width: 1440, height: 900});
  assert.equal(await periods.evaluate(node => node.scrollWidth <= node.clientWidth), true);
  await page.getByRole("button", {name: "生成日程变更预览"}).click();
  const preview = page.getByRole("dialog", {name: "日程变更预览"});
  await preview.getByRole("link", {name: "返回巡天事件"}).click();
  assert.equal(new URL(page.url()).searchParams.get("event"), eventId);
  await page.locator("#sec-selected #selected-title").getByText("2027 XA1", {exact: true}).waitFor();
}

async function main() {
  const browser = await chromium.launch({executablePath: process.env.BEAM_CHROMIUM || undefined});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 900}});
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await login(page);
    await checkCatalogue(page);
    await checkHistory(page);
    await checkLayout(page);
    await checkNarrowUnread(page);
    await page.setViewportSize({width: 390, height: 780});
    await checkCoverageForm(page);
    await checkPrototypeViews(page);
    await checkTargetPlanningReturn(page);
    await checkPlanningDuringHistory(page);
    await page.setViewportSize({width: 320, height: 780});
    await checkDayProposals(page, "2027-01-16", "2027-01-15 22:55:00", true);
    await checkScheduleYear(page);
    assert.deepEqual(errors, []);

    const noJs = await browser.newPage({javaScriptEnabled: false});
    await login(noJs);
    await noJs.goto(base.href);
    assert.equal(await noJs.locator("#layout-toggle").isVisible(), false);
    await checkCoverageForm(noJs);
    await noJs.getByRole("link", {name:"按目标查窗口"}).click();
    assert.match(await noJs.locator(".cat-panel th").first().textContent(), /可见窗口/);
    await checkDayProposals(noJs, "2027-01-17", "2027-01-16 22:46:00");
    await checkEventWindow(page, noJs);
    console.log("Verified catalogue, day proposal previews and event window views with and without JS.");
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
