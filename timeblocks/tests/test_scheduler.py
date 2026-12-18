from __future__ import annotations

import asyncio
from datetime import date, datetime

from app.ha_client import HomeAssistantClient
from app.models import (
    BlockAction,
    ConditionRule,
    ModeDateRange,
    OperationModeCreate,
    OperationModeUpdate,
    Schedule,
    ScheduleCreate,
    SolarRule,
    TemperatureRule,
    TimeBlock,
)
from app.scheduler import (
    TimeBlockScheduler,
    evaluate_condition_rule,
    evaluate_solar_gate,
    evaluate_temperature_gate,
    find_active_block,
    is_block_active_at,
    is_date_in_range,
    is_schedule_allowed_by_modes,
    resolve_block_minutes,
)
from app.storage import JsonStorage


def dt(year: int, month: int, day: int, hour: int, minute: int) -> datetime:
    return datetime(year, month, day, hour, minute)


def test_same_day_block_boundaries() -> None:
    # 2026-12-07 is Monday (weekday=0)
    block = TimeBlock(start_time="08:00", end_time="10:00", days=[0])
    assert is_block_active_at(block, dt(2026, 12, 7, 7, 59)) is False
    assert is_block_active_at(block, dt(2026, 12, 7, 8, 0)) is True
    assert is_block_active_at(block, dt(2026, 12, 7, 9, 59)) is True
    assert is_block_active_at(block, dt(2026, 12, 7, 10, 0)) is False
    # Tuesday (weekday=1) should be inactive
    assert is_block_active_at(block, dt(2026, 12, 8, 8, 30)) is False


def test_end_2400_block() -> None:
    block = TimeBlock(start_time="22:00", end_time="24:00", days=[0])
    assert is_block_active_at(block, dt(2026, 12, 7, 23, 59)) is True
    assert is_block_active_at(block, dt(2026, 12, 8, 0, 0)) is False


def test_overnight_block_across_weekdays() -> None:
    # Monday night 22:00 -> Tuesday morning 06:00
    block = TimeBlock(start_time="22:00", end_time="06:00", days=[0])
    assert is_block_active_at(block, dt(2026, 12, 7, 21, 59)) is False
    assert is_block_active_at(block, dt(2026, 12, 7, 22, 0)) is True
    assert is_block_active_at(block, dt(2026, 12, 7, 23, 55)) is True
    assert is_block_active_at(block, dt(2026, 12, 8, 0, 0)) is True
    assert is_block_active_at(block, dt(2026, 12, 8, 5, 59)) is True
    assert is_block_active_at(block, dt(2026, 12, 8, 6, 0)) is False
    # Tuesday night 22:00 is not enabled (only Monday)
    assert is_block_active_at(block, dt(2026, 12, 8, 22, 30)) is False


def test_sunday_overnight_to_monday() -> None:
    # Sunday (6) 23:00 -> Monday (0) 05:00
    # 2026-12-06 is Sunday, 2026-12-07 is Monday
    block = TimeBlock(start_time="23:00", end_time="05:00", days=[6])
    assert is_block_active_at(block, dt(2026, 12, 6, 23, 15)) is True
    assert is_block_active_at(block, dt(2026, 12, 7, 4, 30)) is True
    assert is_block_active_at(block, dt(2026, 12, 7, 5, 0)) is False


def test_disabled_block_or_schedule() -> None:
    block = TimeBlock(start_time="08:00", end_time="12:00", days=[0], enabled=False)
    schedule = Schedule(name="Test", entity_id="switch.bojler", enabled=True, blocks=[block])
    assert find_active_block(schedule, dt(2026, 12, 7, 9, 0)) is None

    block.enabled = True
    schedule.enabled = False
    assert find_active_block(schedule, dt(2026, 12, 7, 9, 0)) is None


