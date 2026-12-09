// Run with Node and Playwright. Optional argument: directory for review screenshots.
// The fixture chooses its own loopback port and database; it never connects to a running installation.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {randomBytes} = require("node:crypto");
const {once} = require("node:events");
const fs = require("node:fs/promises");
const path = require("node:path");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright");

const root = path.resolve(__dirname, "../..");
const desktop = {width: 1440, height: 900};
const mobile = {width: 390, height: 844};

const fixture = `
import os, sys
from http.server import ThreadingHTTPServer
sys.path.insert(0, "src")
from app.server import BeamHandler, prepare_database
from beamplanner.auth import create_user
from beamplanner.config import StartupConfig
from beamplanner.storage import session
settings = StartupConfig(sys.argv[1]).settings()
prepare_database(settings)
with session(settings.db_path) as db:
    create_user(db, "station_admin", os.environ["BEAM_TEST_PASSWORD"], role="admin", display_name="平台运维")
BeamHandler.settings = settings
with ThreadingHTTPServer(("127.0.0.1", 0), BeamHandler) as server:
    print(server.server_port, flush=True)
    server.serve_forever()
`;

// Poll via fresh evaluate so a submit navigation can't strand the wait (waitForFunction races it).
async function waitForCondition(page, condition, timeout = 30000) {
  const deadline = Date.now() + timeout;
  for (;;) {
    try {
      if (await page.evaluate(condition)) return;
    } catch (error) {
      // Retry only on navigation context loss; rethrow real failures so a crash isn't masked as a timeout.
      if (!/Execution context was destroyed|Cannot find context/.test(error.message)) throw error;
    }
    if (Date.now() >= deadline) throw new Error(`waitForCondition timed out after ${timeout}ms`);
    await new Promise(resolve => setTimeout(resolve, 50));
  }
}

async function snapshot(page, folder, name) {
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.evaluate(() => document.fonts.ready);
  const layout = page.viewportSize().width === desktop.width ? "desktop" : "narrow";
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  assert.ok(overflow <= 1, name + " exceeds the " + layout + " viewport by " + overflow + " px");
  if (folder) await page.screenshot({path: path.join(folder, name + "-" + layout + ".png")});
}

async function login(page, base, username, password) {
  await page.goto(base + "/login");
  await page.locator("input[name=username]").fill(username);
  await page.locator("input[name=password]").fill(password);
  await page.getByRole("button", {name: "登录", exact: true}).click();
}

