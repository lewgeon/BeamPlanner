const assert = require("node:assert/strict");
const { execFile, spawn } = require("node:child_process");
const { randomBytes } = require("node:crypto");
const { once } = require("node:events");
const fs = require("node:fs/promises");
const net = require("node:net");
const path = require("node:path");
const { createInterface } = require("node:readline/promises");
const { promisify } = require("node:util");

const root = path.resolve(__dirname, "..");
const workspace = "ws-station";
const originalFixtures = path.join(root, "data", "fixtures");
const demoEquipment = path.join(root, "configs", "equipment_demo.toml");
const python = process.env.BEAM_TEST_PYTHON || "python";
const runFile = promisify(execFile);

function button(page, name) {
  return page.getByRole("button", { name, exact: true });
}

function link(page, name) {
  return page.getByRole("link", { name, exact: true });
}

function field(form, name) {
  return form.locator(`[name="${name}"]`);
}

async function runPython(script, args, password) {
  try {
    const { stdout } = await runFile(python, ["-B", "-X", "utf8", script, ...args], {
      cwd: root,
      env: { ...process.env, BEAM_FIXTURE_DIR: originalFixtures },
      windowsHide: true,
      timeout: 120000,
    });
    return stdout;
  } catch (error) {
    let output = (error.stderr || error.stdout || String(error.code)).trim();
    if (password) output = output.replaceAll(password, "[密码]");
    throw new Error(`${script} 执行失败\n${output}`);
  }
}

async function withServer(database, fixtures, use) {
  const reservation = net.createServer().listen(0, "127.0.0.1");
  await once(reservation, "listening");
  const { port } = reservation.address();
  await new Promise(resolve => reservation.close(resolve));

  const address = `http://127.0.0.1:${port}`;
  const server = spawn(python, ["-B", "-X", "utf8", "-u", "run.py", "--host", "127.0.0.1", "--port", String(port)], {
    cwd: root,
    env: {
      ...process.env,
      BEAM_DB_PATH: database,
      BEAM_ENV: "local",
      BEAM_FIXTURE_DIR: fixtures,
      BEAM_ALLOW_LIVE_SOURCES: "0",
    },
    stdio: ["ignore", "pipe", "pipe"],
    windowsHide: true,
  });
  const stopped = new Promise(resolve => server.once("close", resolve));
  const output = createInterface({ input: server.stdout });
  let stderr = "";
  server.stderr.setEncoding("utf8").on("data", chunk => { stderr += chunk; });
  let timer;
  try {
    await new Promise((resolve, reject) => {
      timer = setTimeout(() => reject(new Error(`工作台启动超时\n${stderr}`)), 15000);
      output.on("line", line => {
        if (line.endsWith(address)) resolve();
      });
      server.once("error", reject);
      stopped.then(() => reject(new Error(`工作台启动失败\n${stderr}`)));
    });
    clearTimeout(timer);
    console.log(`工作台 ${address} · ${database}`);
    await use(address);
  } finally {
    clearTimeout(timer);
    output.close();
    server.kill();
    await stopped;
  }
}

async function workbench(page, address, tab, params = {}) {
  const url = new URL(address);
  url.search = new URLSearchParams({ workspace, tab, ...params });
  const response = await page.goto(url.href);
  assert.ok(response.ok(), `页面 ${tab} 返回 HTTP ${response.status()}`);
  assert.equal(new URL(page.url()).searchParams.get("tab"), tab, `工作台未打开 ${tab}`);
}

async function fillPassword(form, name, password) {
  try {
    await field(form, name).fill(password);
  } catch {
    throw new Error("未能填写演示账号密码，请检查登录或账号表单是否已打开。");
  }
}

async function login(page, address, username, password, firstPassword) {
  await page.goto(`${address}/login`);
  const form = page.locator('form[action="/actions/login"]');
  await field(form, "username").fill(username);
  await fillPassword(form, "password", password);
  await button(form, "登录").click();
  const destination = firstPassword ? "/account" : "/";
  await page.waitForURL(url => url.pathname === destination);
  if (firstPassword) {
    const passwordForm = page.locator("#password-form");
    await fillPassword(passwordForm, "new_password", firstPassword);
    await fillPassword(passwordForm, "confirm_password", firstPassword);
    await button(passwordForm, "保存并继续").click();
    await page.waitForURL(url => url.pathname !== "/account");
  }
}

