#!/usr/bin/env python3
"""Run one Project Nae watering agent cycle.

The cycle executes already approved watering decisions, then creates a fresh
watering decision from the latest sensor state and requests LINE confirmation
when watering is recommended.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def parse_utc_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@dataclass
class Config:
    base_dir: Path
    db_path: Path
    plant_id: str
    agent_base_url: str
    timeout_sec: int
    confirm_dry_run: bool
    execute_dry_run: bool
    max_execute_per_run: int

    @classmethod
    def from_env(cls) -> "Config":
        base_dir = Path(os.getenv("PROJECT_NAE_HOME", str(Path.home() / "project-nae"))).expanduser()
        db_path = Path(
            os.getenv("PROJECT_NAE_DB_PATH", str(base_dir / "db" / "project-nae.sqlite"))
        ).expanduser()
        return cls(
            base_dir=base_dir,
            db_path=db_path,
            plant_id=os.getenv("PROJECT_NAE_PLANT_ID", "default").strip() or "default",
            agent_base_url=os.getenv("PROJECT_NAE_AGENT_BASE_URL", "http://127.0.0.1:8788").rstrip("/"),
            timeout_sec=int(os.getenv("PROJECT_NAE_AGENT_TIMEOUT_SEC", "30")),
            confirm_dry_run=env_bool("PROJECT_NAE_AGENT_CONFIRM_DRY_RUN", False),
            execute_dry_run=env_bool("PROJECT_NAE_AGENT_EXECUTE_DRY_RUN", False),
            max_execute_per_run=int(os.getenv("PROJECT_NAE_AGENT_MAX_EXECUTE_PER_RUN", "3")),
        )

    def validate(self) -> None:
        if not self.plant_id:
            raise RuntimeError("PROJECT_NAE_PLANT_ID or --plant-id is required")
        if not self.agent_base_url:
            raise RuntimeError("PROJECT_NAE_AGENT_BASE_URL is required")
        if self.timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_AGENT_TIMEOUT_SEC must be > 0")
        if self.max_execute_per_run <= 0:
            raise RuntimeError("PROJECT_NAE_AGENT_MAX_EXECUTE_PER_RUN must be > 0")


def connect_db(config: Config) -> sqlite3.Connection:
    config.db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(config.db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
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


def http_json(
    config: Config,
    path: str,
    *,
    method: str = "POST",
    payload: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    request = urllib.request.Request(
        f"{config.agent_base_url}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(request, timeout=config.timeout_sec) as response:
        response_payload = json.loads(response.read().decode("utf-8") or "{}")
    if not isinstance(response_payload, dict):
        raise RuntimeError(f"{path} returned non-object JSON")
    return response_payload


def log_system_event(
    connection: sqlite3.Connection,
    *,
    level: str,
    plant_id: str,
    event_type: str,
    message: str,
    detail: dict[str, Any] | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO system_events (
            event_id, timestamp, level, source, device_id, plant_id, event_type, message, detail_json
        ) VALUES (?, ?, ?, 'pi', NULL, ?, ?, ?, ?)
        """,
        (
            os.urandom(16).hex(),
            utc_now(),
            level,
            plant_id,
            event_type,
            message,
            json.dumps(detail, ensure_ascii=False) if detail is not None else None,
        ),
    )


def expire_old_action_decisions(connection: sqlite3.Connection, plant_id: str) -> int:
    now = utc_now()
    cursor = connection.execute(
        """
        UPDATE ai_decisions
        SET status = 'expired',
            updated_at = ?
        WHERE plant_id = ?
          AND decision_type = 'water'
          AND status IN ('proposed', 'approved')
          AND expires_at IS NOT NULL
          AND expires_at < ?
        """,
        (now, plant_id, now),
    )
    return cursor.rowcount


def approved_water_decisions(connection: sqlite3.Connection, plant_id: str, limit: int) -> list[sqlite3.Row]:
    now = utc_now()
    return connection.execute(
        """
        SELECT decision_id, plant_id, recommended_duration_sec, expires_at, created_at
        FROM ai_decisions ad
        WHERE ad.plant_id = ?
          AND ad.decision_type = 'water'
          AND ad.status = 'approved'
          AND (ad.expires_at IS NULL OR ad.expires_at >= ?)
          AND NOT EXISTS (
              SELECT 1
              FROM watering_events we
              WHERE we.decision_id = ad.decision_id
                AND we.result = 'success'
          )
        ORDER BY ad.created_at ASC
        LIMIT ?
        """,
        (plant_id, now, limit),
    ).fetchall()


def has_pending_water_decision(connection: sqlite3.Connection, plant_id: str) -> bool:
    now = utc_now()
    row = connection.execute(
        """
        SELECT 1
        FROM ai_decisions ad
        WHERE ad.plant_id = ?
          AND ad.decision_type = 'water'
          AND ad.status IN ('proposed', 'approved', 'executing')
          AND (ad.expires_at IS NULL OR ad.expires_at >= ?)
          AND NOT EXISTS (
              SELECT 1
              FROM watering_events we
              WHERE we.decision_id = ad.decision_id
                AND we.result = 'success'
          )
        LIMIT 1
        """,
        (plant_id, now),
    ).fetchone()
    return row is not None


