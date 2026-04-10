#!/usr/bin/env python3
"""Sync Project Nae SQLite records to Airtable.

High-frequency raw data stays in SQLite. This script sends human-facing AI
decisions and grow/watering history to Airtable.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


AIRTABLE_API_BASE = "https://api.airtable.com/v0"
PROJECT_NAE_AIRTABLE_BASE_ID = "app1OqPwoI2wMh6eb"
DEFAULT_DECISION_TABLE = "AI Decisions"
DEFAULT_LOG_TABLE = "Nae Logs"
DEFAULT_DAILY_SUMMARY_TABLE = "Daily Summaries"


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def pretty_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def load_json_field(value: str | None) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def first_url_from_state(state: Any) -> str | None:
    if not isinstance(state, dict):
        return None
    images = state.get("images")
    if not isinstance(images, dict):
        return None
    for key in ("latest", "latestTop", "latestSide"):
        image = images.get(key)
        if isinstance(image, dict):
            url = image.get("r2Url") or image.get("url")
            if isinstance(url, str) and url.startswith(("http://", "https://")):
                return url
    return None


def prune_none(fields: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in fields.items() if value is not None}


def airtable_formula_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


@dataclass
class Config:
    base_dir: Path
    db_path: Path
    token: str
    base_id: str
    api_base: str
    batch_size: int
    timeout_sec: int
    dry_run: bool
    language: str
    phase: str
    decision_table: str
    log_table: str
    daily_summary_table: str
    refresh_daily: bool
    target_date: str

    @classmethod
    def from_env(cls) -> "Config":
        base_dir = Path(os.getenv("PROJECT_NAE_HOME", str(Path.home() / "project-nae"))).expanduser()
        db_path = Path(
            os.getenv("PROJECT_NAE_DB_PATH", str(base_dir / "db" / "project-nae.sqlite"))
        ).expanduser()
        allow_generic_base_id = env_bool("PROJECT_NAE_ALLOW_GENERIC_AIRTABLE_BASE_ID", False)
        base_id = os.getenv("PROJECT_NAE_AIRTABLE_BASE_ID", "").strip()
        if not base_id and allow_generic_base_id:
            base_id = os.getenv("AIRTABLE_BASE_ID", "").strip()
        if not base_id:
            base_id = PROJECT_NAE_AIRTABLE_BASE_ID
        target_date = (
            datetime.now(timezone.utc) - timedelta(days=int(os.getenv("PROJECT_NAE_DAILY_SUMMARY_OFFSET_DAYS", "1")))
        ).date().isoformat()
        return cls(
            base_dir=base_dir,
            db_path=db_path,
            token=(os.getenv("AIRTABLE_TOKEN") or os.getenv("AIRTABLE_API_KEY") or "").strip(),
            base_id=base_id,
            api_base=os.getenv("AIRTABLE_API_BASE", AIRTABLE_API_BASE).rstrip("/"),
            batch_size=int(os.getenv("PROJECT_NAE_AIRTABLE_SYNC_BATCH_SIZE", "25")),
            timeout_sec=int(os.getenv("PROJECT_NAE_AIRTABLE_TIMEOUT_SEC", "30")),
            dry_run=env_bool("PROJECT_NAE_AIRTABLE_DRY_RUN", False),
            language=os.getenv("PROJECT_NAE_AIRTABLE_LANGUAGE", "JP").strip() or "JP",
            phase=os.getenv("PROJECT_NAE_AIRTABLE_PHASE", "Phase1").strip() or "Phase1",
            decision_table=os.getenv("PROJECT_NAE_AIRTABLE_DECISION_TABLE", DEFAULT_DECISION_TABLE).strip()
            or DEFAULT_DECISION_TABLE,
            log_table=os.getenv("PROJECT_NAE_AIRTABLE_LOG_TABLE", DEFAULT_LOG_TABLE).strip() or DEFAULT_LOG_TABLE,
            daily_summary_table=os.getenv(
                "PROJECT_NAE_AIRTABLE_DAILY_SUMMARY_TABLE",
                DEFAULT_DAILY_SUMMARY_TABLE,
            ).strip()
            or DEFAULT_DAILY_SUMMARY_TABLE,
            refresh_daily=env_bool("PROJECT_NAE_AIRTABLE_REFRESH_DAILY", False),
            target_date=os.getenv("PROJECT_NAE_DAILY_SUMMARY_DATE", target_date).strip() or target_date,
        )

    def validate(self) -> None:
        if self.batch_size <= 0:
            raise RuntimeError("PROJECT_NAE_AIRTABLE_SYNC_BATCH_SIZE must be > 0")
        if self.timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_AIRTABLE_TIMEOUT_SEC must be > 0")
        if self.language not in {"JP", "EN"}:
            raise RuntimeError("PROJECT_NAE_AIRTABLE_LANGUAGE must be JP or EN")
        if self.phase not in {"Phase1", "Phase2", "Phase3", "Phase4"}:
            raise RuntimeError("PROJECT_NAE_AIRTABLE_PHASE must be Phase1..Phase4")
        if not self.dry_run:
            if not self.token:
                raise RuntimeError("AIRTABLE_TOKEN or AIRTABLE_API_KEY is required")
            if not self.base_id:
                raise RuntimeError("PROJECT_NAE_AIRTABLE_BASE_ID or AIRTABLE_BASE_ID is required")


def connect_db(config: Config) -> sqlite3.Connection:
    config.db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(config.db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS airtable_sync_state (
            source_table TEXT NOT NULL,
            source_id TEXT NOT NULL,
            airtable_table TEXT NOT NULL,
            airtable_record_id TEXT NOT NULL,
            source_updated_at TEXT,
            synced_at TEXT NOT NULL,
            last_payload_json TEXT,
            PRIMARY KEY (source_table, source_id, airtable_table)
        );

        CREATE INDEX IF NOT EXISTS idx_airtable_sync_state_table_time
        ON airtable_sync_state(airtable_table, synced_at);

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
        );

        CREATE TABLE IF NOT EXISTS daily_aggregates (
            aggregate_id TEXT PRIMARY KEY,
            plant_id TEXT NOT NULL,
            date TEXT NOT NULL,
            avg_soil_moisture REAL,
            min_soil_moisture REAL,
            max_soil_moisture REAL,
            avg_temperature REAL,
            min_temperature REAL,
            max_temperature REAL,
            avg_humidity REAL,
            avg_light REAL,
            total_watering_count INTEGER DEFAULT 0 CHECK (total_watering_count >= 0),
            total_watering_sec INTEGER DEFAULT 0 CHECK (total_watering_sec >= 0),
            image_count INTEGER DEFAULT 0 CHECK (image_count >= 0),
            sensor_reading_count INTEGER DEFAULT 0 CHECK (sensor_reading_count >= 0),
            synced_to_airtable INTEGER NOT NULL DEFAULT 0 CHECK (synced_to_airtable IN (0, 1)),
            synced_at TEXT
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_aggregate_plant_date
        ON daily_aggregates(plant_id, date);

        CREATE INDEX IF NOT EXISTS idx_aggregate_unsync
        ON daily_aggregates(synced_to_airtable);
        """
    )
    connection.commit()
    return connection