def test_scheduler_transitions_and_back_to_back(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        storage.create_schedule(
            ScheduleCreate(
                name="Světlo obývák",
                entity_id="light.obyvak",
                blocks=[
                    TimeBlock(
                        id="blk1",
                        start_time="08:00",
                        end_time="10:00",
                        days=[0],
                        on_start=BlockAction(service="turn_on", data={"brightness_pct": 50}),
                    ),
                    TimeBlock(
                        id="blk2",
                        start_time="10:00",
                        end_time="12:00",
                        days=[0],
                        on_start=BlockAction(service="turn_on", data={"brightness_pct": 100}),
                    ),
                ],
            )
        )

        # Startup before block starts -> no action
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 7, 55), is_startup=True)
        assert events == []
        assert ha_client._demo_states["light.obyvak"]["state"] == "off"

        # 08:00 -> blk1 starts
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 8, 0))
        assert len(events) == 1
        assert events[0].event == "block_start"
        assert events[0].block_id == "blk1"
        assert ha_client._demo_states["light.obyvak"]["state"] == "on"
        assert ha_client._demo_states["light.obyvak"]["attributes"]["brightness_pct"] == 50

        # 10:00 -> seamless switch to blk2 (no turn_off in between)
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 0))
        assert len(events) == 1
        assert events[0].event == "block_start"
        assert events[0].block_id == "blk2"
        assert ha_client._demo_states["light.obyvak"]["attributes"]["brightness_pct"] == 100

        # 12:00 -> blk2 ends -> turn_off
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 12, 0))
        assert len(events) == 1
        assert events[0].event == "block_end"
        assert ha_client._demo_states["light.obyvak"]["state"] == "off"

    asyncio.run(run())


def test_temperature_gate_hysteresis() -> None:
    heat_rule = TemperatureRule(
        sensor_entity_id="sensor.teplota_obyvak",
        mode="below",
        target_temp=21.0,
        hysteresis=0.5,
    )
    assert evaluate_temperature_gate(heat_rule, False, None) is None
    assert evaluate_temperature_gate(heat_rule, True, None) is None
    assert evaluate_temperature_gate(heat_rule, False, 20.9) is True
    assert evaluate_temperature_gate(heat_rule, False, 21.1) is False
    # Deadband [21.0, 21.5): stays ON while heating up
    assert evaluate_temperature_gate(heat_rule, True, 21.3) is True
    assert evaluate_temperature_gate(heat_rule, True, 21.5) is False

    cool_rule = TemperatureRule(
        sensor_entity_id="sensor.teplota_obyvak",
        mode="above",
        target_temp=25.0,
        hysteresis=0.5,
    )
    assert evaluate_temperature_gate(cool_rule, False, 25.1) is True
    assert evaluate_temperature_gate(cool_rule, False, 24.9) is False
    assert evaluate_temperature_gate(cool_rule, True, 24.6) is True
    assert evaluate_temperature_gate(cool_rule, True, 24.5) is False


def test_scheduler_time_and_temperature_flow(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        storage.create_schedule(
            ScheduleCreate(
                name="Topení obývák",
                entity_id="switch.bojler",
                blocks=[
                    TimeBlock(
                        id="heat1",
                        start_time="08:00",
                        end_time="12:00",
                        days=[0],
                        temp_rule=TemperatureRule(
                            sensor_entity_id="sensor.teplota_obyvak",
                            mode="below",
                            target_temp=21.0,
                            hysteresis=0.5,
                        ),
                    )
                ],
            )
        )

        # Outside window even when cold -> stays OFF
        ha_client.set_demo_temperature("sensor.teplota_obyvak", 18.0)
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 7, 50), is_startup=True)
        assert events == []
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

        # Inside window and cold -> turns ON (temp_on)
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 8, 0))
        assert len(events) == 1
        assert events[0].event == "temp_on"
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # Inside hysteresis deadband (21.2 < 21.5) -> stays ON
        ha_client.set_demo_temperature("sensor.teplota_obyvak", 21.2)
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 8, 15))
        assert events == []
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # Warmed up to 21.6 >= 21.5 -> turns OFF (temp_off)
        ha_client.set_demo_temperature("sensor.teplota_obyvak", 21.6)
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 8, 30))
        assert len(events) == 1
        assert events[0].event == "temp_off"
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

        # Time window ends while already OFF -> no duplicate turn_off
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 12, 0))
        assert events == []

    asyncio.run(run())