async function injectTarget(database, target) {
  const output = await runPython("scripts/demo_inject_target.py", ["--db", database, "--workspace", workspace, "--target", target]);
  process.stdout.write(output);
  const ids = /^event_id=(.+)\r?\nproposal_id=(prop-.+)$/m.exec(output);
  assert.ok(ids, `目标 ${target} 没有返回可演示的事件和方案标识`);
  return { event: ids[1].trim(), proposal: ids[2].trim(), output };
}

async function openPreview(page) {
  await button(page, "生成日程变更预览").click();
  await page.getByRole("heading", { name: "日程变更预览", exact: true }).waitFor();
}

async function liveDemo(page, address, database, password, checkpoint) {
  await login(page, address, "owner", password);
  await workbench(page, address, "equipment");
  await page.getByText("站址仰角剖面", { exact: true }).waitFor();
  await checkpoint("1", "设备能力与站址仰角剖面", page);

  await workbench(page, address, "events");
  await page.getByText("暂无巡天事件", { exact: true }).waitFor();
  await checkpoint("2", "注入前的空事件列表", page);

  const first = await injectTarget(database, "demo-xa1");
  assert.match(first.output, /inserted/);
  assert.match(first.output, /notifications=1/);
  await checkpoint("3", "目标注入结果");

  await workbench(page, address, "events", { event: first.event });
  await page.getByRole("heading", { name: "2027 XA1", exact: true }).waitFor();
  await checkpoint("4A", "新目标响应与候选方案", page, "#sec-selected");
  await page.locator("#notification-list a").filter({ hasText: "2027 XA1" }).waitFor();
  await checkpoint("4B", "新目标站内通知", page, "#sec-notifications");
  await button(page, "全部标为已读").click();
  await page.locator("#mark-read:disabled").waitFor();

  for (const duration of [300, 900]) {
    await workbench(page, address, "events", { event: first.event });
    await link(page.locator("#sec-selected"), `${duration} s`).click();
    await page.getByText("信息增益 G", { exact: true }).waitFor();
    await checkpoint(duration === 300 ? "5A" : "5B", `方案详情 · ${duration / 60} 分钟积分`, page);
  }

  await workbench(page, address, "proposal", { proposal: first.proposal });
  await openPreview(page);
  await page.locator("#sec-preview summary").click();
  await checkpoint("6", "发布前预览 · 新增、校验与基准版本", page, "#sec-preview");
  await page.reload();
  if (await button(page, "确认并发布新版本").isDisabled()) {
    await workbench(page, address, "proposal", { proposal: first.proposal });
    await openPreview(page);
  }
  await button(page, "确认并发布新版本").click();
  await workbench(page, address, "schedule");
  await link(page.locator("#sec-items"), "2027 XA1").waitFor();
  const published = await page.locator("#schedule-view").getAttribute("data-version");
  assert.equal(await page.locator("#sec-history li").count(), 2);
  await checkpoint("7", "正式日程 · 2027 XA1 与版本记录", page);

  const second = await injectTarget(database, "demo-qb2");
  await workbench(page, address, "proposal", { proposal: second.proposal });
  await openPreview(page);
  await button(page, "暂缓此次变更").click();
  await page.getByText(/已拒绝\/暂缓/).waitFor();
  assert.equal(await page.locator("#schedule-view").getAttribute("data-version"), published);
  await checkpoint("8A", "暂缓结果与当前发布版本", page);
  const duplicate = await injectTarget(database, "demo-xa1");
  assert.match(duplicate.output, /duplicate/);
  assert.match(duplicate.output, /notifications=0/);
  assert.equal(duplicate.event, first.event);
  await checkpoint("8B", "事件去重");
}

async function loadExample(page, label, target) {
  const panel = page.locator("details.op-demo");
  if (await panel.getAttribute("open") === null) await panel.locator("summary").click();
  await button(panel, label).click();
  await page.getByRole("heading", { name: target, exact: true }).waitFor();
}