async function checkLoginErrors(page, base, folder) {
  await page.goto(base + "/login");
  const submit = page.getByRole("button", {name: "登录", exact: true});
  const username = page.locator("#login-user");
  const password = page.locator("#login-password");
  const panel = page.locator(".login__panel");
  const geometry = () => Promise.all([panel, username, password, submit].map(el => el.boundingBox()));
  const initial = await geometry();
  const box = initial[0], viewport = page.viewportSize();
  assert.ok(Math.abs(box.x + box.width / 2 - viewport.width / 2) <= 1);
  assert.ok(Math.abs(box.y + box.height / 2 - viewport.height / 2) <= 1);
  await page.keyboard.press("Tab");
  assert.equal(await username.evaluate(el => el === document.activeElement), true);
  await username.fill("typed-name");
  for (const [link, selector, contact, address] of [
    ["忘记密码？", "#recover-account", "台站运维人员", "operations@example.test"],
    ["如何开通账号？", "#open-account", "平台管理员", "planning@example.test"],
  ]) {
    const help = page.locator(selector);
    assert.equal(await help.isVisible(), false);
    await page.getByText(link, {exact: true}).click();
    await help.waitFor();
    assert.match(await help.innerText(), new RegExp(contact));
    assert.ok((await help.getByRole("link", {name: address}).getAttribute("href")).startsWith("mailto:" + address + "?subject="));
    assert.deepEqual(await geometry(), initial);
    const helpBox = await help.boundingBox();
    assert.ok(helpBox.x >= 0 && helpBox.x + helpBox.width <= viewport.width + 1);
    if (selector === "#recover-account" && await help.getAttribute("popover") !== null) {
      await page.keyboard.press("Escape");
    } else {
      await help.getByText("返回登录", {exact: true}).click();
    }
    assert.equal(await help.isVisible(), false);
    assert.equal(await username.inputValue(), "typed-name");
  }
  // Stress the return link with the maximum mailbox length on a short display.
  await page.setViewportSize(viewport.width >= 1000 ? {width: 390, height: 320} : {width: 320, height: 350});
  const recovery = page.locator("#recover-account");
  const addressLink = recovery.locator('a[href^="mailto:"]');
  const originalAddress = await addressLink.textContent();
  const longAddress = "r".repeat(64) + "@" + ["a".repeat(63), "b".repeat(63), "c".repeat(61)].join(".");
  await addressLink.evaluate((el, address) => { el.textContent = address; }, longAddress);
  await page.locator("#recover-link").click();
  const shortBox = await recovery.boundingBox();
  assert.ok(shortBox.y >= 0 && shortBox.y + shortBox.height <= page.viewportSize().height);
  await recovery.getByText("返回登录", {exact: true}).click();
  assert.equal(await recovery.isVisible(), false);
  assert.equal(await username.inputValue(), "typed-name");
  await addressLink.evaluate((el, address) => { el.textContent = address; }, originalAddress);
  await page.setViewportSize(viewport);
  await page.evaluate(() => scrollTo(0, 0));
  await username.fill("");
  await submit.click();
  assert.equal(await username.getAttribute("aria-invalid"), "true");
  assert.equal(await password.getAttribute("aria-invalid"), "true");
  assert.deepEqual(await geometry(), initial);
  await page.emulateMedia({forcedColors: "active"});
  const focus = await username.evaluate(el => {
    const css = getComputedStyle(el);
    return [el === document.activeElement, css.outlineStyle, css.outlineOffset, css.outlineWidth];
  });
  assert.deepEqual(focus, [true, "solid", "-2px", "2px"]);
  await page.emulateMedia({forcedColors: "none"});
  await username.fill("station_admin");
  await submit.click();
  await waitForCondition(page, () => document.activeElement?.id === "login-password", 5000);
  assert.deepEqual(await geometry(), initial);
  await password.fill("intentionally-wrong");
  await submit.click();
  await page.getByText(/用户名或密码不正确/).waitFor();
  assert.equal(await username.inputValue(), "station_admin");
  assert.equal(await password.inputValue(), "");
  assert.deepEqual(await geometry(), initial);
  await snapshot(page, folder, "login-error");
  const requests = [];
  page.on("request", req => { if (req.isNavigationRequest()) requests.push(req.method()); });
  await page.reload();
  assert.ok(requests.includes("GET") && !requests.includes("POST"));
  assert.equal(await page.getByText(/用户名或密码不正确/).count(), 0);
  assert.deepEqual(await geometry(), initial);
  await username.fill("观测员");
  await password.fill("intentionally-wrong");
  await submit.click();
  await page.getByText(/用户名只允许英文字母、数字、下划线、连字符/).waitFor();
  assert.equal(await username.getAttribute("aria-invalid"), "true");
  assert.equal(await username.inputValue(), "观测员");
  assert.equal(await password.inputValue(), "");
  const attemptedName = "throttle-" + randomBytes(6).toString("hex");
  const csrf = await page.locator("input[name=csrf]").inputValue();
  for (let i = 0; i < 10; i++) {
    const rejected = await page.request.post(base + "/actions/login", {
      form: {csrf, username: attemptedName, password: "incorrect"},
    });
    assert.equal(rejected.status(), 422);
  }
  await username.fill(attemptedName);
  await password.fill("incorrect");
  await submit.click();
  await page.getByText(/登录尝试过于频繁/).waitFor();
  assert.deepEqual(await geometry(), initial);
  await page.reload();
}