def test_sunrise_sunset_resolution_and_overnight() -> None:
    sun = (7 * 60 + 30, 16 * 60 + 30)  # 07:30 sunrise, 16:30 sunset
    block = TimeBlock(
        start_mode="sunset",
        start_offset=-15,  # 16:15
        end_mode="sunrise",
        end_offset=30,  # 08:00 next day
        days=[0],  # Monday
    )
    assert resolve_block_minutes(block, sun) == (16 * 60 + 15, 8 * 60)
    assert is_block_active_at(block, dt(2026, 12, 7, 16, 14), sun_times=sun) is False
    assert is_block_active_at(block, dt(2026, 12, 7, 16, 15), sun_times=sun) is True
    assert is_block_active_at(block, dt(2026, 12, 8, 7, 59), sun_times=sun) is True
    assert is_block_active_at(block, dt(2026, 12, 8, 8, 0), sun_times=sun) is False


def test_condition_rule_evaluation() -> None:
    eq_rule = ConditionRule(entity_id="binary_sensor.okno", operator="eq", value="off")
    assert evaluate_condition_rule(eq_rule, "off") is True
    assert evaluate_condition_rule(eq_rule, "on") is False
    assert evaluate_condition_rule(eq_rule, "unavailable") is None

    gt_rule = ConditionRule(entity_id="zone.home", operator="gt", value="0")
    assert evaluate_condition_rule(gt_rule, "2") is True
    assert evaluate_condition_rule(gt_rule, "0") is False


def test_scheduler_condition_and_boost(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        created = storage.create_schedule(
            ScheduleCreate(
                name="Topení s oknem",
                entity_id="switch.bojler",
                blocks=[
                    TimeBlock(
                        id="cblk",
                        start_time="08:00",
                        end_time="12:00",
                        days=[0],
                        condition_rule=ConditionRule(
                            entity_id="binary_sensor.okno_obyvak",
                            operator="eq",
                            value="off",
                        ),
                    )
                ],
            )
        )

        # Window closed ("off") -> turns ON at 09:00
        ha_client._demo_states["binary_sensor.okno_obyvak"]["state"] = "off"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 9, 0))
        assert len(events) == 1
        assert events[0].event == "block_start"
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # Window opened ("on") -> turns OFF immediately
        ha_client._demo_states["binary_sensor.okno_obyvak"]["state"] = "on"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 9, 5))
        assert len(events) == 1
        assert events[0].event == "block_end"
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

        # Start Boost outside time window -> turns ON
        boost_entry = await scheduler.start_boost(created.id, minutes=30)
        assert boost_entry is not None
        assert boost_entry.event == "boost_on"
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # Cancel Boost outside time window -> turns OFF
        cancel_entry = await scheduler.cancel_boost(created.id)
        assert cancel_entry is not None
        assert cancel_entry.event == "boost_off"
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

    asyncio.run(run())


def test_new_schedule_created_mid_window_turns_on_immediately(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        storage.create_schedule(
            ScheduleCreate(
                name="Bojler teď",
                entity_id="switch.bojler",
                blocks=[
                    TimeBlock(
                        id="now1",
                        start_time="09:00",
                        end_time="11:00",
                        days=[0],
                    )
                ],
            )
        )

        # User creates block 09:00-11:00 at 09:44 (not startup) -> must turn ON immediately
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 9, 44), is_startup=False)
        assert len(events) == 1
        assert events[0].event == "block_start"
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

    asyncio.run(run())


def test_mode_date_ranges_and_new_year_wrap() -> None:
    xmas = ModeDateRange(
        enabled=True,
        start_date="2026-12-01",
        end_date="2026-01-06",
        recurring_yearly=True,
    )
    assert is_date_in_range(xmas, date(2026, 11, 30)) is False
    assert is_date_in_range(xmas, date(2026, 12, 1)) is True
    assert is_date_in_range(xmas, date(2026, 12, 24)) is True
    assert is_date_in_range(xmas, date(2027, 1, 6)) is True
    assert is_date_in_range(xmas, date(2027, 1, 7)) is False

    vacation = ModeDateRange(
        enabled=True,
        start_date="2026-07-10",
        end_date="2026-07-24",
        recurring_yearly=False,
    )
    assert is_date_in_range(vacation, date(2026, 7, 9)) is False
    assert is_date_in_range(vacation, date(2026, 7, 15)) is True
    assert is_date_in_range(vacation, date(2027, 7, 15)) is False


