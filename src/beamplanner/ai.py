"""方案科学解释：事实包、提示词、模型调用与输出校验。

本模块只消费已经算好的方案与工具结果，不重新计算 G/U，也不参与排序。
模型服务只通过一个 OpenAI 兼容接口访问，端点和模型名全部来自 Settings。
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import Settings
from .storage import EXPLANATION_FIELDS
from .utils import json_dumps, sha256_text

PROMPT_VERSION = "science-explanation-v3"

FIELD_TITLES = {
    "summary": "结论",
    "fills": "需要补充的信息",
    "uncertainties": "不确定性与边界",
    "tradeoffs": "方案权衡",
    "boundary": "适用边界",
}
FIELDS = EXPLANATION_FIELDS

SYSTEM_PROMPT = """你是地基行星雷达观测方案的科学解释助手。
只使用用户消息中 JSON 事实包提供的信息，不引入外部知识，不补充事实包里没有的参数或结论。
信息增益 G 是二维距离—距离率局部高斯模型下的定轨信息增益，不是探测概率或撞击风险。
如果计算分量有 reference_prior，G 和 U 是统一参考先验情景下的估算。实际轨道误差使用目标自身的定轨协方差。
如果事实包中的 G、效用、质量或成本为空、未知或不适用，必须按未知表述，不能填成 0 或估算值。
如果质量未达标或存在缺失参数，必须如实说明，不能写成达标或可直接执行。
写给排班的观测员。每段一到两句，使用目标名称、时刻和带单位的数字。不要照抄字段名、编号、英文状态值、变量或公式。
结论先说这段观测需要多少机时，预测信噪比与本站门限相差多少。区分准备时间和积分时间，未知量直接说缺什么。
如果有同一目标的对照方案，说明节省多少机时、预测信噪比相差多少，避免把可见等同于可排期。
说明实际回波变化会怎样影响判断。解释定轨信息时说明测距、测速能帮助缩小哪些不确定性，避免重复报分。
输出必须是 JSON 对象，只包含 summary、fills、uncertainties、tradeoffs、boundary 五个字符串字段，使用简体中文。
"""


class ModelError(ValueError):
    """模型调用失败，消息可直接展示给使用者。"""


def endpoint_host(settings: Settings) -> str:
    """取端点主机名用于落库取证；非法端点返回空串，避免落库时再抛错。"""
    try:
        return urllib.parse.urlparse(settings.llm_endpoint).hostname or ""
    except ValueError:
        return ""


def build_facts(
    proposal: dict[str, Any],
    target: dict[str, Any],
    alternatives: list[dict[str, Any]],
) -> dict[str, Any]:
    """把方案、目标与对照方案整理成模型可见的事实包。

    只保留解释需要的字段；设备明细、日程、身份和凭据不进入事实包。
    """
    physical = target.get("physical") or {}
    quality = proposal.get("quality") or {}
    cost = proposal.get("cost") or {}
    components = {key: value for key, value in (proposal.get("components") or {}).items() if key != "priority_score"}
    return {
        "target": {
            "id": target["id"],
            "name": target.get("name"),
            "object_type": target.get("object_type"),
            "orbit_version": target.get("orbit_version"),
            "covariance_status": target.get("covariance_status"),
            "diameter_km": physical.get("diameter_km"),
            "albedo": physical.get("albedo"),
        },
        "proposal": {
            "id": proposal["id"],
            "method": proposal["method"],
            "duration_s": proposal["duration_s"],
            "setup_seconds": proposal["setup_seconds"],
            "start_utc": proposal["start_utc"],
            "end_utc": proposal["end_utc"],
            "ranking_mode": proposal["ranking_mode"],
            "feasibility_status": proposal["feasibility_status"],
            "expires_at": proposal.get("expires_at"),
        },
        "tool_results": {
            "information_gain_nats": proposal.get("g_nats"),
            "gain_status": proposal.get("g_status"),
            "gain_dimension": proposal.get("g_dim"),
            "utility": proposal.get("u_value"),
            "utility_components": components,
            "predicted_snr_db": quality.get("snr_db"),
            "min_snr_db": quality.get("min_snr_db"),
            "quality_status": quality.get("status"),
            "missing_parameters": quality.get("missing") or [],
            "energy_kwh": cost.get("energy_kwh"),
            "estimated_cost": cost.get("money"),
        },
        "assumptions": _abstract_assumptions(proposal.get("assumptions") or []),
        "evidence_notes": _evidence_notes(proposal.get("evidence") or []),
        "alternatives": alternatives,
    }


_DEVICE_DETAIL_MARKERS = ("频率", "功率", "GHz", "MHz", "kW", "dBm")


def _abstract_assumptions(items: list[Any]) -> list[str]:
    """只保留抽象假设，剔除带设备频率、功率数值的条目。"""
    return [
        item.strip() for item in items
        if isinstance(item, str) and item.strip()
        and not any(marker in item for marker in _DEVICE_DETAIL_MARKERS)
    ]


def _evidence_notes(items: list[Any]) -> list[str]:
    notes = []
    for item in items[:5]:
        note = item.get("note") if isinstance(item, dict) else item
        if isinstance(note, str) and note.strip():
            notes.append(note.strip())
    return notes


def trim_alternatives(rows: list[dict[str, Any]], current_id: str) -> list[dict[str, Any]]:
    """从同目标同日候选里取效用最高的三条，排除当前方案与无 u_value 的方案。"""
    candidates = [row for row in rows if row["id"] != current_id and row.get("u_value") is not None]
    candidates.sort(key=lambda row: (-row["u_value"], row["duration_s"], row["id"]))
    return [
        {
            "id": row["id"],
            "method": row["method"],
            "duration_s": row["duration_s"],
            "setup_seconds": row.get("setup_seconds"),
            "predicted_snr_db": (row.get("quality") or {}).get("snr_db"),
            "start_utc": row["start_utc"],
            "end_utc": row["end_utc"],
            "u_value": row["u_value"],
            "ranking_mode": row["ranking_mode"],
            "feasibility_status": row["feasibility_status"],
        }
        for row in candidates[:3]
    ]


def input_hash(settings: Settings, facts: dict[str, Any]) -> str:
    """缓存键：提示词版本、完整端点、模型名与事实包一起决定一份解释。"""
    return sha256_text(
        "|".join((PROMPT_VERSION, settings.llm_endpoint, settings.llm_model, json_dumps(facts)))
    )


def build_messages(facts: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "事实包如下，请生成解释：\n" + json.dumps(
            facts, ensure_ascii=False, sort_keys=True
        )},
    ]


def explain(settings: Settings, facts: dict[str, Any]) -> dict[str, Any]:
    """调用模型并返回 ``output / usage / latency_ms``；失败抛 ModelError。"""
    started = time.monotonic()
    body = _post(settings, build_messages(facts))
    latency_ms = int((time.monotonic() - started) * 1000)
    content = _message_content(body)
    usage = body.get("usage")
    if not isinstance(usage, dict):
        raise ModelError("模型服务响应缺少 usage")
    return {"output": parse_output(content), "usage": usage, "latency_ms": latency_ms}


def _message_content(body: dict[str, Any]) -> Any:
    try:
        return body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelError("模型服务响应缺少 choices[0].message.content") from exc


def interpret_planning_request(settings: Settings, request: str, context: dict[str, Any]) -> dict[str, str]:
    """把自然语言转换为现有推荐入口使用的字段。"""
    fields = (
        "recommend", "recommend_target", "recommend_start", "recommend_end",
        "recommend_minutes", "recommend_margin", "recommend_priority", "method", "clarification",
    )
    system = (
        "把测距测速定轨需求转为 JSON 对象。所有字段值都是字符串。"
        "仅输出如下字段：" + "、".join(fields) + "。"
        "指定目标时 recommend=target，从候选列表中复制对应 ID。需求未明确其他目标时，"
        "可使用 selected_target 作为默认目标。"
        "如果请求是在调整 previous_query，保留其中用户没有要求改变的字段。"
        "没有指定目标且给出某一天时 recommend=day，目标留空。"
        "日期填 YYYY-MM-DD，按 UTC 解析。按目标未指定范围则使用给定的默认范围。"
        "recommend_minutes 是含准备时间的总机时上限，填正整数分钟。"
        "recommend_margin 填用户明确指定的 dB 数值。可选字段未指定时填写空字符串。"
        "recommend_priority 只能选 balanced（综合）、earliest（最早）、least_time（机时最少）。"
        "method 填 range_rate。要求成像等其他方式、无法判断目标或日期、"
        "只给了积分上限而机时含义需要确认时，在 clarification 中提出一个简短问题。"
        "使用上下文提供的日期与目标。不生成观测结论、指标或方案。"
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps({"context": context, "request": request}, ensure_ascii=False)},
    ]
    return parse_output(_message_content(_post(settings, messages)), fields)


_INTERNAL_TERM = re.compile(
    r"[a-z][a-z0-9]*_[a-z0-9_]+|(?<![a-z0-9])(?:null|unknown|nominal|insufficient|qualified|"
    r"utility|covariance|albedo|tool_results|prop-[a-z0-9-]+)(?![a-z0-9])", re.I
)


def contains_internal_terms(output: dict[str, str]) -> bool:
    return any(_INTERNAL_TERM.search(value) for value in output.values())


def parse_output(content: Any, fields: tuple[str, ...] = FIELDS) -> dict[str, str]:
    """校验模型输出的字符串字段，错误信息点明缺失字段。"""
    if not isinstance(content, str):
        raise ModelError("模型输出需要 JSON 文本")
    try:
        payload = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ModelError("模型输出不是合法 JSON") from exc
    if not isinstance(payload, dict):
        raise ModelError("模型输出需要 JSON 对象")
    missing = [field for field in fields if field not in payload]
    if missing:
        raise ModelError(f"模型输出缺少字段：{'、'.join(missing)}")
    invalid = [field for field in fields if not isinstance(payload[field], str)]
    if invalid:
        raise ModelError(f"模型输出字段需要字符串：{'、'.join(invalid)}")
    result = {field: payload[field].strip() for field in fields}
    if fields == FIELDS and contains_internal_terms(result):
        raise ModelError("解释中含有内部字段名，请重新生成。")
    return result


def _post(settings: Settings, messages: list[dict[str, str]]) -> dict[str, Any]:
    payload = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    try:
        request = urllib.request.Request(
            settings.llm_endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {settings.llm_api_key}",
            },
        )
        with urllib.request.urlopen(request, timeout=settings.llm_timeout) as response:
            raw = response.read(1_000_000).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise ModelError(f"模型服务返回 HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ModelError("模型服务不可达") from exc
    except TimeoutError as exc:
        raise ModelError(f"模型服务超时（{settings.llm_timeout} 秒）") from exc
    except http.client.HTTPException as exc:
        raise ModelError(f"模型服务响应读取失败：{type(exc).__name__}") from exc
    except OSError as exc:
        raise ModelError(f"模型服务连接失败：{type(exc).__name__}") from exc
    except ValueError:
        host = endpoint_host(settings) or "未知主机"
        raise ModelError(f"模型服务端点地址无效（主机 {host}）") from None
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ModelError("模型服务返回的内容不是 JSON") from exc
    if not isinstance(body, dict):
        raise ModelError("模型服务返回的内容不是 JSON 对象")
    return body
