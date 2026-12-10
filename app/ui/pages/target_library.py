from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urlencode

from ..components import button, csrf_field, empty_state, field_list, form, hidden_fields, page_head, panel, table, td
from ..format import esc, fmt_num, fmt_utc, target_label
from ..nav import page_url


STATUS_LABELS = {
    "qualified": "模型估算达标", "quality_failed": "几何可见，质量未达标", "geometry_only": "几何可见，质量未知",
    "no_geometry": "未找到几何窗口", "unevaluated": "未评估", "unknown": "无法判断", "demo": "合成目标",
}
REASONS = {
    "below_snr": "已评估的时段均低于当前设备的 SNR 门限。",
    "no_window": "本年度扫描未找到几何窗口，后续年份待算。",
    "needs_catalog": "当前工作区尚无此目标的匹配评估。",
    "cad_only": "已保存 CAD 基础档案，等待补取 SBDB 轨道。",
    "method_not_configured": "设备未配置测距/测速方式。",
    "window_too_short": "窗口时长不足，无法容纳设备准备和任一支持的积分时长。",
    "sbdb_failed": "SBDB 档案获取失败，请管理员续跑初始化批次。",
    "sbdb_missing": "SBDB 未提供可用的目标轨道。",
    "no_library_record": "该目标来自工作区事件，当前 CAD 目标库尚无对应档案。",
}
SOURCE_LABELS = {"jpl_cad": "JPL CAD", "jpl_cad+sbdb": "JPL CAD + SBDB", "jpl_sbdb": "JPL SBDB",
                 "synthetic-demo": "合成演示"}


def _name(target: Mapping[str, Any]) -> str:
    return target_label(target["name"], target["id"])


def _status(row: Mapping[str, Any]) -> str:
    return "几何可见，时段不足" if row["reason"] == "window_too_short" else STATUS_LABELS[row["status"]]


def source_records(records: list[dict[str, Any]], workspace: str) -> str:
    rows = []
    for record in records:
        saved = esc("/api/target-snapshot?" + urlencode({"workspace": workspace, "id": record["id"]}))
        url = esc(record["url"])
        rows.append((SOURCE_LABELS[record["source"]],
                     f'<a href="{saved}">查看保存的响应</a> · <a href="{url}">来源 URL</a>'
                     f'<br>{fmt_utc(record["fetched_at"])} UTC<br><code class="library-digest">{esc(record["sha256"])}</code>'))
    return field_list(rows, columns=1)


def _detail(ctx: Mapping[str, Any], workspace: str, library: Mapping[str, Any]) -> str:
    row = library["selection"]
    target = row["target"]
    detail = row["detail"]
    physical = target["physical"]
    reason = REASONS.get(row["reason"], "")
    if row["reason"] == "missing_physical":
        missing = [label for key, label in (("diameter_km", "直径"), ("albedo", "光学几何反照率"))
                   if physical.get(key) is None]
        reason = "缺少" + "、".join(missing) + "。" if missing else "目标物理参数不满足估算要求。"
    facts = [("本站评估", esc(_status(row))),
             ("直径（km）", esc(fmt_num(physical.get("diameter_km"), 3))),
             ("光学几何反照率", esc(fmt_num(physical.get("albedo"), 3)))]
    if detail is not None:
        approach = detail["approach"]
        facts.extend((("目标编号", esc(detail["designation"])),
                      ("CAD 接近时间（TDB）", esc(approach["approach_tdb"])),
                      ("CAD 地心名义距离（AU）", esc(fmt_num(approach["distance_au"], 6))),
                      ("CAD 相对速度（km/s）", esc(fmt_num(approach["v_rel_kms"], 3))),
                      ("绝对星等 H", esc(fmt_num(approach["h_mag"], 2)))))
    content = field_list(facts) + (f'<p class="muted">{esc(reason)}</p>' if reason else "")
    if target["elements"]:
        labels = {"a_au": "半长轴（AU）", "e": "偏心率", "i_deg": "倾角（°）", "raan_deg": "升交点赤经（°）",
                  "argp_deg": "近心点幅角（°）", "mean_anomaly_deg": "J2000 平近点角（°）"}
        orbit = [(label, esc(fmt_num(target["elements"].get(key), 6))) for key, label in labels.items()]
        content += '<details class="op-details"><summary>轨道根数</summary>' + field_list(orbit) + '</details>'
    if row["sources"]:
        content += ('<details class="op-details"><summary>来源快照与估算依据</summary>'
                    + (f'<p>{esc(library["model_note"])}</p>' if target["elements"] else "")
                    + source_records(row["sources"], workspace) + '</details>')
    catalog = library["catalog"]
    if row["assessment"] is not None and row["status"] in {"qualified", "quality_failed", "geometry_only"}:
        catalog_id = catalog["id"]
        windows = page_url(workspace, "catalog", catalog=catalog_id, mode="target", target=target["id"])
        content += f'<p><a href="{windows}">查看本站窗口</a></p>'
        days = row["assessment"]["days"]
        if days:
            rows = []
            for day, durations in days.items():
                action = form("/actions/generate_day_proposals", csrf_field(ctx["csrf"])
                              + hidden_fields({"workspace": workspace, "catalog": catalog_id, "target": target["id"],
                                               "day": day, "mode": "target"})
                              + f'<button type="submit" class="cat-plan-link" aria-label="规划 {day} UTC">规划该日</button>')
                rows.append(f'<tr>{td(day, mono=True)}{td(" / ".join(map(str, durations)))}<td>{action}</td></tr>')
            dates = table((("达标日期（UTC）", "left"), ("积分时长（s）", "left"), ("规划", "left")), "".join(rows))
            content += panel("达标日期", f'<div class="workbench-readout">{dates}</div>')
    return panel(_name(target), content)