async function createConflictFixture(folder) {
  const fixture = JSON.parse(await fs.readFile(path.join(originalFixtures, "events.json"), "utf8"));
  const event = fixture.events.find(item => item.key === "evt-2027-tc3-live");
  delete event.source_url;
  event.notes = "Synthetic fixture for a locked reservation conflict.";
  event.nominal_window.start_utc = "2027-01-15T09:15:00+00:00";
  event.nominal_window.end_utc = "2027-01-15T10:15:00+00:00";
  await fs.mkdir(folder);
  await fs.writeFile(path.join(folder, "events.json"), JSON.stringify(fixture, null, 2), "utf8");
}

async function fullDemo(page, address, password, checkpoint) {
  await login(page, address, "owner", password);
  await workbench(page, address, "catalog");
  const initialCatalog = await page.locator("#catalog-results").getAttribute("data-catalog");
  const month = page.locator(".cat-month").filter({ has: page.locator(".cat-day.level-1, .cat-day.level-2") }).first();
  const selectedMonth = await month.getAttribute("data-month");
  await month.click();
  await page.locator(`#catalog-results[data-month="${selectedMonth}"]`).waitFor();
  await page.getByRole("link", { name: /^机会窗口/ }).click();
  await page.waitForFunction(() => document.querySelector("#catalog-results th:nth-child(3)").textContent.includes("距离"));
  const target = await page.locator("#catalog-results tbody tr").first().locator("td").first().innerText();
  const search = page.getByRole("searchbox", { name: "目标名称或编号" });
  await search.fill(target.trim());
  await search.press("Enter");
  await page.waitForURL(url => url.searchParams.get("q") === target.trim());
  await checkpoint("9A", "年度目录 · 月份、目标筛选与机会窗口", page);
  await page.locator("#catalog-versions summary").click();
  await page.locator("#catalog-coverage summary").click();
  await checkpoint("9B", "目录版本与覆盖记录", page, "#catalog-versions");

  await workbench(page, address, "events");
  await page.locator("#sec-events a").filter({ hasText: "2027 QB2" }).click();
  await page.locator("#sec-selected").getByText("可行性—紧迫性轨", { exact: true }).waitFor();
  await checkpoint("10A", "2027 QB2 · 短弧与未知收益", page, "#sec-selected");
  await loadExample(page, "轨道更新", "2027 QB2");
  await page.locator("#sec-selected").getByText("收益量化轨", { exact: true }).waitFor();
  await checkpoint("10B", "2027 QB2 · 轨道更新后重新评估", page, "#sec-selected");
  await loadExample(page, "几何信息不足", "2027 XX9");
  await page.getByText("暂无可执行方案", { exact: true }).waitFor();
  await checkpoint("11", "2027 XX9 · 待补信息与缺项说明", page, "#sec-selected");

  await workbench(page, address, "schedule", { agenda_month: "2027-01" });
  const baseline = await page.locator("#schedule-view").getAttribute("data-version");
  await page.locator("#sec-items").getByText("既有合作观测（锁定）", { exact: true }).waitFor();
  await checkpoint("12A", "锁定预约与设备停机", page);
  await workbench(page, address, "events");
  await loadExample(page, "已知协方差新目标", "2027 TC3");
  await link(page.locator("#sec-selected"), "300 s").click();
  await openPreview(page);
  await page.locator("#sec-preview").getByText(/与“既有合作观测（锁定）”冲突/).waitFor();
  assert.ok(await button(page, "确认并发布新版本").isDisabled());
  assert.equal(await page.locator("#schedule-view").getAttribute("data-version"), baseline);
  await checkpoint("12B", "锁定冲突 · 确认发布不可用", page, "#sec-preview");

  await workbench(page, address, "equipment", { edit: "1" });
  await field(page, "min_elevation_deg").fill("95");
  await button(page, "保存配置").click();
  await page.locator('[name="min_elevation_deg"][aria-invalid="true"]').waitFor();
  await checkpoint("13A", "设备参数 · 最低仰角字段校验", page, '[name="min_elevation_deg"]');
  await field(page, "min_elevation_deg").fill("20");
  await button(page, "保存配置").click();
  await page.getByRole("heading", { name: "设备能力", exact: true }).waitFor();
  await workbench(page, address, "catalog");
  await page.getByText(/此目录按历史设备配置/).waitFor();
  await checkpoint("13B", "设备配置已更新 · 旧目录提示", page);
  await button(page, "生成新目录").click();
  await page.waitForFunction(id => {
    const current = document.querySelector("#catalog-results")?.dataset.catalog;
    return current && current !== id;
  }, initialCatalog);
  await page.locator("#catalog-versions summary").click();
  await link(page.locator("#catalog-versions"), initialCatalog).waitFor();
  await checkpoint("13C", "新旧年度目录版本与差异", page, "#catalog-versions");
}