async function checkEdgeReveal(page, base, scriptsEnabled) {
  if (!/msedge\.exe$/i.test(process.env.BEAM_CHROMIUM || "")) return;
  await page.goto(base + "/login");
  const password = page.locator("#login-password");
  await password.click();
  await password.pressSequentially("test-only");
  // The built-in eye lives inside Edge's user-agent shadow tree.
  const cdp = await page.context().newCDPSession(page);
  try {
    await cdp.send("DOM.enable");
    await cdp.send("CSS.enable");
    const {root} = await cdp.send("DOM.getDocument", {depth: -1, pierce: true});
    function revealNode(node) {
      if (node.attributes?.includes("-ms-reveal")) return node;
      for (const child of [...(node.children || []), ...(node.shadowRoots || [])]) {
        const match = revealNode(child);
        if (match) return match;
      }
    }
    const reveal = revealNode(root);
    assert.ok(reveal, "Expected Edge's native password reveal control");
    const {computedStyle} = await cdp.send("CSS.getComputedStyleForNode", {nodeId: reveal.nodeId});
    assert.equal(computedStyle.find(style => style.name === "display").value === "none", scriptsEnabled);
    assert.equal(await page.getByRole("button", {name: "显示密码"}).isVisible(), scriptsEnabled);
  } finally {
    await cdp.detach();
  }
}

async function checkAdminNavigation(page, folder, viewport) {
  const nav = page.locator("#primary-nav");
  const links = nav.getByRole("link");
  const boxes = await links.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().width));
  assert.equal(boxes.length, 3);
  assert.ok(Math.max(...boxes) - Math.min(...boxes) <= 1, "All admin tabs use the same width");
  const layout = page.locator("#layout-toggle");
  if (viewport.width < 860) {
    assert.equal(await layout.isVisible(), false);
    return;
  }
  await layout.focus();
  await page.keyboard.press("Space");
  await nav.getByRole("link", {name: "操作记录"}).click();
  assert.equal(await layout.getAttribute("aria-pressed"), "true");
  for (const width of [860, 900, 990, viewport.width]) {
    await page.setViewportSize({...viewport, width});
    const rail = await nav.boundingBox();
    const main = await page.locator("main").boundingBox();
    assert.ok(rail.x + rail.width <= main.x + 1);
    const rows = await links.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
    assert.ok(rows.slice(1).every((row, index) => row.top >= rows[index].bottom && row.left === rows[0].left),
      "Every admin destination has its own row in the side navigation at " + width);
  }
  await snapshot(page, folder, "admin-side");
  await layout.click();
  await nav.getByRole("link", {name: "账号", exact: true}).click();
  assert.equal(await layout.getAttribute("aria-pressed"), "false");
}

