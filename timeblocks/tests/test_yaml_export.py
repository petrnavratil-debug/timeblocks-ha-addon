from __future__ import annotations

import yaml

from app.models import BlockAction, ConditionRule, Schedule, TemperatureRule, TimeBlock
from app.yaml_export import schedule_to_ha_yaml


def test_yaml_export_standard_and_overnight() -> None:
    schedule = Schedule(
        name="Bojler a noční režim",
        entity_id="switch.bojler",
        blocks=[
            TimeBlock(
                id="day1",
                start_time="06:00",
                end_time="08:00",
                days=[0, 1],
                on_start=BlockAction(service="turn_on"),
                on_end=BlockAction(service="turn_off"),
            ),
            TimeBlock(
                id="night1",
                start_time="22:00",
                end_time="05:00",
                days=[0],  # Monday night -> Tuesday morning
            ),
        ],
    )

    raw_yaml = schedule_to_ha_yaml(schedule)
    parsed = yaml.safe_load(raw_yaml)

    assert parsed["alias"] == "TimeBlocks: Bojler a noční režim"
    assert len(parsed["triggers"]) == 4
    assert parsed["triggers"][0]["at"] == "06:00:00"
    assert parsed["triggers"][2]["at"] == "22:00:00"
    assert parsed["triggers"][3]["at"] == "05:00:00"

    # Check overnight end weekday shifted from mon -> tue
    night_end_action = parsed["actions"][3]
    assert night_end_action["if"][1]["weekday"] == ["tue"]


def test_yaml_export_with_temperature_rule() -> None:
    schedule = Schedule(
        name="Topení s teplotou",
        entity_id="switch.bojler",
        blocks=[
            TimeBlock(
                id="temp1",
                start_time="06:00",
                end_time="09:00",
                days=[0, 1, 2, 3, 4],
                temp_rule=TemperatureRule(
                    sensor_entity_id="sensor.teplota_obyvak",
                    mode="below",
                    target_temp=21.5,
                    hysteresis=0.5,
                ),
            )
        ],
    )
    parsed = yaml.safe_load(schedule_to_ha_yaml(schedule))
    assert len(parsed["triggers"]) == 4
    numeric_triggers = [t for t in parsed["triggers"] if t["trigger"] == "numeric_state"]
    assert len(numeric_triggers) == 2
    assert numeric_triggers[0]["below"] == 21.5
    assert numeric_triggers[1]["above"] == 22.0


def test_yaml_export_sun_and_condition() -> None:
    schedule = Schedule(
        name="Venkovní světlo",
        entity_id="light.venkovni_vstup",
        blocks=[
            TimeBlock(
                id="sun1",
                start_mode="sunset",
                start_offset=-15,
                end_mode="fixed",
                end_time="23:00",
                days=[0, 1, 2, 3, 4],
                condition_rule=ConditionRule(
                    entity_id="person.doma",
                    operator="eq",
                    value="home",
                ),
            )
        ],
    )
    parsed = yaml.safe_load(schedule_to_ha_yaml(schedule))
    assert parsed["triggers"][0]["trigger"] == "sun"
    assert parsed["triggers"][0]["event"] == "sunset"
    assert parsed["triggers"][0]["offset"] == "-00:15:00"
    assert parsed["actions"][0]["if"][2]["entity_id"] == "person.doma"
