from __future__ import annotations

import json
import os
from pathlib import Path
from threading import RLock

from .models import (
    AddonOptions,
    ExecutionLogEntry,
    ModeDateRange,
    OperationMode,
    OperationModeCreate,
    OperationModeUpdate,
    Schedule,
    ScheduleCreate,
    ScheduleUpdate,
    utc_now_iso,
)

MAX_LOG_ENTRIES = 100


def _default_modes() -> list[OperationMode]:
    return [
        OperationMode(
            id="dovolena",
            name="Dovolená",
            icon="🏖️",
            color="#f59e0b",
            enabled=False,
        ),
        OperationMode(
            id="vanoce",
            name="Vánoce",
            icon="🎄",
            color="#10b981",
            enabled=False,
            date_range=ModeDateRange(
                enabled=True,
                start_date="2026-12-01",
                end_date="2026-01-06",
                recurring_yearly=True,
            ),
        ),
        OperationMode(
            id="leto",
            name="Léto",
            icon="☀️",
            color="#03a9f4",
            enabled=False,
            date_range=ModeDateRange(
                enabled=False,
                start_date="2026-06-01",
                end_date="2026-08-31",
                recurring_yearly=True,
            ),
        ),
    ]


class JsonStorage:
    """Thread-safe JSON file persistence for schedules and execution logs."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        resolved_dir = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
        resolved_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir = resolved_dir
        self.schedules_file = resolved_dir / "schedules.json"
        self.modes_file = resolved_dir / "modes.json"
        self.logs_file = resolved_dir / "logs.json"
        self.options_file = Path(os.environ.get("OPTIONS_FILE", str(resolved_dir / "options.json")))
        self._lock = RLock()

    def load_options(self) -> AddonOptions:
        if self.options_file.exists():
            try:
                raw = json.loads(self.options_file.read_text(encoding="utf-8"))
                return AddonOptions(**raw)
            except Exception:
                return AddonOptions()
        return AddonOptions()

    def list_schedules(self) -> list[Schedule]:
        with self._lock:
            if not self.schedules_file.exists():
                return []
            raw = json.loads(self.schedules_file.read_text(encoding="utf-8"))
            return [Schedule(**item) for item in raw]

    def _save_schedules(self, schedules: list[Schedule]) -> None:
        payload = [item.model_dump() for item in schedules]
        tmp_file = self.schedules_file.with_suffix(".tmp")
        tmp_file.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp_file.replace(self.schedules_file)

    def get_schedule(self, schedule_id: str) -> Schedule | None:
        for item in self.list_schedules():
            if item.id == schedule_id:
                return item
        return None

    def create_schedule(self, payload: ScheduleCreate) -> Schedule:
        with self._lock:
            schedules = self.list_schedules()
            now = utc_now_iso()
            schedule = Schedule(
                name=payload.name,
                entity_id=payload.entity_id,
                enabled=payload.enabled,
                enforce_state=payload.enforce_state,
                blocks=payload.blocks,
                mode_ids=payload.mode_ids,
                exclude_mode_ids=payload.exclude_mode_ids,
                conditions=payload.conditions,
                created_at=now,
                updated_at=now,
            )
            schedules.append(schedule)
            self._save_schedules(schedules)
            return schedule

    def update_schedule(self, schedule_id: str, payload: ScheduleUpdate) -> Schedule | None:
        with self._lock:
            schedules = self.list_schedules()
            for idx, item in enumerate(schedules):
                if item.id == schedule_id:
                    updated_data = item.model_dump()
                    patch = payload.model_dump(exclude_unset=True)
                    updated_data.update(patch)
                    updated_data["updated_at"] = utc_now_iso()
                    updated = Schedule(**updated_data)
                    schedules[idx] = updated
                    self._save_schedules(schedules)
                    return updated
            return None

    def delete_schedule(self, schedule_id: str) -> bool:
        with self._lock:
            schedules = self.list_schedules()
            remaining = [item for item in schedules if item.id != schedule_id]
            if len(remaining) == len(schedules):
                return False
            self._save_schedules(remaining)
            return True

    def list_modes(self) -> list[OperationMode]:
        with self._lock:
            if not self.modes_file.exists():
                defaults = _default_modes()
                self._save_modes(defaults)
                return defaults
            raw = json.loads(self.modes_file.read_text(encoding="utf-8"))
            return [OperationMode(**item) for item in raw]

    def _save_modes(self, modes: list[OperationMode]) -> None:
        payload = [item.model_dump() for item in modes]
        tmp_file = self.modes_file.with_suffix(".tmp")
        tmp_file.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp_file.replace(self.modes_file)

    def get_mode(self, mode_id: str) -> OperationMode | None:
        for item in self.list_modes():
            if item.id == mode_id:
                return item
        return None

    def create_mode(self, payload: OperationModeCreate) -> OperationMode:
        with self._lock:
            modes = self.list_modes()
            mode = OperationMode(**payload.model_dump())
            modes.append(mode)
            self._save_modes(modes)
            return mode

    def update_mode(self, mode_id: str, payload: OperationModeUpdate) -> OperationMode | None:
        with self._lock:
            modes = self.list_modes()
            for idx, item in enumerate(modes):
                if item.id == mode_id:
                    updated_data = item.model_dump()
                    patch = payload.model_dump(exclude_unset=True)
                    updated_data.update(patch)
                    updated = OperationMode(**updated_data)
                    modes[idx] = updated
                    self._save_modes(modes)
                    return updated
            return None

    def delete_mode(self, mode_id: str) -> bool:
        with self._lock:
            modes = self.list_modes()
            remaining = [item for item in modes if item.id != mode_id]
            if len(remaining) == len(modes):
                return False
            self._save_modes(remaining)
            # Clean references in schedules
            schedules = self.list_schedules()
            changed = False
            for s in schedules:
                if mode_id in s.mode_ids or mode_id in s.exclude_mode_ids:
                    s.mode_ids = [m for m in s.mode_ids if m != mode_id]
                    s.exclude_mode_ids = [m for m in s.exclude_mode_ids if m != mode_id]
                    changed = True
            if changed:
                self._save_schedules(schedules)
            return True

    def list_logs(self) -> list[ExecutionLogEntry]:
        with self._lock:
            if not self.logs_file.exists():
                return []
            raw = json.loads(self.logs_file.read_text(encoding="utf-8"))
            return [ExecutionLogEntry(**item) for item in raw]

    def append_log(self, entry: ExecutionLogEntry) -> None:
        with self._lock:
            logs = self.list_logs()
            logs.insert(0, entry)
            logs = logs[:MAX_LOG_ENTRIES]
            tmp_file = self.logs_file.with_suffix(".tmp")
            tmp_file.write_text(
                json.dumps([item.model_dump() for item in logs], indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp_file.replace(self.logs_file)
