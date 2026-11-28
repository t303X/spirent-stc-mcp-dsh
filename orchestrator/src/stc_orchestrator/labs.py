"""Resolve an explicitly selected local two-port fixture into ordinary case answers."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .intake import Draft
from .intent import IntentError, intent_from_dict

_WIRING = {"chassis", "tx_port", "rx_ports", "src_mac", "dst_mac", "link_speed_bps"}


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise IntentError("台架配置中存在重复的名称或字段")
    return fields


def configured_labs() -> dict[str, Any]:
    location = os.environ.get("STC_LAB_PROFILES", "").strip()
    if not location:
        return {}
    try:
        labs = json.loads(Path(location).read_text(encoding="utf-8-sig"),
                          object_pairs_hook=_unique_fields)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise IntentError(f"无法读取 STC_LAB_PROFILES 台架配置：{exc}") from exc
    if not isinstance(labs, dict) or any(not name.strip() for name in labs):
        raise IntentError("台架配置应为按名称索引的 JSON 对象")
    result = {}
    for name, wiring in labs.items():
        if not isinstance(wiring, dict) or set(wiring) - _WIRING:
            raise IntentError(f"台架 {name!r} 只接受机箱、收发端口、MAC 和链路速率")
        validated = intent_from_dict({**wiring, "test_type": "rfc2544.throughput"}).to_dict()
        if len(validated["rx_ports"]) != 1 or not validated.get("dst_mac"):
            raise IntentError(f"两口台架 {name!r} 需要一个接收端口和目的 MAC")
        result[name] = validated
    return result


def wiring_answers(name: str, draft: Draft, answers: dict[str, Any] | None) -> dict[str, Any]:
    labs = configured_labs()
    if name not in labs:
        raise IntentError(f"没有名为 {name!r} 的台架。可用台架：{', '.join(labs) or '无'}")
    validated = labs[name]
    if (answers or {}).get("port_orientation"):
        raise IntentError("已命名台架的收发方向固定，需更换方向时请指定对应接线")
    # A named wiring diagram cannot silently change the user's target or reverse the link.
    for supplied in (draft.fields, answers or {}):
        explicit = {key: value for key, value in supplied.items() if key in _WIRING}
        normalized = intent_from_dict({**validated, **explicit}).to_dict()
        for key in explicit.keys() & validated.keys():
            if normalized.get(key) != validated[key]:
                raise IntentError(f"{key} 与台架 {name!r} 的接线冲突，请核实目标台架")
    validated.pop("test_type")
    return {**validated, **(answers or {})}
