#!/usr/bin/env python3
"""Fetch a sensor reading from a local HTTP endpoint and store it in SQLite."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def first_number(payload: dict[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        if key in payload:
            return parse_optional_float(payload[key])
    return None


def valid_percent(value: float | None) -> float | None:
    if value is None:
        return None
    if value < 0 or value > 100:
        return None
    return value


@dataclass
class Config:
    base_dir: Path
    db_path: Path
    plant_id: str
    device_id: str
    sensor_url: str
    source: str
    timeout_sec: int
    soil_raw_tolerance: int

    @classmethod
    def from_env(cls) -> "Config":
        base_dir = Path(os.getenv("PROJECT_NAE_HOME", str(Path.home() / "project-nae"))).expanduser()
        db_path = Path(
            os.getenv("PROJECT_NAE_DB_PATH", str(base_dir / "db" / "project-nae.sqlite"))
        ).expanduser()
        timeout_raw = os.getenv("PROJECT_NAE_SENSOR_TIMEOUT_SEC", "15").strip()
        soil_raw_tolerance_raw = os.getenv("PROJECT_NAE_SOIL_RAW_TOLERANCE", "150").strip()
        return cls(
            base_dir=base_dir,
            db_path=db_path,
            plant_id=os.getenv("PROJECT_NAE_PLANT_ID", "").strip(),
            device_id=os.getenv("PROJECT_NAE_SENSOR_DEVICE_ID", "esp32-001").strip(),
            sensor_url=os.getenv("PROJECT_NAE_SENSOR_URL", "").strip(),
            source=os.getenv("PROJECT_NAE_SENSOR_SOURCE", "esp32").strip(),
            timeout_sec=int(timeout_raw),
            soil_raw_tolerance=int(soil_raw_tolerance_raw),
        )

    def validate(self) -> None:
        if not self.plant_id:
            raise RuntimeError("PROJECT_NAE_PLANT_ID or --plant-id is required")
        if not self.device_id:
            raise RuntimeError("PROJECT_NAE_SENSOR_DEVICE_ID or --device-id is required")
        if not self.sensor_url:
            raise RuntimeError("PROJECT_NAE_SENSOR_URL or --sensor-url is required")
        if self.source not in {"esp32", "switchbot", "manual"}:
            raise RuntimeError("sensor source must be esp32, switchbot, or manual")
        if self.timeout_sec <= 0:
            raise RuntimeError("sensor timeout must be > 0")
        if self.soil_raw_tolerance < 0:
            raise RuntimeError("soil raw tolerance must be >= 0")


def connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS sensor_logs (
            log_id TEXT PRIMARY KEY,
            plant_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            soil_moisture REAL,
            temperature REAL,
            humidity REAL,
            light REAL,
            source TEXT NOT NULL DEFAULT 'esp32'
                CHECK (source IN ('esp32', 'switchbot', 'manual')),
            raw_json TEXT
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS system_events (
            event_id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            level TEXT NOT NULL CHECK (level IN ('info', 'warn', 'error', 'critical')),
            source TEXT NOT NULL CHECK (source IN ('esp32', 'pi', 'worker', 'switchbot', 'openai', 'x_api')),
            device_id TEXT,
            plant_id TEXT,
            event_type TEXT NOT NULL,
            message TEXT,
            detail_json TEXT
        )
        """
    )
    connection.commit()
    return connection


