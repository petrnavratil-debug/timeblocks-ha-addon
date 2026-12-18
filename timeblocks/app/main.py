from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .ha_client import HomeAssistantClient
from .models import (
    BlockAction,
    ExecutionLogEntry,
    OperationModeCreate,
    OperationModeUpdate,
    ScheduleCreate,
    ScheduleUpdate,
)
from .scheduler import TimeBlockScheduler, is_boost_active
from .storage import JsonStorage
from .yaml_export import schedule_to_ha_yaml

STATIC_DIR = Path(__file__).parent / "static"


class DemoTemperaturePayload(BaseModel):
    entity_id: str
    temperature: float


def _enrich_schedule(scheduler: TimeBlockScheduler, schedule) -> dict[str, Any]:
    item = schedule.model_dump()
    now_utc = datetime.now(timezone.utc)
    boost_active = is_boost_active(schedule, now_utc)
    boost_remaining = None
    if boost_active and schedule.boost_until:
        until_dt = datetime.fromisoformat(schedule.boost_until.replace("Z", "+00:00"))
        if until_dt.tzinfo is None:
            until_dt = until_dt.replace(tzinfo=timezone.utc)
        boost_remaining = max(1, int((until_dt - now_utc).total_seconds() // 60) + 1)

    item["active_block_id"] = scheduler.get_active_block_id(schedule)
    item["output_active"] = scheduler.is_output_active(schedule.id)
    item["mode_allowed"] = scheduler.is_schedule_mode_allowed(schedule)
    item["boost_active"] = boost_active
    item["boost_remaining_minutes"] = boost_remaining
    return item


def create_app(data_dir: str | Path | None = None, start_scheduler: bool = True) -> FastAPI:
    storage = JsonStorage(data_dir=data_dir)
    ha_client = HomeAssistantClient()
    scheduler = TimeBlockScheduler(storage=storage, ha_client=ha_client)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if start_scheduler:
            await scheduler.start()
        try:
            yield
        finally:
            if start_scheduler:
                await scheduler.stop()

    app = FastAPI(title="TimeBlocks – HA Add-on", version="0.3.0", lifespan=lifespan)
    app.state.storage = storage
    app.state.ha_client = ha_client
    app.state.scheduler = scheduler

    @app.get("/")
    async def serve_index() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "index.html",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        info = await ha_client.get_info()
        now = scheduler.current_local_time()
        sunrise_m, sunset_m = await ha_client.get_sun_times(info.time_zone)
        return {
            "version": "0.3.0",
            "mode": info.mode,
            "connected": info.connected,
            "location_name": info.location_name,
            "time_zone": info.time_zone,
            "current_time": now.strftime("%H:%M:%S"),
            "current_weekday": now.weekday(),
            "sunrise_minutes": sunrise_m,
            "sunset_minutes": sunset_m,
            "sunrise": f"{sunrise_m // 60:02d}:{sunrise_m % 60:02d}",
            "sunset": f"{sunset_m // 60:02d}:{sunset_m % 60:02d}",
            "schedule_count": len(storage.list_schedules()),
        }

    @app.get("/api/entities")
    async def list_entities(all_domains: bool = Query(default=False)) -> dict[str, Any]:
        try:
            entities = await ha_client.get_entities(include_all=all_domains)
            return {"entities": entities}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Chyba komunikace s Home Assistant: {exc}") from exc

    @app.get("/api/temp-sensors")
    async def list_temp_sensors() -> dict[str, Any]:
        try:
            sensors = await ha_client.get_temperature_entities()
            return {"sensors": sensors}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Chyba komunikace s Home Assistant: {exc}") from exc

    @app.get("/api/condition-entities")
    async def list_condition_entities() -> dict[str, Any]:
        try:
            entities = await ha_client.get_condition_entities()
            return {"entities": entities}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Chyba komunikace s Home Assistant: {exc}") from exc

    @app.get("/api/solar-sensors")
    async def list_solar_sensors() -> dict[str, Any]:
        try:
            return await ha_client.get_solar_sensors()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Chyba komunikace s Home Assistant: {exc}") from exc

    @app.post("/api/demo/temperature")
    async def update_demo_temperature(payload: DemoTemperaturePayload) -> dict[str, Any]:
        if ha_client.mode != "demo":
            raise HTTPException(status_code=400, detail="Dostupné pouze v Demo režimu")
        ok = ha_client.set_demo_temperature(payload.entity_id, payload.temperature)
        if not ok:
            raise HTTPException(status_code=404, detail="Senzor v Demo režimu nenalezen")
        events = await scheduler.evaluate_once()
        return {"updated": True, "events": [e.model_dump() for e in events]}

    @app.get("/api/modes")
    async def list_modes() -> dict[str, Any]:
        reasons_map = await scheduler.refresh_active_modes()
        enriched = []
        for m in storage.list_modes():
            item = m.model_dump()
            reasons = reasons_map.get(m.id, [])
            item["active"] = bool(reasons)
            item["active_reasons"] = reasons
            enriched.append(item)
        return {"modes": enriched}

    @app.post("/api/modes", status_code=201)
    async def create_mode(payload: OperationModeCreate) -> dict[str, Any]:
        created = storage.create_mode(payload)
        await scheduler.evaluate_once()
        reasons_map = await scheduler.refresh_active_modes()
        item = created.model_dump()
        item["active"] = created.id in reasons_map
        item["active_reasons"] = reasons_map.get(created.id, [])
        return {"mode": item}

    @app.put("/api/modes/{mode_id}")
    async def update_mode(mode_id: str, payload: OperationModeUpdate) -> dict[str, Any]:
        updated = storage.update_mode(mode_id, payload)
        if not updated:
            raise HTTPException(status_code=404, detail="Režim nenalezen")
        await scheduler.evaluate_once()
        reasons_map = await scheduler.refresh_active_modes()
        item = updated.model_dump()
        item["active"] = updated.id in reasons_map
        item["active_reasons"] = reasons_map.get(updated.id, [])
        return {"mode": item}

    @app.delete("/api/modes/{mode_id}")
    async def delete_mode(mode_id: str) -> dict[str, bool]:
        deleted = storage.delete_mode(mode_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Režim nenalezen")
        await scheduler.evaluate_once()
        return {"deleted": True}

    @app.get("/api/schedules")
    async def list_schedules() -> dict[str, Any]:
        await scheduler.refresh_active_modes()
        schedules = storage.list_schedules()
        return {"schedules": [_enrich_schedule(scheduler, s) for s in schedules]}

    @app.post("/api/schedules", status_code=201)
    async def create_schedule(payload: ScheduleCreate) -> dict[str, Any]:
        created = storage.create_schedule(payload)
        await scheduler.evaluate_once()
        refreshed = storage.get_schedule(created.id) or created
        return {"schedule": _enrich_schedule(scheduler, refreshed)}

    @app.put("/api/schedules/{schedule_id}")
    async def update_schedule(schedule_id: str, payload: ScheduleUpdate) -> dict[str, Any]:
        updated = storage.update_schedule(schedule_id, payload)
        if not updated:
            raise HTTPException(status_code=404, detail="Plán nenalezen")
        await scheduler.evaluate_once()
        refreshed = storage.get_schedule(schedule_id) or updated
        return {"schedule": _enrich_schedule(scheduler, refreshed)}

    @app.delete("/api/schedules/{schedule_id}")
    async def delete_schedule(schedule_id: str) -> dict[str, bool]:
        deleted = storage.delete_schedule(schedule_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Plán nenalezen")
        return {"deleted": True}

    @app.post("/api/schedules/{schedule_id}/apply")
    async def apply_schedule_now(schedule_id: str) -> dict[str, Any]:
        entry = await scheduler.apply_current_state(schedule_id)
        if not entry:
            raise HTTPException(status_code=404, detail="Plán nenalezen")
        return {"entry": entry.model_dump()}

    @app.post("/api/schedules/{schedule_id}/boost")
    async def start_schedule_boost(
        schedule_id: str,
        minutes: int = Query(default=60, ge=5, le=720),
    ) -> dict[str, Any]:
        entry = await scheduler.start_boost(schedule_id, minutes)
        if not entry:
            raise HTTPException(status_code=404, detail="Plán nenalezen")
        schedule = storage.get_schedule(schedule_id)
        return {
            "entry": entry.model_dump(),
            "schedule": _enrich_schedule(scheduler, schedule) if schedule else None,
        }

    @app.delete("/api/schedules/{schedule_id}/boost")
    async def cancel_schedule_boost(schedule_id: str) -> dict[str, Any]:
        schedule = storage.get_schedule(schedule_id)
        if not schedule:
            raise HTTPException(status_code=404, detail="Plán nenalezen")
        entry = await scheduler.cancel_boost(schedule_id)
        updated = storage.get_schedule(schedule_id)
        return {
            "entry": entry.model_dump() if entry else None,
            "schedule": _enrich_schedule(scheduler, updated) if updated else None,
        }

    @app.post("/api/schedules/{schedule_id}/test")
    async def test_schedule_action(
        schedule_id: str,
        action_type: str = Query(default="on", pattern="^(on|off)$"),
    ) -> dict[str, Any]:
        schedule = storage.get_schedule(schedule_id)
        if not schedule:
            raise HTTPException(status_code=404, detail="Plán nenalezen")
        action = BlockAction(service="turn_on" if action_type == "on" else "turn_off")
        if schedule.entity_id.startswith("cover."):
            action = BlockAction(service="open_cover" if action_type == "on" else "close_cover")
        success, msg = await ha_client.call_service(schedule.entity_id, action.service, action.data)
        entry = ExecutionLogEntry(
            schedule_id=schedule.id,
            schedule_name=schedule.name,
            entity_id=schedule.entity_id,
            event="manual_test",
            service=action.service,
            success=success,
            message=msg,
        )
        storage.append_log(entry)
        return {"entry": entry.model_dump()}

    @app.get("/api/schedules/{schedule_id}/yaml")
    async def export_schedule_yaml(schedule_id: str) -> PlainTextResponse:
        schedule = storage.get_schedule(schedule_id)
        if not schedule:
            raise HTTPException(status_code=404, detail="Plán nenalezen")
        return PlainTextResponse(content=schedule_to_ha_yaml(schedule), media_type="text/yaml")

    @app.get("/api/logs")
    async def list_logs() -> dict[str, Any]:
        return {"logs": [entry.model_dump() for entry in storage.list_logs()]}

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()
