from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .ha_client import HomeAssistantClient
from .models import (
    BlockAction,
    ConditionRule,
    ExecutionLogEntry,
    ModeDateRange,
    OperationMode,
    Schedule,
    ScheduleUpdate,
    SolarRule,
    TemperatureRule,
    TimeBlock,
    parse_time_to_minutes,
)
from .storage import JsonStorage

logger = logging.getLogger("timeblocks.scheduler")
BOOST_MARKER = "__boost__"
ENFORCE_COOLDOWN_SECONDS = 60


def is_entity_state_on(entity_id: str, actual_state: str | None) -> bool | None:
    """Interpret HA entity state as True (on/open/active), False (off/closed), or None (unavailable)."""
    if actual_state is None:
        return None
    norm = actual_state.strip().lower()
    if norm in ("unknown", "unavailable", ""):
        return None
    domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
    if domain == "cover":
        if norm in ("open", "opening"):
            return True
        if norm in ("closed", "closing"):
            return False
        return None
    if domain == "climate":
        return norm != "off"
    if norm == "on":
        return True
    if norm == "off":
        return False
    return None


def _parse_date_parts(value: str, fallback_year: int) -> tuple[int, int, int]:
    parts = value.split("-")
    if len(parts) == 2:
        return fallback_year, int(parts[0]), int(parts[1])
    return int(parts[0]), int(parts[1]), int(parts[2])


def is_date_in_range(rule: ModeDateRange | None, today: date) -> bool:
    """Return True if `today` falls within `rule` (supports yearly recurring & New Year wrap)."""
    if rule is None or not rule.enabled:
        return False
    sy, sm, sd = _parse_date_parts(rule.start_date, today.year)
    ey, em, ed = _parse_date_parts(rule.end_date, today.year)

    if rule.recurring_yearly:
        start_md = (sm, sd)
        end_md = (em, ed)
        today_md = (today.month, today.day)
        if start_md <= end_md:
            return start_md <= today_md <= end_md
        return today_md >= start_md or today_md <= end_md

    try:
        start_d = date(sy, sm, sd)
        end_d = date(ey, em, ed)
    except ValueError:
        return False
    return start_d <= today <= end_d


def is_schedule_allowed_by_modes(schedule: Schedule, active_mode_ids: set[str]) -> bool:
    """Return True if `schedule` is allowed to run under currently active modes."""
    if schedule.exclude_mode_ids and any(m in active_mode_ids for m in schedule.exclude_mode_ids):
        return False
    if schedule.mode_ids and not any(m in active_mode_ids for m in schedule.mode_ids):
        return False
    return True