def execute_approved_decisions(config: Config) -> list[dict[str, Any]]:
    connection = connect_db(config)
    try:
        expired = expire_old_action_decisions(connection, config.plant_id)
        rows = approved_water_decisions(connection, config.plant_id, config.max_execute_per_run)
        connection.commit()
    finally:
        connection.close()

    results: list[dict[str, Any]] = []
    if expired:
        results.append({"type": "expired", "count": expired})

    for row in rows:
        decision_id = row["decision_id"]
        try:
            response = http_json(
                config,
                "/api/agent/watering/execute",
                payload={
                    "decisionId": decision_id,
                    "plantId": config.plant_id,
                    "requestedBy": "ai",
                    "dryRun": config.execute_dry_run,
                },
                idempotency_key=f"execute-{decision_id}",
            )
            results.append({"type": "execute", "decisionId": decision_id, "response": response})
        except Exception as error:
            results.append({"type": "execute_error", "decisionId": decision_id, "error": str(error)})
    return results


def request_confirmation_if_needed(config: Config, decision: dict[str, Any]) -> dict[str, Any] | None:
    if decision.get("decisionType") != "water":
        return None
    decision_id = str(decision.get("decisionId") or "")
    if not decision_id:
        raise RuntimeError("watering decision response did not include decisionId")
    return http_json(
        config,
        "/api/agent/confirmations",
        payload={
            "decisionId": decision_id,
            "plantId": config.plant_id,
            "channel": "line",
            "messageType": "confirm_watering",
            "dryRun": config.confirm_dry_run,
        },
        idempotency_key=f"confirm-{decision_id}",
    )


def decide_and_confirm(config: Config) -> dict[str, Any]:
    connection = connect_db(config)
    try:
        if has_pending_water_decision(connection, config.plant_id):
            return {"skipped": True, "reason": "pending_water_decision_exists"}
    finally:
        connection.close()

    decision = http_json(
        config,
        "/api/agent/decisions/watering",
        payload={
            "plantId": config.plant_id,
            "requestedBy": "ai",
        },
    )
    confirmation = request_confirmation_if_needed(config, decision)
    return {"skipped": False, "decision": decision, "confirmation": confirmation}


def parse_args(config: Config) -> Config:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plant-id", default=config.plant_id)
    parser.add_argument("--agent-base-url", default=config.agent_base_url)
    parser.add_argument("--timeout-sec", type=int, default=config.timeout_sec)
    parser.add_argument("--confirm-dry-run", action="store_true", default=config.confirm_dry_run)
    parser.add_argument("--execute-dry-run", action="store_true", default=config.execute_dry_run)
    parser.add_argument("--skip-decide", action="store_true")
    parser.add_argument("--skip-execute", action="store_true")
    parser.add_argument("--max-execute-per-run", type=int, default=config.max_execute_per_run)
    args = parser.parse_args()

    config.plant_id = args.plant_id.strip()
    config.agent_base_url = args.agent_base_url.rstrip("/")
    config.timeout_sec = args.timeout_sec
    config.confirm_dry_run = args.confirm_dry_run
    config.execute_dry_run = args.execute_dry_run
    config.max_execute_per_run = args.max_execute_per_run
    config.skip_decide = args.skip_decide  # type: ignore[attr-defined]
    config.skip_execute = args.skip_execute  # type: ignore[attr-defined]
    return config


def main() -> int:
    try:
        config = parse_args(Config.from_env())
        config.validate()
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1

    summary: dict[str, Any] = {
        "ok": True,
        "plantId": config.plant_id,
        "capturedAt": utc_now(),
        "executeDryRun": config.execute_dry_run,
        "confirmDryRun": config.confirm_dry_run,
        "executions": [],
        "decisionCycle": None,
    }

    exit_code = 0
    try:
        if not getattr(config, "skip_execute", False):
            summary["executions"] = execute_approved_decisions(config)
        if not getattr(config, "skip_decide", False):
            summary["decisionCycle"] = decide_and_confirm(config)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        summary.update({"ok": False, "error": "http_error", "status": error.code, "detail": detail})
        exit_code = 1
    except Exception as error:
        summary.update({"ok": False, "error": str(error)})
        exit_code = 1

    try:
        connection = connect_db(config)
        log_system_event(
            connection,
            level="info" if summary["ok"] else "error",
            plant_id=config.plant_id,
            event_type="watering_agent_cycle_completed",
            message="Watering agent cycle completed" if summary["ok"] else "Watering agent cycle failed",
            detail=summary,
        )
        connection.commit()
        connection.close()
    except Exception:
        pass

    print(json.dumps(summary, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