async function checkAccounts(browser, base, password, folder, viewport) {
  const admin = await browser.newPage({viewport});
  const member = await browser.newPage({viewport});
  const errors = [];
  for (const page of [admin, member]) {
    page.setDefaultTimeout(8000);
    page.on("pageerror", error => errors.push(error.message));
    page.on("response", response => {
      if (new URL(response.url()).pathname.startsWith("/static/") && response.status() >= 400) {
        errors.push("Missing asset: " + response.url());
      }
    });
  }
  await checkEdgeReveal(admin, base, true);
  await checkLoginErrors(admin, base, folder);
  await snapshot(admin, folder, "login");
  await admin.getByRole("button", {name: "显示密码"}).click();
  assert.equal(await admin.locator("input[name=password]").getAttribute("type"), "text");
  await admin.getByRole("button", {name: "隐藏密码"}).click();
  assert.equal(await admin.locator("input[name=password]").getAttribute("type"), "password");
  await login(admin, base, "station_admin", password);
  await admin.getByRole("heading", {name: "账号管理"}).waitFor();
  await checkAdminNavigation(admin, folder, viewport);
  for (const name of ["observer_lin", "observer_lyu"]) {
    await admin.locator("summary").filter({hasText: "创建业务账号"}).click();
    const form = admin.locator('form[action="/actions/admin_create_user"]');
    await form.locator('[name="username"]').fill(name);
    await form.locator('[name="display_name"]').fill("值班调度员");
    await form.locator('[name="password"]').fill(password);
    await form.getByRole("button", {name: "创建账号"}).click();
    await admin.locator("tr").filter({hasText: name}).waitFor();
  }
  assert.equal(await admin.locator("tbody tr").filter({hasText: "值班调度员"}).count(), 2);
  assert.equal(await admin.locator("tr").filter({hasText: "station_admin"}).locator("form, details").count(), 0);
  await snapshot(admin, folder, "accounts");
  await admin.locator("summary").filter({hasText: "创建业务账号"}).click();
  const draft = admin.locator('[action="/actions/admin_create_user"]');
  await draft.locator("[name=username]").fill("observer_lin");
  await admin.getByRole("link", {name: /^已禁用/}).click();
  await waitForCondition(admin, () => document.querySelector('[action="/actions/admin_create_user"] [name=status_filter]').value === "disabled");
  assert.equal(await draft.locator("[name=username]").inputValue(), "observer_lin");
  await draft.locator("[name=password]").fill(password);
  await draft.getByRole("button", {name: "创建账号"}).click();
  assert.match(await admin.locator(".admin-filters [aria-current]").innerText(), /已禁用/);
  assert.equal(await draft.locator("[name=username]").inputValue(), "observer_lin");
  assert.equal(await draft.locator("[name=password]").inputValue(), "");

  await login(member, base, "observer_lin", password);
  await member.getByRole("heading", {name: "设置新密码"}).waitFor();
  await snapshot(member, folder, "first-password");
  await member.locator("input[name=new_password]").fill(password + "-personal");
  await member.locator("input[name=confirm_password]").fill(password + "-personal");
  await member.getByRole("button", {name: "保存并继续"}).click();
  await member.getByRole("heading", {name: "建立观测站"}).waitFor();
  const frequency = member.locator("input[name=frequency_ghz]");
  assert.equal(await frequency.inputValue(), "");
  await snapshot(member, folder, "onboarding");
  await frequency.fill("7.81");
  await member.getByRole("button", {name: "用示例补全空项"}).click();
  assert.equal(await frequency.inputValue(), "7.81");
  assert.notEqual(await member.locator("input[name=latitude_deg]").inputValue(), "");

  await admin.getByRole("link", {name: "工作区", exact: true}).click();
  await admin.locator("summary").filter({hasText: "创建工作区"}).click();
  const create = admin.locator('form[action="/actions/admin_create_workspace"]');
  await create.locator("input[name=name]").fill("月面与近地目标观测站");
  const owners = create.locator("select[name=owner]");
  const choices = await owners.locator("option").allTextContents();
  assert.ok(choices.some(text => text.includes("值班调度员") && text.includes("observer_lin")));
  assert.ok(choices.some(text => text.includes("值班调度员") && text.includes("observer_lyu")));
  assert.ok(!choices.some(text => text.includes("station_admin")));
  await owners.selectOption("observer_lyu");
  await create.getByRole("button", {name: "创建工作区"}).click();
  const space = admin.locator(".admin-workspace").filter({hasText: "月面与近地目标观测站"});
  const expandSpace = async () => {
    if (await space.getAttribute("open") === null) await space.locator(":scope > summary").click();
  };
  const manageMembers = space.locator(":scope > summary");
  await manageMembers.dblclick();
  assert.equal(await admin.evaluate(() => window.getSelection().toString()), "");
  await manageMembers.locator(".admin-workspace-name").dblclick();
  assert.equal(await admin.evaluate(() => window.getSelection().toString()), "");
  await expandSpace();
  const add = space.locator('form[action="/actions/admin_add_member"]');
  const newMember = add.locator("select[name=username]");
  if (await newMember.evaluate(el => getComputedStyle(el).appearance === "base-select")) {
    await newMember.click();
    assert.equal(await newMember.evaluate(el => el.matches(":open")), true);
    if (folder) {
      const size = viewport.width === desktop.width ? "desktop" : "narrow";
      await admin.screenshot({path: path.join(folder, "member-picker-" + size + ".png")});
    }
    await newMember.locator('option[value="observer_lin"]').click();
    const role = add.locator("select[name=role]");
    await role.focus();
    await role.press("Space");
    assert.equal(await role.evaluate(el => el.matches(":open")), true);
    await admin.keyboard.press("End");
    await admin.keyboard.press("Enter");
    assert.equal(await role.inputValue(), "owner");
    await role.selectOption("member");
  } else {
    await newMember.selectOption("observer_lin");
  }
  await add.getByRole("button", {name: "添加成员"}).click();
  const stationMember = space.locator("li").filter({hasText: "observer_lin"});
  await stationMember.waitFor();
  const memberName = stationMember.locator(":scope > span").first();
  await memberName.scrollIntoViewIfNeeded();
  const word = await memberName.evaluate(el => {
    const text = el.firstChild;
    const range = document.createRange();
    const start = text.textContent.indexOf("值班调度员");
    range.setStart(text, start);
    range.setEnd(text, start + 5);
    const box = range.getBoundingClientRect();
    return {x: box.x, end: box.right, y: box.y + box.height / 2};
  });
  await admin.mouse.move(word.x + 1, word.y);
  await admin.mouse.down();
  await admin.mouse.move(word.end - 1, word.y, {steps: 6});
  await admin.mouse.up();
  assert.equal(await admin.evaluate(() => window.getSelection().toString()), "值班调度员");
  await admin.evaluate(() => window.getSelection().removeAllRanges());
  await snapshot(admin, folder, "workspaces");
  const savedSpace = new URL(admin.url()).searchParams.get("expanded");
  assert.ok(savedSpace);
  await admin.getByRole("link", {name: /账号设置/}).click();
  await admin.getByRole("link", {name: "返回平台管理"}).click();
  assert.equal(new URL(admin.url()).searchParams.get("expanded"), savedSpace);
  assert.notEqual(await space.getAttribute("open"), null);

  await member.goto(base + "/");
  await member.getByRole("heading", {name: "年度机会目录"}).waitFor();
  if (viewport.width === desktop.width) {
    const tools = member.locator(".shell-tools");
    const layout = tools.locator("#layout-toggle");
    const identity = tools.getByRole("link", {name: /账号设置/});
    const logout = tools.getByRole("button", {name: "退出登录"});
    const positions = await Promise.all([layout, identity, logout].map(control => control.boundingBox()));
    assert.ok(positions[0].x < positions[1].x && positions[1].x < positions[2].x);
    await layout.click();
    assert.equal(await member.locator("html").getAttribute("data-nav-layout"), "side");
    await layout.click();
  }
  const navIcons = await member.locator("#primary-nav a svg").evaluateAll(nodes => nodes.map(svg => {
    const box = svg.getBoundingClientRect(), drawing = svg.getBBox();
    return {width: box.width, height: box.height, drawingHeight: drawing.height};
  }));
  assert.equal(navIcons.length, 4);
  assert.equal(new Set(navIcons.map(icon => [icon.width, icon.height].join("x"))).size, 1);
  assert.ok(navIcons.every(icon => icon.drawingHeight >= 16), JSON.stringify(navIcons));
  await member.getByRole("link", {name: "设备日程", exact: true}).click();
  const scheduleURL = new URL(member.url());
  await member.getByRole("link", {name: /账号设置/}).click();
  await member.getByRole("heading", {name: "账号设置"}).waitFor();
  assert.equal(await member.locator('[action="/actions/logout"]').count(), 0);
  assert.equal(await member.locator('[name="current_password"]').isVisible(), false);
  await snapshot(member, folder, "account-settings");
  await member.locator("summary").filter({hasText: "更改密码"}).click();
  assert.equal(await member.locator('[name="current_password"]').isVisible(), true);
  await member.locator('[name="current_password"]').fill("incorrect-current-password");
  await member.locator('[name="new_password"]').fill("test-proposed-password");
  await member.locator('[name="confirm_password"]').fill("test-proposed-password");
  await member.getByRole("button", {name: "保存新密码"}).click();
  await member.getByText("当前密码不正确", {exact: true}).waitFor();
  assert.equal(await member.locator('[name="current_password"]').isVisible(), true);
  assert.equal(await member.locator('[name="new_password"]').inputValue(), "");
  await member.locator("summary").filter({hasText: "更改密码"}).click();
  await member.locator('[name="display_name"]').fill("夜班调度员");
  await member.locator('form[action="/actions/account_name"] button[type=submit]').click();
  await member.getByRole("link", {name: "返回工作台"}).click();
  assert.equal(new URL(member.url()).searchParams.get("workspace"), scheduleURL.searchParams.get("workspace"));
  assert.equal(new URL(member.url()).searchParams.get("tab"), "schedule");
  await stationMember.getByRole("button", {name: /设为负责人/}).click();
  await stationMember.getByRole("button", {name: /改为成员/}).click();
  await stationMember.getByRole("link", {name: /^移出/}).click();
  await admin.getByRole("dialog").getByRole("button", {name: "确认移出"}).click();
  await member.goto(base + "/");
  await member.getByRole("heading", {name: "等待分配工作区"}).waitFor();
  assert.equal(await member.locator('[name="workspace_name"]').count(), 0);
  await admin.getByRole("link", {name: "账号", exact: true}).click();
  const owner = admin.locator("tbody tr").filter({hasText: "observer_lyu"});
  const disableOwner = owner.getByRole("link", {name: /^禁用/});
  await disableOwner.click();
  const dialog = admin.getByRole("dialog");
  await dialog.getByText("月面与近地目标观测站", {exact: true}).waitFor();
  assert.equal(await dialog.evaluate(el => el.contains(document.activeElement) && document.activeElement.textContent.trim() === "取消"), true);
  await snapshot(admin, folder, "disable-owner");
  await admin.keyboard.press("Escape");
  assert.equal(await dialog.count(), 0);
  assert.equal(await disableOwner.evaluate(el => el === document.activeElement), true);
  const row = admin.locator("tbody tr").filter({hasText: "observer_lin"});
  await row.getByRole("link", {name: /^禁用/}).click();
  await dialog.getByRole("button", {name: "确认禁用"}).click();
  assert.match(await row.innerText(), /已禁用/);
  await member.goto(base + "/");
  await member.getByRole("heading", {name: "账号登录"}).waitFor();
  await admin.getByRole("link", {name: "操作记录", exact: true}).click();
  const audit = admin.locator("tbody tr").filter({hasText: "禁用账号"}).filter({hasText: "observer_lin"});
  assert.match(await audit.innerText(), /station_admin/);
  await snapshot(admin, folder, "audit");
  assert.deepEqual(errors, []);

  // Usernames are ASCII-only (1–32 chars); display names may use Chinese up to 60 chars,
  // including supplementary-plane Han characters that count as one character each.
  await admin.getByRole("link", {name: "账号", exact: true}).click();
  await admin.locator("summary").filter({hasText: "创建业务账号"}).click();
  const extra = admin.locator('form[action="/actions/admin_create_user"]');
  const boundaryName = "observer-" + "x".repeat(23);
  const hanDisplay = "𠮷".repeat(60);
  await extra.locator("[name=username]").fill(boundaryName);
  await extra.locator("[name=display_name]").fill(hanDisplay);
  await extra.locator("[name=password]").fill(password);
  await extra.getByRole("button", {name: "创建账号"}).click();
  await admin.getByText(boundaryName, {exact: true}).waitFor();
  await admin.getByText(hanDisplay, {exact: true}).waitFor();

  const plain = await browser.newPage({viewport, javaScriptEnabled: false});
  await checkEdgeReveal(plain, base, false);
  await checkLoginErrors(plain, base, null);
  await login(plain, base, "observer_lyu", password);
  await plain.locator("[name=new_password]").fill(password + "-owner");
  await plain.locator("[name=confirm_password]").fill(password + "-owner");
  await plain.getByRole("button", {name: "保存并继续"}).click();
  await plain.getByRole("link", {name: "设备能力", exact: true}).first().click();
  const profile = plain.locator('form[action="/actions/equipment_create"]');
  for (const input of await profile.locator("input[data-example]").all()) {
    await input.fill(await input.getAttribute("data-example"));
  }
  const longitude = profile.locator("[name=longitude_deg]");
  const frequencyInput = profile.locator("[name=frequency_ghz]");
  await longitude.fill("181");
  await frequencyInput.fill("8e");
  await profile.getByRole("button", {name: "保存设备配置"}).click();
  await profile.locator("#eq-frequency_ghz-error").waitFor();
  await waitForCondition(plain, () => document.activeElement?.id === "eq-longitude_deg");
  assert.equal(await profile.locator('[aria-invalid="true"]').count(), 2);
  assert.equal(await frequencyInput.inputValue(), "8e");
  await longitude.fill("116");
  await frequencyInput.fill("8.56");
  await profile.getByRole("button", {name: "保存设备配置"}).click();
  await plain.getByRole("heading", {name: "设备能力", exact: true}).waitFor();
  assert.match(await plain.locator("main").innerText(), /8\.56\s*GHz/);

  const plainAdmin = await browser.newPage({viewport, javaScriptEnabled: false});
  await login(plainAdmin, base, "station_admin", password);
  await plainAdmin.getByRole("link", {name: /^已启用/}).click();
  const ownerRow = plainAdmin.locator("tbody tr").filter({hasText: "observer_lyu"});
  await ownerRow.getByRole("link", {name: /^禁用/}).click();
  const warning = plainAdmin.locator(".admin-confirm:target");
  await warning.getByText("月面与近地目标观测站", {exact: true}).waitFor();
  await warning.getByRole("link", {name: "取消"}).click();
  assert.equal(await warning.count(), 0);
  await ownerRow.getByRole("link", {name: /^禁用/}).click();
  await warning.getByRole("button", {name: "确认禁用"}).click();
  assert.equal(new URL(plainAdmin.url()).searchParams.get("status"), "active");
  assert.equal(await ownerRow.count(), 0);
  await plainAdmin.getByRole("link", {name: /^已禁用/}).click();
  await ownerRow.getByRole("button", {name: /^启用/}).click();
  assert.equal(new URL(plainAdmin.url()).searchParams.get("status"), "disabled");
  assert.equal(await ownerRow.count(), 0);
}