async function createBusinessAccount(admin, username, displayName, password) {
  await link(admin, "账号").click();
  await admin.locator("summary").filter({ hasText: "创建业务账号" }).click();
  const form = admin.locator('form[action="/actions/admin_create_user"]');
  await field(form, "username").fill(username);
  await field(form, "display_name").fill(displayName);
  await fillPassword(form, "password", password);
  await button(form, "创建账号").click();
  await admin.getByRole("row").filter({ hasText: username }).waitFor();
}

async function accountDemo(browser, address, password, checkpoint, options) {
  const admin = await demoPage(browser, options);
  const observer = await demoPage(browser, options);
  const personal = randomBytes(12).toString("hex");
  await login(admin, address, "demo-admin", password, personal);
  await createBusinessAccount(admin, "demo-observer", "演示值班员", password);
  await link(admin, "工作区").click();
  const station = admin.locator(".admin-workspace").filter({
    has: admin.locator(`input[name="workspace"][value="${workspace}"]`),
  });
  await station.locator("summary").click();
  const assignment = station.locator('form[action="/actions/admin_add_member"]');
  await field(assignment, "username").selectOption("demo-observer");
  await button(assignment, "添加成员").click();
  const member = station.locator(".admin-roster li").filter({ hasText: "demo-observer" });
  await member.getByText("成员", { exact: true }).waitFor();
  await checkpoint("14A", "平台管理 · 分配工作区成员", admin);
  await member.getByRole("button", { name: /^设为负责人/ }).click();
  await member.getByText("负责人", { exact: true }).waitFor();
  await member.getByRole("button", { name: /^改为成员/ }).click();
  await member.getByText("成员", { exact: true }).waitFor();
  await link(admin, "操作记录").click();
  await admin.getByRole("heading", { name: "平台操作记录" }).waitFor();
  await checkpoint("14B", "平台管理 · 账号与成员分配的操作记录", admin);

  await login(observer, address, "demo-observer", password, personal);
  await observer.goto(`${address}/account`);
  await field(observer, "display_name").fill("演示观测员");
  await button(observer, "保存显示名").click();
  await observer.getByText("显示名已保存。", { exact: true }).waitFor();
  const denied = await observer.goto(`${address}/admin`);
  assert.equal(denied.status(), 403);
  await checkpoint("14C", "业务成员访问平台管理 · 权限拒绝", observer);

  await link(admin, "账号").click();
  const account = admin.getByRole("row").filter({ hasText: "demo-observer" });
  await account.getByRole("link", { name: /^禁用/ }).click();
  await button(admin.getByRole("dialog"), "确认禁用").click();
  await account.getByText("已禁用", { exact: true }).waitFor();
  await observer.goto(address);
  await observer.getByRole("heading", { name: "账号登录" }).waitFor();
  await checkpoint("14D", "账号禁用 · 工作台会话失效", admin);
  await account.getByRole("button", { name: /^启用/ }).click();
  await account.getByText("已启用", { exact: true }).waitFor();
  await login(observer, address, "demo-observer", personal);

  await link(admin, "工作区").click();
  await admin.locator("summary").filter({ hasText: "创建工作区" }).click();
  const create = admin.locator('form[action="/actions/admin_create_workspace"]');
  const stationName = "演示分配观测站";
  await field(create, "name").fill(stationName);
  await field(create, "owner").selectOption("demo-observer");
  await button(create, "创建工作区").click();
  await admin.locator(".admin-workspace summary").filter({ hasText: stationName }).waitFor();
  await observer.reload();
  await observer.getByRole("combobox", { name: "工作区" }).selectOption({ label: stationName });
  await link(observer, "设备能力").click();
  await observer.getByRole("heading", { name: "创建设备配置" }).waitFor();
  await button(observer, "用示例补全空项").click();
  await button(observer, "保存设备配置").click();
  await observer.getByText("站址仰角剖面", { exact: true }).waitFor();
  await checkpoint("14E", "管理员分配工作区后保存首份设备配置", observer);

  await createBusinessAccount(admin, "demo-new-station", "演示建站员", password);
  await observer.context().clearCookies();
  await login(observer, address, "demo-new-station", password, personal);
  await observer.getByRole("heading", { name: "建立观测站", exact: true }).waitFor();
  await field(observer, "workspace_name").fill("演示专用观测站");
  await button(observer, "用示例补全空项").click();
  await button(observer, "创建观测站").click();
  await observer.getByRole("heading", { name: "设备能力", exact: true }).waitFor();
  await checkpoint("14F", "首次建站 · 新工作区与首份设备配置", observer);
}

