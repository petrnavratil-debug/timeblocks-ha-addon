from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def test_api_crud_and_actions(tmp_path) -> None:
    app = create_app(data_dir=tmp_path, start_scheduler=False)
    client = TestClient(app)

    # Index page serves HTML
    resp = client.get("/")
    assert resp.status_code == 200
    assert "TimeBlocks" in resp.text

    # Status endpoint
    status = client.get("/api/status").json()
    assert status["mode"] == "demo"
    assert status["connected"] is True

    # Entities endpoint
    entities = client.get("/api/entities").json()["entities"]
    assert any(e["entity_id"] == "switch.bojler" for e in entities)

    # Create schedule
    create_resp = client.post(
        "/api/schedules",
        json={
            "name": "Test Bojler",
            "entity_id": "switch.bojler",
            "enabled": True,
            "blocks": [
                {
                    "label": "Ráno",
                    "start_time": "06:00",
                    "end_time": "08:00",
                    "days": [0, 1, 2, 3, 4],
                    "color": "#f59e0b",
                }
            ],
        },
    )
    assert create_resp.status_code == 201
    schedule = create_resp.json()["schedule"]
    schedule_id = schedule["id"]
    assert len(schedule["blocks"]) == 1

    # Invalid equal start/end rejected
    bad_resp = client.post(
        "/api/schedules",
        json={
            "name": "Invalid",
            "entity_id": "switch.bojler",
            "blocks": [{"start_time": "08:00", "end_time": "08:00", "days": [0]}],
        },
    )
    assert bad_resp.status_code == 422

    # Update schedule
    upd = client.put(f"/api/schedules/{schedule_id}", json={"enabled": False})
    assert upd.status_code == 200
    assert upd.json()["schedule"]["enabled"] is False

    # Manual test action
    test_on = client.post(f"/api/schedules/{schedule_id}/test?action_type=on")
    assert test_on.status_code == 200
    assert test_on.json()["entry"]["success"] is True

    # Logs populated
    logs = client.get("/api/logs").json()["logs"]
    assert len(logs) == 1
    assert logs[0]["event"] == "manual_test"

    # YAML export
    yaml_resp = client.get(f"/api/schedules/{schedule_id}/yaml")
    assert yaml_resp.status_code == 200
    assert "switch.bojler" in yaml_resp.text

    # Delete schedule
    del_resp = client.delete(f"/api/schedules/{schedule_id}")
    assert del_resp.status_code == 200
    assert client.get("/api/schedules").json()["schedules"] == []


def test_api_temperature_sensors_and_demo_control(tmp_path) -> None:
    app = create_app(data_dir=tmp_path, start_scheduler=False)
    client = TestClient(app)

    sensors = client.get("/api/temp-sensors").json()["sensors"]
    assert any(s["entity_id"] == "sensor.teplota_obyvak" for s in sensors)

    # Create schedule with time+temp covering full 24h day so it is always in window
    create_resp = client.post(
        "/api/schedules",
        json={
            "name": "Chytré topení",
            "entity_id": "switch.bojler",
            "enabled": True,
            "blocks": [
                {
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "days": [0, 1, 2, 3, 4, 5, 6],
                    "temp_rule": {
                        "enabled": True,
                        "sensor_entity_id": "sensor.teplota_obyvak",
                        "mode": "below",
                        "target_temp": 22.0,
                        "hysteresis": 0.5,
                    },
                }
            ],
        },
    )
    assert create_resp.status_code == 201
    # Demo sensor starts at 20.4°C (< 22.0°C), so creating an active block turns it ON immediately
    assert create_resp.json()["schedule"]["output_active"] is True

    # Raise demo temperature above 22.5°C -> triggers immediate turn_off
    demo_resp = client.post(
        "/api/demo/temperature",
        json={"entity_id": "sensor.teplota_obyvak", "temperature": 23.0},
    )
    assert demo_resp.status_code == 200
    assert len(demo_resp.json()["events"]) == 1
    assert demo_resp.json()["events"][0]["event"] == "temp_off"

    schedules = client.get("/api/schedules").json()["schedules"]
    assert schedules[0]["output_active"] is False