def log_system_event(
    connection: sqlite3.Connection,
    *,
    level: str,
    source: str,
    device_id: str,
    plant_id: str,
    event_type: str,
    message: str,
    detail: dict[str, Any] | None = None,
    ) -> None:
    system_source = source if source in {"esp32", "pi", "worker", "switchbot", "openai", "x_api"} else "pi"
    connection.execute(
        """
        INSERT INTO system_events (
            event_id,
            timestamp,
            level,
            source,
            device_id,
            plant_id,
            event_type,
            message,
            detail_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            utc_now(),
            level,
            system_source,
            device_id,
            plant_id,
            event_type,
            message,
            json.dumps(detail, ensure_ascii=False) if detail is not None else None,
        ),
    )


def fetch_sensor_payload(config: Config) -> dict[str, Any]:
    request = urllib.request.Request(config.sensor_url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=config.timeout_sec) as response:
        body = response.read().decode("utf-8")
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise RuntimeError("sensor response must be a JSON object")
    return payload


def normalize_sensor_payload(payload: dict[str, Any]) -> dict[str, float | None]:
    return {
        "soil_moisture": valid_percent(
            first_number(
                payload,
                (
                    "soil_moisture",
                    "soilMoisture",
                    "soil_moisture_percent",
                    "soilMoisturePercent",
                    "moisture",
                    "moisture_percent",
                    "moisturePercent",
                ),
            ),
        ),
        "temperature": first_number(payload, ("temperature", "temperature_c", "temperatureC", "temp", "temp_c")),
        "humidity": first_number(payload, ("humidity", "humidity_percent", "humidityPercent")),
        "light": first_number(payload, ("light", "lux", "illuminance", "illuminance_lux")),
    }


def soil_calibration_warning(payload: dict[str, Any], tolerance: int) -> dict[str, Any] | None:
    raw = first_number(payload, ("raw", "soil_raw", "soilRaw", "adc", "adc_raw", "adcRaw"))
    dry = first_number(payload, ("dry", "dry_value", "dryValue"))
    wet = first_number(payload, ("wet", "wet_value", "wetValue"))
    if raw is None or dry is None or wet is None or dry == wet:
        return None

    lower = min(dry, wet) - tolerance
    upper = max(dry, wet) + tolerance
    if lower <= raw <= upper:
        return None

    return {
        "reason": "soil_raw_outside_calibration_range",
        "raw": raw,
        "dry": dry,
        "wet": wet,
        "tolerance": tolerance,
        "expectedMin": lower,
        "expectedMax": upper,
    }


def insert_sensor_log(
    connection: sqlite3.Connection,
    *,
    config: Config,
    timestamp: str,
    payload: dict[str, Any],
    values: dict[str, float | None],
) -> str:
    log_id = str(uuid.uuid4())
    connection.execute(
        """
        INSERT INTO sensor_logs (
            log_id,
            plant_id,
            device_id,
            timestamp,
            soil_moisture,
            temperature,
            humidity,
            light,
            source,
            raw_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            log_id,
            config.plant_id,
            config.device_id,
            timestamp,
            values["soil_moisture"],
            values["temperature"],
            values["humidity"],
            values["light"],
            config.source,
            json.dumps(payload, ensure_ascii=False),
        ),
    )
    return log_id


def parse_args(config: Config) -> tuple[Config, dict[str, Any] | None]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plant-id", default=config.plant_id)
    parser.add_argument("--device-id", default=config.device_id)
    parser.add_argument("--sensor-url", default=config.sensor_url)
    parser.add_argument("--source", default=config.source)
    parser.add_argument("--timeout-sec", type=int, default=config.timeout_sec)
    parser.add_argument("--payload-json", help="Use a local JSON payload instead of calling --sensor-url")
    args = parser.parse_args()

    config.plant_id = args.plant_id.strip()
    config.device_id = args.device_id.strip()
    config.sensor_url = args.sensor_url.strip()
    config.source = args.source.strip()
    config.timeout_sec = args.timeout_sec
    payload_override = json.loads(args.payload_json) if args.payload_json else None
    if payload_override is not None and not isinstance(payload_override, dict):
        raise RuntimeError("--payload-json must be a JSON object")
    return config, payload_override


def main() -> int:
    try:
        config, payload_override = parse_args(Config.from_env())
        config.validate()
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1

    connection = connect_db(config.db_path)
    timestamp = utc_now()
    try:
        payload = payload_override if payload_override is not None else fetch_sensor_payload(config)
        values = normalize_sensor_payload(payload)
        warning = soil_calibration_warning(payload, config.soil_raw_tolerance)
        if warning is not None:
            values["soil_moisture"] = None
        if all(value is None for value in values.values()) and warning is None:
            raise RuntimeError("sensor payload did not contain any supported numeric fields")
        log_id = insert_sensor_log(
            connection,
            config=config,
            timestamp=timestamp,
            payload=payload,
            values=values,
        )
        if warning is not None:
            log_system_event(
                connection,
                level="warn",
                source=config.source,
                device_id=config.device_id,
                plant_id=config.plant_id,
                event_type="sensor_reading_suspect",
                message="Sensor raw value is outside the calibrated range",
                detail={"logId": log_id, **warning},
            )
        log_system_event(
            connection,
            level="info",
            source=config.source,
            device_id=config.device_id,
            plant_id=config.plant_id,
            event_type="sensor_reading_captured",
            message="Sensor reading captured",
            detail={"logId": log_id, **values},
        )
        connection.commit()
        print(
            json.dumps(
                {
                    "ok": True,
                    "logId": log_id,
                    "plantId": config.plant_id,
                    "deviceId": config.device_id,
                    "timestamp": timestamp,
                    **values,
                    "warning": warning,
                },
                ensure_ascii=False,
            )
        )
        return 0
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        log_system_event(
            connection,
            level="error",
            source=config.source,
            device_id=config.device_id,
            plant_id=config.plant_id,
            event_type="sensor_fetch_failed",
            message="Sensor HTTP request failed",
            detail={"status": error.code, "body": detail},
        )
        connection.commit()
        print(json.dumps({"ok": False, "error": "sensor_http_error", "status": error.code}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as error:
        log_system_event(
            connection,
            level="error",
            source=config.source,
            device_id=config.device_id,
            plant_id=config.plant_id,
            event_type="sensor_fetch_failed",
            message="Sensor reading failed",
            detail={"error": str(error)},
        )
        connection.commit()
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
