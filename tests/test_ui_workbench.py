"""工作区页面、导航、表单与渲染层边界测试。"""

from __future__ import annotations

import ast
import re
from datetime import datetime, timedelta, timezone
import unittest
import urllib.parse
from html.parser import HTMLParser

from tests.support import ROOT, TempV2

from app.render import render_page
from app.server import BeamHandler
from app.ui.pages.account import render_account
from beamplanner_status import BLOCKED, QUALIFIED, READY, UTILITY
from beamplanner.storage import latest_catalog, list_proposals, session

try:  # pragma: no cover - 按用例报告导入失败
    from app.ui import components as ui_components
except Exception as exc:  # noqa: BLE001 - 需要保留原始异常用于失败信息
    ui_components = None  # type: ignore[assignment]
    _UI_IMPORT_ERROR: Exception | None = exc
else:
    _UI_IMPORT_ERROR = None

TABS: tuple[str, ...] = ("equipment", "catalog", "events", "proposal", "schedule")
TAB_VALUES = frozenset(TABS)

# HTML 中无需闭合标签的元素（HTMLParser 不会为它们产生 endtag）。
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


class _Node:
    """极简 DOM 节点，只保留测试需要的属性、子节点与文本。"""

    __slots__ = ("tag", "attrs", "children", "text_parts")

    def __init__(self, tag: str, attrs: dict[str, str | None]) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[_Node] = []
        self.text_parts: list[str] = []

    @property
    def classes(self) -> set[str]:
        raw = self.attrs.get("class") or ""
        return set(raw.split())

    def text(self) -> str:
        """自身直接文本（不含子元素文本）。"""
        return "".join(self.text_parts)

    def deep_text(self) -> str:
        """包含全部后代在内的文本。"""
        parts = list(self.text_parts)
        for child in self.children:
            parts.append(child.deep_text())
        return "".join(parts)

    def walk(self) -> list[_Node]:
        nodes = [self]
        for child in self.children:
            nodes.extend(child.walk())
        return nodes


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root", {})
        self._stack: list[_Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _Node(tag, dict(attrs))
        self._stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._stack[-1].children.append(_Node(tag, dict(attrs)))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self._stack[-1].text_parts.append(data)


class _Doc:
    """页面 HTML 的轻量只读视图，避免用字符串切片做结构断言。"""

    def __init__(self, html_text: str) -> None:
        builder = _TreeBuilder()
        builder.feed(html_text)
        builder.close()
        self.raw = html_text
        self.root = builder.root

    def all(self) -> list[_Node]:
        return self.root.walk()

    def tags(self, tag: str) -> list[_Node]:
        return [node for node in self.all() if node.tag == tag]

    def by_id(self, node_id: str) -> list[_Node]:
        return [node for node in self.all() if node.attrs.get("id") == node_id]

    def by_class(self, class_name: str) -> list[_Node]:
        return [node for node in self.all() if class_name in node.classes]

    def text(self) -> str:
        return self.root.deep_text()


def _squash(text: str) -> str:
    """去掉全部空白，便于比较被换行/缩进拆开的文案。"""
    return re.sub(r"\s+", "", text)


def _find_button(doc: _Doc, label: str) -> list[_Node]:
    return [node for node in doc.tags("button") if label in node.deep_text()]


class UIWorkbenchTests(unittest.TestCase):
    """工作台页面渲染测试。"""

    def setUp(self) -> None:
        self.temp = TempV2(target_count=8)
        self.handler = object.__new__(BeamHandler)
        self.handler.settings = self.temp.settings
        self.handler._user = self.temp.user
        self.workspace_id = self.temp.workspace
        with session(self.temp.settings.db_path) as connection:
            catalog = latest_catalog(connection, self.workspace_id)
            proposals = (
                list_proposals(connection, self.workspace_id, catalog["id"])
                if catalog
                else []
            )
        self.proposal_id = next(
            (item["id"] for item in proposals if item["ranking_mode"] == UTILITY), ""
        )
        if not self.proposal_id and proposals:
            self.proposal_id = proposals[0]["id"]

    def tearDown(self) -> None:
        self.temp.cleanup()

    # ------------------------------------------------------------------ 辅助

    def _context(self, tab: str, **query: str) -> dict:
        raw: dict[str, list[str]] = {"tab": [tab], "workspace": [self.workspace_id]}
        for key, value in query.items():
            raw[key] = [value]
        return self.handler._context(raw)

    def _page(self, tab: str, **query: str) -> str:
        return render_page(self._context(tab, **query))

    def _representative_page(self, tab: str) -> str:
        """proposal 需要选中方案才有完整区块（C-PAGE-CONTENT@1 空态除外）。"""
        if tab == "proposal" and self.proposal_id:
            return self._page(tab, proposal=self.proposal_id)
        return self._page(tab)

    def _require_components(self):
        """返回 app.ui.components。"""
        if ui_components is None:
            self.fail(
                "app.ui 不可用，无法导入 app/ui/components.py："
                f"{_UI_IMPORT_ERROR!r}"
            )
        return ui_components

    # ① 布局结构
    def test_layout_structure(self) -> None:
        for tab in TABS:
            with self.subTest(tab=tab):
                page = self._representative_page(tab)
                doc = _Doc(page)

                topbars = doc.by_class("topbar")
                self.assertEqual(len(topbars), 1, f"{tab} 页必须恰好有 1 个 .topbar")
                nav = doc.by_id("primary-nav")
                self.assertEqual(len(nav), 1)
                self.assertIn(nav[0], topbars[0].walk())
                toggles = doc.by_id("layout-toggle")
                self.assertEqual(len(toggles), 1)
                self.assertEqual(toggles[0].attrs.get("aria-controls"), "primary-nav")
                self.assertFalse(doc.by_id("utc-clock"))

                html_nodes = doc.tags("html")
                self.assertEqual(len(html_nodes), 1, "整页必须恰好有 1 个 <html>")
                self.assertEqual(
                    html_nodes[0].attrs.get("lang"), "zh-CN", "C-A11Y@1 要求 lang=zh-CN"
                )

                page_titles = [
                    node
                    for node in doc.tags("h1")
                    if "page__title" in node.classes
                ]
                self.assertEqual(
                    len(page_titles),
                    1,
                    f"{tab} 页必须恰好有 1 个 <h1 class=\"page__title\">",
                )
                self.assertEqual(
                    len(doc.tags("h1")), 1, f"{tab} 页只能有 1 个 <h1>（R1.8）"
                )

                brand, = doc.by_class("brand")
                self.assertFalse(any(node.tag == "a" for node in brand.walk()))
                self.assertEqual(len([n for n in nav[0].walk() if n.tag == "a"]), 4)
                tools, = doc.by_class("shell-tools")
                account, = [n for n in tools.walk() if n.tag == "a"]
                target = urllib.parse.urlsplit(account.attrs["href"])
                self.assertEqual(target.path, "/account")
                origin, = urllib.parse.parse_qs(target.query)["return_to"]
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(origin).query)
                self.assertEqual(query["workspace"], [self.workspace_id])
                self.assertEqual(query["tab"], [tab])
                if tab == "proposal" and self.proposal_id:
                    self.assertEqual(query["proposal"], [self.proposal_id])
                self.assertIn("账号设置", account.attrs["aria-label"])
                self.assertTrue(any(n.tag == "svg" for n in account.walk()))
                logout, = [n for n in tools.walk() if n.attrs.get("action") == "/actions/logout"]
                self.assertLess(tools.children.index(toggles[0]), tools.children.index(account))
                self.assertLess(tools.children.index(account), tools.children.index(logout))
                self.assertIn("退出登录", logout.deep_text())

    def test_account_settings_return_and_password_disclosure(self) -> None:
        user = {"username": "test", "display_name": "台站值班员"}
        for back, label in (("/?workspace=ws-main&tab=schedule", "返回工作台"),
                            ("/admin?view=audit", "返回平台管理"), ("/onboarding", "返回工作区入口")):
            with self.subTest(back=back):
                doc = _Doc(render_account(user, "token", back=back))
                link, = doc.by_class("account-back")
                self.assertEqual((link.attrs["href"], link.deep_text()), (back, label))
                self.assertFalse(doc.by_class("topbar__logout"))
                self.assertNotIn("open", doc.tags("details")[0].attrs)
                self.assertEqual([n.attrs["value"] for n in doc.tags("input") if n.attrs.get("name") == "return_to"],
                                 [back, back])
        invalid = _Doc(render_account(user, "token", section="password", error="当前密码不正确"))
        self.assertIn("open", invalid.tags("details")[0].attrs)
        self.assertIn("当前密码不正确", invalid.tags("details")[0].deep_text())
        forced = _Doc(render_account({**user, "must_change_password": True}, "token"))
        self.assertEqual(len(forced.by_class("topbar__logout")), 1)
        self.assertFalse(forced.by_class("account-back"))
        self.assertFalse(forced.tags("details"))
        self.assertFalse(any(node.attrs.get("name") in {"display_name", "current_password", "return_to"}
                             for node in forced.tags("input")))

    # ② 导航分组与未读角标
    def test_primary_navigation_and_unread(self) -> None:
        for tab in TABS:
            with self.subTest(tab=tab):
                ctx = self._context(tab)
                doc = _Doc(render_page(ctx))

                primary, = doc.by_id("primary-nav")
                nav_items = [node for node in primary.walk() if "data-tab" in node.attrs]
                self.assertEqual(
                    [node.attrs["data-tab"] for node in nav_items],
                    ["catalog", "schedule", "events", "equipment"],
                )

                current = [
                    node for node in doc.all() if node.attrs.get("aria-current") == "page"
                ]
                self.assertEqual(
                    len(current), 1, "aria-current=\"page\" 只允许出现在当前页导航项"
                )
                self.assertEqual(current[0].attrs.get("data-tab"), "catalog" if tab == "proposal" else tab)

                badges = doc.by_id("unread-count")
                self.assertLessEqual(
                    len(badges), 1, "全站只允许一个 #unread-count（C-SHELL@1）"
                )
                unread = ctx.get("unread") or 0
                if unread > 0:
                    self.assertEqual(
                        len(badges), 1, "未读数大于 0 时侧栏必须显示角标"
                    )
                    self.assertEqual(_squash(badges[0].deep_text()), str(unread))
                else:
                    self.assertEqual(
                        len(badges), 0, "未读数为 0 时不得渲染角标（R1.4）"
                    )

    def test_navigation_reads_zero_from_the_unread_field(self) -> None:
        ctx = self._context("events")
        ctx["stats"] = {"unread": 9}
        ctx["unread"] = 0
        self.assertFalse(_Doc(render_page(ctx)).by_id("unread-count"))
        ctx["unread"] = 3
        badge, = _Doc(render_page(ctx)).by_id("unread-count")
        self.assertEqual(badge.deep_text(), "3")

    def test_workbench_queries_follow_the_selected_page(self) -> None:
        with session(self.temp.settings.db_path) as connection:
            workspace = connection.execute("SELECT * FROM workspaces WHERE id=?", (self.workspace_id,)).fetchone()
            queries = []
            connection.set_trace_callback(queries.append)
            self.handler._workbench_context(connection, self.temp.user, [dict(workspace)], {"tab": ["equipment"]})
            equipment_sql = "\n".join(queries)
            for table in ("catalog_versions", "events", "proposals", "schedule_versions", "audit_log"):
                self.assertNotIn(f"FROM {table}", equipment_sql)
            self.assertIn("MAX(id)", equipment_sql)
            self.assertEqual(equipment_sql.count("read_at IS NULL"), 1)

            queries.clear()
            context = self.handler._workbench_context(connection, self.temp.user, [dict(workspace)], {"tab": ["events"]})
            self.assertGreater(len(context["events"]), 1)
            event_id = context["selected_event"]["id"]
            self.assertEqual(set(context["event_proposals"]), {event_id})
            proposal_queries = [sql for sql in queries if "FROM proposals" in sql]
            self.assertEqual(len(proposal_queries), 1)
            self.assertIn(f"event_id = '{event_id}'", proposal_queries[0])

    def test_section_links_resolve(self) -> None:
        for tab in TABS:
            with self.subTest(tab=tab):
                doc = _Doc(self._representative_page(tab))
                anchors = [
                    node
                    for node in doc.tags("a")
                    if (node.attrs.get("href") or "").startswith("#")
                ]
                self.assertTrue(anchors, "每个页面提供跳到主要内容的入口")

                ids = {
                    node.attrs["id"] for node in doc.all() if node.attrs.get("id")
                }
                for anchor in anchors:
                    target = anchor.attrs["href"][1:]
                    self.assertNotEqual(target, "", "subnav 锚点不得为裸 \"#\"")
                    self.assertIn(
                        target,
                        ids,
                        f"{tab} 页 subnav 锚点 #{target} 在页内找不到对应 id",
                    )

    # ④ URL 契约
    def test_url_contract(self) -> None:
        for tab in TABS:
            with self.subTest(tab=tab):
                doc = _Doc(self._representative_page(tab))
                links = [
                    node
                    for node in doc.tags("a")
                    if (node.attrs.get("href") or "").startswith("/?workspace=")
                ]
                self.assertGreaterEqual(
                    len(links), 5, f"{tab} 页应有至少 5 个 workspace 链接"
                )

                for link in links:
                    href = link.attrs["href"]
                    query = urllib.parse.parse_qs(
                        urllib.parse.urlsplit(href).query, keep_blank_values=True
                    )
                    self.assertEqual(
                        query.get("workspace"),
                        [self.workspace_id],
                        f"链接必须保持当前 workspace：{href}",
                    )
                    self.assertEqual(
                        len(query.get("tab", [])), 1, f"链接必须且只能带一个 tab：{href}"
                    )
                    self.assertIn(
                        query["tab"][0],
                        TAB_VALUES,
                        f"tab 值必须落在五个允许值内：{href}",
                    )

    # ⑤ 锁定文案与真伪边界
    def test_text_lock(self) -> None:
        proposal_page = self._page("proposal", proposal=self.proposal_id)
        for locked_text in (
            "信息增益与效用分解",
            "生成日程变更预览",
            "二维距离—距离率",
        ):
            self.assertIn(
                locked_text,
                proposal_page,
                f"C-TEXT-LOCK@1 要求方案页逐字保留「{locked_text}」",
            )

        for tab in TABS:
            with self.subTest(tab=tab):
                page = self._representative_page(tab)
                self.assertIn("beamplanner", page, "C-TEXT-LOCK@1 要求每页含品牌名")
                self.assertNotIn("None", page, "C-TEXT-LOCK@1 禁止输出字面量 None")
                if tab in {"catalog", "events"}:
                    self.assertIn(
                        "csrf", page, f"{tab} 页必须输出 CSRF 隐藏字段"
                    )

    # ⑥ 主题切换（服务端首屏决定）
    def test_theme_switch(self) -> None:
        cases: tuple[tuple[str | None, str, str], ...] = (
            ("dense", "dense", "compact"),
            ("nope", "console", "comfortable"),
            (None, "console", "comfortable"),
            ("", "console", "comfortable"),
            ("default", "console", "comfortable"),
            ("reset", "console", "comfortable"),
        )
        for raw, expected_theme, expected_density in cases:
            with self.subTest(theme=raw):
                ctx = (
                    self._context("equipment")
                    if raw is None
                    else self._context("equipment", theme=raw)
                )
                self.assertEqual(
                    ctx.get("theme"),
                    expected_theme,
                    "C-CTX@1/C-THEME-MECH@1 要求 ctx[theme] 已归一化",
                )

                doc = _Doc(render_page(ctx))
                html_nodes = doc.tags("html")
                self.assertEqual(len(html_nodes), 1)
                self.assertEqual(
                    html_nodes[0].attrs.get("data-theme"), expected_theme
                )
                self.assertEqual(
                    html_nodes[0].attrs.get("data-density"), expected_density
                )

    # ⑦ 组件契约
    def test_components_contract(self) -> None:
        components = self._require_components()

        badge_html = components.badge("x", "ok")
        badge_doc = _Doc(badge_html)
        self.assertIn("badge--ok", badge_html, "badge 必须使用 tone 类名")
        self.assertEqual(
            _squash(badge_doc.text()), "x", "badge 必须携带文本（R4.2）"
        )

        empty_html = components.empty_state(
            "暂无方案", "从年度目录或新目标中心选择一个方案。"
        )
        empty_doc = _Doc(empty_html)
        hints = empty_doc.by_class("empty-state__hint")
        self.assertEqual(len(hints), 1, "empty_state 必须输出 .empty-state__hint")
        self.assertIn("从年度目录", _squash(hints[0].deep_text()))

        timeline_items = [
            {
                "label": "预约",
                "kind": "reservation",
                "start_utc": "2027-01-01T00:00:00Z",
                "end_utc": "2027-01-01T01:00:00Z",
            },
            {
                "label": "停机",
                "kind": "outage",
                "start_utc": "2027-01-01T02:00:00Z",
                "end_utc": "2027-01-01T03:00:00Z",
            },
            {
                "label": "任务",
                "kind": "task",
                "start_utc": "2027-01-01T04:00:00Z",
                "end_utc": "2027-01-01T05:00:00Z",
            },
            {
                "label": "候选",
                "kind": "proposal",
                "start_utc": "2027-01-01T06:00:00Z",
                "end_utc": "2027-01-01T07:00:00Z",
            },
            {
                "label": "锁定任务",
                "kind": "task",
                "locked": True,
                "start_utc": "2027-01-01T08:00:00Z",
                "end_utc": "2027-01-01T09:00:00Z",
            },
        ]
        timeline_html = components.timeline(timeline_items)
        timeline_doc = _Doc(timeline_html)
        legend_items = timeline_doc.by_class("timeline__legend-item")
        self.assertEqual(
            [_squash(node.deep_text()) for node in legend_items],
            ["预约", "停机", "任务", "候选方案", "锁定"],
            "C-COMPONENTS@1 要求时间轴固定 5 项图例且顺序固定",
        )

        labels = self._context("equipment").get("labels")
        self.assertIsInstance(
            labels,
            dict,
            "C-CTX@1/C-CTX-LABELS@1 要求 service 注入 labels 映射",
        )
        status_html = components.status_badge(QUALIFIED, labels=labels)
        self.assertEqual(
            _squash(_Doc(status_html).text()),
            "有依据满足能力条件",
            "status_badge 文本必须来自 ctx 标签映射",
        )
        self.assertIn("badge--ok", status_html)
        self.assertEqual(
            _squash(_Doc(components.status_badge(QUALIFIED)).text()),
            QUALIFIED,
            "labels 缺失时必须回退原值，证明 UI 未硬编码中文标签",
        )

    # ⑧ UI 层不得导入业务/算法模块
    def test_ui_has_no_business_import(self) -> None:
        ui_dir = ROOT / "app" / "ui"
        if not ui_dir.is_dir():
            self.fail(
                "app/ui 目录不存在"
            )

        python_files = sorted(ui_dir.rglob("*.py"))
        self.assertTrue(python_files, "app/ui 下必须存在 Python 模块")
        offenders = []
        for path in python_files:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or ""]
                else:
                    continue
                if any(module.split(".")[0] == "beamplanner" for module in modules):
                    offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(
            offenders, [], "R6.1/R6.6：app/ui/** 内不得出现 beamplanner 依赖"
        )

    # ⑨ 确认按钮 disabled 语义
    def test_confirm_button_disabled(self) -> None:
        base_ctx = self._context("schedule")
        base_version = (base_ctx.get("schedule") or {}).get("id") or "v0"

        def make_preview(status: str, validation_ok: bool) -> dict:
            return {
                "id": "pv-contract-test",
                "status": status,
                "validation": {"ok": validation_ok},
                "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
                "base_version_id": base_version,
                "diff": {"added": [], "removed": [], "unschedulable": []},
            }

        cases: tuple[tuple[str, bool, bool], ...] = (
            (BLOCKED, False, True),
            (READY, True, False),
            (READY, False, True),
        )
        for status, validation_ok, expect_disabled in cases:
            with self.subTest(status=status, validation_ok=validation_ok):
                ctx = dict(base_ctx)
                ctx["preview"] = make_preview(status, validation_ok)
                doc = _Doc(render_page(ctx))
                buttons = _find_button(doc, "确认并发布新版本")
                self.assertEqual(
                    len(buttons),
                    1,
                    "C-FORM-CONTRACT@1 要求确认按钮保持可见（R4.7）",
                )
                if expect_disabled:
                    self.assertIn("disabled", buttons[0].attrs)
                else:
                    self.assertNotIn("disabled", buttons[0].attrs)

    # ⑩ 页面不得暴露主题切换控件
    def test_no_theme_switcher_in_dom(self) -> None:
        for tab in TABS:
            with self.subTest(tab=tab):
                doc = _Doc(self._representative_page(tab))
                for node in doc.all():
                    self.assertNotEqual(
                        node.attrs.get("name"),
                        "theme",
                        "R3.8：页面 DOM 不得出现 name=\"theme\" 的主题选择控件",
                    )
                    node_id = node.attrs.get("id") or ""
                    self.assertNotEqual(
                        node_id, "theme", "R3.8：页面 DOM 不得出现 id=\"theme\" 控件"
                    )
                    self.assertFalse(
                        node_id.startswith("theme-"),
                        f"R3.8：页面 DOM 不得出现 id=\"theme-*\" 控件（命中 {node_id}）",
                    )

    # ⑪ 既有五页渲染回归
    def test_old_pages_still_render(self) -> None:
        for tab in TABS:
            with self.subTest(tab=tab):
                page = self._representative_page(tab)
                self.assertIsInstance(page, str, "C-PAGE-RENDER@1 要求返回 str")
                self.assertIn("<!doctype html>", page.lower())
                self.assertIn("beamplanner", page)
                self.assertNotIn("None", page)


if __name__ == "__main__":
    unittest.main()