async function checkSize(viewport) {
  const tmp = path.join(root, "tmp");
  await fs.mkdir(tmp, {recursive: true});
  const run = await fs.mkdtemp(path.join(tmp, "account-e2e-"));
  const folder = process.argv[2] ? path.resolve(process.argv[2]) : null;
  if (folder) await fs.mkdir(folder, {recursive: true});
  const password = randomBytes(15).toString("hex");
  const envFile = path.join(run, "fixture.env");
  await fs.writeFile(envFile, [
    "BEAM_HOST=127.0.0.1", "BEAM_PORT=8010", "BEAM_ENV=local", "BEAM_RELEASE_ID=account-test",
    "BEAM_TARGET_SOURCE=demo", "BEAM_FIXTURE_DIR=data/fixtures",
    "BEAM_ACCOUNT_CONTACT=planning@example.test", "BEAM_RECOVERY_CONTACT=operations@example.test",
    `BEAM_DB_PATH=${path.join(run, "fixture.db")}`, "",
  ].join("\n"));
  const server = spawn(process.env.BEAM_TEST_PYTHON || "python", ["-X", "utf8", "-u", "-c", fixture, envFile], {
    cwd: root, windowsHide: true, env: {...process.env, TMP: run, TEMP: run, BEAM_TEST_PASSWORD: password},
    stdio: ["ignore", "pipe", "pipe"],
  });
  let stderr = "";
  server.stderr.on("data", chunk => { stderr = (stderr + chunk).slice(-4000); });
  const closed = once(server, "close");
  let browser;
  try {
    const lines = createInterface({input: server.stdout});
    const [port] = await Promise.race([once(lines, "line"), closed.then(() => {
      throw Error("Test server exited before binding: " + stderr);
    })]);
    assert.match(port, /^\d+$/);
    browser = await chromium.launch({executablePath: process.env.BEAM_CHROMIUM || undefined});
    await checkAccounts(browser, "http://127.0.0.1:" + port, password, folder, viewport);
    console.log("Verified account, workspace and script-free equipment forms at " + viewport.width + "px.");
    if (folder) console.log("Screenshots: " + folder);
  } finally {
    if (browser) await browser.close();
    server.kill();
    await closed;
    // Only remove these fixture files in our exclusively created test directory.
    for (const name of ["fixture.env", "fixture.db", "fixture.db-wal", "fixture.db-shm", "fixture.db-journal"]) {
      await fs.rm(path.join(run, name), {force: true});
    }
    await fs.rmdir(run);
  }
}

async function main() {
  for (const viewport of [desktop, mobile]) await checkSize(viewport);
}

main().catch(error => { console.error(error); process.exitCode = 1; });