async function demoPage(browser, options) {
  const page = await browser.newPage(options);
  page.setDefaultTimeout(12000);
  return page;
}

async function main() {
  const { values } = require("node:util").parseArgs({
    options: { headless: { type: "boolean", default: false }, help: { type: "boolean", short: "h" } },
  });
  if (values.help) {
    console.log("node scripts/demo_showcase.cjs [--headless]\n默认打开浏览器并等待逐图截图。--headless 无窗口连续核验。");
    return;
  }
  if (!values.headless && !process.stdin.isTTY) throw new Error("请在 VS Code 或 PowerShell 的交互终端运行。");
  let chromium;
  try {
    ({ chromium } = require("playwright"));
  } catch (error) {
    if (error.code !== "MODULE_NOT_FOUND") throw error;
    throw new Error("请先在项目根目录运行 npm.cmd ci，安装仓库已有的 Playwright 依赖。");
  }
  const executablePath = process.env.BEAM_CHROMIUM;
  const channel = process.platform === "win32" && !executablePath ? "msedge" : undefined;
  const browser = await chromium.launch({
    headless: values.headless, executablePath, channel,
    args: values.headless ? [] : ["--start-maximized"],
  });
  const terminal = values.headless ? null : createInterface({ input: process.stdin, output: process.stdout });
  const stop = new AbortController();
  const interrupt = () => stop.abort();
  process.once("SIGINT", interrupt);
  terminal?.on("SIGINT", interrupt);
  async function checkpoint(figure, description, page, selector) {
    if (page && selector) await page.locator(selector).scrollIntoViewIfNeeded();
    if (terminal && page) await page.bringToFront();
    console.log(`\n图 ${figure} · ${description}`);
    if (terminal) await terminal.question("保存后切回本终端，按 Enter 继续（Ctrl+C 退出）", { signal: stop.signal });
  }

  try {
    const tmp = path.join(root, "tmp");
    await fs.mkdir(tmp, { recursive: true });
    const folder = await fs.mkdtemp(path.join(tmp, "showcase-"));
    const live = path.join(folder, "live.db");
    const full = path.join(folder, "full.db");
    const fixtures = path.join(folder, "fixtures");
    const password = randomBytes(12).toString("hex");
    const options = { viewport: values.headless ? { width: 1440, height: 960 } : null };
    console.log(`本次演示数据目录 ${folder}`);
    const firstPage = await demoPage(browser, options);
    await runPython("scripts/prepare_demo_workspace.py", ["--db", live, "--equipment", demoEquipment, "--password", password], password);
    await withServer(live, originalFixtures, address => liveDemo(firstPage, address, live, password, checkpoint));

    await runPython("scripts/seed_demo.py", ["--db", full, "--targets", "8", "--equipment", demoEquipment, "--password", password], password);
    await runPython("scripts/create_admin.py", ["--db", full, "--username", "demo-admin", "--password", password], password);
    await createConflictFixture(fixtures);
    const fullPage = await demoPage(browser, options);
    await firstPage.close();
    await withServer(full, fixtures, async address => {
      await fullDemo(fullPage, address, password, checkpoint);
      await accountDemo(browser, address, password, checkpoint, options);
    });
    console.log("演示完成。");
  } catch (error) {
    if (!stop.signal.aborted) throw error;
    console.log("\n已结束本次演示。");
  } finally {
    process.removeListener("SIGINT", interrupt);
    terminal?.close();
    await browser.close();
  }
}

main().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
