from __future__ import annotations

from typing import Any

import yaml

from .models import Schedule
from .scheduler import default_end_action, default_start_action

HA_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _format_service(entity_id: str, service_name: str) -> str:
    if "." in service_name:
        return service_name
    domain = entity_id.split(".", 1)[0] if "." in entity_id else "homeassistant"
    return f"{domain}.{service_name}"


def _format_sun_offset(offset_minutes: int) -> str:
    sign = "-" if offset_minutes < 0 else "+"
    abs_m = abs(offset_minutes)
    hours, mins = divmod(abs_m, 60)
    return f"{sign}{hours:02d}:{mins:02d}:00"


def _build_time_or_sun_trigger(mode: str, time_str: str, offset: int, trigger_id: str) -> dict[str, Any]:
    if mode in ("sunrise", "sunset"):
        trig: dict[str, Any] = {
            "trigger": "sun",
            "event": mode,
            "id": trigger_id,
        }
        if offset != 0:
            trig["offset"] = _format_sun_offset(offset)
        return trig
    at_val = "00:00:00" if time_str == "24:00" else f"{time_str}:00"
    return {
        "trigger": "time",
        "at": at_val,
        "id": trigger_id,
    }


def _build_condition_clause(block) -> dict[str, Any] | None:
    if not block.condition_rule or not block.condition_rule.enabled:
        return None
    rule = block.condition_rule
    if rule.operator == "eq":
        return {"condition": "state", "entity_id": rule.entity_id, "state": rule.value}
    if rule.operator == "neq":
        return {
            "condition": "not",
            "conditions": [{"condition": "state", "entity_id": rule.entity_id, "state": rule.value}],
        }
    key = "below" if rule.operator == "lt" else "above"
    return {
        "condition": "numeric_state",
        "entity_id": rule.entity_id,
        key: float(rule.value),
    }


def schedule_to_ha_yaml(schedule: Schedule) -> str:
    """Convert a TimeBlocks Schedule into a standard Home Assistant automation YAML."""
    triggers: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []

    for idx, block in enumerate(schedule.blocks, start=1):
        if not block.enabled:
            continue

        start_trigger_id = f"start_{idx}_{block.id}"
        end_trigger_id = f"end_{idx}_{block.id}"

        triggers.append(
            _build_time_or_sun_trigger(
                block.start_mode, block.start_time, block.start_offset, start_trigger_id
            )
        )
        triggers.append(
            _build_time_or_sun_trigger(
                block.end_mode, block.end_time, block.end_offset, end_trigger_id
            )
        )

        start_days = [HA_WEEKDAYS[d] for d in block.days]
        if block.is_overnight or block.end_time == "24:00":
            end_days = [HA_WEEKDAYS[(d + 1) % 7] for d in block.days]
        else:
            end_days = start_days

        start_act = block.on_start or default_start_action(schedule.entity_id)
        end_act = block.on_end or default_end_action(schedule.entity_id)

        start_seq: dict[str, Any] = {
            "action": _format_service(schedule.entity_id, start_act.service),
            "target": {"entity_id": schedule.entity_id},
        }
        if start_act.data:
            start_seq["data"] = start_act.data

        end_seq: dict[str, Any] = {
            "action": _format_service(schedule.entity_id, end_act.service),
            "target": {"entity_id": schedule.entity_id},
        }
        if end_act.data:
            end_seq["data"] = end_act.data

        extra_cond = _build_condition_clause(block)
        end_at = "00:00:00" if block.end_time == "24:00" else f"{block.end_time}:00"

        if block.temp_rule and block.temp_rule.enabled:
            rule = block.temp_rule
            temp_on_trigger_id = f"temp_on_{idx}_{block.id}"
            temp_off_trigger_id = f"temp_off_{idx}_{block.id}"

            if rule.mode == "below":
                on_trigger: dict[str, Any] = {
                    "trigger": "numeric_state",
                    "entity_id": rule.sensor_entity_id,
                    "below": rule.target_temp,
                    "id": temp_on_trigger_id,
                }
                off_trigger: dict[str, Any] = {
                    "trigger": "numeric_state",
                    "entity_id": rule.sensor_entity_id,
                    "above": round(rule.target_temp + rule.hysteresis, 2),
                    "id": temp_off_trigger_id,
                }
                temp_on_condition: dict[str, Any] = {
                    "condition": "numeric_state",
                    "entity_id": rule.sensor_entity_id,
                    "below": rule.target_temp,
                }
            else:
                on_trigger = {
                    "trigger": "numeric_state",
                    "entity_id": rule.sensor_entity_id,
                    "above": rule.target_temp,
                    "id": temp_on_trigger_id,
                }
                off_trigger = {
                    "trigger": "numeric_state",
                    "entity_id": rule.sensor_entity_id,
                    "below": round(rule.target_temp - rule.hysteresis, 2),
                    "id": temp_off_trigger_id,
                }
                temp_on_condition = {
                    "condition": "numeric_state",
                    "entity_id": rule.sensor_entity_id,
                    "above": rule.target_temp,
                }

            if rule.sensor_entity_id.startswith("climate."):
                on_trigger["attribute"] = "current_temperature"
                off_trigger["attribute"] = "current_temperature"
                temp_on_condition["attribute"] = "current_temperature"

            triggers.append(on_trigger)
            triggers.append(off_trigger)

            start_if = [
                {
                    "condition": "or",
                    "conditions": [
                        {"condition": "trigger", "id": start_trigger_id},
                        {"condition": "trigger", "id": temp_on_trigger_id},
                    ],
                },
                {
                    "condition": "time",
                    "after": f"{block.start_time}:00",
                    "before": end_at,
                    "weekday": start_days,
                },
                temp_on_condition,
            ]
            if extra_cond:
                start_if.append(extra_cond)

            actions.append({"if": start_if, "then": [start_seq]})
            actions.append(
                {
                    "if": [
                        {
                            "condition": "or",
                            "conditions": [
                                {"condition": "trigger", "id": temp_off_trigger_id},
                                {"condition": "trigger", "id": end_trigger_id},
                            ],
                        }
                    ],
                    "then": [end_seq],
                }
            )
        else:
            start_if_simple: list[dict[str, Any]] = [
                {"condition": "trigger", "id": start_trigger_id},
                {"condition": "time", "weekday": start_days},
            ]
            if extra_cond:
                start_if_simple.append(extra_cond)
            actions.append({"if": start_if_simple, "then": [start_seq]})
            actions.append(
                {
                    "if": [
                        {"condition": "trigger", "id": end_trigger_id},
                        {"condition": "time", "weekday": end_days},
                    ],
                    "then": [end_seq],
                }
            )

    automation_doc = {
        "alias": f"TimeBlocks: {schedule.name}",
        "description": f"Vygenerováno z TimeBlocks pro {schedule.entity_id}",
        "mode": "single",
        "triggers": triggers,
        "actions": actions,
    }
    return yaml.safe_dump(automation_doc, sort_keys=False, allow_unicode=True)