def test_scheduler_modes_switch_without_entity_conflict(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        # Ensure default modes exist (dovolena, vanoce, leto)
        storage.list_modes()

        # Two schedules for the same switch.bojler: normal (paused on dovolena) vs holiday (only on dovolena)
        storage.create_schedule(
            ScheduleCreate(
                name="Bojler běžný",
                entity_id="switch.bojler",
                exclude_mode_ids=["dovolena"],
                blocks=[TimeBlock(id="norm1", start_time="08:00", end_time="12:00", days=[0])],
            )
        )
        storage.create_schedule(
            ScheduleCreate(
                name="Bojler dovolená",
                entity_id="switch.bojler",
                mode_ids=["dovolena"],
                blocks=[TimeBlock(id="hol1", start_time="08:00", end_time="10:00", days=[0])],
            )
        )

        # Normal day at 09:00 -> normal schedule runs
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 9, 0))
        assert any(e.event == "block_start" and e.schedule_name == "Bojler běžný" for e in events)
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # Enable Dovolená at 09:10 -> holiday schedule takes over without turning boiler OFF!
        storage.update_mode("dovolena", OperationModeUpdate(enabled=True))
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 9, 10))
        assert not any(e.event == "block_end" for e in events)
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # At 10:05 holiday block ended and normal is excluded -> turns OFF
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 5))
        assert any(e.event == "block_end" for e in events)
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

        # Christmas schedule only active during Christmas date range
        storage.create_schedule(
            ScheduleCreate(
                name="Vánoční stromeček",
                entity_id="light.venkovni_vstup",
                mode_ids=["vanoce"],
                blocks=[TimeBlock(id="xmas1", start_time="16:00", end_time="22:00", days=[0])],
            )
        )
        # Dec 7 is in Christmas range (12-01..01-06) -> turns ON at 17:00
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 17, 0))
        assert any(e.schedule_name == "Vánoční stromeček" and e.event == "block_start" for e in events)
        # Jan 11 (Monday 2027) is outside Christmas range -> turns OFF
        events = await scheduler.evaluate_once(now=dt(2027, 1, 11, 17, 0))
        assert any(e.schedule_name == "Vánoční stromeček" and e.event == "block_end" for e in events)

    asyncio.run(run())


def test_scheduler_enforce_state_auto_recovery_and_cooldown(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        storage.create_schedule(
            ScheduleCreate(
                name="Bojler s hlídáním",
                entity_id="switch.bojler",
                enforce_state=True,
                blocks=[TimeBlock(id="b1", start_time="08:00", end_time="12:00", days=[0])],
            )
        )

        # Normal start at 08:00 -> ON
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 8, 0))
        assert any(e.event == "block_start" for e in events)
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # Device drops offline ("unavailable") -> should NOT spam
        ha_client._demo_states["switch.bojler"]["state"] = "unavailable"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 8, 5))
        assert events == []

        # Device reconnects in "off" state -> enforce_on turns it back ON!
        ha_client._demo_states["switch.bojler"]["state"] = "off"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 8, 6))
        assert len(events) == 1
        assert events[0].event == "enforce_on"
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # Immediately dropped to "off" again within 30s -> cooldown skips spam
        ha_client._demo_states["switch.bojler"]["state"] = "off"
        events = await scheduler.evaluate_once(now=datetime(2026, 12, 7, 8, 6, 30))
        assert events == []

        # After 60s cooldown -> enforces ON again
        events = await scheduler.evaluate_once(now=datetime(2026, 12, 7, 8, 7, 5))
        assert len(events) == 1
        assert events[0].event == "enforce_on"
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # Outside window (13:00), if stuck ON -> enforce_off turns it OFF
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 12, 0))
        assert any(e.event == "block_end" for e in events)
        ha_client._demo_states["switch.bojler"]["state"] = "on"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 13, 0))
        assert len(events) == 1
        assert events[0].event == "enforce_off"
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

    asyncio.run(run())


