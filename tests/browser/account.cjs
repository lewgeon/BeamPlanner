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
from beamplanner.config import load_settings
from beamplanner.storage import session
settings = load_settings()
prepare_database(settings)
with session(settings.db_path) as db:
    create_user(db, "station_admin", os.environ["BEAM_TEST_PASSWORD"], role="admin", display_name="平台运维")
BeamHandler.settings = settings
with ThreadingHTTPServer(("127.0.0.1", 0), BeamHandler) as server:
    print(server.server_port, flush=True)
    server.serve_forever()
`;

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
  await admin.goto(base + "/login");
  await snapshot(admin, folder, "login");
  await admin.getByRole("button", {name: "显示密码"}).click();
  assert.equal(await admin.locator("input[name=password]").getAttribute("type"), "text");
  await login(admin, base, "station_admin", password);
  await admin.getByRole("heading", {name: "账号管理"}).waitFor();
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
  const space = admin.locator("details").filter({has: admin.locator("summary strong", {hasText: "月面与近地目标观测站"})});
  const expandSpace = async () => {
    if (await space.getAttribute("open") === null) await space.locator(":scope > summary").click();
  };
  await expandSpace();
  const add = space.locator('form[action="/actions/admin_add_member"]');
  await add.locator("select[name=username]").selectOption("observer_lin");
  await add.getByRole("button", {name: "添加成员"}).click();
  await expandSpace();
  const stationMember = space.locator("li").filter({hasText: "observer_lin"});
  await stationMember.waitFor();
  await snapshot(admin, folder, "workspaces");

  await member.goto(base + "/");
  await member.getByRole("heading", {name: "年度机会目录"}).waitFor();
  await stationMember.getByRole("button", {name: /设为负责人/}).click();
  await expandSpace();
  await stationMember.getByRole("button", {name: /改为成员/}).click();
  await expandSpace();
  await stationMember.locator("summary").click();
  await stationMember.getByRole("button", {name: "确认移出"}).click();
  await member.goto(base + "/");
  await member.getByRole("heading", {name: "等待分配工作区"}).waitFor();
  assert.equal(await member.locator('[name="workspace_name"]').count(), 0);
  await admin.getByRole("link", {name: "账号", exact: true}).click();
  const row = admin.locator("tbody tr").filter({hasText: "observer_lin"});
  await row.locator("summary").click();
  await row.getByRole("button", {name: "确认禁用"}).click();
  assert.match(await row.innerText(), /已禁用/);
  await member.goto(base + "/");
  await member.getByRole("heading", {name: "账号登录"}).waitFor();
  await admin.getByRole("link", {name: "操作记录", exact: true}).click();
  const audit = admin.locator("tbody tr").filter({hasText: "禁用账号"}).filter({hasText: "observer_lin"});
  assert.match(await audit.innerText(), /station_admin/);
  await snapshot(admin, folder, "audit");
  assert.deepEqual(errors, []);

  // HTML maxlength counts UTF-16 units. A supplementary Han character counts once in our name policy.
  await admin.getByRole("link", {name: "账号", exact: true}).click();
  await admin.locator("summary").filter({hasText: "创建业务账号"}).click();
  const extra = admin.locator('form[action="/actions/admin_create_user"]');
  const han = "𠮷".repeat(32);
  await extra.locator("[name=username]").fill(han);
  await extra.locator("[name=display_name]").fill("𠮷".repeat(60));
  await extra.locator("[name=password]").fill(password);
  await extra.getByRole("button", {name: "创建账号"}).click();
  await admin.getByText(han, {exact: true}).waitFor();
  await admin.getByText("𠮷".repeat(60), {exact: true}).waitFor();

  const plain = await browser.newPage({viewport, javaScriptEnabled: false});
  await login(plain, base, "observer_lyu", password);
  await plain.locator("[name=new_password]").fill(password + "-owner");
  await plain.locator("[name=confirm_password]").fill(password + "-owner");
  await plain.getByRole("button", {name: "保存并继续"}).click();
  await plain.getByRole("link", {name: "设备能力", exact: true}).first().click();
  const profile = plain.locator('form[action="/actions/equipment_create"]');
  for (const input of await profile.locator("input[data-example]").all()) {
    await input.fill(await input.getAttribute("data-example"));
  }
  await profile.getByRole("button", {name: "保存设备配置"}).click();
  await plain.getByRole("heading", {name: "设备能力", exact: true}).waitFor();
  assert.match(await plain.locator("main").innerText(), /8\.56\s*GHz/);
}

async function checkSize(viewport) {
  const tmp = path.join(root, "tmp");
  await fs.mkdir(tmp, {recursive: true});
  const run = await fs.mkdtemp(path.join(tmp, "account-e2e-"));
  const folder = process.argv[2] ? path.resolve(process.argv[2]) : null;
  if (folder) await fs.mkdir(folder, {recursive: true});
  const password = randomBytes(15).toString("hex");
  const server = spawn(process.env.BEAM_TEST_PYTHON || "python", ["-X", "utf8", "-u", "-c", fixture], {
    cwd: root, windowsHide: true, env: {...process.env, TMP: run, TEMP: run, BEAM_ENV: "local",
      BEAM_DB_PATH: path.join(run, "fixture.db"), BEAM_TEST_PASSWORD: password},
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
    for (const name of ["fixture.db", "fixture.db-wal", "fixture.db-shm", "fixture.db-journal"]) {
      await fs.rm(path.join(run, name), {force: true});
    }
    await fs.rmdir(run);
  }
}

async function main() {
  for (const viewport of [desktop, mobile]) await checkSize(viewport);
}

main().catch(error => { console.error(error); process.exitCode = 1; });
