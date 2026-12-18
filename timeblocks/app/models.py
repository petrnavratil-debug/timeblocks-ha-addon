from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
END_TIME_PATTERN = re.compile(r"^(([01]\d|2[0-3]):([0-5]\d)|24:00)$")


def parse_time_to_minutes(time_str: str, allow_2400: bool = False) -> int:
    """Convert HH:MM string into minutes since midnight (0..1440)."""
    if allow_2400 and time_str == "24:00":
        return 1440
    parts = time_str.split(":")
    return int(parts[0]) * 60 + int(parts[1])


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class BlockAction(BaseModel):
    """Action executed at block start or block end."""

    service: str = Field(
        default="turn_on",
        description="HA service name without domain (e.g. turn_on, turn_off, set_temperature) or domain.service",
    )
    data: dict[str, Any] = Field(default_factory=dict)


class TemperatureRule(BaseModel):
    """Optional temperature condition evaluated while the time block is active."""

    enabled: bool = True
    sensor_entity_id: str = Field(..., min_length=3, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    mode: Literal["below", "above"] = Field(
        default="below",
        description="below = turn on when temp < target (heating); above = turn on when temp > target (cooling/fan)",
    )
    target_temp: float = Field(..., ge=-50.0, le=120.0)
    hysteresis: float = Field(default=0.5, ge=0.0, le=10.0)


class ConditionRule(BaseModel):
    """Optional entity state condition ('only when ...') evaluated while the block is active."""

    enabled: bool = True
    entity_id: str = Field(..., min_length=3, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    operator: Literal["eq", "neq", "lt", "gt"] = "eq"
    value: str = Field(..., min_length=1, max_length=120)


class SolarRule(BaseModel):
    """Optional PV/solar surplus rule (battery SoC + PV power/export + zero-export probe + weather)."""

    enabled: bool = True
    battery_entity_id: str | None = Field(default=None, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    battery_on_pct: float = Field(default=95.0, ge=0.0, le=100.0)
    battery_off_pct: float = Field(default=85.0, ge=0.0, le=100.0)
    power_entity_id: str | None = Field(default=None, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    power_on_w: float = Field(default=2000.0, ge=0.0, le=100000.0)
    power_off_w: float = Field(default=800.0, ge=0.0, le=100000.0)
    invert_power: bool = False
    off_delay_minutes: int = Field(default=3, ge=0, le=60)
    probe_mode: bool = False
    probe_duration_seconds: int = Field(default=60, ge=15, le=300)
    probe_interval_minutes: int = Field(default=20, ge=5, le=180)
    weather_entity_id: str | None = Field(default=None, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    weather_allow_partlycloudy: bool = True
    voltage_entity_id: str | None = Field(default=None, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    voltage_min_v: float = Field(default=250.0, ge=0.0, le=1500.0)

    @model_validator(mode="after")
    def validate_solar_sources(self) -> SolarRule:
        if not self.battery_entity_id and not self.power_entity_id and not self.voltage_entity_id:
            raise ValueError(
                "SolarRule requires at least battery_entity_id, power_entity_id, or voltage_entity_id"
            )
        return self


class TimeBlock(BaseModel):
    """A single visual time window (from start_time to end_time) on selected weekdays."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    label: str = Field(default="", max_length=80)
    start_time: str = Field(default="08:00", description="Start time in HH:MM (00:00..23:59)")
    end_time: str = Field(default="12:00", description="End time in HH:MM (00:00..24:00)")
    start_mode: Literal["fixed", "sunrise", "sunset"] = "fixed"
    start_offset: int = Field(default=0, ge=-240, le=240)
    end_mode: Literal["fixed", "sunrise", "sunset"] = "fixed"
    end_offset: int = Field(default=0, ge=-240, le=240)
    days: list[int] = Field(
        default_factory=lambda: [0, 1, 2, 3, 4, 5, 6],
        description="Weekdays 0=Mon .. 6=Sun",
    )
    enabled: bool = True
    color: str = Field(default="#3b82f6")
    temp_rule: TemperatureRule | None = None
    solar_rule: SolarRule | None = None
    condition_rule: ConditionRule | None = None
    on_start: BlockAction | None = None
    on_end: BlockAction | None = None

    @field_validator("start_time")
    @classmethod
    def validate_start_time(cls, value: str) -> str:
        if not TIME_PATTERN.match(value):
            raise ValueError("start_time must be in HH:MM format (00:00..23:59)")
        return value

    @field_validator("end_time")
    @classmethod
    def validate_end_time(cls, value: str) -> str:
        if not END_TIME_PATTERN.match(value):
            raise ValueError("end_time must be in HH:MM format (00:00..24:00)")
        return value

    @field_validator("days")
    @classmethod
    def validate_days(cls, value: list[int]) -> list[int]:
        cleaned = sorted(set(value))
        if not cleaned:
            raise ValueError("days must contain at least one weekday (0..6)")
        if any(d < 0 or d > 6 for d in cleaned):
            raise ValueError("days entries must be between 0 (Mon) and 6 (Sun)")
        return cleaned

    @model_validator(mode="after")
    def validate_time_range(self) -> TimeBlock:
        if self.start_mode == "fixed" and self.end_mode == "fixed":
            start_m = parse_time_to_minutes(self.start_time)
            end_m = parse_time_to_minutes(self.end_time, allow_2400=True)
            if start_m == end_m:
                raise ValueError("start_time and end_time cannot be identical")
        return self

    @property
    def is_overnight(self) -> bool:
        if self.start_mode != "fixed" or self.end_mode != "fixed":
            return False
        start_m = parse_time_to_minutes(self.start_time)
        end_m = parse_time_to_minutes(self.end_time, allow_2400=True)
        return end_m < start_m


DATE_PATTERN = re.compile(r"^(\d{4}-)?(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")


class ModeDateRange(BaseModel):
    """Date range activating a mode automatically (one-time or recurring yearly)."""

    enabled: bool = True
    start_date: str = Field(..., description="YYYY-MM-DD or MM-DD")
    end_date: str = Field(..., description="YYYY-MM-DD or MM-DD")
    recurring_yearly: bool = False

    @field_validator("start_date", "end_date")
    @classmethod
    def validate_date_str(cls, value: str) -> str:
        if not DATE_PATTERN.match(value):
            raise ValueError("Date must be in YYYY-MM-DD or MM-DD format")
        return value


class OperationModeCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    icon: str = Field(default="🏷️", max_length=8)
    color: str = Field(default="#03a9f4")
    enabled: bool = False
    date_range: ModeDateRange | None = None
    ha_entity_id: str | None = Field(default=None, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    ha_entity_value: str = Field(default="on", min_length=1, max_length=60)


class OperationModeUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    icon: str | None = Field(default=None, max_length=8)
    color: str | None = None
    enabled: bool | None = None
    date_range: ModeDateRange | None = None
    ha_entity_id: str | None = Field(default=None, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    ha_entity_value: str | None = Field(default=None, min_length=1, max_length=60)


class OperationMode(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    name: str
    icon: str = "🏷️"
    color: str = "#03a9f4"
    enabled: bool = False
    date_range: ModeDateRange | None = None
    ha_entity_id: str | None = None
    ha_entity_value: str = "on"


class ScheduleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    entity_id: str = Field(..., min_length=3, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    enabled: bool = True
    enforce_state: bool = False
    blocks: list[TimeBlock] = Field(default_factory=list)
    mode_ids: list[str] = Field(default_factory=list)
    exclude_mode_ids: list[str] = Field(default_factory=list)
    conditions: dict[str, Any] = Field(default_factory=dict)


class ScheduleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    entity_id: str | None = Field(default=None, min_length=3, pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    enabled: bool | None = None
    enforce_state: bool | None = None
    blocks: list[TimeBlock] | None = None
    mode_ids: list[str] | None = None
    exclude_mode_ids: list[str] | None = None
    conditions: dict[str, Any] | None = None
    boost_until: str | None = None


class Schedule(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    name: str
    entity_id: str
    enabled: bool = True
    enforce_state: bool = False
    blocks: list[TimeBlock] = Field(default_factory=list)
    mode_ids: list[str] = Field(default_factory=list)
    exclude_mode_ids: list[str] = Field(default_factory=list)
    conditions: dict[str, Any] = Field(default_factory=dict)
    boost_until: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class ExecutionLogEntry(BaseModel):
    timestamp: str = Field(default_factory=utc_now_iso)
    schedule_id: str
    schedule_name: str
    entity_id: str
    block_id: str | None = None
    event: Literal[
        "block_start",
        "block_end",
        "temp_on",
        "temp_off",
        "solar_on",
        "solar_off",
        "boost_on",
        "boost_off",
        "enforce_on",
        "enforce_off",
        "reconcile",
        "manual_test",
    ]
    service: str
    success: bool
    message: str


class AddonOptions(BaseModel):
    check_interval_seconds: int = Field(default=15, ge=5, le=60)
    reconcile_on_startup: bool = False
    language: str = "cs"