def resolve_block_minutes(
    block: TimeBlock,
    sun_times: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """Resolve effective (start_minutes, end_minutes) considering sunrise/sunset + offset."""
    sunrise_m, sunset_m = sun_times or (7 * 60 + 45, 16 * 60 + 5)

    if block.start_mode == "sunrise":
        start_m = max(0, min(1439, sunrise_m + block.start_offset))
    elif block.start_mode == "sunset":
        start_m = max(0, min(1439, sunset_m + block.start_offset))
    else:
        start_m = parse_time_to_minutes(block.start_time)

    if block.end_mode == "sunrise":
        end_m = max(0, min(1439, sunrise_m + block.end_offset))
    elif block.end_mode == "sunset":
        end_m = max(0, min(1439, sunset_m + block.end_offset))
    else:
        end_m = parse_time_to_minutes(block.end_time, allow_2400=True)

    return start_m, end_m


def is_block_active_at(
    block: TimeBlock,
    now: datetime,
    sun_times: tuple[int, int] | None = None,
) -> bool:
    """Return True if the given TimeBlock covers `now` (supports overnight and sun-based ranges)."""
    if not block.enabled:
        return False

    weekday = now.weekday()  # 0=Mon .. 6=Sun
    prev_weekday = (weekday - 1) % 7
    now_minutes = now.hour * 60 + now.minute

    start_m, end_m = resolve_block_minutes(block, sun_times)
    if start_m == end_m:
        return False

    if end_m > start_m:
        return weekday in block.days and start_m <= now_minutes < end_m
    in_today_part = weekday in block.days and now_minutes >= start_m
    in_yesterday_tail = prev_weekday in block.days and now_minutes < end_m
    return in_today_part or in_yesterday_tail


def find_active_block(
    schedule: Schedule,
    now: datetime,
    sun_times: tuple[int, int] | None = None,
) -> TimeBlock | None:
    """Return the first enabled TimeBlock in `schedule` that is active at `now`."""
    if not schedule.enabled:
        return None
    for block in schedule.blocks:
        if is_block_active_at(block, now, sun_times=sun_times):
            return block
    return None


def evaluate_condition_rule(rule: ConditionRule, actual_state: str | None) -> bool | None:
    """Evaluate an entity condition rule ('only when ...'). Returns None if unavailable."""
    if actual_state is None or actual_state.lower() in ("unknown", "unavailable", ""):
        return None
    target = rule.value.strip()
    if rule.operator == "eq":
        return actual_state.strip().lower() == target.lower()
    if rule.operator == "neq":
        return actual_state.strip().lower() != target.lower()
    try:
        actual_num = float(actual_state)
        target_num = float(target)
    except ValueError:
        return None
    if rule.operator == "lt":
        return actual_num < target_num
    return actual_num > target_num


def is_boost_active(schedule: Schedule, now_utc: datetime) -> bool:
    if not schedule.boost_until:
        return False
    try:
        until_dt = datetime.fromisoformat(schedule.boost_until.replace("Z", "+00:00"))
        if until_dt.tzinfo is None:
            until_dt = until_dt.replace(tzinfo=timezone.utc)
        return now_utc < until_dt
    except ValueError:
        return False


def evaluate_temperature_gate(
    rule: TemperatureRule,
    currently_on: bool,
    current_temp: float | None,
) -> bool | None:
    """Return True (should be ON), False (should be OFF), or None (sensor unavailable)."""
    if current_temp is None:
        return None
    if rule.mode == "below":
        if currently_on:
            return current_temp < (rule.target_temp + rule.hysteresis)
        return current_temp < rule.target_temp
    if currently_on:
        return current_temp > (rule.target_temp - rule.hysteresis)
    return current_temp > rule.target_temp


def is_weather_sunny_enough(
    weather_state: str | None,
    allow_partlycloudy: bool = True,
) -> bool | None:
    """Return True if HA weather state indicates sunshine suitable for FVE surplus."""
    if weather_state is None:
        return None
    norm = weather_state.strip().lower()
    if norm in ("unknown", "unavailable", ""):
        return None
    allowed = {"sunny", "exceptional", "clear"}
    if allow_partlycloudy:
        allowed.update({"partlycloudy", "windy"})
    return norm in allowed


def evaluate_solar_gate(
    rule: SolarRule,
    currently_on: bool,
    battery_pct: float | None,
    power_w: float | None,
) -> bool | None:
    """Evaluate FVE surplus rule (battery % and/or PV/export W with hysteresis)."""
    if rule.battery_entity_id and battery_pct is None:
        return None
    if rule.power_entity_id and power_w is None:
        return None

    effective_power = (-power_w if rule.invert_power else power_w) if power_w is not None else 0.0
    if currently_on:
        battery_ok = (rule.battery_entity_id is None) or (
            battery_pct is not None and battery_pct >= rule.battery_off_pct
        )
        power_ok = (rule.power_entity_id is None) or (effective_power >= rule.power_off_w)
        return battery_ok and power_ok

    battery_ok = (rule.battery_entity_id is None) or (
        battery_pct is not None and battery_pct >= rule.battery_on_pct
    )
    power_ok = (rule.power_entity_id is None) or (effective_power >= rule.power_on_w)
    return battery_ok and power_ok


def default_start_action(entity_id: str) -> BlockAction:
    domain = entity_id.split(".", 1)[0] if "." in entity_id else "homeassistant"
    if domain == "cover":
        return BlockAction(service="open_cover")
    return BlockAction(service="turn_on")


def default_end_action(entity_id: str) -> BlockAction:
    domain = entity_id.split(".", 1)[0] if "." in entity_id else "homeassistant"
    if domain == "cover":
        return BlockAction(service="close_cover")
    return BlockAction(service="turn_off")


class TimeBlockScheduler:
    """Evaluates schedules periodically and fires HA actions on block transitions."""

    def __init__(self, storage: JsonStorage, ha_client: HomeAssistantClient) -> None:
        self.storage = storage
        self.ha_client = ha_client
        # Tracks last known active output block id (or None) per schedule_id
        self._active_blocks: dict[str, str | None] = {}
        # Tracks last time-window block id to detect block boundaries cleanly
        self._window_blocks: dict[str, str | None] = {}
        self._initialized = False
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._time_zone = "Europe/Prague"
        self._sun_times: tuple[int, int] = (7 * 60 + 45, 16 * 60 + 5)
        self._active_mode_reasons: dict[str, list[str]] = {}
        self._last_enforce_at: dict[str, datetime] = {}
        self._solar_low_since: dict[str, datetime] = {}
        self._solar_probe_started: dict[str, datetime] = {}
        self._solar_probe_cooldown_until: dict[str, datetime] = {}

    @property
    def active_mode_ids(self) -> set[str]:
        return set(self._active_mode_reasons.keys())

    async def refresh_active_modes(self, today: date | None = None) -> dict[str, list[str]]:
        ref_date = today or self.current_local_time().date()
        modes = self.storage.list_modes()
        reasons_map: dict[str, list[str]] = {}
        for mode in modes:
            reasons: list[str] = []
            if mode.enabled:
                reasons.append("manual")
            if is_date_in_range(mode.date_range, ref_date):
                reasons.append("date")
            if mode.ha_entity_id:
                actual = await self.ha_client.get_entity_state(mode.ha_entity_id)
                if actual is not None and actual.strip().lower() == mode.ha_entity_value.strip().lower():
                    reasons.append("entity")
            if reasons:
                reasons_map[mode.id] = reasons
        self._active_mode_reasons = reasons_map
        return reasons_map

    @property
    def sun_times(self) -> tuple[int, int]:
        return self._sun_times

    @property
    def time_zone(self) -> str:
        return self._time_zone

    def current_local_time(self) -> datetime:
        try:
            tz = ZoneInfo(self._time_zone)
            return datetime.now(tz)
        except Exception:
            return datetime.now().astimezone()

    async def start(self) -> None:
        info = await self.ha_client.get_info()
        self._time_zone = info.time_zone or "Europe/Prague"
        options = self.storage.load_options()
        now = self.current_local_time()

        await self.evaluate_once(now=now, is_startup=True, reconcile=options.reconcile_on_startup)
        self._initialized = True
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(options.check_interval_seconds))
        logger.info(
            "Scheduler spuštěn (interval=%ss, tz=%s, reconcile=%s)",
            options.check_interval_seconds,
            self._time_zone,
            options.reconcile_on_startup,
        )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run_loop(self, interval_seconds: int) -> None:
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                pass
            if self._stop_event.is_set():
                break
            try:
                await self.evaluate_once(now=self.current_local_time())
            except Exception as exc:
                logger.exception("Chyba v cyklu plánovače: %s", exc)

    async def evaluate_once(
        self,
        now: datetime | None = None,
        is_startup: bool = False,
        reconcile: bool = False,
    ) -> list[ExecutionLogEntry]:
        """Evaluate all schedules for timestamp `now` and trigger any transitions."""
        eval_time = now or self.current_local_time()
        eval_utc = (
            eval_time.astimezone(timezone.utc)
            if eval_time.tzinfo is not None
            else datetime.now(timezone.utc)
        )
        self._sun_times = await self.ha_client.get_sun_times(self._time_zone)
        await self.refresh_active_modes(today=eval_time.date())
        active_modes = self.active_mode_ids
        schedules = self.storage.list_schedules()
        active_schedule_ids = {s.id for s in schedules}

        # Precompute entities claimed ON by another enabled & mode-allowed schedule
        entities_claimed_on: set[str] = set()
        for s in schedules:
            if is_boost_active(s, eval_utc):
                entities_claimed_on.add(s.entity_id)
                continue
            if is_schedule_allowed_by_modes(s, active_modes) and find_active_block(
                s, eval_time, sun_times=self._sun_times
            ):
                entities_claimed_on.add(s.entity_id)

        # Clean deleted schedules from state tracking
        for old_id in list(self._active_blocks.keys()):
            if old_id not in active_schedule_ids:
                del self._active_blocks[old_id]
                self._window_blocks.pop(old_id, None)
                self._last_enforce_at.pop(old_id, None)
                self._solar_low_since.pop(old_id, None)
                self._solar_probe_started.pop(old_id, None)
                self._solar_probe_cooldown_until.pop(old_id, None)

        events: list[ExecutionLogEntry] = []

        for schedule in schedules:
            # 1. Handle temporary Boost override
            if is_boost_active(schedule, eval_utc):
                prev_output_id = self._active_blocks.get(schedule.id)
                if prev_output_id != BOOST_MARKER:
                    self._active_blocks[schedule.id] = BOOST_MARKER
                    if not (is_startup and not reconcile):
                        entry = await self._execute_boost_action(schedule, active=True)
                        events.append(entry)
                continue

            # Clear expired boost_until if present
            boost_just_expired = False
            if schedule.boost_until:
                self.storage.update_schedule(schedule.id, ScheduleUpdate(boost_until=None))
                boost_just_expired = self._active_blocks.get(schedule.id) == BOOST_MARKER

            mode_allowed = is_schedule_allowed_by_modes(schedule, active_modes)
            active_block = (
                find_active_block(schedule, eval_time, sun_times=self._sun_times)
                if mode_allowed
                else None
            )
            window_block_id = active_block.id if active_block else None
            has_temp_rule = bool(
                active_block and active_block.temp_rule and active_block.temp_rule.enabled
            )
            has_solar_rule = bool(
                active_block and active_block.solar_rule and active_block.solar_rule.enabled
            )
            has_cond_rule = bool(
                active_block and active_block.condition_rule and active_block.condition_rule.enabled
            )
            has_any_gate = has_temp_rule or has_solar_rule or has_cond_rule

            if schedule.id not in self._active_blocks:
                self._window_blocks[schedule.id] = window_block_id
                if is_startup and not reconcile:
                    self._active_blocks[schedule.id] = (
                        window_block_id if (active_block and not has_any_gate) else None
                    )
                    continue

                if active_block is None:
                    self._active_blocks[schedule.id] = None
                    continue

                if has_any_gate:
                    should_on, event_name, note = await self._evaluate_block_gates(
                        schedule.id, active_block, currently_on=False, eval_time=eval_time
                    )
                    if should_on is True:
                        self._active_blocks[schedule.id] = active_block.id
                        entry = await self._execute_block_start(
                            schedule,
                            active_block,
                            event="reconcile" if is_startup else event_name,
                            extra_note=note,
                        )
                        events.append(entry)
                    else:
                        self._active_blocks[schedule.id] = None
                    continue

                self._active_blocks[schedule.id] = window_block_id
                if not is_startup or reconcile or self._is_exact_minute_start(active_block, eval_time):
                    entry = await self._execute_block_start(
                        schedule,
                        active_block,
                        event="reconcile" if is_startup else "block_start",
                    )
                    events.append(entry)
                continue

            prev_output_id = self._active_blocks[schedule.id]
            prev_window_id = self._window_blocks.get(schedule.id)
            self._window_blocks[schedule.id] = window_block_id

            if active_block is None:
                self._solar_low_since.pop(schedule.id, None)
                self._solar_probe_started.pop(schedule.id, None)
                if prev_output_id is not None:
                    self._active_blocks[schedule.id] = None
                    if schedule.entity_id in entities_claimed_on:
                        continue
                    if boost_just_expired or prev_output_id == BOOST_MARKER:
                        entry = await self._execute_boost_action(schedule, active=False)
                    else:
                        prev_block = next((b for b in schedule.blocks if b.id == prev_output_id), None)
                        entry = await self._execute_block_end(schedule, prev_block, event="block_end")
                    events.append(entry)
                continue

            if has_any_gate:
                currently_on_for_block = prev_output_id == active_block.id
                should_on, event_name, note = await self._evaluate_block_gates(
                    schedule.id,
                    active_block,
                    currently_on=currently_on_for_block,
                    eval_time=eval_time,
                )
                if should_on is None:
                    continue
                desired_output_id = active_block.id if should_on else None
                if desired_output_id == prev_output_id:
                    continue
                self._active_blocks[schedule.id] = desired_output_id
                if desired_output_id is not None:
                    entry = await self._execute_block_start(
                        schedule, active_block, event=event_name, extra_note=note
                    )
                    events.append(entry)
                else:
                    if boost_just_expired or prev_output_id == BOOST_MARKER:
                        entry = await self._execute_boost_action(schedule, active=False)
                    else:
                        prev_block = next((b for b in schedule.blocks if b.id == prev_output_id), active_block)
                        off_event = event_name if event_name in ("solar_off", "temp_off") else "block_end"
                        entry = await self._execute_block_end(
                            schedule, prev_block, event=off_event, extra_note=note
                        )
                    events.append(entry)
                continue

            # Pure time-based block
            if prev_output_id == window_block_id and prev_window_id == window_block_id:
                pass
            elif prev_output_id != window_block_id:
                self._active_blocks[schedule.id] = window_block_id
                if prev_output_id != BOOST_MARKER:
                    entry = await self._execute_block_start(schedule, active_block, event="block_start")
                    events.append(entry)

        # 2. State enforcement pass (auto-recovery if HA state drifted from expected state)
        if not is_startup or reconcile:
            for schedule in schedules:
                if not schedule.enabled or not schedule.enforce_state:
                    continue
                boost_now = is_boost_active(schedule, eval_utc)
                mode_allowed = is_schedule_allowed_by_modes(schedule, active_modes)
                if not mode_allowed and not boost_now:
                    continue
                enforce_entry = await self._check_and_enforce_state(
                    schedule, eval_time, entities_claimed_on
                )
                if enforce_entry is not None:
                    events.append(enforce_entry)

        return events

    async def _check_and_enforce_state(
        self,
        schedule: Schedule,
        eval_time: datetime,
        entities_claimed_on: set[str],
    ) -> ExecutionLogEntry | None:
        last_at = self._last_enforce_at.get(schedule.id)
        if last_at is not None and (eval_time - last_at).total_seconds() < ENFORCE_COOLDOWN_SECONDS:
            return None

        output_id = self._active_blocks.get(schedule.id)
        expected_on = output_id is not None

        if not expected_on and schedule.entity_id in entities_claimed_on:
            return None

        actual_raw = await self.ha_client.get_entity_state(schedule.entity_id)
        actual_on = is_entity_state_on(schedule.entity_id, actual_raw)
        if actual_on is None or actual_on == expected_on:
            return None

        self._last_enforce_at[schedule.id] = eval_time
        note = f" (Auto-oprava: v HA bylo '{actual_raw}')"

        if expected_on:
            if output_id == BOOST_MARKER:
                action = default_start_action(schedule.entity_id)
                success, msg = await self.ha_client.call_service(
                    schedule.entity_id, action.service, action.data
                )
                entry = ExecutionLogEntry(
                    schedule_id=schedule.id,
                    schedule_name=schedule.name,
                    entity_id=schedule.entity_id,
                    event="enforce_on",
                    service=action.service,
                    success=success,
                    message=f"{msg}{note}",
                )
                self.storage.append_log(entry)
                return entry
            active_block = next((b for b in schedule.blocks if b.id == output_id), None)
            if active_block is not None:
                return await self._execute_block_start(
                    schedule, active_block, event="enforce_on", extra_note=note
                )
            return None

        return await self._execute_block_end(
            schedule, None, event="enforce_off", extra_note=note
        )

    async def _evaluate_block_gates(
        self,
        schedule_id: str,
        block: TimeBlock,
        currently_on: bool,
        eval_time: datetime,
    ) -> tuple[bool | None, str, str]:
        """Evaluate ConditionRule, SolarRule (with cloud buffer), and TemperatureRule."""
        notes: list[str] = []

        if block.condition_rule and block.condition_rule.enabled:
            actual_state = await self.ha_client.get_entity_state(block.condition_rule.entity_id)
            cond_ok = evaluate_condition_rule(block.condition_rule, actual_state)
            if cond_ok is None:
                return None, "block_start", ""
            notes.append(f"podmínka {block.condition_rule.entity_id}={actual_state}")
            if not cond_ok:
                self._solar_low_since.pop(schedule_id, None)
                return False, "block_end", f" ({'; '.join(notes)})"

        if block.temp_rule and block.temp_rule.enabled:
            temp_val = await self.ha_client.get_entity_temperature(block.temp_rule.sensor_entity_id)
            temp_gate = evaluate_temperature_gate(block.temp_rule, currently_on, temp_val)
            if temp_gate is None:
                return None, "temp_on", ""
            notes.append(self._format_temp_note(block.temp_rule, temp_val).strip())
            if not temp_gate:
                self._solar_low_since.pop(schedule_id, None)
                return False, "temp_off", f" ({'; '.join(notes)})"

        if block.solar_rule and block.solar_rule.enabled:
            rule = block.solar_rule
            batt_pct = (
                await self.ha_client.get_entity_numeric(rule.battery_entity_id)
                if rule.battery_entity_id
                else None
            )
            power_w = (
                await self.ha_client.get_entity_numeric(rule.power_entity_id, convert_kw_to_w=True)
                if rule.power_entity_id
                else None
            )
            weather_raw = (
                await self.ha_client.get_entity_state(rule.weather_entity_id)
                if rule.weather_entity_id
                else None
            )
            weather_ok = (
                is_weather_sunny_enough(weather_raw, rule.weather_allow_partlycloudy)
                if rule.weather_entity_id
                else True
            )
            pv_voltage = (
                await self.ha_client.get_entity_numeric(rule.voltage_entity_id)
                if rule.voltage_entity_id
                else None
            )
            if rule.voltage_entity_id and pv_voltage is None:
                return None, "solar_on", ""
            voltage_ok = (
                (pv_voltage >= rule.voltage_min_v)
                if (rule.voltage_entity_id and pv_voltage is not None)
                else True
            )

            solar_gate = evaluate_solar_gate(rule, currently_on, batt_pct, power_w)
            if solar_gate is None:
                return None, "solar_on", ""

            eff_w = (-power_w if rule.invert_power else power_w) if power_w is not None else None
            parts: list[str] = []
            if batt_pct is not None:
                parts.append(f"baterie {batt_pct:.0f}%")
            if eff_w is not None:
                parts.append(f"výkon {eff_w:.0f} W")
            if pv_voltage is not None:
                parts.append(f"napětí {pv_voltage:.0f} V")
            if weather_raw:
                parts.append(f"počasí {weather_raw}")
            notes.append(f"FVE {', '.join(parts)}")

            # Zero-export probe mode: when battery is full, briefly turn ON load to un-curtail MPPT
            if rule.probe_mode and rule.power_entity_id:
                probe_start = self._solar_probe_started.get(schedule_id)
                if currently_on and probe_start is not None:
                    elapsed_probe = (eval_time - probe_start).total_seconds()
                    if elapsed_probe < rule.probe_duration_seconds:
                        return True, "solar_on", f" ({'; '.join(notes)})"
                    self._solar_probe_started.pop(schedule_id, None)
                    if eff_w is not None and eff_w >= rule.power_on_w:
                        self._solar_low_since.pop(schedule_id, None)
                        return True, "solar_on", f" ({'; '.join(notes)})"
                    self._solar_probe_cooldown_until[schedule_id] = eval_time + timedelta(
                        minutes=rule.probe_interval_minutes
                    )
                    return (
                        False,
                        "solar_off",
                        f" (FVE test: jen {eff_w or 0:.0f} W, další pokus za {rule.probe_interval_minutes} min)",
                    )

                if not currently_on:
                    if weather_ok is False or not voltage_ok:
                        return False, "solar_off", f" ({'; '.join(notes)})"
                    if solar_gate:
                        self._solar_low_since.pop(schedule_id, None)
                        return True, "solar_on", f" ({'; '.join(notes)})"
                    batt_ready = (rule.battery_entity_id is None) or (
                        batt_pct is not None and batt_pct >= rule.battery_on_pct
                    )
                    if batt_ready:
                        cooldown_until = self._solar_probe_cooldown_until.get(schedule_id)
                        if cooldown_until is None or eval_time >= cooldown_until:
                            self._solar_probe_started[schedule_id] = eval_time
                            return (
                                True,
                                "solar_on",
                                f" (FVE zkusmý puls {rule.probe_duration_seconds}s; {'; '.join(notes)})",
                            )
                    return False, "solar_off", f" ({'; '.join(notes)})"

            # Standard solar check (or steady state after successful probe)
            if not currently_on and (weather_ok is False or not voltage_ok):
                return False, "solar_off", f" ({'; '.join(notes)})"

            if solar_gate:
                self._solar_low_since.pop(schedule_id, None)
                return True, "solar_on", f" ({'; '.join(notes)})"

            # Cloud buffer: keep running for off_delay_minutes before turning OFF
            if currently_on and rule.off_delay_minutes > 0:
                low_since = self._solar_low_since.get(schedule_id)
                if low_since is None:
                    self._solar_low_since[schedule_id] = eval_time
                    return True, "solar_on", f" ({'; '.join(notes)})"
                elapsed = (eval_time - low_since).total_seconds()
                if elapsed < rule.off_delay_minutes * 60:
                    return True, "solar_on", f" ({'; '.join(notes)})"
            self._solar_low_since.pop(schedule_id, None)
            return False, "solar_off", f" ({'; '.join(notes)})"

        if block.temp_rule and block.temp_rule.enabled:
            return True, "temp_on", f" ({'; '.join(notes)})"

        return True, "block_start", (f" ({'; '.join(notes)})" if notes else "")

    @staticmethod
    def _format_temp_note(rule: TemperatureRule, temp_val: float | None) -> str:
        if temp_val is None:
            return ""
        op = "<" if rule.mode == "below" else ">"
        return f"teplota {temp_val:.1f} °C, cíl {op} {rule.target_temp:.1f} °C"

    def _is_exact_minute_start(self, block: TimeBlock, now: datetime) -> bool:
        now_m = now.hour * 60 + now.minute
        start_m, _ = resolve_block_minutes(block, self._sun_times)
        return now_m == start_m

    async def start_boost(self, schedule_id: str, minutes: int) -> ExecutionLogEntry | None:
        schedule = self.storage.get_schedule(schedule_id)
        if not schedule:
            return None
        until_iso = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
        updated = self.storage.update_schedule(schedule_id, ScheduleUpdate(boost_until=until_iso))
        if not updated:
            return None
        self._active_blocks[schedule_id] = BOOST_MARKER
        return await self._execute_boost_action(updated, active=True, minutes=minutes)

    async def cancel_boost(self, schedule_id: str) -> ExecutionLogEntry | None:
        schedule = self.storage.get_schedule(schedule_id)
        if not schedule:
            return None
        self.storage.update_schedule(schedule_id, ScheduleUpdate(boost_until=None))
        if self._active_blocks.get(schedule_id) == BOOST_MARKER:
            self._active_blocks[schedule_id] = None
            entry = await self._execute_boost_action(schedule, active=False)
            await self.evaluate_once()
            return entry
        return None

    async def _execute_boost_action(
        self,
        schedule: Schedule,
        active: bool,
        minutes: int | None = None,
    ) -> ExecutionLogEntry:
        action = default_start_action(schedule.entity_id) if active else default_end_action(schedule.entity_id)
        success, msg = await self.ha_client.call_service(
            schedule.entity_id, action.service, action.data
        )
        suffix = f" (Boost {minutes} min)" if active and minutes else " (Boost)" if active else " (Konec Boostu)"
        entry = ExecutionLogEntry(
            schedule_id=schedule.id,
            schedule_name=schedule.name,
            entity_id=schedule.entity_id,
            event="boost_on" if active else "boost_off",
            service=action.service,
            success=success,
            message=f"{msg}{suffix}",
        )
        self.storage.append_log(entry)
        return entry

    async def apply_current_state(self, schedule_id: str) -> ExecutionLogEntry | None:
        """Immediately apply the expected state (start or end action) for a schedule."""
        schedule = self.storage.get_schedule(schedule_id)
        if not schedule:
            return None
        now = self.current_local_time()
        self._sun_times = await self.ha_client.get_sun_times(self._time_zone)
        active_block = find_active_block(schedule, now, sun_times=self._sun_times)
        self._window_blocks[schedule.id] = active_block.id if active_block else None
        if active_block:
            should_on, _, note = await self._evaluate_block_gates(
                schedule.id, active_block, currently_on=False, eval_time=now
            )
            if should_on:
                self._active_blocks[schedule.id] = active_block.id
                return await self._execute_block_start(
                    schedule, active_block, event="reconcile", extra_note=note
                )
            self._active_blocks[schedule.id] = None
            return await self._execute_block_end(
                schedule, active_block, event="reconcile", extra_note=note
            )
        self._active_blocks[schedule.id] = None
        return await self._execute_block_end(schedule, None, event="reconcile")

    async def _execute_block_start(
        self,
        schedule: Schedule,
        block: TimeBlock,
        event: str = "block_start",
        extra_note: str = "",
    ) -> ExecutionLogEntry:
        action = block.on_start or default_start_action(schedule.entity_id)
        success, msg = await self.ha_client.call_service(
            schedule.entity_id, action.service, action.data
        )
        entry = ExecutionLogEntry(
            schedule_id=schedule.id,
            schedule_name=schedule.name,
            entity_id=schedule.entity_id,
            block_id=block.id,
            event=event,  # type: ignore[arg-type]
            service=action.service,
            success=success,
            message=f"{msg}{extra_note}",
        )
        self.storage.append_log(entry)
        return entry

    async def _execute_block_end(
        self,
        schedule: Schedule,
        prev_block: TimeBlock | None,
        event: str = "block_end",
        extra_note: str = "",
    ) -> ExecutionLogEntry:
        action = (prev_block.on_end if prev_block and prev_block.on_end else None) or default_end_action(
            schedule.entity_id
        )
        success, msg = await self.ha_client.call_service(
            schedule.entity_id, action.service, action.data
        )
        entry = ExecutionLogEntry(
            schedule_id=schedule.id,
            schedule_name=schedule.name,
            entity_id=schedule.entity_id,
            block_id=prev_block.id if prev_block else None,
            event=event,  # type: ignore[arg-type]
            service=action.service,
            success=success,
            message=f"{msg}{extra_note}",
        )
        self.storage.append_log(entry)
        return entry

    def get_active_block_id(self, schedule: Schedule) -> str | None:
        if not is_schedule_allowed_by_modes(schedule, self.active_mode_ids):
            return None
        now = self.current_local_time()
        active = find_active_block(schedule, now, sun_times=self._sun_times)
        return active.id if active else None

    def is_schedule_mode_allowed(self, schedule: Schedule) -> bool:
        return is_schedule_allowed_by_modes(schedule, self.active_mode_ids)

    def is_output_active(self, schedule_id: str) -> bool:
        return bool(self._active_blocks.get(schedule_id))
