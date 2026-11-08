"""设备建档与编辑使用同一套字段、展示单位和输入范围。"""

from __future__ import annotations

from typing import Mapping

from ..equipment_fields import FIELDS, EquipmentField
from .format import esc


def _number_input(field: EquipmentField, value: str, error: str, focus: bool, example: str | None) -> str:
    identifier = f"eq-{field.name}"
    references = f"{identifier}-unit"
    attributes = " autofocus" if focus else ""
    message = ""
    if error:
        references += f" {identifier}-error"
        attributes += ' aria-invalid="true"'
        message = f'<p id="{identifier}-error" class="eq-field-error">{esc(error)}</p>'
    if example is not None:
        attributes += f' data-example="{esc(example)}"'
    direction = "numeric" if field.integer else "decimal"
    return f"""<div class="eq-edit-field">
      <label for="{identifier}">{esc(field.label)}</label>
      <div class="eq-edit-control"><input id="{identifier}" type="text" name="{esc(field.name)}"
        value="{esc(value)}" inputmode="{direction}" required{attributes} aria-describedby="{references}">
        <span class="eq-edit-unit" id="{identifier}-unit">{esc(field.unit)}</span></div>{message}</div>"""


def equipment_inputs(values: Mapping[str, str], errors: Mapping[str, str], examples: Mapping[str, str] | None = None) -> str:
    groups = []
    first_invalid = next(iter(errors), None)
    for key, title in (("station", "站址与几何"), ("radar", "雷达参数"), ("constraints", "观测约束")):
        inputs = "".join(
            _number_input(field, values.get(field.name, ""), errors.get(field.name, ""),
                          field.name == first_invalid, (examples or {}).get(field.name))
            for field in FIELDS if field.group == key
        )
        groups.append(
            f'<section class="eq-input-section" aria-labelledby="eq-group-{key}">'
            f'<h2 id="eq-group-{key}">{title}</h2><div class="eq-input-grid">{inputs}</div></section>'
        )
    return "".join(groups)