def airtable_request(
    config: Config,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data = None
    headers = {
        "Authorization": f"Bearer {config.token}",
        "Accept": "application/json",
    }
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(
        f"{config.api_base}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(request, timeout=config.timeout_sec) as response:
        body = response.read().decode("utf-8")
    parsed = json.loads(body or "{}")
    if not isinstance(parsed, dict):
        raise RuntimeError("Airtable response must be a JSON object")
    return parsed


def table_path(base_id: str, table_name: str) -> str:
    return f"/{base_id}/{urllib.parse.quote(table_name, safe='')}"


def existing_record_id(
    connection: sqlite3.Connection,
    *,
    source_table: str,
    source_id: str,
    airtable_table: str,
) -> str | None:
    row = connection.execute(
        """
        SELECT airtable_record_id
        FROM airtable_sync_state
        WHERE source_table = ?
          AND source_id = ?
          AND airtable_table = ?
        """,
        (source_table, source_id, airtable_table),
    ).fetchone()
    return None if row is None else row["airtable_record_id"]


def find_airtable_record_by_key(
    config: Config,
    *,
    table_name: str,
    key_field: str,
    key_value: str,
) -> str | None:
    formula = f"{{{key_field}}} = '{airtable_formula_escape(key_value)}'"
    query = urllib.parse.urlencode({"filterByFormula": formula, "maxRecords": "1"})
    response = airtable_request(config, "GET", f"{table_path(config.base_id, table_name)}?{query}")
    records = response.get("records")
    if not isinstance(records, list) or not records:
        return None
    record = records[0]
    if not isinstance(record, dict):
        return None
    record_id = record.get("id")
    return record_id if isinstance(record_id, str) else None


def upsert_airtable_record(
    config: Config,
    connection: sqlite3.Connection,
    *,
    source_table: str,
    source_id: str,
    source_updated_at: str | None,
    airtable_table: str,
    key_field: str,
    key_value: str,
    fields: dict[str, Any],
) -> dict[str, Any]:
    payload_fields = prune_none(fields)
    payload = {"fields": payload_fields, "typecast": True}
    record_id = existing_record_id(
        connection,
        source_table=source_table,
        source_id=source_id,
        airtable_table=airtable_table,
    )
    action = "update" if record_id else "create"

    if config.dry_run:
        return {
            "sourceTable": source_table,
            "sourceId": source_id,
            "airtableTable": airtable_table,
            "action": f"dry_run_{action}",
            "airtableRecordId": record_id,
            "fields": payload_fields,
        }

    if record_id is None:
        record_id = find_airtable_record_by_key(
            config,
            table_name=airtable_table,
            key_field=key_field,
            key_value=key_value,
        )

    if record_id:
        response = airtable_request(
            config,
            "PATCH",
            f"{table_path(config.base_id, airtable_table)}/{record_id}",
            payload,
        )
        action = "update"
    else:
        response = airtable_request(
            config,
            "POST",
            table_path(config.base_id, airtable_table),
            payload,
        )
        action = "create"

    response_record_id = response.get("id")
    if not isinstance(response_record_id, str):
        raise RuntimeError(f"Airtable {airtable_table} response did not include record id")

    now = utc_now()
    connection.execute(
        """
        INSERT INTO airtable_sync_state (
            source_table,
            source_id,
            airtable_table,
            airtable_record_id,
            source_updated_at,
            synced_at,
            last_payload_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_table, source_id, airtable_table)
        DO UPDATE SET
            airtable_record_id = excluded.airtable_record_id,
            source_updated_at = excluded.source_updated_at,
            synced_at = excluded.synced_at,
            last_payload_json = excluded.last_payload_json
        """,
        (
            source_table,
            source_id,
            airtable_table,
            response_record_id,
            source_updated_at,
            now,
            compact_json(payload_fields),
        ),
    )
    return {
        "sourceTable": source_table,
        "sourceId": source_id,
        "airtableTable": airtable_table,
        "action": action,
        "airtableRecordId": response_record_id,
    }


def source_changed_clause(alias: str) -> str:
    return f"(s.source_id IS NULL OR COALESCE({alias}.updated_at, {alias}.created_at, '') > COALESCE(s.source_updated_at, ''))"


def pending_ai_decisions(connection: sqlite3.Connection, config: Config) -> list[sqlite3.Row]:
    return connection.execute(
        f"""
        SELECT ad.*
        FROM ai_decisions ad
        LEFT JOIN airtable_sync_state s
          ON s.source_table = 'ai_decisions'
         AND s.source_id = ad.decision_id
         AND s.airtable_table = ?
        WHERE {source_changed_clause('ad')}
        ORDER BY ad.created_at ASC
        LIMIT ?
        """,
        (config.decision_table, config.batch_size),
    ).fetchall()


def pending_grow_logs(connection: sqlite3.Connection, config: Config) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT gl.*
        FROM grow_logs gl
        LEFT JOIN airtable_sync_state s
          ON s.source_table = 'grow_logs'
         AND s.source_id = gl.grow_log_id
         AND s.airtable_table = ?
        WHERE s.source_id IS NULL
          AND NOT (gl.log_kind = 'watering' AND gl.watering_event_id IS NOT NULL)
        ORDER BY gl.timestamp ASC
        LIMIT ?
        """,
        (config.log_table, config.batch_size),
    ).fetchall()


def pending_watering_events(connection: sqlite3.Connection, config: Config) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT we.*
        FROM watering_events we
        LEFT JOIN airtable_sync_state s
          ON s.source_table = 'watering_events'
         AND s.source_id = we.event_id
         AND s.airtable_table = ?
        WHERE s.source_id IS NULL
        ORDER BY we.timestamp ASC
        LIMIT ?
        """,
        (config.log_table, config.batch_size),
    ).fetchall()


def refresh_daily_aggregate(connection: sqlite3.Connection, target_date: str) -> int:
    cursor = connection.execute(
        """
        INSERT INTO daily_aggregates (
            aggregate_id,
            plant_id,
            date,
            avg_soil_moisture,
            min_soil_moisture,
            max_soil_moisture,
            avg_temperature,
            min_temperature,
            max_temperature,
            avg_humidity,
            avg_light,
            total_watering_count,
            total_watering_sec,
            image_count,
            sensor_reading_count,
            synced_to_airtable,
            synced_at
        )
        WITH sensor_rollup AS (
            SELECT
                plant_id,
                DATE(timestamp) AS date,
                AVG(soil_moisture) AS avg_soil_moisture,
                MIN(soil_moisture) AS min_soil_moisture,
                MAX(soil_moisture) AS max_soil_moisture,
                AVG(temperature) AS avg_temperature,
                MIN(temperature) AS min_temperature,
                MAX(temperature) AS max_temperature,
                AVG(humidity) AS avg_humidity,
                AVG(light) AS avg_light,
                COUNT(*) AS sensor_reading_count
            FROM sensor_logs
            WHERE DATE(timestamp) = ?
            GROUP BY plant_id, DATE(timestamp)
        ),
        watering_rollup AS (
            SELECT
                plant_id,
                DATE(timestamp) AS date,
                COUNT(*) AS total_watering_count,
                COALESCE(SUM(duration_sec), 0) AS total_watering_sec
            FROM watering_events
            WHERE DATE(timestamp) = ?
            GROUP BY plant_id, DATE(timestamp)
        ),
        image_rollup AS (
            SELECT
                plant_id,
                DATE(timestamp) AS date,
                COUNT(*) AS image_count
            FROM image_metadata
            WHERE DATE(timestamp) = ?
            GROUP BY plant_id, DATE(timestamp)
        ),
        plant_dates AS (
            SELECT plant_id, date FROM sensor_rollup
            UNION
            SELECT plant_id, date FROM watering_rollup
            UNION
            SELECT plant_id, date FROM image_rollup
        )
        SELECT
            printf('%s-%s', pd.plant_id, pd.date) AS aggregate_id,
            pd.plant_id,
            pd.date,
            sr.avg_soil_moisture,
            sr.min_soil_moisture,
            sr.max_soil_moisture,
            sr.avg_temperature,
            sr.min_temperature,
            sr.max_temperature,
            sr.avg_humidity,
            sr.avg_light,
            COALESCE(wr.total_watering_count, 0),
            COALESCE(wr.total_watering_sec, 0),
            COALESCE(ir.image_count, 0),
            COALESCE(sr.sensor_reading_count, 0),
            0,
            NULL
        FROM plant_dates pd
        LEFT JOIN sensor_rollup sr
            ON sr.plant_id = pd.plant_id AND sr.date = pd.date
        LEFT JOIN watering_rollup wr
            ON wr.plant_id = pd.plant_id AND wr.date = pd.date
        LEFT JOIN image_rollup ir
            ON ir.plant_id = pd.plant_id AND ir.date = pd.date
        ON CONFLICT(plant_id, date) DO UPDATE SET
            avg_soil_moisture = excluded.avg_soil_moisture,
            min_soil_moisture = excluded.min_soil_moisture,
            max_soil_moisture = excluded.max_soil_moisture,
            avg_temperature = excluded.avg_temperature,
            min_temperature = excluded.min_temperature,
            max_temperature = excluded.max_temperature,
            avg_humidity = excluded.avg_humidity,
            avg_light = excluded.avg_light,
            total_watering_count = excluded.total_watering_count,
            total_watering_sec = excluded.total_watering_sec,
            image_count = excluded.image_count,
            sensor_reading_count = excluded.sensor_reading_count,
            synced_to_airtable = 0,
            synced_at = NULL
        """,
        (target_date, target_date, target_date),
    )
    return cursor.rowcount


def pending_daily_aggregates(connection: sqlite3.Connection, config: Config) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT da.*
        FROM daily_aggregates da
        LEFT JOIN airtable_sync_state s
          ON s.source_table = 'daily_aggregates'
         AND s.source_id = da.aggregate_id
         AND s.airtable_table = ?
        WHERE da.synced_to_airtable = 0
           OR s.source_id IS NULL
        ORDER BY da.date ASC, da.plant_id ASC
        LIMIT ?
        """,
        (config.daily_summary_table, config.batch_size),
    ).fetchall()


def decision_value_for_airtable(decision_type: str) -> str:
    if decision_type in {"water", "wait", "alert"}:
        return decision_type
    return "alert"


def ai_decision_fields(row: sqlite3.Row) -> dict[str, Any]:
    snapshot = load_json_field(row["input_snapshot_json"])
    rationale = load_json_field(row["rationale_json"])
    image_url = first_url_from_state(snapshot)
    image_detail = {
        "status": row["status"],
        "originalDecisionType": row["decision_type"],
        "recommendedDurationSec": row["recommended_duration_sec"],
        "recommendedAmountMl": row["recommended_amount_ml"],
        "earliestExecuteAt": row["earliest_execute_at"],
        "expiresAt": row["expires_at"],
        "modelName": row["model_name"],
        "promptVersion": row["prompt_version"],
        "requestedBy": row["requested_by"],
        "correlationId": row["correlation_id"],
        "rationale": rationale,
    }
    reason = row["rationale_text"] or ""
    if row["decision_type"] == "check":
        reason = f"[check mapped to alert] {reason}".strip()
    return {
        "decision_id": row["decision_id"],
        "plant_id": row["plant_id"],
        "timestamp": row["created_at"],
        "decision": decision_value_for_airtable(row["decision_type"]),
        "reason": reason,
        "confidence": row["confidence"],
        "sensor_snapshot": pretty_json(snapshot),
        "image_url": image_url,
        "image_analysis": pretty_json(image_detail),
    }


def nae_log_type_from_grow_log(log_kind: str) -> str:
    if log_kind == "watering":
        return "watering"
    if log_kind == "decision":
        return "learning"
    if log_kind == "report":
        return "evening_log"
    return "reflection"


def grow_log_content(row: sqlite3.Row) -> str:
    lines = [row["summary"]]
    metadata = {
        "logKind": row["log_kind"],
        "actorType": row["actor_type"],
        "actorId": row["actor_id"],
        "decisionId": row["decision_id"],
        "confirmationId": row["confirmation_id"],
        "wateringEventId": row["watering_event_id"],
        "correlationId": row["correlation_id"],
        "detail": load_json_field(row["detail_json"]),
    }
    lines.append("")
    lines.append(pretty_json(metadata))
    return "\n".join(lines)


def grow_log_fields(row: sqlite3.Row, config: Config) -> dict[str, Any]:
    return {
        "post_id": f"grow_{row['grow_log_id']}",
        "timestamp": row["timestamp"],
        "type": nae_log_type_from_grow_log(row["log_kind"]),
        "content": grow_log_content(row),
        "language": config.language,
        "phase": config.phase,
        "related_decision_id": row["decision_id"],
    }


def watering_event_content(row: sqlite3.Row) -> str:
    return "\n".join(
        [
            f"水やり実行: {row['result']} / {row['duration_sec']}秒",
            "",
            pretty_json(
                {
                    "eventId": row["event_id"],
                    "plantId": row["plant_id"],
                    "deviceId": row["device_id"],
                    "trigger": row["trigger"],
                    "decisionId": row["decision_id"],
                    "moistureBefore": row["moisture_before"],
                    "moistureAfter": row["moisture_after"],
                    "measuredAfterAt": row["measured_after_at"],
                }
            ),
        ]
    )


def watering_event_fields(row: sqlite3.Row, config: Config) -> dict[str, Any]:
    return {
        "post_id": f"water_{row['event_id']}",
        "timestamp": row["timestamp"],
        "type": "watering",
        "content": watering_event_content(row),
        "language": config.language,
        "phase": config.phase,
        "related_decision_id": row["decision_id"],
    }


def daily_summary_fields(row: sqlite3.Row) -> dict[str, Any]:
    note = {
        "aggregateId": row["aggregate_id"],
        "minTemperature": row["min_temperature"],
        "maxTemperature": row["max_temperature"],
        "imageCount": row["image_count"],
        "sensorReadingCount": row["sensor_reading_count"],
    }
    return {
        "summary_id": row["aggregate_id"],
        "plant_id": row["plant_id"],
        "date": row["date"],
        "avg_soil_moisture": row["avg_soil_moisture"],
        "min_soil_moisture": row["min_soil_moisture"],
        "max_soil_moisture": row["max_soil_moisture"],
        "avg_temperature": row["avg_temperature"],
        "avg_humidity": row["avg_humidity"],
        "avg_light": row["avg_light"],
        "total_watering_count": row["total_watering_count"],
        "total_watering_sec": row["total_watering_sec"],
        "note": pretty_json(note),
    }


def sync_ai_decisions(connection: sqlite3.Connection, config: Config) -> list[dict[str, Any]]:
    results = []
    for row in pending_ai_decisions(connection, config):
        results.append(
            upsert_airtable_record(
                config,
                connection,
                source_table="ai_decisions",
                source_id=row["decision_id"],
                source_updated_at=row["updated_at"],
                airtable_table=config.decision_table,
                key_field="decision_id",
                key_value=row["decision_id"],
                fields=ai_decision_fields(row),
            )
        )
    return results


def sync_grow_logs(connection: sqlite3.Connection, config: Config) -> list[dict[str, Any]]:
    results = []
    for row in pending_grow_logs(connection, config):
        post_id = f"grow_{row['grow_log_id']}"
        results.append(
            upsert_airtable_record(
                config,
                connection,
                source_table="grow_logs",
                source_id=row["grow_log_id"],
                source_updated_at=row["created_at"],
                airtable_table=config.log_table,
                key_field="post_id",
                key_value=post_id,
                fields=grow_log_fields(row, config),
            )
        )
    return results


def sync_watering_events(connection: sqlite3.Connection, config: Config) -> list[dict[str, Any]]:
    results = []
    for row in pending_watering_events(connection, config):
        post_id = f"water_{row['event_id']}"
        results.append(
            upsert_airtable_record(
                config,
                connection,
                source_table="watering_events",
                source_id=row["event_id"],
                source_updated_at=row["timestamp"],
                airtable_table=config.log_table,
                key_field="post_id",
                key_value=post_id,
                fields=watering_event_fields(row, config),
            )
        )
    return results


def sync_daily_aggregates(connection: sqlite3.Connection, config: Config) -> list[dict[str, Any]]:
    results = []
    for row in pending_daily_aggregates(connection, config):
        result = upsert_airtable_record(
            config,
            connection,
            source_table="daily_aggregates",
            source_id=row["aggregate_id"],
            source_updated_at=row["date"],
            airtable_table=config.daily_summary_table,
            key_field="summary_id",
            key_value=row["aggregate_id"],
            fields=daily_summary_fields(row),
        )
        results.append(result)
        if not config.dry_run:
            connection.execute(
                """
                UPDATE daily_aggregates
                SET synced_to_airtable = 1,
                    synced_at = ?
                WHERE aggregate_id = ?
                """,
                (utc_now(), row["aggregate_id"]),
            )
    return results


def log_system_event(connection: sqlite3.Connection, *, ok: bool, summary: dict[str, Any]) -> None:
    connection.execute(
        """
        INSERT INTO system_events (
            event_id, timestamp, level, source, device_id, plant_id, event_type, message, detail_json
        ) VALUES (?, ?, ?, 'pi', NULL, NULL, 'airtable_sync_completed', ?, ?)
        """,
        (
            os.urandom(16).hex(),
            utc_now(),
            "info" if ok else "error",
            "Airtable sync completed" if ok else "Airtable sync failed",
            compact_json(summary),
        ),
    )


def parse_args(config: Config) -> tuple[Config, set[str]]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=str(config.db_path))
    parser.add_argument("--base-id", default=config.base_id)
    parser.add_argument("--batch-size", type=int, default=config.batch_size)
    parser.add_argument("--timeout-sec", type=int, default=config.timeout_sec)
    parser.add_argument("--dry-run", action="store_true", default=config.dry_run)
    parser.add_argument("--refresh-daily", action="store_true", default=config.refresh_daily)
    parser.add_argument("--date", default=config.target_date, help="Target date for --refresh-daily in YYYY-MM-DD")
    parser.add_argument(
        "--only",
        choices=["ai_decisions", "grow_logs", "watering_events", "daily_aggregates"],
        action="append",
        help="Sync only selected source table. Can be repeated.",
    )
    args = parser.parse_args()

    config.db_path = Path(args.db_path).expanduser()
    config.base_id = args.base_id.strip()
    config.batch_size = args.batch_size
    config.timeout_sec = args.timeout_sec
    config.dry_run = args.dry_run
    config.refresh_daily = args.refresh_daily
    config.target_date = args.date.strip()
    only = set(args.only or ["ai_decisions", "grow_logs", "watering_events", "daily_aggregates"])
    return config, only


def main() -> int:
    config, only = parse_args(Config.from_env())
    try:
        config.validate()
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1

    summary: dict[str, Any] = {
        "ok": True,
        "dryRun": config.dry_run,
        "syncedAt": utc_now(),
        "results": {
            "ai_decisions": [],
            "grow_logs": [],
            "watering_events": [],
            "daily_aggregates": [],
        },
        "refreshDaily": None,
    }
    exit_code = 0
    connection = connect_db(config)
    try:
        if config.refresh_daily:
            refreshed_count = refresh_daily_aggregate(connection, config.target_date)
            summary["refreshDaily"] = {
                "date": config.target_date,
                "rowCount": refreshed_count,
            }
        if "ai_decisions" in only:
            summary["results"]["ai_decisions"] = sync_ai_decisions(connection, config)
        if "grow_logs" in only:
            summary["results"]["grow_logs"] = sync_grow_logs(connection, config)
        if "watering_events" in only:
            summary["results"]["watering_events"] = sync_watering_events(connection, config)
        if "daily_aggregates" in only:
            summary["results"]["daily_aggregates"] = sync_daily_aggregates(connection, config)
        if not config.dry_run:
            connection.commit()
        else:
            connection.rollback()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        summary.update({"ok": False, "error": "airtable_http_error", "status": error.code, "detail": detail})
        connection.rollback()
        exit_code = 1
    except Exception as error:
        summary.update({"ok": False, "error": str(error)})
        connection.rollback()
        exit_code = 1
    finally:
        try:
            log_system_event(connection, ok=bool(summary["ok"]), summary=summary)
            connection.commit()
        except Exception:
            pass
        connection.close()

    print(json.dumps(summary, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
