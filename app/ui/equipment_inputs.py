"""设备建档与编辑使用同一套字段、展示单位和输入范围。"""

from __future__ import annotations

from typing import Mapping

from ..equipment_fields import FIELDS, EquipmentField
from .format import esc


def _number_input(field: EquipmentField, value: str, error: str, example: str | None) -> str:
    identifier = f"eq-{field.name}"
    # Number inputs discard invalid strings on load. Keep a rejected draft intact.
    kind = "text" if error else "number"
    attributes = "" if error else f' min="{field.minimum}" max="{field.maximum}" step="{field.step}"'
    references = f"{identifier}-unit {identifier}-hint"
    if error.startswith((field.label, f"请填写{field.label}")):
        attributes += ' aria-invalid="true"'
    if example is not None:
        attributes += f' data-example="{esc(example)}"'
    direction = "numeric" if field.integer else "decimal"
    return f"""<div class="eq-edit-field">
      <label for="{identifier}">{esc(field.label)}</label>
      <div class="eq-edit-control"><input id="{identifier}" type="{kind}" name="{esc(field.name)}"
        value="{esc(value)}" inputmode="{direction}" required{attributes} aria-describedby="{references}">
        <span class="eq-edit-unit" id="{identifier}-unit">{esc(field.unit)}</span></div>
      <small id="{identifier}-hint">{field.minimum:g} 至 {field.maximum:g}</small></div>"""


def equipment_inputs(values: Mapping[str, str], error: str = "", examples: Mapping[str, str] | None = None) -> str:
    groups = []
    for key, title in (("station", "站址与几何"), ("radar", "雷达参数"), ("constraints", "观测约束")):
        inputs = "".join(
            _number_input(field, values.get(field.name, ""), error, (examples or {}).get(field.name))
            for field in FIELDS if field.group == key
        )
        groups.append(
            f'<section class="eq-input-section" aria-labelledby="eq-group-{key}">'
            f'<h2 id="eq-group-{key}">{title}</h2><div class="eq-input-grid">{inputs}</div></section>'
        )
    return "".join(groups)