def test_api_sun_conditions_and_boost(tmp_path) -> None:
    app = create_app(data_dir=tmp_path, start_scheduler=False)
    client = TestClient(app)

    status = client.get("/api/status").json()
    assert "sunrise" in status and "sunset" in status

    cond_entities = client.get("/api/condition-entities").json()["entities"]
    assert any(e["entity_id"] == "binary_sensor.okno_obyvak" for e in cond_entities)

    created = client.post(
        "/api/schedules",
        json={
            "name": "Venkovní světlo",
            "entity_id": "light.venkovni_vstup",
            "blocks": [
                {
                    "start_mode": "sunset",
                    "start_offset": -15,
                    "end_mode": "fixed",
                    "end_time": "23:00",
                    "days": [0, 1, 2, 3, 4, 5, 6],
                    "condition_rule": {
                        "enabled": True,
                        "entity_id": "person.doma",
                        "operator": "eq",
                        "value": "home",
                    },
                }
            ],
        },
    ).json()["schedule"]

    boost_res = client.post(f"/api/schedules/{created['id']}/boost?minutes=45")
    assert boost_res.status_code == 200
    assert boost_res.json()["schedule"]["boost_active"] is True
    assert boost_res.json()["entry"]["event"] == "boost_on"

    cancel_res = client.delete(f"/api/schedules/{created['id']}/boost")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["schedule"]["boost_active"] is False


def test_api_modes_crud_and_schedule_filtering(tmp_path) -> None:
    app = create_app(data_dir=tmp_path, start_scheduler=False)
    client = TestClient(app)

    modes = client.get("/api/modes").json()["modes"]
    assert any(m["id"] == "dovolena" for m in modes)
    assert any(m["id"] == "vanoce" for m in modes)

    # Create custom mode
    new_mode = client.post(
        "/api/modes",
        json={
            "name": "Hosté",
            "icon": "🛋️",
            "color": "#8b5cf6",
            "enabled": False,
        },
    )
    assert new_mode.status_code == 201
    mode_id = new_mode.json()["mode"]["id"]

    # Create schedule requiring this mode
    sched = client.post(
        "/api/schedules",
        json={
            "name": "Pokoj pro hosty",
            "entity_id": "light.obyvak",
            "mode_ids": [mode_id],
            "blocks": [{"start_time": "00:00", "end_time": "24:00", "days": [0, 1, 2, 3, 4, 5, 6]}],
        },
    ).json()["schedule"]
    assert sched["mode_allowed"] is False

    # Enable mode -> schedule becomes allowed and active
    upd = client.put(f"/api/modes/{mode_id}", json={"enabled": True})
    assert upd.status_code == 200
    assert upd.json()["mode"]["active"] is True

    refreshed = client.get("/api/schedules").json()["schedules"][0]
    assert refreshed["mode_allowed"] is True

    # Delete mode cleans references
    assert client.delete(f"/api/modes/{mode_id}").status_code == 200
    after_del = client.get("/api/schedules").json()["schedules"][0]
    assert after_del["mode_ids"] == []


def test_api_solar_sensors_and_schedule(tmp_path) -> None:
    app = create_app(data_dir=tmp_path, start_scheduler=False)
    client = TestClient(app)

    solar = client.get("/api/solar-sensors").json()
    assert any(s["entity_id"] == "sensor.fve_baterie" for s in solar["battery_sensors"])
    assert any(s["entity_id"] == "sensor.fve_vykon" for s in solar["power_sensors"])
    assert any(s["entity_id"] == "sensor.fve_napeti_pv1" for s in solar["voltage_sensors"])
    assert any(w["entity_id"] == "weather.forecast_home" for w in solar["weather_entities"])

    res = client.post(
        "/api/schedules",
        json={
            "name": "Filtrace bazénu z FVE",
            "entity_id": "switch.cerpadlo_bazen",
            "blocks": [
                {
                    "start_time": "00:00",
                    "end_time": "24:00",
                    "days": [0, 1, 2, 3, 4, 5, 6],
                    "solar_rule": {
                        "enabled": True,
                        "battery_entity_id": "sensor.fve_baterie",
                        "battery_on_pct": 95,
                        "battery_off_pct": 85,
                        "power_entity_id": "sensor.fve_vykon",
                        "power_on_w": 2000,
                        "power_off_w": 800,
                        "off_delay_minutes": 3,
                    },
                }
            ],
        },
    )
    assert res.status_code == 201
    # Demo FVE starts at 96% and 3200W -> immediately turns ON!
    assert res.json()["schedule"]["output_active"] is True