def test_solar_gate_hysteresis_and_inverted_export() -> None:
    rule = SolarRule(
        battery_entity_id="sensor.fve_baterie",
        battery_on_pct=95,
        battery_off_pct=85,
        power_entity_id="sensor.fve_vykon",
        power_on_w=2000,
        power_off_w=800,
    )
    assert evaluate_solar_gate(rule, False, 90, 3000) is False  # battery not full yet
    assert evaluate_solar_gate(rule, False, 96, 1500) is False  # power too low
    assert evaluate_solar_gate(rule, False, 96, 2500) is True  # both OK -> ON
    # Deadband while running (90% >= 85%, 1000W >= 800W) -> stays ON
    assert evaluate_solar_gate(rule, True, 90, 1000) is True
    assert evaluate_solar_gate(rule, True, 84, 3000) is False  # battery dropped below 85%

    inv_rule = SolarRule(
        power_entity_id="sensor.fve_pretok",
        power_on_w=1500,
        power_off_w=500,
        invert_power=True,
    )
    assert evaluate_solar_gate(inv_rule, False, None, -1800) is True
    assert evaluate_solar_gate(inv_rule, False, None, -1000) is False


def test_scheduler_solar_cloud_buffer_and_temp_cap(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        storage.create_schedule(
            ScheduleCreate(
                name="Bojler FVE přebytky",
                entity_id="switch.bojler",
                blocks=[
                    TimeBlock(
                        id="fve1",
                        start_time="09:00",
                        end_time="17:00",
                        days=[0],
                        solar_rule=SolarRule(
                            battery_entity_id="sensor.fve_baterie",
                            battery_on_pct=95,
                            battery_off_pct=85,
                            power_entity_id="sensor.fve_vykon",
                            power_on_w=2000,
                            power_off_w=800,
                            off_delay_minutes=3,
                        ),
                        temp_rule=TemperatureRule(
                            sensor_entity_id="sensor.teplota_bojler",
                            mode="below",
                            target_temp=65.0,
                            hysteresis=1.0,
                        ),
                    )
                ],
            )
        )

        # Sunny + full battery (96%, 3200W) + boiler 44°C -> turns ON
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 0))
        assert len(events) == 1
        assert events[0].event == "solar_on"
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # Passing cloud drops PV to 400W -> stays ON during 3-minute cloud buffer
        ha_client._demo_states["sensor.fve_vykon"]["state"] = "400"
        assert await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 1)) == []
        assert await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 3)) == []
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # After 3 full minutes of cloud (10:04) -> turns OFF (solar_off)
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 4))
        assert len(events) == 1
        assert events[0].event == "solar_off"
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

        # Sun returns (3000W) -> turns back ON, then boiler hits 66.5°C -> temp_off stops it!
        ha_client._demo_states["sensor.fve_vykon"]["state"] = "3000"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 10))
        assert events[0].event == "solar_on"

        ha_client.set_demo_temperature("sensor.teplota_bojler", 66.5)
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 20))
        assert len(events) == 1
        assert events[0].event == "temp_off"
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

    asyncio.run(run())


def test_scheduler_zero_export_probe_with_weather(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        storage.create_schedule(
            ScheduleCreate(
                name="Bojler bezpřetoková FVE",
                entity_id="switch.bojler",
                blocks=[
                    TimeBlock(
                        id="probe1",
                        start_time="09:00",
                        end_time="17:00",
                        days=[0],
                        solar_rule=SolarRule(
                            battery_entity_id="sensor.fve_baterie",
                            battery_on_pct=98,
                            battery_off_pct=90,
                            power_entity_id="sensor.fve_vykon",
                            power_on_w=2000,
                            power_off_w=800,
                            probe_mode=True,
                            probe_duration_seconds=60,
                            probe_interval_minutes=20,
                            weather_entity_id="weather.forecast_home",
                            weather_allow_partlycloudy=True,
                        ),
                    )
                ],
            )
        )

        # Battery full (99%), inverter curtailed PV to 200W, but weather is RAINY -> do NOT probe!
        ha_client._demo_states["sensor.fve_baterie"]["state"] = "99"
        ha_client._demo_states["sensor.fve_vykon"]["state"] = "200"
        ha_client._demo_states["weather.forecast_home"]["state"] = "rainy"
        assert await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 0)) == []
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

        # Weather turns SUNNY -> starts 60s test probe!
        ha_client._demo_states["weather.forecast_home"]["state"] = "sunny"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 5))
        assert len(events) == 1
        assert events[0].event == "solar_on"
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # At +30s still probing -> stays ON
        assert await scheduler.evaluate_once(now=datetime(2026, 12, 7, 10, 5, 30)) == []
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

        # At +65s PV stayed at 300W (cloudy in reality) -> probe FAILS -> turns OFF + 20m cooldown
        ha_client._demo_states["sensor.fve_vykon"]["state"] = "300"
        events = await scheduler.evaluate_once(now=datetime(2026, 12, 7, 10, 6, 5))
        assert len(events) == 1
        assert events[0].event == "solar_off"
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

        # During 20m cooldown (10:15) -> does NOT probe again
        assert await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 15)) == []
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

        # After 20m cooldown (10:27) -> probes again, this time MPPT ramps to 2600W -> stays ON!
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 27))
        assert len(events) == 1
        assert events[0].event == "solar_on"
        ha_client._demo_states["sensor.fve_vykon"]["state"] = "2600"
        assert await scheduler.evaluate_once(now=datetime(2026, 12, 7, 10, 28, 5)) == []
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

    asyncio.run(run())


