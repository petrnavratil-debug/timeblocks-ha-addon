from __future__ import annotations

import json
import os
from pathlib import Path
from threading import RLock

from .models import AddonOptions, ExecutionLogEntry, Schedule, ScheduleCreate, ScheduleUpdate, utc_now_iso

MAX_LOG_ENTRIES = 100


class JsonStorage:
    """Thread-safe JSON file persistence for schedules and execution logs."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        resolved_dir = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
        resolved_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir = resolved_dir
        self.schedules_file = resolved_dir / "schedules.json"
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
                blocks=payload.blocks,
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
