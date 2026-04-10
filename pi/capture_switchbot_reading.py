#!/usr/bin/env python3
"""Fetch a SwitchBot meter reading and store it in SQLite sensor_logs."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SWITCHBOT_API_BASE = "https://api.switch-bot.com/v1.1"


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def first_configured_device_id(raw: str) -> str:
    return next((item.strip() for item in raw.split(",") if item.strip()), "")


def parse_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


@dataclass
class Config:
    base_dir: Path
    db_path: Path
    plant_id: str
    device_id: str
    token: str
    secret: str
    api_base: str
    timeout_sec: int

    @classmethod
    def from_env(cls) -> "Config":
        base_dir = Path(os.getenv("PROJECT_NAE_HOME", str(Path.home() / "project-nae"))).expanduser()
        db_path = Path(
            os.getenv("PROJECT_NAE_DB_PATH", str(base_dir / "db" / "project-nae.sqlite"))
        ).expanduser()
        device_id = (
            os.getenv("PROJECT_NAE_SWITCHBOT_METER_DEVICE_ID", "").strip()
            or os.getenv("SWITCHBOT_METER_DEVICE_ID", "").strip()
            or os.getenv("PROJECT_NAE_SENSOR_DEVICE_ID", "").strip()
            or os.getenv("SWITCHBOT_DEVICE_ID", "").strip()
            or first_configured_device_id(os.getenv("SWITCHBOT_DEVICE_IDS", ""))
        )
        return cls(
            base_dir=base_dir,
            db_path=db_path,
            plant_id=os.getenv("PROJECT_NAE_PLANT_ID", "").strip(),
            device_id=device_id,
            token=os.getenv("SWITCHBOT_TOKEN", "").strip(),
            secret=os.getenv("SWITCHBOT_SECRET", "").strip(),
            api_base=os.getenv("SWITCHBOT_API_BASE", SWITCHBOT_API_BASE).rstrip("/"),
            timeout_sec=int(os.getenv("PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC", "15")),
        )

    def validate_credentials(self) -> None:
        if not self.token:
            raise RuntimeError("SWITCHBOT_TOKEN is required")
        if not self.secret:
            raise RuntimeError("SWITCHBOT_SECRET is required")
        if self.timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC must be > 0")

    def validate_capture(self) -> None:
        self.validate_credentials()
        if not self.plant_id:
            raise RuntimeError("PROJECT_NAE_PLANT_ID or --plant-id is required")
        if not self.device_id:
            raise RuntimeError("PROJECT_NAE_SWITCHBOT_METER_DEVICE_ID or --device-id is required")


def switchbot_headers(config: Config) -> dict[str, str]:
    timestamp_ms = str(int(round(time.time() * 1000)))
    nonce = str(uuid.uuid4())
    data = f"{config.token}{timestamp_ms}{nonce}".encode("utf-8")
    digest = hmac.new(config.secret.encode("utf-8"), data, hashlib.sha256).digest()
    sign = base64.b64encode(digest).decode("utf-8").upper()
    return {
        "Authorization": config.token,
        "sign": sign,
        "t": timestamp_ms,
        "nonce": nonce,
        "Accept": "application/json",
    }


def switchbot_get(config: Config, path: str) -> dict[str, Any]:
    request = urllib.request.Request(f"{config.api_base}{path}", headers=switchbot_headers(config))
    with urllib.request.urlopen(request, timeout=config.timeout_sec) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("SwitchBot response must be a JSON object")
    if payload.get("statusCode") != 100:
        raise RuntimeError(f"SwitchBot API returned statusCode={payload.get('statusCode')}: {payload.get('message')}")
    return payload


def list_devices(config: Config) -> list[dict[str, Any]]:
    payload = switchbot_get(config, "/devices")
    body = payload.get("body") if isinstance(payload.get("body"), dict) else {}
    devices = body.get("deviceList") if isinstance(body, dict) else []
    if not isinstance(devices, list):
        return []
    return [device for device in devices if isinstance(device, dict)]


def fetch_meter_status(config: Config) -> dict[str, Any]:
    payload = switchbot_get(config, f"/devices/{config.device_id}/status")
    body = payload.get("body")
    if not isinstance(body, dict):
        raise RuntimeError("SwitchBot status response did not include body")
    return body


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
    device_id: str,
    plant_id: str,
    event_type: str,
    message: str,
    detail: dict[str, Any] | None = None,
) -> None:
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
        ) VALUES (?, ?, ?, 'switchbot', ?, ?, ?, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            utc_now(),
            level,
            device_id,
            plant_id,
            event_type,
            message,
            json.dumps(detail, ensure_ascii=False) if detail is not None else None,
        ),
    )


def insert_sensor_log(
    connection: sqlite3.Connection,
    *,
    config: Config,
    timestamp: str,
    payload: dict[str, Any],
    temperature: float | None,
    humidity: float | None,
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
        ) VALUES (?, ?, ?, ?, NULL, ?, ?, NULL, 'switchbot', ?)
        """,
        (
            log_id,
            config.plant_id,
            config.device_id,
            timestamp,
            temperature,
            humidity,
            json.dumps(payload, ensure_ascii=False),
        ),
    )
    return log_id


def parse_args(config: Config) -> tuple[Config, bool]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plant-id", default=config.plant_id)
    parser.add_argument("--device-id", default=config.device_id)
    parser.add_argument("--timeout-sec", type=int, default=config.timeout_sec)
    parser.add_argument("--list-devices", action="store_true", help="List SwitchBot devices and exit")
    args = parser.parse_args()

    config.plant_id = args.plant_id.strip()
    config.device_id = args.device_id.strip()
    config.timeout_sec = args.timeout_sec
    return config, args.list_devices


def main() -> int:
    try:
        config, should_list_devices = parse_args(Config.from_env())
        if should_list_devices:
            config.validate_credentials()
            print(json.dumps({"ok": True, "devices": list_devices(config)}, ensure_ascii=False, indent=2))
            return 0
        config.validate_capture()
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1

    connection = connect_db(config.db_path)
    timestamp = utc_now()
    try:
        payload = fetch_meter_status(config)
        temperature = parse_optional_float(payload.get("temperature"))
        humidity = parse_optional_float(payload.get("humidity"))
        if temperature is None and humidity is None:
            raise RuntimeError("SwitchBot payload did not include temperature or humidity")
        log_id = insert_sensor_log(
            connection,
            config=config,
            timestamp=timestamp,
            payload=payload,
            temperature=temperature,
            humidity=humidity,
        )
        log_system_event(
            connection,
            level="info",
            device_id=config.device_id,
            plant_id=config.plant_id,
            event_type="sensor_reading_captured",
            message="SwitchBot reading captured",
            detail={"logId": log_id, "temperature": temperature, "humidity": humidity},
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
                    "temperature": temperature,
                    "humidity": humidity,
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
            device_id=config.device_id,
            plant_id=config.plant_id,
            event_type="sensor_fetch_failed",
            message="SwitchBot HTTP request failed",
            detail={"status": error.code, "body": detail},
        )
        connection.commit()
        print(json.dumps({"ok": False, "error": "switchbot_http_error", "status": error.code}, ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as error:
        log_system_event(
            connection,
            level="error",
            device_id=config.device_id,
            plant_id=config.plant_id,
            event_type="sensor_fetch_failed",
            message="SwitchBot reading failed",
            detail={"error": str(error)},
        )
        connection.commit()
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