def test_solar_battery_only_mode(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        storage.create_schedule(
            ScheduleCreate(
                name="Bojler jen baterie",
                entity_id="switch.bojler",
                blocks=[
                    TimeBlock(
                        id="bat1",
                        start_time="09:00",
                        end_time="17:00",
                        days=[0],
                        solar_rule=SolarRule(
                            battery_entity_id="sensor.fve_baterie",
                            battery_on_pct=98,
                            battery_off_pct=90,
                            power_entity_id=None,
                            off_delay_minutes=0,
                        ),
                    )
                ],
            )
        )

        ha_client._demo_states["sensor.fve_baterie"]["state"] = "99"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 11, 0))
        assert len(events) == 1 and events[0].event == "solar_on"

        ha_client._demo_states["sensor.fve_baterie"]["state"] = "88"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 11, 10))
        assert len(events) == 1 and events[0].event == "solar_off"

    asyncio.run(run())


def test_solar_pv_voltage_gate_allows_vmp_drop_under_load(tmp_path) -> None:
    async def run() -> None:
        storage = JsonStorage(data_dir=tmp_path)
        ha_client = HomeAssistantClient()
        scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

        storage.create_schedule(
            ScheduleCreate(
                name="Bojler s napětím PV",
                entity_id="switch.bojler",
                blocks=[
                    TimeBlock(
                        id="volt1",
                        start_time="09:00",
                        end_time="17:00",
                        days=[0],
                        solar_rule=SolarRule(
                            battery_entity_id="sensor.fve_baterie",
                            battery_on_pct=95,
                            battery_off_pct=85,
                            power_entity_id="sensor.fve_vykon",
                            power_on_w=2000,
                            power_off_w=800,
                            voltage_entity_id="sensor.fve_napeti_pv1",
                            voltage_min_v=320.0,
                            probe_mode=True,
                            probe_duration_seconds=60,
                        ),
                    )
                ],
            )
        )

        # Low PV voltage (180V < 320V) -> blocks probe even when battery is full
        ha_client._demo_states["sensor.fve_baterie"]["state"] = "98"
        ha_client._demo_states["sensor.fve_vykon"]["state"] = "150"
        ha_client._demo_states["sensor.fve_napeti_pv1"]["state"] = "180.0"
        assert await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 0)) == []
        assert ha_client._demo_states["switch.bojler"]["state"] == "off"

        # High open-circuit PV voltage (385V >= 320V) -> starts probe
        ha_client._demo_states["sensor.fve_napeti_pv1"]["state"] = "385.0"
        events = await scheduler.evaluate_once(now=dt(2026, 12, 7, 10, 5))
        assert len(events) == 1 and events[0].event == "solar_on"

        # Under load, voltage naturally drops from Voc (385V) to Vmp (290V), power ramps to 2600W -> stays ON!
        ha_client._demo_states["sensor.fve_napeti_pv1"]["state"] = "290.0"
        ha_client._demo_states["sensor.fve_vykon"]["state"] = "2600"
        assert await scheduler.evaluate_once(now=datetime(2026, 12, 7, 10, 6, 5)) == []
        assert ha_client._demo_states["switch.bojler"]["state"] == "on"

    asyncio.run(run())
