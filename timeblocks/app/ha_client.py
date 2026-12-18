from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger("timeblocks.ha")

SUPPORTED_DOMAINS = {
    "light",
    "switch",
    "climate",
    "fan",
    "cover",
    "input_boolean",
    "media_player",
    "water_heater",
    "humidifier",
    "valve",
    "siren",
    "automation",
    "script",
    "scene",
}


@dataclass
class HaConnectionInfo:
    mode: str  # "supervisor" | "external" | "demo"
    base_url: str
    connected: bool
    time_zone: str = "Europe/Prague"
    location_name: str = "Home"


class HomeAssistantClient:
    """Async client talking to HA Core API (Supervisor, external token, or local Demo mode)."""

    def __init__(self) -> None:
        token = (
            os.environ.get("SUPERVISOR_TOKEN", "").strip()
            or os.environ.get("HASSIO_TOKEN", "").strip()
        )
        if not token:
            s6_token_path = "/run/s6/container_environment/SUPERVISOR_TOKEN"
            if os.path.isfile(s6_token_path):
                try:
                    with open(s6_token_path, encoding="utf-8") as fh:
                        token = fh.read().strip()
                except OSError:
                    token = ""

        self.supervisor_token = token
        self.ha_url = os.environ.get("HA_URL", "").strip().rstrip("/")
        self.ha_token = os.environ.get("HA_TOKEN", "").strip()

        if self.supervisor_token:
            self.mode = "supervisor"
            self.base_url = "http://supervisor/core/api"
            self.token = self.supervisor_token
        elif self.ha_url and self.ha_token:
            self.mode = "external"
            self.base_url = f"{self.ha_url}/api"
            self.token = self.ha_token
        else:
            self.mode = "demo"
            self.base_url = "mock://homeassistant"
            self.token = ""

        self._demo_states: dict[str, dict[str, Any]] = {
            "switch.bojler": {
                "entity_id": "switch.bojler",
                "state": "off",
                "attributes": {"friendly_name": "Bojler – ohřev vody", "icon": "mdi:water-boiler"},
            },
            "light.obyvak": {
                "entity_id": "light.obyvak",
                "state": "off",
                "attributes": {
                    "friendly_name": "Obývák – hlavní světlo",
                    "supported_color_modes": ["brightness"],
                },
            },
            "light.venkovni_vstup": {
                "entity_id": "light.venkovni_vstup",
                "state": "off",
                "attributes": {"friendly_name": "Venkovní osvětlení – vstup"},
            },
            "switch.kavovar": {
                "entity_id": "switch.kavovar",
                "state": "off",
                "attributes": {"friendly_name": "Kávovar v kuchyni"},
            },
            "switch.cerpadlo_bazen": {
                "entity_id": "switch.cerpadlo_bazen",
                "state": "off",
                "attributes": {"friendly_name": "Filtrace bazénu"},
            },
            "climate.loznice": {
                "entity_id": "climate.loznice",
                "state": "heat",
                "attributes": {
                    "friendly_name": "Termostat ložnice",
                    "temperature": 20.5,
                    "current_temperature": 19.2,
                },
            },
            "sensor.teplota_obyvak": {
                "entity_id": "sensor.teplota_obyvak",
                "state": "20.4",
                "attributes": {
                    "friendly_name": "Teplota obývák",
                    "unit_of_measurement": "°C",
                    "device_class": "temperature",
                },
            },
            "sensor.teplota_loznice": {
                "entity_id": "sensor.teplota_loznice",
                "state": "18.8",
                "attributes": {
                    "friendly_name": "Teplota ložnice",
                    "unit_of_measurement": "°C",
                    "device_class": "temperature",
                },
            },
            "sensor.teplota_bojler": {
                "entity_id": "sensor.teplota_bojler",
                "state": "44.0",
                "attributes": {
                    "friendly_name": "Teplota bojleru",
                    "unit_of_measurement": "°C",
                    "device_class": "temperature",
                },
            },
            "sensor.teplota_venku": {
                "entity_id": "sensor.teplota_venku",
                "state": "6.2",
                "attributes": {
                    "friendly_name": "Venkovní teplota",
                    "unit_of_measurement": "°C",
                    "device_class": "temperature",
                },
            },
            "cover.zaluzie_obyvak": {
                "entity_id": "cover.zaluzie_obyvak",
                "state": "open",
                "attributes": {"friendly_name": "Žaluzie obývák", "current_position": 100},
            },
            "fan.rekuperace": {
                "entity_id": "fan.rekuperace",
                "state": "on",
                "attributes": {"friendly_name": "Rekuperace vzduchu", "percentage": 40},
            },
            "input_boolean.nocni_rezim": {
                "entity_id": "input_boolean.nocni_rezim",
                "state": "off",
                "attributes": {"friendly_name": "Noční režim domu"},
            },
            "input_boolean.dovolena": {
                "entity_id": "input_boolean.dovolena",
                "state": "off",
                "attributes": {"friendly_name": "Režim Dovolená"},
            },
            "binary_sensor.okno_obyvak": {
                "entity_id": "binary_sensor.okno_obyvak",
                "state": "off",
                "attributes": {"friendly_name": "Okno obývák", "device_class": "window"},
            },
            "binary_sensor.nizky_tarif": {
                "entity_id": "binary_sensor.nizky_tarif",
                "state": "on",
                "attributes": {"friendly_name": "Nízký tarif HDO"},
            },
            "person.doma": {
                "entity_id": "person.doma",
                "state": "home",
                "attributes": {"friendly_name": "Petr (přítomnost)"},
            },
            "zone.home": {
                "entity_id": "zone.home",
                "state": "1",
                "attributes": {"friendly_name": "Doma (počet osob)"},
            },
            "sensor.fve_baterie": {
                "entity_id": "sensor.fve_baterie",
                "state": "96",
                "attributes": {
                    "friendly_name": "FVE Baterie (SoC)",
                    "unit_of_measurement": "%",
                    "device_class": "battery",
                },
            },
            "sensor.fve_vykon": {
                "entity_id": "sensor.fve_vykon",
                "state": "3200",
                "attributes": {
                    "friendly_name": "FVE Výkon panelů",
                    "unit_of_measurement": "W",
                    "device_class": "power",
                },
            },
            "sensor.fve_pretok": {
                "entity_id": "sensor.fve_pretok",
                "state": "-1800",
                "attributes": {
                    "friendly_name": "FVE Přetok do sítě (záporný = export)",
                    "unit_of_measurement": "W",
                    "device_class": "power",
                },
            },
            "sensor.fve_napeti_pv1": {
                "entity_id": "sensor.fve_napeti_pv1",
                "state": "385.0",
                "attributes": {
                    "friendly_name": "FVE Napětí PV1 stringu",
                    "unit_of_measurement": "V",
                    "device_class": "voltage",
                },
            },
            "weather.forecast_home": {
                "entity_id": "weather.forecast_home",
                "state": "sunny",
                "attributes": {
                    "friendly_name": "Počasí doma (Met.no)",
                    "temperature": 18.5,
                },
            },
        }

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    async def get_info(self) -> HaConnectionInfo:
        if self.mode == "demo":
            return HaConnectionInfo(
                mode="demo",
                base_url=self.base_url,
                connected=True,
                time_zone=os.environ.get("TZ", "Europe/Prague"),
                location_name="Demo domácnost",
            )
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(f"{self.base_url}/config", headers=self._headers())
                resp.raise_for_status()
                cfg = resp.json()
                return HaConnectionInfo(
                    mode=self.mode,
                    base_url=self.base_url,
                    connected=True,
                    time_zone=cfg.get("time_zone", "Europe/Prague"),
                    location_name=cfg.get("location_name", "Home Assistant"),
                )
        except Exception as exc:
            logger.warning("Nepodařilo se načíst /config z HA: %s", exc)
            return HaConnectionInfo(
                mode=self.mode,
                base_url=self.base_url,
                connected=False,
                time_zone=os.environ.get("TZ", "Europe/Prague"),
            )

    async def get_entities(self, include_all: bool = False) -> list[dict[str, Any]]:
        if self.mode == "demo":
            raw_states = list(self._demo_states.values())
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(f"{self.base_url}/states", headers=self._headers())
                resp.raise_for_status()
                raw_states = resp.json()

        entities: list[dict[str, Any]] = []
        for item in raw_states:
            entity_id = item.get("entity_id", "")
            if "." not in entity_id:
                continue
            domain = entity_id.split(".", 1)[0]
            if not include_all and domain not in SUPPORTED_DOMAINS:
                continue
            attrs = item.get("attributes") or {}
            entities.append(
                {
                    "entity_id": entity_id,
                    "domain": domain,
                    "state": item.get("state", "unknown"),
                    "friendly_name": attrs.get("friendly_name", entity_id),
                    "attributes": attrs,
                }
            )

        entities.sort(key=lambda e: (e["domain"], e["friendly_name"].lower()))
        return entities

    @staticmethod
    def extract_temperature(state_obj: dict[str, Any]) -> float | None:
        entity_id = state_obj.get("entity_id", "")
        attrs = state_obj.get("attributes") or {}
        raw_val: Any = None
        if entity_id.startswith("climate."):
            raw_val = attrs.get("current_temperature", attrs.get("temperature"))
        else:
            raw_val = state_obj.get("state")
        if raw_val in (None, "unknown", "unavailable", ""):
            return None
        try:
            return float(raw_val)
        except (TypeError, ValueError):
            return None

    async def get_temperature_entities(self) -> list[dict[str, Any]]:
        if self.mode == "demo":
            raw_states = list(self._demo_states.values())
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(f"{self.base_url}/states", headers=self._headers())
                resp.raise_for_status()
                raw_states = resp.json()

        sensors: list[dict[str, Any]] = []
        for item in raw_states:
            entity_id = item.get("entity_id", "")
            if "." not in entity_id:
                continue
            domain = entity_id.split(".", 1)[0]
            attrs = item.get("attributes") or {}
            unit = str(attrs.get("unit_of_measurement", ""))
            is_temp_sensor = domain == "sensor" and (
                attrs.get("device_class") == "temperature" or unit in ("°C", "°F", "C", "F")
            )
            is_climate = domain == "climate" and (
                "current_temperature" in attrs or "temperature" in attrs
            )
            if not (is_temp_sensor or is_climate):
                continue

            temp_val = self.extract_temperature(item)
            sensors.append(
                {
                    "entity_id": entity_id,
                    "domain": domain,
                    "friendly_name": attrs.get("friendly_name", entity_id),
                    "current_temp": temp_val,
                    "unit": unit or "°C",
                }
            )

        sensors.sort(key=lambda e: e["friendly_name"].lower())
        return sensors

    async def get_entity_temperature(self, entity_id: str) -> float | None:
        if self.mode == "demo":
            state_obj = self._demo_states.get(entity_id)
            return self.extract_temperature(state_obj) if state_obj else None
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(f"{self.base_url}/states/{entity_id}", headers=self._headers())
                resp.raise_for_status()
                return self.extract_temperature(resp.json())
        except Exception as exc:
            logger.warning("Nepodařilo se načíst teplotu pro %s: %s", entity_id, exc)
            return None

    def set_demo_temperature(self, entity_id: str, temp: float) -> bool:
        if self.mode != "demo" or entity_id not in self._demo_states:
            return False
        obj = self._demo_states[entity_id]
        if entity_id.startswith("climate."):
            obj.setdefault("attributes", {})["current_temperature"] = round(temp, 1)
        else:
            obj["state"] = str(round(temp, 1))
        return True

    async def get_condition_entities(self) -> list[dict[str, Any]]:
        allowed_domains = {
            "binary_sensor",
            "person",
            "device_tracker",
            "input_boolean",
            "switch",
            "zone",
            "sensor",
            "input_select",
        }
        if self.mode == "demo":
            raw_states = list(self._demo_states.values())
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(f"{self.base_url}/states", headers=self._headers())
                resp.raise_for_status()
                raw_states = resp.json()

        results: list[dict[str, Any]] = []
        for item in raw_states:
            entity_id = item.get("entity_id", "")
            if "." not in entity_id:
                continue
            domain = entity_id.split(".", 1)[0]
            if domain not in allowed_domains:
                continue
            attrs = item.get("attributes") or {}
            results.append(
                {
                    "entity_id": entity_id,
                    "domain": domain,
                    "state": str(item.get("state", "unknown")),
                    "friendly_name": attrs.get("friendly_name", entity_id),
                }
            )
        results.sort(key=lambda e: (e["domain"], e["friendly_name"].lower()))
        return results

    async def get_entity_state(self, entity_id: str) -> str | None:
        if self.mode == "demo":
            state_obj = self._demo_states.get(entity_id)
            return str(state_obj.get("state")) if state_obj else None
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(f"{self.base_url}/states/{entity_id}", headers=self._headers())
                resp.raise_for_status()
                return str(resp.json().get("state"))
        except Exception as exc:
            logger.warning("Nepodařilo se načíst stav pro %s: %s", entity_id, exc)
            return None

    async def get_entity_numeric(
        self,
        entity_id: str,
        convert_kw_to_w: bool = False,
    ) -> float | None:
        """Read numeric state of a sensor; optionally converts kW values to Watts."""
        if self.mode == "demo":
            state_obj = self._demo_states.get(entity_id)
        else:
            try:
                async with httpx.AsyncClient(timeout=6.0) as client:
                    resp = await client.get(
                        f"{self.base_url}/states/{entity_id}", headers=self._headers()
                    )
                    resp.raise_for_status()
                    state_obj = resp.json()
            except Exception as exc:
                logger.warning("Nepodařilo se načíst číselný stav pro %s: %s", entity_id, exc)
                return None

        if not state_obj:
            return None
        raw = state_obj.get("state")
        if raw in (None, "unknown", "unavailable", ""):
            return None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None
        if convert_kw_to_w:
            unit = str((state_obj.get("attributes") or {}).get("unit_of_measurement", "")).strip()
            if unit.lower() == "kw":
                val *= 1000.0
        return val

    async def get_solar_sensors(self) -> dict[str, list[dict[str, Any]]]:
        """Return battery (%) and power (W/kW) sensors for FVE/solar rules."""
        if self.mode == "demo":
            raw_states = list(self._demo_states.values())
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(f"{self.base_url}/states", headers=self._headers())
                resp.raise_for_status()
                raw_states = resp.json()

        battery_sensors: list[dict[str, Any]] = []
        power_sensors: list[dict[str, Any]] = []
        voltage_sensors: list[dict[str, Any]] = []
        weather_entities: list[dict[str, Any]] = []

        for item in raw_states:
            entity_id = item.get("entity_id", "")
            attrs = item.get("attributes") or {}
            if entity_id.startswith("weather."):
                weather_entities.append(
                    {
                        "entity_id": entity_id,
                        "friendly_name": attrs.get("friendly_name", entity_id),
                        "state": str(item.get("state", "unknown")),
                    }
                )
                continue
            if not entity_id.startswith("sensor."):
                continue
            dev_class = str(attrs.get("device_class", "")).lower()
            unit = str(attrs.get("unit_of_measurement", "")).strip()
            raw_val = item.get("state")
            try:
                num_val: float | None = float(raw_val)
            except (TypeError, ValueError):
                num_val = None

            entry = {
                "entity_id": entity_id,
                "friendly_name": attrs.get("friendly_name", entity_id),
                "value": num_val,
                "unit": unit,
            }
            if dev_class == "battery" or unit == "%":
                battery_sensors.append(entry)
            if dev_class == "power" or unit.lower() in ("w", "kw"):
                power_sensors.append(entry)
            if dev_class == "voltage" or unit.lower() == "v":
                voltage_sensors.append(entry)

        battery_sensors.sort(key=lambda e: e["friendly_name"].lower())
        power_sensors.sort(key=lambda e: e["friendly_name"].lower())
        voltage_sensors.sort(key=lambda e: e["friendly_name"].lower())
        weather_entities.sort(key=lambda e: e["friendly_name"].lower())
        return {
            "battery_sensors": battery_sensors,
            "power_sensors": power_sensors,
            "voltage_sensors": voltage_sensors,
            "weather_entities": weather_entities,
        }

    async def get_sun_times(self, time_zone: str = "Europe/Prague") -> tuple[int, int]:
        """Return (sunrise_minutes, sunset_minutes) in local time."""
        default_sunrise = 7 * 60 + 45
        default_sunset = 16 * 60 + 5
        if self.mode == "demo":
            return default_sunrise, default_sunset
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(f"{self.base_url}/states/sun.sun", headers=self._headers())
                resp.raise_for_status()
                attrs = resp.json().get("attributes") or {}
            tz = ZoneInfo(time_zone)
            rising_raw = attrs.get("next_rising")
            setting_raw = attrs.get("next_setting")
            sunrise_m = default_sunrise
            sunset_m = default_sunset
            if rising_raw:
                dt_rise = datetime.fromisoformat(rising_raw.replace("Z", "+00:00")).astimezone(tz)
                sunrise_m = dt_rise.hour * 60 + dt_rise.minute
            if setting_raw:
                dt_set = datetime.fromisoformat(setting_raw.replace("Z", "+00:00")).astimezone(tz)
                sunset_m = dt_set.hour * 60 + dt_set.minute
            return sunrise_m, sunset_m
        except Exception as exc:
            logger.warning("Nepodařilo se načíst sun.sun z HA: %s", exc)
            return default_sunrise, default_sunset

    async def call_service(
        self,
        entity_id: str,
        service_name: str,
        data: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        if "." in service_name:
            domain, service = service_name.split(".", 1)
        else:
            domain = entity_id.split(".", 1)[0] if "." in entity_id else "homeassistant"
            service = service_name

        payload = dict(data or {})
        payload["entity_id"] = entity_id

        if self.mode == "demo":
            self._apply_demo_service(entity_id, domain, service, payload)
            return True, f"[DEMO] Zavolána služba {domain}.{service} pro {entity_id}"

        url = f"{self.base_url}/services/{domain}/{service}"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(url, headers=self._headers(), json=payload)
                resp.raise_for_status()
            return True, f"Služba {domain}.{service} pro {entity_id} proběhla úspěšně"
        except Exception as exc:
            logger.error("Chyba volání služby %s.%s (%s): %s", domain, service, entity_id, exc)
            return False, f"Chyba {domain}.{service}: {exc}"

    def _apply_demo_service(
        self,
        entity_id: str,
        domain: str,
        service: str,
        payload: dict[str, Any],
    ) -> None:
        state_obj = self._demo_states.setdefault(
            entity_id,
            {
                "entity_id": entity_id,
                "state": "off",
                "attributes": {"friendly_name": entity_id},
            },
        )
        if service == "turn_on":
            state_obj["state"] = "on"
            if "brightness_pct" in payload:
                state_obj["attributes"]["brightness_pct"] = payload["brightness_pct"]
        elif service == "turn_off":
            state_obj["state"] = "off"
        elif service == "open_cover":
            state_obj["state"] = "open"
            state_obj["attributes"]["current_position"] = 100
        elif service == "close_cover":
            state_obj["state"] = "closed"
            state_obj["attributes"]["current_position"] = 0
        elif service == "set_cover_position":
            pos = int(payload.get("position", 50))
            state_obj["state"] = "open" if pos > 0 else "closed"
            state_obj["attributes"]["current_position"] = pos
        elif service == "set_temperature":
            if "temperature" in payload:
                state_obj["attributes"]["temperature"] = payload["temperature"]
            state_obj["state"] = "heat"
        elif service == "set_hvac_mode":
            state_obj["state"] = payload.get("hvac_mode", "heat")