def render(ctx: Mapping[str, Any]) -> str:
    workspace = ctx["workspace"]["id"]
    library = ctx["library"]
    base_url = page_url(workspace, "catalog")
    back = f'<a class="btn btn--secondary" href="{base_url}">返回年度机会目录</a>'
    filters = {"library_q": library["search"], "library_status": library["status"]}
    evaluate = ""
    if library["can_evaluate"] and not library["requested_target"]:
        evaluate = form("/actions/survey", csrf_field(ctx["csrf"])
                        + hidden_fields({"workspace": workspace, "library": "1", **filters})
                        + button("生成本站评估"))
    head = page_head(kicker="", title="全部目标", actions=back + evaluate)
    state = library["state"]
    if library["source"] == "real" and state is None and library["total"] == 0 and not library["search"]:
        return head + empty_state("真实目标库未初始化", "请管理员运行目标库初始化脚本。")
    if library["requested_target"]:
        url = page_url(workspace, "catalog", library=1, library_q=library["search"],
                       library_status=library["status"], library_page=library["page"])
        detail = (_detail(ctx, workspace, library) if library["selection"] is not None
                  else empty_state("目标不可用", "请从当前目标库选择目标。"))
        return head + f'<p><a href="{url}">返回目标列表</a></p>' + detail
    if state is not None and state["cad_query_empty"] and library["total"] == 0:
        return head + empty_state("CAD 查询未返回接近事件", "可核对已初始化的日期区间与地心距离范围。")
    options = '<option value="">全部状态</option>'
    for status, label in STATUS_LABELS.items():
        if (status == "demo") == (library["source"] == "demo"):
            selected = ' selected' if status == library["status"] else ''
            options += f'<option value="{status}"{selected}>{label}</option>'
    search = ('<form class="cat-date-picker" action="/" method="get">'
              + hidden_fields({"workspace": workspace, "tab": "catalog", "library": 1})
              + f'<label>名称或编号<input class="input" type="search" name="library_q" value="{esc(library["search"])}"></label>'
              + f'<label>本站评估<select class="input" name="library_status">{options}</select></label>'
              + button("筛选目标") + '</form>')
    rows = []
    for row in library["rows"]:
        target = row["target"]
        url = page_url(workspace, "catalog", library=1, library_target=target["id"], library_q=library["search"],
                       library_status=library["status"], library_page=library["page"])
        rows.append(f'<tr><td><a href="{url}">{esc(_name(target))}</a></td>'
                    + td(SOURCE_LABELS.get(target["source"], target["source"])) + td(_status(row)) + '</tr>')
    if not rows:
        results = empty_state("没有匹配的目标", "可清除筛选条件或返回首页。",
                              action=f'<a href="{page_url(workspace, "catalog", library=1)}">清除筛选</a>')
    else:
        results = '<div class="workbench-readout">' + table(
            (("目标", "left"), ("来源", "left"), ("本站评估", "left")), "".join(rows),
        ) + '</div>'
    links = []
    for number, label in ((library["page"] - 1 if library["page"] > 1 else None, "上一页"),
                          (library["next_page"], "下一页")):
        if number is not None:
            url = page_url(workspace, "catalog", library=1, library_q=library["search"],
                           library_status=library["status"], library_page=number)
            links.append(f'<a class="btn btn--secondary" href="{url}">{label}</a>')
    pager = ""
    if library["total"]:
        page, page_count = library["page"], library["page_count"]
        jump = ""
        if page_count > 1:
            fields = hidden_fields({"workspace": workspace, "tab": "catalog", "library": "1", **filters})
            fields += (f'<label>页码 <input class="input" type="number" name="library_page" min="1" '
                       f'max="{page_count}" value="{page}" required></label>')
            jump = form("/", fields + button("跳转", variant="secondary"), method="get", cls="library-page-jump")
        pager = (f'<nav class="library-pagination" aria-label="目标库分页">{" ".join(links)}'
                 f'<span>第 {page} / {page_count} 页</span>{jump}</nav>')
    note = ""
    if library["source"] == "real":
        if state is not None:
            note += (f'<p class="muted">CAD 接近筛选 {esc(state["cad_year_start"])} 至 {esc(state["cad_year_end"])}'
                     f'（截止日不含） · 地心名义距离 ≤ {esc(state["dist_max_au"])} AU</p>')
            note += (f'<p class="muted">已取得 SBDB 轨道档案 {state["sbdb_ready_count"]} 个 · '
                     f'本站已评估 {library["evaluated_count"]} 个 · 按目标编号排序</p>')
        if library["needs_refresh"]:
            note += '<p class="notice">设备名义距离上限已扩大，请管理员运行初始化脚本的 --refresh-range。</p>'
        if not library["initialized"]:
            note += '<p class="notice">真实目标库未初始化，请管理员运行初始化脚本。</p>'
        elif library["catalog"] is None and library["can_evaluate"]:
            note += '<p class="notice">可点击「生成本站评估」，用当前设备参数计算已有轨道档案的目标。</p>'
    return head + note + search + panel(f'{library["total"]} 个目标', results + pager)
