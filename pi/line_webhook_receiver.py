#!/usr/bin/env python3
"""Minimal Project Nae LINE webhook receiver for Raspberry Pi.

This service accepts Cloudflare-forwarded LINE webhook payloads, verifies the
shared bearer token and optional HMAC signature, and stores the raw events in
the local SQLite database for OpenClaw or later processing.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class Config:
    def __init__(self) -> None:
        base_dir = Path(os.getenv("PROJECT_NAE_HOME", str(Path.home() / "project-nae"))).expanduser()
        self.base_dir = base_dir
        self.host = os.getenv("PROJECT_NAE_LINE_WEBHOOK_HOST", "127.0.0.1")
        self.port = int(os.getenv("PROJECT_NAE_LINE_WEBHOOK_PORT", "8788"))
        self.db_path = Path(
            os.getenv("PROJECT_NAE_DB_PATH", str(base_dir / "db" / "project-nae.sqlite"))
        ).expanduser()
        self.plant_id = os.getenv("PROJECT_NAE_PLANT_ID", "default").strip() or "default"
        self.media_root = Path(
            os.getenv("PROJECT_NAE_MEDIA_ROOT", str(base_dir / "media"))
        ).expanduser()
        self.forward_token = os.getenv("PI_FORWARD_TOKEN", "")
        self.signing_secret = os.getenv("PI_SIGNING_SECRET", "")
        self.line_access_token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
        self.line_push_url = os.getenv(
            "PROJECT_NAE_LINE_PUSH_URL",
            "https://api.line.me/v2/bot/message/push",
        ).strip()
        self.line_recipient_id = os.getenv("PROJECT_NAE_LINE_RECIPIENT_ID", "").strip()
        self.moisture_threshold = float(os.getenv("PROJECT_NAE_MOISTURE_THRESHOLD", "30"))
        self.watering_duration_sec = int(os.getenv("PROJECT_NAE_WATERING_DURATION_SEC", "10"))
        self.min_watering_interval_min = int(os.getenv("PROJECT_NAE_MIN_WATERING_INTERVAL_MIN", "360"))
        self.decision_expires_min = int(os.getenv("PROJECT_NAE_DECISION_EXPIRES_MIN", "60"))
        self.max_watering_sec = int(os.getenv("PROJECT_NAE_MAX_WATERING_SEC", "30"))
        self.max_daily_watering = int(os.getenv("PROJECT_NAE_MAX_DAILY_WATERING", "4"))
        self.switchbot_token = os.getenv("SWITCHBOT_TOKEN", "").strip()
        self.switchbot_secret = os.getenv("SWITCHBOT_SECRET", "").strip()
        self.switchbot_api_base = os.getenv("SWITCHBOT_API_BASE", "https://api.switch-bot.com/v1.1").rstrip("/")
        self.switchbot_timeout_sec = int(os.getenv("PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC", "15"))
        self.switchbot_plug_device_id = os.getenv("PROJECT_NAE_SWITCHBOT_PLUG_DEVICE_ID", "").strip()
        self.view_token = os.getenv("PROJECT_NAE_VIEW_TOKEN", "").strip()
        self.view_capture_timeout_sec = int(os.getenv("PROJECT_NAE_VIEW_CAPTURE_TIMEOUT_SEC", "60"))

    def validate(self) -> None:
        if not self.forward_token:
            raise RuntimeError("PI_FORWARD_TOKEN is required")
        if self.moisture_threshold < 0:
            raise RuntimeError("PROJECT_NAE_MOISTURE_THRESHOLD must be >= 0")
        if self.watering_duration_sec < 0:
            raise RuntimeError("PROJECT_NAE_WATERING_DURATION_SEC must be >= 0")
        if self.min_watering_interval_min < 0:
            raise RuntimeError("PROJECT_NAE_MIN_WATERING_INTERVAL_MIN must be >= 0")
        if self.decision_expires_min <= 0:
            raise RuntimeError("PROJECT_NAE_DECISION_EXPIRES_MIN must be > 0")
        if self.max_watering_sec <= 0:
            raise RuntimeError("PROJECT_NAE_MAX_WATERING_SEC must be > 0")
        if self.max_daily_watering <= 0:
            raise RuntimeError("PROJECT_NAE_MAX_DAILY_WATERING must be > 0")
        if self.switchbot_timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC must be > 0")
        if self.view_capture_timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_VIEW_CAPTURE_TIMEOUT_SEC must be > 0")


CONFIG = Config()
CLASSIFIER_VERSION = "line-router-v1"
PLANT_TEXT_ALIASES = {
    "basil-001": ("バジル", "ばじる", "basil"),
    "strawberry-001": ("イチゴ", "いちご", "苺", "strawberry"),
}
SENSOR_STALE_AFTER_SEC = 90 * 60
IMAGE_STALE_AFTER_SEC = 4 * 60 * 60
DECISION_TYPES = {"water", "wait", "check", "alert"}


def guess_content_type(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def connect_db() -> sqlite3.Connection:
    CONFIG.db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(CONFIG.db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS line_webhook_events (
            event_id TEXT PRIMARY KEY,
            delivery_id TEXT NOT NULL UNIQUE,
            line_event_id TEXT,
            destination TEXT,
            event_type TEXT,
            source_type TEXT,
            received_at TEXT NOT NULL,
            body_json TEXT NOT NULL,
            headers_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'processed', 'failed', 'ignored')),
            processed_at TEXT,
            processed_by TEXT,
            process_note TEXT
        )
        """
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_line_webhook_line_event_id
        ON line_webhook_events(line_event_id)
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_line_webhook_status_time
        ON line_webhook_events(status, received_at)
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_command_queue (
            command_id TEXT PRIMARY KEY,
            source_event_id TEXT NOT NULL UNIQUE,
            source_channel TEXT NOT NULL
                CHECK (source_channel IN ('line')),
            source_user_id TEXT,
            source_group_id TEXT,
            source_room_id TEXT,
            plant_id TEXT NOT NULL DEFAULT 'default',
            command_type TEXT NOT NULL
                CHECK (
                    command_type IN (
                        'status_query',
                        'decision_rationale_query',
                        'task_query',
                        'completion_report',
                        'memo',
                        'action_request',
                        'confirmation_response',
                        'unknown'
                    )
                ),
            command_text TEXT NOT NULL,
            normalized_text TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 50 CHECK (priority BETWEEN 0 AND 100),
            requires_confirmation INTEGER NOT NULL DEFAULT 0 CHECK (requires_confirmation IN (0, 1)),
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'acked', 'completed', 'ignored', 'failed')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            acked_at TEXT,
            completed_at TEXT,
            processed_by TEXT,
            process_note TEXT,
            FOREIGN KEY(source_event_id) REFERENCES line_webhook_events(event_id)
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_agent_command_queue_status_time
        ON agent_command_queue(status, created_at)
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_agent_command_queue_type_time
        ON agent_command_queue(command_type, created_at)
        """
    )
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS watering_events (
            event_id TEXT PRIMARY KEY,
            plant_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            duration_sec INTEGER NOT NULL CHECK (duration_sec >= 0),
            trigger TEXT NOT NULL CHECK (trigger IN ('AI', 'manual')),
            decision_id TEXT,
            result TEXT NOT NULL CHECK (result IN ('success', 'fail', 'timeout')),
            moisture_before REAL,
            moisture_after REAL,
            measured_after_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_watering_plant_time
        ON watering_events(plant_id, timestamp);

        CREATE INDEX IF NOT EXISTS idx_watering_date
        ON watering_events(timestamp);
        """
    )
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS ai_decisions (
            decision_id TEXT PRIMARY KEY,
            plant_id TEXT NOT NULL,
            decision_type TEXT NOT NULL
                CHECK (decision_type IN ('water', 'wait', 'check', 'alert')),
            status TEXT NOT NULL DEFAULT 'proposed'
                CHECK (status IN ('proposed', 'approved', 'rejected', 'expired', 'executing', 'executed', 'skipped', 'failed')),
            confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
            rationale_text TEXT,
            rationale_json TEXT,
            input_snapshot_json TEXT NOT NULL,
            recommended_duration_sec INTEGER CHECK (recommended_duration_sec IS NULL OR recommended_duration_sec >= 0),
            recommended_amount_ml REAL CHECK (recommended_amount_ml IS NULL OR recommended_amount_ml >= 0),
            earliest_execute_at TEXT,
            expires_at TEXT,
            model_name TEXT,
            prompt_version TEXT,
            requested_by TEXT NOT NULL DEFAULT 'ai'
                CHECK (requested_by IN ('ai', 'human', 'system')),
            correlation_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_ai_decisions_plant_time
        ON ai_decisions(plant_id, created_at);

        CREATE INDEX IF NOT EXISTS idx_ai_decisions_status_time
        ON ai_decisions(status, created_at);

        CREATE TABLE IF NOT EXISTS human_confirmations (
            confirmation_id TEXT PRIMARY KEY,
            decision_id TEXT NOT NULL,
            plant_id TEXT NOT NULL,
            channel TEXT NOT NULL
                CHECK (channel IN ('line')),
            recipient_id TEXT NOT NULL,
            message_type TEXT NOT NULL
                CHECK (message_type IN ('confirm_watering', 'daily_report', 'alert')),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected', 'timeout', 'cancelled')),
            request_payload_json TEXT NOT NULL,
            response_payload_json TEXT,
            idempotency_key TEXT NOT NULL UNIQUE,
            sent_at TEXT NOT NULL,
            responded_at TEXT,
            expires_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(decision_id) REFERENCES ai_decisions(decision_id)
        );

        CREATE INDEX IF NOT EXISTS idx_human_confirmations_decision
        ON human_confirmations(decision_id);

        CREATE INDEX IF NOT EXISTS idx_human_confirmations_status_time
        ON human_confirmations(status, sent_at);

        CREATE TABLE IF NOT EXISTS grow_logs (
            grow_log_id TEXT PRIMARY KEY,
            plant_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            log_kind TEXT NOT NULL
                CHECK (log_kind IN ('observation', 'decision', 'confirmation', 'watering', 'report', 'system')),
            actor_type TEXT NOT NULL
                CHECK (actor_type IN ('ai', 'human', 'system')),
            actor_id TEXT,
            decision_id TEXT,
            confirmation_id TEXT,
            watering_event_id TEXT,
            summary TEXT NOT NULL,
            detail_json TEXT,
            correlation_id TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(decision_id) REFERENCES ai_decisions(decision_id),
            FOREIGN KEY(confirmation_id) REFERENCES human_confirmations(confirmation_id)
        );

        CREATE INDEX IF NOT EXISTS idx_grow_logs_plant_time
        ON grow_logs(plant_id, timestamp DESC);

        CREATE INDEX IF NOT EXISTS idx_grow_logs_kind_time
        ON grow_logs(log_kind, timestamp DESC);
        """
    )
    connection.commit()
    return connection


def constant_time_equal(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def compute_signature(secret: str, received_at: str, body: bytes) -> str:
    digest = hmac.new(
        secret.encode("utf-8"),
        received_at.encode("utf-8") + b"." + body,
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def normalize_command_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def is_confirmation_response(text: str) -> tuple[bool, str | None]:
    positive = {"はい", "ok", "okay", "了解", "お願いします", "お願い", "実行", "やって", "yes"}
    negative = {"いいえ", "no", "やめて", "見送る", "不要", "キャンセル", "stop"}
    if text.lower() in positive or text in positive:
        return True, "approve"
    if text.lower() in negative or text in negative:
        return True, "reject"
    return False, None


def resolve_plant_id_from_text(text: str, default_plant_id: str) -> tuple[str, list[dict[str, Any]]]:
    normalized = normalize_command_text(text)
    lowered = normalized.lower()
    matches: list[dict[str, Any]] = []
    for plant_id, aliases in PLANT_TEXT_ALIASES.items():
        matched_aliases = [
            alias
            for alias in aliases
            if (alias.lower() in lowered if alias.isascii() else alias in normalized)
        ]
        if matched_aliases:
            matches.append({"plantId": plant_id, "aliases": matched_aliases})

    matched_plant_ids = {item["plantId"] for item in matches}
    if len(matched_plant_ids) == 1:
        return next(iter(matched_plant_ids)), matches
    return default_plant_id, matches


def classify_line_text_message(text: str) -> dict[str, Any]:
    normalized = normalize_command_text(text)
    lowered = normalized.lower()
    reasons: list[str] = []
    response_kind: str | None = None

    def contains_any(*keywords: str) -> bool:
        matched = [keyword for keyword in keywords if keyword and keyword in normalized]
        if matched:
            reasons.extend(f"matched:{keyword}" for keyword in matched)
            return True
        return False

    if normalized.startswith("メモ:") or normalized.startswith("メモ ") or lowered.startswith("memo:"):
        command_type = "memo"
        priority = 45
        requires_confirmation = False
    else:
        is_confirmation, response_kind = is_confirmation_response(normalized)
        if is_confirmation:
            reasons.append(f"confirmation_response:{response_kind}")
            command_type = "confirmation_response"
            priority = 75
            requires_confirmation = False
        elif contains_any("理由", "なぜ", "なんで"):
            command_type = "decision_rationale_query"
            priority = 65
            requires_confirmation = False
        elif contains_any("今日のタスク", "やること", "タスク", "今日なに", "今日何"):
            command_type = "task_query"
            priority = 60
            requires_confirmation = False
        elif contains_any("水やりした", "完了", "やった", "終わった", "対応した"):
            command_type = "completion_report"
            priority = 70
            requires_confirmation = False
        elif contains_any("水やりして", "実行して", "ポンプ動かして", "開始して", "やって"):
            command_type = "action_request"
            priority = 85
            requires_confirmation = True
        elif contains_any(
            "状態",
            "様子",
            "いまどう",
            "今どう",
            "元気",
            "今日の状態",
            "どう？",
            "どう?",
            "温度",
            "気温",
            "湿度",
            "温湿度",
            "センサー",
            "土壌水分",
            "土の水分",
            "水分",
            "室温",
            "発芽",
            "あと何日",
            "積算温度",
            "GDD",
            "gdd",
        ):
            command_type = "status_query"
            priority = 55
            requires_confirmation = False
        else:
            command_type = "unknown"
            priority = 30
            requires_confirmation = False
            reasons.append("no_rule_matched")

    return {
        "classifierVersion": CLASSIFIER_VERSION,
        "commandType": command_type,
        "normalizedText": normalized,
        "priority": priority,
        "requiresConfirmation": requires_confirmation,
        "reasons": reasons,
        "responseKind": response_kind,
    }


def mark_line_event_status(
    cursor: sqlite3.Cursor,
    event_id: str,
    status: str,
    note: str,
    processed_by: str = "line_command_router",
) -> None:
    cursor.execute(
        """
        UPDATE line_webhook_events
        SET status = ?, processed_at = ?, processed_by = ?, process_note = ?
        WHERE event_id = ?
        """,
        (status, utc_now(), processed_by, note, event_id),
    )


def insert_grow_log_with_cursor(
    cursor: sqlite3.Cursor,
    *,
    plant_id: str,
    log_kind: str,
    actor_type: str,
    summary: str,
    actor_id: str | None = None,
    decision_id: str | None = None,
    confirmation_id: str | None = None,
    watering_event_id: str | None = None,
    detail: dict[str, Any] | None = None,
    correlation_id: str | None = None,
) -> str:
    grow_log_id = str(uuid.uuid4())
    now = utc_now()
    cursor.execute(
        """
        INSERT INTO grow_logs (
            grow_log_id,
            plant_id,
            timestamp,
            log_kind,
            actor_type,
            actor_id,
            decision_id,
            confirmation_id,
            watering_event_id,
            summary,
            detail_json,
            correlation_id,
            created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            grow_log_id,
            plant_id,
            now,
            log_kind,
            actor_type,
            actor_id,
            decision_id,
            confirmation_id,
            watering_event_id,
            summary,
            json.dumps(detail, ensure_ascii=False) if detail is not None else None,
            correlation_id,
            now,
        ),
    )
    return grow_log_id


def resolve_pending_confirmation_response(
    cursor: sqlite3.Cursor,
    *,
    source: dict[str, Any],
    text: str,
    response_kind: str | None,
    received_at: str,
) -> dict[str, Any] | None:
    if response_kind not in {"approve", "reject"}:
        return None

    now = utc_now()
    cursor.execute(
        """
        UPDATE human_confirmations
        SET status = 'timeout',
            responded_at = COALESCE(responded_at, ?),
            updated_at = ?
        WHERE status = 'pending'
          AND expires_at IS NOT NULL
          AND expires_at < ?
        """,
        (now, now, now),
    )

    recipient_candidates = [
        source.get("userId"),
        source.get("groupId"),
        source.get("roomId"),
    ]
    recipient_candidates = [str(value) for value in recipient_candidates if value]
    if not recipient_candidates:
        return {
            "matched": False,
            "responseKind": response_kind,
            "reason": "missing_line_recipient_candidate",
        }

    placeholders = ",".join("?" for _ in recipient_candidates)
    row = cursor.execute(
        f"""
        SELECT
            hc.confirmation_id,
            hc.decision_id,
            hc.plant_id,
            hc.recipient_id,
            hc.expires_at,
            ad.correlation_id
        FROM human_confirmations hc
        LEFT JOIN ai_decisions ad
          ON ad.decision_id = hc.decision_id
        WHERE hc.status = 'pending'
          AND hc.recipient_id IN ({placeholders})
          AND (hc.expires_at IS NULL OR hc.expires_at >= ?)
        ORDER BY hc.sent_at DESC
        LIMIT 1
        """,
        (*recipient_candidates, now),
    ).fetchone()

    if row is None:
        return {
            "matched": False,
            "responseKind": response_kind,
            "reason": "no_pending_confirmation",
            "recipientCandidates": recipient_candidates,
        }

    confirmation_status = "approved" if response_kind == "approve" else "rejected"
    decision_status = "approved" if response_kind == "approve" else "rejected"
    response_payload = {
        "source": "line",
        "responseKind": response_kind,
        "rawText": text,
        "receivedAt": received_at,
        "recipientCandidates": recipient_candidates,
    }
    cursor.execute(
        """
        UPDATE human_confirmations
        SET status = ?,
            response_payload_json = ?,
            responded_at = ?,
            updated_at = ?
        WHERE confirmation_id = ?
        """,
        (
            confirmation_status,
            json.dumps(response_payload, ensure_ascii=False),
            now,
            now,
            row["confirmation_id"],
        ),
    )
    cursor.execute(
        """
        UPDATE ai_decisions
        SET status = ?,
            updated_at = ?
        WHERE decision_id = ?
        """,
        (decision_status, now, row["decision_id"]),
    )
    grow_log_id = insert_grow_log_with_cursor(
        cursor,
        plant_id=row["plant_id"],
        log_kind="confirmation",
        actor_type="human",
        actor_id=row["recipient_id"],
        decision_id=row["decision_id"],
        confirmation_id=row["confirmation_id"],
        summary=f"Human {confirmation_status} watering decision via LINE",
        detail=response_payload,
        correlation_id=row["correlation_id"],
    )
    return {
        "matched": True,
        "responseKind": response_kind,
        "confirmationStatus": confirmation_status,
        "decisionStatus": decision_status,
        "confirmationId": row["confirmation_id"],
        "decisionId": row["decision_id"],
        "plantId": row["plant_id"],
        "recipientId": row["recipient_id"],
        "growLogId": grow_log_id,
    }


def route_line_event(
    cursor: sqlite3.Cursor,
    event_id: str,
    destination: str | None,
    event: dict[str, Any],
    received_at: str,
) -> tuple[str, str]:
    if event.get("type") != "message":
        return "ignored", f"unsupported_event_type:{event.get('type')}"

    message = event.get("message") or {}
    if message.get("type") != "text":
        return "ignored", f"unsupported_message_type:{message.get('type')}"

    text = str(message.get("text") or "")
    classification = classify_line_text_message(text)
    source = event.get("source") or {}
    created_at = utc_now()
    confirmation_result = None
    if classification["commandType"] == "confirmation_response":
        confirmation_result = resolve_pending_confirmation_response(
            cursor,
            source=source,
            text=text,
            response_kind=classification["responseKind"],
            received_at=received_at,
        )
    if isinstance(confirmation_result, dict) and confirmation_result.get("plantId"):
        plant_id = confirmation_result["plantId"]
        plant_matches: list[dict[str, Any]] = []
    else:
        plant_id, plant_matches = resolve_plant_id_from_text(text, CONFIG.plant_id)
    payload = {
        "classifierVersion": classification["classifierVersion"],
        "destination": destination,
        "lineEventId": event.get("webhookEventId"),
        "replyToken": event.get("replyToken"),
        "receivedAt": received_at,
        "eventType": event.get("type"),
        "messageType": message.get("type"),
        "sourceType": source.get("type"),
        "sourceUserId": source.get("userId"),
        "sourceGroupId": source.get("groupId"),
        "sourceRoomId": source.get("roomId"),
        "rawText": text,
        "normalizedText": classification["normalizedText"],
        "reasons": classification["reasons"],
        "responseKind": classification["responseKind"],
        "confirmationResult": confirmation_result,
        "plantMatches": plant_matches,
    }
    cursor.execute(
        """
        INSERT INTO agent_command_queue (
            command_id,
            source_event_id,
            source_channel,
            source_user_id,
            source_group_id,
            source_room_id,
            plant_id,
            command_type,
            command_text,
            normalized_text,
            priority,
            requires_confirmation,
            payload_json,
            status,
            created_at,
            updated_at
        ) VALUES (?, ?, 'line', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
        """,
        (
            str(uuid.uuid4()),
            event_id,
            source.get("userId"),
            source.get("groupId"),
            source.get("roomId"),
            plant_id,
            classification["commandType"],
            text,
            classification["normalizedText"],
            classification["priority"],
            1 if classification["requiresConfirmation"] else 0,
            json.dumps(payload, ensure_ascii=False),
            created_at,
            created_at,
        ),
    )
    route_note = f"queued:{classification['commandType']}"
    if isinstance(confirmation_result, dict) and confirmation_result.get("matched"):
        route_note += f":{confirmation_result['confirmationStatus']}"
    elif isinstance(confirmation_result, dict):
        route_note += f":{confirmation_result.get('reason')}"
    return "processed", route_note


def fetch_pending_commands(limit: int) -> list[dict[str, Any]]:
    connection = connect_db()
    try:
        rows = connection.execute(
            """
            SELECT
                command_id,
                source_event_id,
                source_channel,
                source_user_id,
                source_group_id,
                source_room_id,
                plant_id,
                command_type,
                command_text,
                normalized_text,
                priority,
                requires_confirmation,
                payload_json,
                status,
                created_at,
                updated_at,
                acked_at,
                completed_at,
                processed_by,
                process_note
            FROM agent_command_queue
            WHERE status = 'pending'
            ORDER BY priority DESC, created_at ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    finally:
        connection.close()

    items: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["requires_confirmation"] = bool(item["requires_confirmation"])
        item["payload"] = json.loads(item.pop("payload_json"))
        items.append(item)
    return items


def update_command_status(command_id: str, status: str, processed_by: str, note: str | None) -> dict[str, Any] | None:
    now = utc_now()
    acked_at = now if status == "acked" else None
    completed_at = now if status in {"completed", "ignored", "failed"} else None

    connection = connect_db()
    try:
        cursor = connection.cursor()
        cursor.execute(
            """
            UPDATE agent_command_queue
            SET status = ?,
                updated_at = ?,
                acked_at = COALESCE(acked_at, ?),
                completed_at = ?,
                processed_by = ?,
                process_note = ?
            WHERE command_id = ?
            """,
            (status, now, acked_at, completed_at, processed_by, note, command_id),
        )
        if cursor.rowcount == 0:
            return None
        connection.commit()
        row = connection.execute(
            """
            SELECT command_id, status, updated_at, acked_at, completed_at, processed_by, process_note
            FROM agent_command_queue
            WHERE command_id = ?
            """,
            (command_id,),
        ).fetchone()
    finally:
        connection.close()

    return dict(row) if row is not None else None


def parse_utc_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def timestamp_age_sec(value: str | None) -> int | None:
    parsed = parse_utc_timestamp(value)
    if parsed is None:
        return None
    return max(0, int((datetime.now(timezone.utc) - parsed).total_seconds()))


def load_json_field(value: str | None) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def get_latest_sensor(connection: sqlite3.Connection, plant_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        """
        SELECT
            latest.log_id,
            latest.device_id,
            latest.timestamp,
            latest.source,
            latest.raw_json,
            (SELECT soil_moisture FROM sensor_logs WHERE plant_id = ? AND soil_moisture IS NOT NULL ORDER BY timestamp DESC LIMIT 1) AS soil_moisture,
            (SELECT temperature FROM sensor_logs WHERE plant_id = ? AND temperature IS NOT NULL ORDER BY timestamp DESC LIMIT 1) AS temperature,
            (SELECT humidity FROM sensor_logs WHERE plant_id = ? AND humidity IS NOT NULL ORDER BY timestamp DESC LIMIT 1) AS humidity,
            (SELECT light FROM sensor_logs WHERE plant_id = ? AND light IS NOT NULL ORDER BY timestamp DESC LIMIT 1) AS light
        FROM (
            SELECT log_id, device_id, timestamp, source, raw_json
            FROM sensor_logs
            WHERE plant_id = ?
            ORDER BY timestamp DESC
            LIMIT 1
        ) latest
        """,
        (plant_id, plant_id, plant_id, plant_id, plant_id),
    ).fetchone()
    if row is None:
        return None

    age_sec = timestamp_age_sec(row["timestamp"])
    return {
        "logId": row["log_id"],
        "deviceId": row["device_id"],
        "soilMoisture": row["soil_moisture"],
        "temperature": row["temperature"],
        "humidity": row["humidity"],
        "light": row["light"],
        "source": row["source"],
        "observedAt": row["timestamp"],
        "ageSec": age_sec,
        "isStale": age_sec is None or age_sec > SENSOR_STALE_AFTER_SEC,
        "raw": load_json_field(row["raw_json"]),
    }


def get_watering_summary(connection: sqlite3.Connection, plant_id: str) -> dict[str, Any]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(microsecond=0)
    cutoff_text = cutoff.isoformat().replace("+00:00", "Z")
    row = connection.execute(
        """
        SELECT
            MAX(timestamp) AS last_event_at,
            COUNT(*) AS count_24h,
            COALESCE(SUM(duration_sec), 0) AS total_duration_sec_24h
        FROM watering_events
        WHERE plant_id = ?
          AND timestamp >= ?
        """,
        (plant_id, cutoff_text),
    ).fetchone()
    latest = connection.execute(
        """
        SELECT event_id, device_id, timestamp, duration_sec, trigger, decision_id, result,
               moisture_before, moisture_after, measured_after_at
        FROM watering_events
        WHERE plant_id = ?
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        (plant_id,),
    ).fetchone()

    latest_item = None
    if latest is not None:
        latest_item = {
            "eventId": latest["event_id"],
            "deviceId": latest["device_id"],
            "timestamp": latest["timestamp"],
            "durationSec": latest["duration_sec"],
            "trigger": latest["trigger"],
            "decisionId": latest["decision_id"],
            "result": latest["result"],
            "moistureBefore": latest["moisture_before"],
            "moistureAfter": latest["moisture_after"],
            "measuredAfterAt": latest["measured_after_at"],
        }

    return {
        "lastEventAt": None if row is None else row["last_event_at"],
        "count24h": 0 if row is None else row["count_24h"],
        "totalDurationSec24h": 0 if row is None else row["total_duration_sec_24h"],
        "latest": latest_item,
    }


def format_image_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "imageId": row["image_id"],
        "timestamp": row["timestamp"],
        "camera": row["camera"],
        "angle": row["angle"],
        "r2Key": row["r2_key"],
        "r2Url": row["r2_url"],
        "width": row["width"],
        "height": row["height"],
        "fileSizeBytes": row["file_size_bytes"],
        "isResized": bool(row["is_resized"]),
        "originalImageId": row["original_image_id"],
        "analysisVersion": row["analysis_version"],
        "localPath": row["local_path"],
    }


def get_latest_images(connection: sqlite3.Connection, plant_id: str) -> dict[str, Any]:
    def latest_for_angle(angle: str) -> sqlite3.Row | None:
        return connection.execute(
            """
            SELECT image_id, plant_id, timestamp, camera, angle, r2_key, r2_url, width, height,
                   file_size_bytes, is_resized, original_image_id, analysis_version, local_path
            FROM image_metadata
            WHERE plant_id = ?
              AND angle = ?
            ORDER BY timestamp DESC
            LIMIT 1
            """,
            (plant_id, angle),
        ).fetchone()

    latest = connection.execute(
        """
        SELECT image_id, plant_id, timestamp, camera, angle, r2_key, r2_url, width, height,
               file_size_bytes, is_resized, original_image_id, analysis_version, local_path
        FROM image_metadata
        WHERE plant_id = ?
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        (plant_id,),
    ).fetchone()

    return {
        "latest": format_image_row(latest),
        "latestTop": format_image_row(latest_for_angle("top")),
        "latestSide": format_image_row(latest_for_angle("side")),
    }


def get_pending_decision(connection: sqlite3.Connection, plant_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        """
        SELECT decision_id, plant_id, decision_type, status, confidence, rationale_text, rationale_json,
               input_snapshot_json, recommended_duration_sec, recommended_amount_ml, earliest_execute_at,
               expires_at, model_name, prompt_version, requested_by, correlation_id, created_at, updated_at
        FROM ai_decisions
        WHERE plant_id = ?
          AND status IN ('proposed', 'approved', 'executing')
        ORDER BY created_at DESC
        LIMIT 1
        """,
        (plant_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "decisionId": row["decision_id"],
        "plantId": row["plant_id"],
        "decisionType": row["decision_type"],
        "status": row["status"],
        "confidence": row["confidence"],
        "rationaleText": row["rationale_text"],
        "rationale": load_json_field(row["rationale_json"]),
        "inputSnapshot": load_json_field(row["input_snapshot_json"]),
        "recommendedDurationSec": row["recommended_duration_sec"],
        "recommendedAmountMl": row["recommended_amount_ml"],
        "earliestExecuteAt": row["earliest_execute_at"],
        "expiresAt": row["expires_at"],
        "modelName": row["model_name"],
        "promptVersion": row["prompt_version"],
        "requestedBy": row["requested_by"],
        "correlationId": row["correlation_id"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def build_state_alerts(sensor: dict[str, Any] | None, images: dict[str, Any]) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    if sensor is None:
        alerts.append({"type": "sensor_missing", "severity": "warn", "message": "No sensor readings found."})
    elif sensor["isStale"]:
        alerts.append(
            {
                "type": "sensor_stale",
                "severity": "warn",
                "message": "Latest sensor reading is stale.",
                "ageSec": sensor["ageSec"],
            }
        )

    latest_image = images.get("latest")
    image_age_sec = timestamp_age_sec(None if latest_image is None else latest_image.get("timestamp"))
    if latest_image is None:
        alerts.append({"type": "image_missing", "severity": "warn", "message": "No images found."})
    elif image_age_sec is None or image_age_sec > IMAGE_STALE_AFTER_SEC:
        alerts.append(
            {
                "type": "image_stale",
                "severity": "info",
                "message": "Latest image is older than 4 hours.",
                "ageSec": image_age_sec,
            }
        )

    if not alerts:
        alerts.append({"type": "none", "severity": "info"})
    return alerts


def get_latest_state(plant_id: str) -> dict[str, Any]:
    connection = connect_db()
    try:
        sensor = get_latest_sensor(connection, plant_id)
        watering = get_watering_summary(connection, plant_id)
        images = get_latest_images(connection, plant_id)
        pending_decision = get_pending_decision(connection, plant_id)
    finally:
        connection.close()

    return {
        "plantId": plant_id,
        "capturedAt": utc_now(),
        "sensor": sensor,
        "watering": watering,
        "images": images,
        "alerts": build_state_alerts(sensor, images),
        "pendingDecision": pending_decision,
    }


def build_media_url_from_local_path(local_path: str | None) -> str | None:
    if not local_path:
        return None
    candidate = Path(local_path).expanduser().resolve()
    media_root = CONFIG.media_root.resolve()
    try:
        relative = candidate.relative_to(media_root)
    except ValueError:
        return None
    encoded_relative = "/".join(quote(part) for part in relative.parts)
    return f"/media/{encoded_relative}"


def add_public_image_url(image: dict[str, Any] | None) -> dict[str, Any] | None:
    if image is None:
        return None
    item = dict(image)
    public_url = str(item.get("r2Url") or "").strip() or build_media_url_from_local_path(item.get("localPath"))
    if public_url and public_url.startswith("/media/") and item.get("timestamp"):
        public_url = f"{public_url}?v={quote(str(item['timestamp']), safe='')}"
    item["publicUrl"] = public_url or None
    return item


def get_view_state(plant_id: str) -> dict[str, Any]:
    state = get_latest_state(plant_id)
    images = state.get("images") if isinstance(state.get("images"), dict) else {}
    view_images = {
        key: add_public_image_url(value if isinstance(value, dict) else None)
        for key, value in images.items()
    }
    state["images"] = view_images
    latest = view_images.get("latest")
    state["view"] = {
        "latestImageUrl": latest.get("publicUrl") if isinstance(latest, dict) else None,
    }
    return state


def capture_script_path() -> Path:
    deployed_path = CONFIG.base_dir / "services" / "capture_usb_camera.py"
    if deployed_path.is_file():
        return deployed_path
    return Path(__file__).with_name("capture_usb_camera.py")


def run_view_camera_capture(plant_id: str) -> dict[str, Any]:
    script_path = capture_script_path()
    env = os.environ.copy()
    env["PROJECT_NAE_PLANT_ID"] = plant_id
    completed = subprocess.run(
        [sys.executable, str(script_path), "--plant-id", plant_id],
        cwd=str(CONFIG.base_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=CONFIG.view_capture_timeout_sec,
        check=False,
    )
    stdout = completed.stdout.strip()
    stderr = completed.stderr.strip()
    if completed.returncode != 0:
        raise RuntimeError(stderr or stdout or f"camera capture failed with exit code {completed.returncode}")
    if not stdout:
        raise RuntimeError("camera capture returned no output")
    try:
        payload = json.loads(stdout.splitlines()[-1])
    except json.JSONDecodeError as error:
        raise RuntimeError(f"camera capture returned invalid JSON: {stdout[-500:]}") from error
    if not isinstance(payload, dict) or not payload.get("ok"):
        raise RuntimeError(str(payload.get("error") if isinstance(payload, dict) else payload))
    return payload


VIEW_PAGE_HTML = r"""<!doctype html>
<html lang="ja">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>Project Nae</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f4f6f1;
      --ink: #17211a;
      --muted: #667064;
      --line: #d8dfd2;
      --panel: #ffffff;
      --green: #2f7d4f;
      --blue: #246b8f;
      --warn: #9b5c18;
      --bad: #9a2f2f;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      letter-spacing: 0;
    }
    main {
      min-height: 100dvh;
      display: grid;
      grid-template-rows: auto minmax(260px, 58dvh) auto;
    }
    header {
      padding: max(16px, env(safe-area-inset-top)) 16px 12px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }
    h1 {
      margin: 0;
      font-size: 24px;
      line-height: 1.1;
    }
    .sub {
      margin-top: 4px;
      color: var(--muted);
      font-size: 13px;
    }
    .actions {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      justify-content: flex-end;
    }
    button {
      min-height: 40px;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel);
      color: var(--ink);
      font-size: 14px;
      font-weight: 700;
      padding: 0 12px;
    }
    button.primary {
      border-color: var(--green);
      background: var(--green);
      color: white;
    }
    button:disabled {
      opacity: .55;
    }
    .imageStage {
      position: relative;
      background: #111;
      overflow: hidden;
      display: grid;
      place-items: center;
      min-height: 260px;
    }
    .imageStage img {
      width: 100%;
      height: 100%;
      object-fit: contain;
      display: none;
    }
    .placeholder {
      color: #dbe5d6;
      text-align: center;
      padding: 24px;
      font-size: 15px;
    }
    .badge {
      position: absolute;
      left: 12px;
      bottom: 12px;
      padding: 7px 10px;
      border-radius: 8px;
      background: rgba(255, 255, 255, .9);
      color: var(--ink);
      font-size: 12px;
      font-weight: 700;
    }
    .content {
      padding: 14px 16px max(24px, env(safe-area-inset-bottom));
      display: grid;
      gap: 12px;
    }
    .metrics {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 8px;
    }
    .metric, .status {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
    }
    .label {
      color: var(--muted);
      font-size: 12px;
      line-height: 1.2;
    }
    .value {
      margin-top: 6px;
      font-size: 22px;
      font-weight: 800;
      line-height: 1.1;
      overflow-wrap: anywhere;
    }
    .status {
      display: grid;
      gap: 8px;
      font-size: 14px;
      color: var(--muted);
    }
    .row {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 12px;
      border-top: 1px solid var(--line);
      padding-top: 8px;
    }
    .row:first-child {
      border-top: 0;
      padding-top: 0;
    }
    .row strong {
      color: var(--ink);
      text-align: right;
      overflow-wrap: anywhere;
    }
    .alert {
      border-color: #edc06a;
      background: #fff9eb;
      color: var(--warn);
    }
    .alert.bad {
      border-color: #e3a0a0;
      background: #fff0f0;
      color: var(--bad);
    }
    @media (min-width: 760px) {
      main {
        grid-template-rows: auto minmax(420px, 64dvh) auto;
      }
      header, .content {
        max-width: 980px;
        width: 100%;
        margin: 0 auto;
      }
      .metrics {
        grid-template-columns: repeat(4, minmax(0, 1fr));
      }
      .imageStage {
        margin: 0 auto;
        width: min(980px, calc(100% - 32px));
        border-radius: 8px;
      }
    }
  </style>
</head>
<body>
  <main>
    <header>
      <div>
        <h1>Project Nae</h1>
        <div class="sub" id="subtitle">読み込み中</div>
      </div>
      <div class="actions">
        <button type="button" id="refreshBtn">更新</button>
        <button type="button" class="primary" id="captureBtn">撮影</button>
      </div>
    </header>

    <section class="imageStage" aria-label="latest plant image">
      <img id="plantImage" alt="最新の野菜画像">
      <div class="placeholder" id="placeholder">画像を読み込み中</div>
      <div class="badge" id="imageBadge">--</div>
    </section>

    <section class="content">
      <div class="metrics">
        <div class="metric">
          <div class="label">土壌水分</div>
          <div class="value" id="soil">--</div>
        </div>
        <div class="metric">
          <div class="label">温度</div>
          <div class="value" id="temp">--</div>
        </div>
        <div class="metric">
          <div class="label">湿度</div>
          <div class="value" id="humidity">--</div>
        </div>
        <div class="metric">
          <div class="label">明るさ</div>
          <div class="value" id="light">--</div>
        </div>
      </div>

      <div class="status" id="alerts"></div>

      <div class="status">
        <div class="row"><span>最新画像</span><strong id="imageTime">--</strong></div>
        <div class="row"><span>最新センサー</span><strong id="sensorTime">--</strong></div>
        <div class="row"><span>水やり 24h</span><strong id="watering">--</strong></div>
      </div>
    </section>
  </main>

  <script>
    const params = new URLSearchParams(location.search);
    const queryToken = params.get("token") || "";
    const storedToken = localStorage.getItem("projectNaeViewToken") || "";
    const token = queryToken || storedToken;
    if (queryToken) localStorage.setItem("projectNaeViewToken", queryToken);
    const plantId = params.get("plantId") || params.get("plant_id") || "";
    const els = {
      subtitle: document.getElementById("subtitle"),
      refreshBtn: document.getElementById("refreshBtn"),
      captureBtn: document.getElementById("captureBtn"),
      plantImage: document.getElementById("plantImage"),
      placeholder: document.getElementById("placeholder"),
      imageBadge: document.getElementById("imageBadge"),
      soil: document.getElementById("soil"),
      temp: document.getElementById("temp"),
      humidity: document.getElementById("humidity"),
      light: document.getElementById("light"),
      alerts: document.getElementById("alerts"),
      imageTime: document.getElementById("imageTime"),
      sensorTime: document.getElementById("sensorTime"),
      watering: document.getElementById("watering"),
    };

    function authHeaders() {
      return token ? { "Authorization": `Bearer ${token}` } : {};
    }

    function withAuthQuery(path, extra = {}) {
      const query = new URLSearchParams();
      if (token) query.set("token", token);
      Object.entries(extra).forEach(([key, value]) => {
        if (value) query.set(key, value);
      });
      const text = query.toString();
      return text ? `${path}?${text}` : path;
    }

    function fmtNumber(value, unit) {
      if (value === null || value === undefined || value === "") return "--";
      const number = Number(value);
      if (!Number.isFinite(number)) return "--";
      return `${Math.round(number * 10) / 10}${unit}`;
    }

    function fmtTime(value) {
      if (!value) return "--";
      const date = new Date(value);
      if (Number.isNaN(date.getTime())) return value;
      return new Intl.DateTimeFormat("ja-JP", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      }).format(date);
    }

    function setBusy(isBusy) {
      els.refreshBtn.disabled = isBusy;
      els.captureBtn.disabled = isBusy || !token;
    }

    function renderAlert(message, bad = false) {
      els.alerts.className = `status alert${bad ? " bad" : ""}`;
      els.alerts.textContent = message;
    }

    function renderState(state) {
      const sensor = state.sensor || {};
      const images = state.images || {};
      const latest = images.latest || {};
      const imageUrl = state.view && state.view.latestImageUrl;
      els.subtitle.textContent = state.plantId || "default";
      els.soil.textContent = fmtNumber(sensor.soilMoisture, "%");
      els.temp.textContent = fmtNumber(sensor.temperature, "℃");
      els.humidity.textContent = fmtNumber(sensor.humidity, "%");
      els.light.textContent = fmtNumber(sensor.light, "lx");
      els.imageTime.textContent = fmtTime(latest.timestamp);
      els.sensorTime.textContent = fmtTime(sensor.observedAt);
      const watering = state.watering || {};
      els.watering.textContent = `${watering.count24h || 0}回 / ${watering.totalDurationSec24h || 0}秒`;
      els.imageBadge.textContent = latest.angle ? `${latest.angle} / ${fmtTime(latest.timestamp)}` : "--";

      if (imageUrl) {
        els.plantImage.src = imageUrl;
        els.plantImage.style.display = "block";
        els.placeholder.style.display = "none";
      } else {
        els.plantImage.removeAttribute("src");
        els.plantImage.style.display = "none";
        els.placeholder.style.display = "block";
        els.placeholder.textContent = "画像がありません";
      }

      const alerts = Array.isArray(state.alerts) ? state.alerts.filter(item => item.type !== "none") : [];
      if (!alerts.length) {
        els.alerts.className = "status";
        els.alerts.textContent = "状態: OK";
      } else {
        const highest = alerts.some(item => item.severity === "warn" || item.severity === "error");
        renderAlert(alerts.map(item => item.message || item.type).join(" / "), highest);
      }
    }

    async function refresh() {
      setBusy(true);
      try {
        if (!token) {
          throw new Error("LINEで「閲覧URL送って」と送って、トークン付きリンクから開いてください");
        }
        const response = await fetch(withAuthQuery("/api/view/state", { plantId }), { headers: authHeaders() });
        const payload = await response.json();
        if (!response.ok || !payload.ok) throw new Error(payload.error || "state_error");
        renderState(payload.state);
      } catch (error) {
        renderAlert(`取得失敗: ${error.message}`, true);
        els.subtitle.textContent = "接続エラー";
      } finally {
        setBusy(false);
      }
    }

    async function capture() {
      if (!token) {
        renderAlert("PROJECT_NAE_VIEW_TOKEN が必要です", true);
        return;
      }
      setBusy(true);
      try {
        const response = await fetch(withAuthQuery("/api/view/capture"), {
          method: "POST",
          headers: { "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify({ plantId }),
        });
        const payload = await response.json();
        if (!response.ok || !payload.ok) throw new Error(payload.error || "capture_error");
        renderState(payload.state);
      } catch (error) {
        renderAlert(`撮影失敗: ${error.message}`, true);
      } finally {
        setBusy(false);
      }
    }

    els.refreshBtn.addEventListener("click", refresh);
    els.captureBtn.addEventListener("click", capture);
    refresh();
    setInterval(refresh, 60000);
  </script>
</body>
</html>
"""


def count_recent_watering_failures(connection: sqlite3.Connection, plant_id: str, limit: int = 3) -> int:
    rows = connection.execute(
        """
        SELECT result
        FROM watering_events
        WHERE plant_id = ?
        ORDER BY timestamp DESC
        LIMIT ?
        """,
        (plant_id, limit),
    ).fetchall()
    return sum(1 for row in rows if row["result"] in {"fail", "timeout"})


def minutes_since(value: str | None) -> float | None:
    parsed = parse_utc_timestamp(value)
    if parsed is None:
        return None
    return max(0.0, (datetime.now(timezone.utc) - parsed).total_seconds() / 60)


def water_confidence(soil_moisture: float, threshold: float) -> float:
    if threshold <= 0:
        return 0.5
    dryness_ratio = max(0.0, min(1.0, (threshold - soil_moisture) / threshold))
    return round(min(0.95, 0.65 + dryness_ratio * 0.3), 2)


def clamp_confidence(value: Any) -> float | None:
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not 0 <= numeric <= 1:
        return None
    return round(numeric, 2)


def normalize_text_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def normalize_openclaw_assessment(payload: dict[str, Any]) -> dict[str, Any] | None:
    raw = None
    for key in (
        "openClawAssessment",
        "openclawAssessment",
        "chatgptAssessment",
        "advisorAssessment",
        "aiAssessment",
        "assessment",
    ):
        candidate = payload.get(key)
        if isinstance(candidate, dict):
            raw = candidate
            break

    if raw is None:
        return None

    decision_type = str(
        raw.get("decisionType")
        or raw.get("decision")
        or raw.get("recommendation")
        or ""
    ).strip().lower()
    if decision_type and decision_type not in DECISION_TYPES:
        raise ValueError("invalid_openclaw_assessment_decision")

    confidence = clamp_confidence(raw.get("confidence"))
    recommended_duration_sec = raw.get("recommendedDurationSec", raw.get("recommended_duration_sec"))
    if recommended_duration_sec is not None:
        try:
            recommended_duration_sec = int(recommended_duration_sec)
        except (TypeError, ValueError):
            raise ValueError("invalid_openclaw_assessment_duration") from None
        if recommended_duration_sec < 0:
            raise ValueError("invalid_openclaw_assessment_duration")

    assessment = {
        "source": str(raw.get("source") or "openclaw-chatgpt"),
        "modelName": raw.get("modelName") or raw.get("model_name"),
        "promptVersion": raw.get("promptVersion") or raw.get("prompt_version"),
        "analyzedAt": raw.get("analyzedAt") or raw.get("analyzed_at") or utc_now(),
        "decisionType": decision_type or None,
        "confidence": confidence,
        "recommendedDurationSec": recommended_duration_sec,
        "recommendedAmountMl": raw.get("recommendedAmountMl", raw.get("recommended_amount_ml")),
        "requiresConfirmation": bool(raw.get("requiresConfirmation", True)),
        "visualAssessment": raw.get("visualAssessment") or raw.get("visual_assessment") or {},
        "sensorAssessment": raw.get("sensorAssessment") or raw.get("sensor_assessment") or {},
        "environmentAssessment": raw.get("environmentAssessment") or raw.get("environment_assessment") or {},
        "imageRefs": raw.get("imageRefs") or raw.get("image_refs") or [],
        "riskFlags": raw.get("riskFlags") or raw.get("risk_flags") or [],
        "rationale": normalize_text_list(raw.get("rationale") or raw.get("reasons")),
        "raw": raw,
    }
    return assessment


def merge_openclaw_assessment(
    local_decision: dict[str, Any],
    assessment: dict[str, Any] | None,
) -> dict[str, Any]:
    if assessment is None:
        return local_decision

    decision = dict(local_decision)
    local_safety = decision.get("safety") or {}
    hard_block_water = bool(local_safety.get("hardBlockWater"))
    advisor_decision = assessment.get("decisionType")
    advisor_reasons = normalize_text_list(assessment.get("rationale"))

    decision["openClawAssessment"] = assessment
    decision["modelName"] = assessment.get("modelName") or "openclaw-chatgpt+local-rule-engine"
    decision["promptVersion"] = assessment.get("promptVersion") or "watering-openclaw-assessment-v1"
    decision["rules"] = {
        **(decision.get("rules") or {}),
        "openClawAssessmentApplied": bool(advisor_decision),
        "openClawAssessmentSource": assessment.get("source"),
    }

    if advisor_reasons:
        decision["rationale"] = [
            *decision["rationale"],
            *[f"OpenClaw/ChatGPT: {reason}" for reason in advisor_reasons],
        ]

    if not advisor_decision:
        decision["rationale"].append("OpenClaw/ChatGPT assessment stored without changing the local decision")
        return decision

    if advisor_decision == "water" and hard_block_water:
        decision["rationale"].append("OpenClaw/ChatGPT recommended water, but the local safety guard blocked watering")
        return decision

    decision["decisionType"] = advisor_decision
    if assessment.get("confidence") is not None:
        decision["confidence"] = assessment["confidence"]

    if advisor_decision == "water":
        duration = assessment.get("recommendedDurationSec") or decision.get("recommendedDurationSec")
        decision["recommendedDurationSec"] = duration or CONFIG.watering_duration_sec
        decision["recommendedAmountMl"] = assessment.get("recommendedAmountMl")
        decision["earliestExecuteAt"] = decision.get("earliestExecuteAt") or utc_now()
        decision["requiresConfirmation"] = True
    else:
        decision["recommendedDurationSec"] = None
        decision["recommendedAmountMl"] = None
        decision["earliestExecuteAt"] = None
        decision["requiresConfirmation"] = False

    decision["rationale"].append(f"OpenClaw/ChatGPT decision selected: {advisor_decision}")
    return decision


def decide_watering_from_state(
    state: dict[str, Any],
    *,
    recent_failure_count: int,
) -> dict[str, Any]:
    sensor = state.get("sensor")
    watering = state.get("watering") or {}
    latest_watering = watering.get("latest")
    reasons: list[str] = []
    recommended_duration_sec: int | None = None
    recommended_amount_ml = None
    earliest_execute_at: str | None = None
    requires_confirmation = False
    confidence = 0.7
    hard_block_water = False
    guard_reason: str | None = None

    if recent_failure_count >= 3:
        decision_type = "alert"
        confidence = 0.9
        hard_block_water = True
        guard_reason = "recent_failures"
        reasons.append("recent watering attempts failed or timed out")
    elif sensor is None:
        decision_type = "check"
        confidence = 0.95
        hard_block_water = True
        guard_reason = "sensor_missing"
        reasons.append("no sensor readings are available")
    elif sensor.get("isStale"):
        decision_type = "check"
        confidence = 0.9
        hard_block_water = True
        guard_reason = "sensor_stale"
        reasons.append("latest sensor reading is stale")
    elif sensor.get("soilMoisture") is None:
        decision_type = "check"
        confidence = 0.85
        hard_block_water = True
        guard_reason = "soil_moisture_missing"
        reasons.append("soil moisture is missing from the latest sensor context")
    else:
        soil_moisture = float(sensor["soilMoisture"])
        minutes_from_last_watering = None if latest_watering is None else minutes_since(latest_watering.get("timestamp"))

        if minutes_from_last_watering is not None and minutes_from_last_watering < CONFIG.min_watering_interval_min:
            decision_type = "wait"
            confidence = 0.88
            hard_block_water = True
            guard_reason = "watering_interval_guard"
            reasons.append(
                "watering happened recently "
                f"({minutes_from_last_watering:.0f} min ago < {CONFIG.min_watering_interval_min} min guard)"
            )
        elif soil_moisture < CONFIG.moisture_threshold:
            decision_type = "water"
            confidence = water_confidence(soil_moisture, CONFIG.moisture_threshold)
            recommended_duration_sec = CONFIG.watering_duration_sec
            earliest_execute_at = utc_now()
            requires_confirmation = True
            reasons.append(
                f"soil moisture {soil_moisture:g} is below threshold {CONFIG.moisture_threshold:g}"
            )
            if latest_watering is None:
                reasons.append("no previous watering event is recorded")
            elif minutes_from_last_watering is not None:
                reasons.append(f"last watering was {minutes_from_last_watering:.0f} min ago")
        else:
            decision_type = "wait"
            confidence = 0.82
            reasons.append(
                f"soil moisture {soil_moisture:g} is at or above threshold {CONFIG.moisture_threshold:g}"
            )

    if not reasons:
        reasons.append("no watering condition matched")

    expires_at = (
        datetime.now(timezone.utc) + timedelta(minutes=CONFIG.decision_expires_min)
    ).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    return {
        "decisionType": decision_type,
        "confidence": confidence,
        "recommendedDurationSec": recommended_duration_sec,
        "recommendedAmountMl": recommended_amount_ml,
        "earliestExecuteAt": earliest_execute_at,
        "expiresAt": expires_at,
        "rationale": reasons,
        "requiresConfirmation": requires_confirmation,
        "safety": {
            "hardBlockWater": hard_block_water,
            "guardReason": guard_reason,
            "source": "local-rule-engine",
        },
        "rules": {
            "moistureThreshold": CONFIG.moisture_threshold,
            "wateringDurationSec": CONFIG.watering_duration_sec,
            "minWateringIntervalMin": CONFIG.min_watering_interval_min,
            "decisionExpiresMin": CONFIG.decision_expires_min,
            "recentFailureCount": recent_failure_count,
        },
    }


def insert_ai_decision(
    connection: sqlite3.Connection,
    *,
    decision_id: str,
    plant_id: str,
    requested_by: str,
    state: dict[str, Any],
    decision: dict[str, Any],
    correlation_id: str | None,
) -> None:
    now = utc_now()
    rationale_text = "; ".join(decision["rationale"])
    connection.execute(
        """
        INSERT INTO ai_decisions (
            decision_id,
            plant_id,
            decision_type,
            status,
            confidence,
            rationale_text,
            rationale_json,
            input_snapshot_json,
            recommended_duration_sec,
            recommended_amount_ml,
            earliest_execute_at,
            expires_at,
            model_name,
            prompt_version,
            requested_by,
            correlation_id,
            created_at,
            updated_at
        ) VALUES (?, ?, ?, 'proposed', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            decision_id,
            plant_id,
            decision["decisionType"],
            decision["confidence"],
            rationale_text,
            json.dumps(decision["rationale"], ensure_ascii=False),
            json.dumps(state, ensure_ascii=False),
            decision["recommendedDurationSec"],
            decision["recommendedAmountMl"],
            decision["earliestExecuteAt"],
            decision["expiresAt"],
            decision.get("modelName") or "local-rule-engine",
            decision.get("promptVersion") or "watering-rules-v1",
            requested_by,
            correlation_id,
            now,
            now,
        ),
    )


def decide_watering(payload: dict[str, Any]) -> dict[str, Any]:
    plant_id = str(payload_value(payload, "plantId", "plant_id") or "default").strip() or "default"
    requested_by = str(payload_value(payload, "requestedBy", "requested_by") or "ai").strip()
    if requested_by not in {"ai", "human", "system"}:
        raise ValueError("invalid_requested_by")
    correlation_id = payload_value(payload, "correlationId", "correlation_id")

    state = get_latest_state(plant_id)
    connection = connect_db()
    try:
        recent_failure_count = count_recent_watering_failures(connection, plant_id)
        openclaw_assessment = normalize_openclaw_assessment(payload)
        local_decision = decide_watering_from_state(state, recent_failure_count=recent_failure_count)
        decision = merge_openclaw_assessment(local_decision, openclaw_assessment)
        input_snapshot = dict(state)
        if openclaw_assessment is not None:
            input_snapshot["openClawAssessment"] = openclaw_assessment
        decision_id = str(payload_value(payload, "decisionId", "decision_id") or uuid.uuid4())
        insert_ai_decision(
            connection,
            decision_id=decision_id,
            plant_id=plant_id,
            requested_by=requested_by,
            state=input_snapshot,
            decision=decision,
            correlation_id=None if correlation_id is None else str(correlation_id),
        )
        connection.commit()
    finally:
        connection.close()

    actor_type = requested_by if requested_by in {"human", "system"} else "ai"
    append_grow_log(
        {
            "plantId": plant_id,
            "logKind": "decision",
            "actorType": actor_type,
            "actorId": "openclaw" if actor_type == "ai" else actor_type,
            "decisionId": decision_id,
            "summary": f"Watering decision: {decision['decisionType']} ({'; '.join(decision['rationale'])})",
            "detail": {
                "confidence": decision["confidence"],
                "recommendedDurationSec": decision["recommendedDurationSec"],
                "recommendedAmountMl": decision["recommendedAmountMl"],
                "requiresConfirmation": decision["requiresConfirmation"],
                "safety": decision.get("safety"),
                "rules": decision["rules"],
                "openClawAssessment": decision.get("openClawAssessment"),
            },
            "correlationId": correlation_id,
        }
    )

    return {
        "decisionId": decision_id,
        "plantId": plant_id,
        **decision,
        "status": "proposed",
        "modelName": decision.get("modelName") or "local-rule-engine",
        "promptVersion": decision.get("promptVersion") or "watering-rules-v1",
        "requestedBy": requested_by,
        "correlationId": correlation_id,
        "inputSnapshot": input_snapshot,
        "openClawAssessment": decision.get("openClawAssessment"),
    }


def format_local_timestamp(value: str | None) -> str:
    parsed = parse_utc_timestamp(value)
    if parsed is None:
        return "未設定"
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M")


def get_decision_row(connection: sqlite3.Connection, decision_id: str) -> sqlite3.Row | None:
    return connection.execute(
        """
        SELECT decision_id, plant_id, decision_type, status, confidence, rationale_text, rationale_json,
               input_snapshot_json, recommended_duration_sec, recommended_amount_ml, earliest_execute_at,
               expires_at, model_name, prompt_version, requested_by, correlation_id, created_at, updated_at
        FROM ai_decisions
        WHERE decision_id = ?
        """,
        (decision_id,),
    ).fetchone()


def confirmation_to_item(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "confirmationId": row["confirmation_id"],
        "decisionId": row["decision_id"],
        "plantId": row["plant_id"],
        "channel": row["channel"],
        "recipientId": row["recipient_id"],
        "messageType": row["message_type"],
        "status": row["status"],
        "requestPayload": load_json_field(row["request_payload_json"]),
        "responsePayload": load_json_field(row["response_payload_json"]),
        "idempotencyKey": row["idempotency_key"],
        "sentAt": row["sent_at"],
        "respondedAt": row["responded_at"],
        "expiresAt": row["expires_at"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def get_confirmation_by_idempotency_key(
    connection: sqlite3.Connection,
    idempotency_key: str,
) -> dict[str, Any] | None:
    row = connection.execute(
        """
        SELECT confirmation_id, decision_id, plant_id, channel, recipient_id, message_type, status,
               request_payload_json, response_payload_json, idempotency_key, sent_at, responded_at,
               expires_at, created_at, updated_at
        FROM human_confirmations
        WHERE idempotency_key = ?
        """,
        (idempotency_key,),
    ).fetchone()
    return None if row is None else confirmation_to_item(row)


def build_confirmation_message(decision: sqlite3.Row, confirmation_id: str) -> str:
    rationale = load_json_field(decision["rationale_json"])
    if isinstance(rationale, list):
        reason_text = " / ".join(str(item) for item in rationale[:3])
    else:
        reason_text = decision["rationale_text"] or "理由は記録済みです。"

    duration = decision["recommended_duration_sec"]
    duration_text = "推奨秒数なし" if duration is None else f"{duration}秒"
    confidence = decision["confidence"]
    confidence_text = "未設定" if confidence is None else f"{float(confidence):.2f}"

    return "\n".join(
        [
            "ナエ水やり確認",
            f"株: {decision['plant_id']}",
            f"判断: {decision['decision_type']}",
            f"推奨: {duration_text}",
            f"信頼度: {confidence_text}",
            f"理由: {reason_text}",
            f"期限: {format_local_timestamp(decision['expires_at'])}",
            "",
            "実行してよければ「はい」、見送るなら「見送る」と返信してください。",
            f"確認ID: {confirmation_id}",
        ]
    )


def send_line_push_message(recipient_id: str, message_text: str) -> dict[str, Any]:
    if not CONFIG.line_access_token:
        raise RuntimeError("LINE_CHANNEL_ACCESS_TOKEN is required")
    payload = json.dumps(
        {
            "to": recipient_id,
            "messages": [{"type": "text", "text": message_text}],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        CONFIG.line_push_url,
        data=payload,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {CONFIG.line_access_token}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        body = response.read().decode("utf-8")
        return {"status": response.status, "body": body}


def validate_switchbot_config(device_id: str) -> None:
    if not CONFIG.switchbot_token:
        raise RuntimeError("SWITCHBOT_TOKEN is required")
    if not CONFIG.switchbot_secret:
        raise RuntimeError("SWITCHBOT_SECRET is required")
    if not device_id:
        raise RuntimeError("PROJECT_NAE_SWITCHBOT_PLUG_DEVICE_ID or deviceId is required")


def switchbot_headers() -> dict[str, str]:
    timestamp_ms = str(int(round(time.time() * 1000)))
    nonce = str(uuid.uuid4())
    data = f"{CONFIG.switchbot_token}{timestamp_ms}{nonce}".encode("utf-8")
    digest = hmac.new(CONFIG.switchbot_secret.encode("utf-8"), data, hashlib.sha256).digest()
    sign = base64.b64encode(digest).decode("utf-8").upper()
    return {
        "Authorization": CONFIG.switchbot_token,
        "sign": sign,
        "t": timestamp_ms,
        "nonce": nonce,
        "Accept": "application/json",
    }


def switchbot_request(
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data = None
    headers = switchbot_headers()
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(
        f"{CONFIG.switchbot_api_base}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    with urllib.request.urlopen(request, timeout=CONFIG.switchbot_timeout_sec) as response:
        response_payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(response_payload, dict):
        raise RuntimeError("SwitchBot response must be a JSON object")
    if response_payload.get("statusCode") != 100:
        raise RuntimeError(
            f"SwitchBot API returned statusCode={response_payload.get('statusCode')}: "
            f"{response_payload.get('message')}"
        )
    return response_payload


def get_switchbot_device_status(device_id: str) -> dict[str, Any]:
    validate_switchbot_config(device_id)
    payload = switchbot_request(f"/devices/{device_id}/status")
    body = payload.get("body")
    if not isinstance(body, dict):
        raise RuntimeError("SwitchBot status response did not include body")
    return body


def send_switchbot_plug_command(device_id: str, command: str) -> dict[str, Any]:
    validate_switchbot_config(device_id)
    if command not in {"turnOn", "turnOff"}:
        raise ValueError("invalid_switchbot_plug_command")
    return switchbot_request(
        f"/devices/{device_id}/commands",
        method="POST",
        payload={
            "command": command,
            "parameter": "default",
            "commandType": "command",
        },
    )


def switchbot_power_state(status: dict[str, Any]) -> str | None:
    for key in ("power", "powerState", "power_state"):
        value = status.get(key)
        if isinstance(value, str) and value.strip():
            normalized = value.strip().lower()
            if normalized in {"on", "off"}:
                return normalized
        if isinstance(value, bool):
            return "on" if value else "off"
    return None


def insert_confirmation(
    connection: sqlite3.Connection,
    *,
    confirmation_id: str,
    decision: sqlite3.Row,
    channel: str,
    recipient_id: str,
    message_type: str,
    idempotency_key: str,
    request_payload: dict[str, Any],
    response_payload: dict[str, Any],
    sent_at: str,
    expires_at: str | None,
) -> None:
    connection.execute(
        """
        INSERT INTO human_confirmations (
            confirmation_id,
            decision_id,
            plant_id,
            channel,
            recipient_id,
            message_type,
            status,
            request_payload_json,
            response_payload_json,
            idempotency_key,
            sent_at,
            responded_at,
            expires_at,
            created_at,
            updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, NULL, ?, ?, ?)
        """,
        (
            confirmation_id,
            decision["decision_id"],
            decision["plant_id"],
            channel,
            recipient_id,
            message_type,
            json.dumps(request_payload, ensure_ascii=False),
            json.dumps(response_payload, ensure_ascii=False),
            idempotency_key,
            sent_at,
            expires_at,
            sent_at,
            sent_at,
        ),
    )


def request_human_confirmation(payload: dict[str, Any], idempotency_key: str | None) -> dict[str, Any]:
    decision_id = str(payload_value(payload, "decisionId", "decision_id") or "").strip()
    if not decision_id:
        raise ValueError("missing_decision_id")
    channel = str(payload.get("channel") or "line").strip()
    if channel != "line":
        raise ValueError("unsupported_confirmation_channel")
    message_type = str(payload_value(payload, "messageType", "message_type") or "confirm_watering").strip()
    if message_type not in {"confirm_watering", "daily_report", "alert"}:
        raise ValueError("invalid_message_type")
    dry_run = bool(payload_value(payload, "dryRun", "dry_run"))
    idem_key = (idempotency_key or str(payload_value(payload, "idempotencyKey", "idempotency_key") or "")).strip()
    if not idem_key:
        idem_key = f"confirm-{decision_id}"

    connection = connect_db()
    try:
        existing = get_confirmation_by_idempotency_key(connection, idem_key)
        if existing is not None:
            existing["idempotentReplay"] = True
            return existing

        decision = get_decision_row(connection, decision_id)
        if decision is None:
            raise LookupError("decision_not_found")

        plant_id = str(payload_value(payload, "plantId", "plant_id") or decision["plant_id"]).strip()
        if plant_id != decision["plant_id"]:
            raise ValueError("plant_id_does_not_match_decision")

        recipient_id = str(
            payload_value(payload, "recipientId", "recipient_id") or CONFIG.line_recipient_id
        ).strip()
        if not recipient_id:
            raise ValueError("missing_recipient_id")

        confirmation_id = str(payload_value(payload, "confirmationId", "confirmation_id") or uuid.uuid4())
        message_text = str(payload_value(payload, "messageText", "message_text") or "").strip()
        if not message_text:
            message_text = build_confirmation_message(decision, confirmation_id)

        sent_at = utc_now()
        response_payload: dict[str, Any]
        if dry_run:
            response_payload = {"dryRun": True, "lineSent": False}
        else:
            response_payload = send_line_push_message(recipient_id, message_text)

        request_payload = {
            "messageText": message_text,
            "dryRun": dry_run,
            "decisionType": decision["decision_type"],
            "recommendedDurationSec": decision["recommended_duration_sec"],
            "confidence": decision["confidence"],
        }
        insert_confirmation(
            connection,
            confirmation_id=confirmation_id,
            decision=decision,
            channel=channel,
            recipient_id=recipient_id,
            message_type=message_type,
            idempotency_key=idem_key,
            request_payload=request_payload,
            response_payload=response_payload,
            sent_at=sent_at,
            expires_at=decision["expires_at"],
        )
        connection.commit()
    finally:
        connection.close()

    append_grow_log(
        {
            "plantId": plant_id,
            "logKind": "confirmation",
            "actorType": "system",
            "actorId": "line",
            "decisionId": decision_id,
            "confirmationId": confirmation_id,
            "summary": f"Confirmation requested via LINE for decision {decision_id}",
            "detail": {
                "messageType": message_type,
                "recipientId": recipient_id,
                "dryRun": dry_run,
            },
            "correlationId": decision["correlation_id"],
        }
    )

    return {
        "confirmationId": confirmation_id,
        "decisionId": decision_id,
        "plantId": plant_id,
        "channel": channel,
        "recipientId": recipient_id,
        "messageType": message_type,
        "status": "pending",
        "requestPayload": request_payload,
        "responsePayload": response_payload,
        "idempotencyKey": idem_key,
        "sentAt": sent_at,
        "respondedAt": None,
        "expiresAt": decision["expires_at"],
        "createdAt": sent_at,
        "updatedAt": sent_at,
    }


def watering_event_to_item(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "eventId": row["event_id"],
        "plantId": row["plant_id"],
        "deviceId": row["device_id"],
        "timestamp": row["timestamp"],
        "durationSec": row["duration_sec"],
        "trigger": row["trigger"],
        "decisionId": row["decision_id"],
        "result": row["result"],
        "moistureBefore": row["moisture_before"],
        "moistureAfter": row["moisture_after"],
        "measuredAfterAt": row["measured_after_at"],
    }


def get_successful_watering_by_decision(
    connection: sqlite3.Connection,
    decision_id: str,
) -> dict[str, Any] | None:
    row = connection.execute(
        """
        SELECT event_id, plant_id, device_id, timestamp, duration_sec, trigger, decision_id, result,
               moisture_before, moisture_after, measured_after_at
        FROM watering_events
        WHERE decision_id = ?
          AND result = 'success'
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        (decision_id,),
    ).fetchone()
    return None if row is None else watering_event_to_item(row)


def latest_soil_moisture(connection: sqlite3.Connection, plant_id: str) -> tuple[float | None, str | None]:
    row = connection.execute(
        """
        SELECT soil_moisture, timestamp
        FROM sensor_logs
        WHERE plant_id = ?
          AND soil_moisture IS NOT NULL
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        (plant_id,),
    ).fetchone()
    if row is None:
        return None, None
    return row["soil_moisture"], row["timestamp"]


def latest_successful_watering(connection: sqlite3.Connection, plant_id: str) -> sqlite3.Row | None:
    return connection.execute(
        """
        SELECT event_id, timestamp, duration_sec
        FROM watering_events
        WHERE plant_id = ?
          AND result = 'success'
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        (plant_id,),
    ).fetchone()


def successful_watering_count_24h(connection: sqlite3.Connection, plant_id: str) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(microsecond=0)
    cutoff_text = cutoff.isoformat().replace("+00:00", "Z")
    row = connection.execute(
        """
        SELECT COUNT(*) AS count_24h
        FROM watering_events
        WHERE plant_id = ?
          AND result = 'success'
          AND timestamp >= ?
        """,
        (plant_id, cutoff_text),
    ).fetchone()
    return 0 if row is None else int(row["count_24h"])


def ensure_watering_execution_allowed(
    connection: sqlite3.Connection,
    *,
    decision: sqlite3.Row,
    plant_id: str,
    duration_sec: int,
) -> None:
    now = utc_now()
    expires_at = parse_utc_timestamp(decision["expires_at"])
    if expires_at is not None and expires_at < datetime.now(timezone.utc):
        connection.execute(
            """
            UPDATE ai_decisions
            SET status = 'expired',
                updated_at = ?
            WHERE decision_id = ?
            """,
            (now, decision["decision_id"]),
        )
        connection.commit()
        raise ValueError("decision_expired")

    if decision["decision_type"] != "water":
        raise ValueError("decision_type_is_not_water")

    if decision["status"] != "approved":
        raise ValueError("decision_not_approved")

    if duration_sec <= 0:
        raise ValueError("watering_duration_must_be_positive")
    if duration_sec > CONFIG.max_watering_sec:
        raise ValueError("watering_duration_exceeds_max")

    latest_watering = latest_successful_watering(connection, plant_id)
    minutes_from_last = None if latest_watering is None else minutes_since(latest_watering["timestamp"])
    if minutes_from_last is not None and minutes_from_last < CONFIG.min_watering_interval_min:
        raise ValueError("watering_interval_guard_active")

    if successful_watering_count_24h(connection, plant_id) >= CONFIG.max_daily_watering:
        raise ValueError("daily_watering_limit_reached")


def insert_watering_event_with_cursor(
    cursor: sqlite3.Cursor,
    *,
    event_id: str,
    plant_id: str,
    device_id: str,
    timestamp: str,
    duration_sec: int,
    trigger: str,
    decision_id: str,
    result: str,
    moisture_before: float | None,
    moisture_after: float | None,
    measured_after_at: str | None,
) -> None:
    cursor.execute(
        """
        INSERT INTO watering_events (
            event_id,
            plant_id,
            device_id,
            timestamp,
            duration_sec,
            trigger,
            decision_id,
            result,
            moisture_before,
            moisture_after,
            measured_after_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            plant_id,
            device_id,
            timestamp,
            duration_sec,
            trigger,
            decision_id,
            result,
            moisture_before,
            moisture_after,
            measured_after_at,
        ),
    )


def execute_watering(payload: dict[str, Any], idempotency_key: str | None) -> dict[str, Any]:
    decision_id = str(payload_value(payload, "decisionId", "decision_id") or "").strip()
    if not decision_id:
        raise ValueError("missing_decision_id")

    requested_by = str(payload_value(payload, "requestedBy", "requested_by") or "ai").strip()
    if requested_by not in {"ai", "human", "system"}:
        raise ValueError("invalid_requested_by")

    device_id = str(
        payload_value(payload, "deviceId", "device_id") or CONFIG.switchbot_plug_device_id
    ).strip()
    if not device_id:
        raise RuntimeError("PROJECT_NAE_SWITCHBOT_PLUG_DEVICE_ID or deviceId is required")

    dry_run = bool(payload_value(payload, "dryRun", "dry_run"))
    connection = connect_db()
    try:
        existing = get_successful_watering_by_decision(connection, decision_id)
        if existing is not None:
            existing["idempotentReplay"] = True
            return existing

        decision = get_decision_row(connection, decision_id)
        if decision is None:
            raise LookupError("decision_not_found")

        plant_id = str(payload_value(payload, "plantId", "plant_id") or decision["plant_id"]).strip()
        if plant_id != decision["plant_id"]:
            raise ValueError("plant_id_does_not_match_decision")

        duration_value = payload_value(payload, "durationSec", "duration_sec")
        duration_sec = int(
            duration_value
            if duration_value is not None
            else decision["recommended_duration_sec"] or CONFIG.watering_duration_sec
        )
        ensure_watering_execution_allowed(
            connection,
            decision=decision,
            plant_id=plant_id,
            duration_sec=duration_sec,
        )

        moisture_before, _ = latest_soil_moisture(connection, plant_id)
        if dry_run:
            return {
                "eventId": None,
                "decisionId": decision_id,
                "plantId": plant_id,
                "deviceId": device_id,
                "result": "dry_run",
                "durationSec": duration_sec,
                "startedAt": None,
                "finishedAt": None,
                "moistureBefore": moisture_before,
                "moistureAfter": None,
                "measuredAfterAt": None,
                "commandPlan": ["status", "turnOn", f"sleep:{duration_sec}", "turnOff"],
                "idempotencyKey": idempotency_key,
            }

        plug_status = get_switchbot_device_status(device_id)
        power_state = switchbot_power_state(plug_status)
        if power_state == "on":
            raise RuntimeError("switchbot_plug_must_be_off_before_watering")

        now = utc_now()
        connection.execute(
            """
            UPDATE ai_decisions
            SET status = 'executing',
                updated_at = ?
            WHERE decision_id = ?
            """,
            (now, decision_id),
        )
        connection.commit()

        event_id = str(payload_value(payload, "eventId", "event_id") or uuid.uuid4())
        trigger = "manual" if requested_by == "human" else "AI"
        started_at = utc_now()
        finished_at = started_at
        result = "success"
        command_detail: dict[str, Any] = {
            "plugStatusBefore": plug_status,
            "commands": [],
            "idempotencyKey": idempotency_key,
        }

        try:
            command_detail["commands"].append(
                {"command": "turnOn", "response": send_switchbot_plug_command(device_id, "turnOn")}
            )
            time.sleep(duration_sec)
            command_detail["commands"].append(
                {"command": "turnOff", "response": send_switchbot_plug_command(device_id, "turnOff")}
            )
        except Exception as error:
            result = "fail"
            command_detail["error"] = str(error)
            try:
                command_detail["commands"].append(
                    {
                        "command": "turnOff",
                        "response": send_switchbot_plug_command(device_id, "turnOff"),
                        "recovery": True,
                    }
                )
            except Exception as recovery_error:
                command_detail["turnOffRecoveryError"] = str(recovery_error)
        finally:
            finished_at = utc_now()

        moisture_after, measured_after_at = latest_soil_moisture(connection, plant_id)
        cursor = connection.cursor()
        insert_watering_event_with_cursor(
            cursor,
            event_id=event_id,
            plant_id=plant_id,
            device_id=device_id,
            timestamp=started_at,
            duration_sec=duration_sec,
            trigger=trigger,
            decision_id=decision_id,
            result=result,
            moisture_before=moisture_before,
            moisture_after=moisture_after,
            measured_after_at=measured_after_at,
        )
        cursor.execute(
            """
            UPDATE ai_decisions
            SET status = ?,
                updated_at = ?
            WHERE decision_id = ?
            """,
            ("executed" if result == "success" else "failed", finished_at, decision_id),
        )
        insert_grow_log_with_cursor(
            cursor,
            plant_id=plant_id,
            log_kind="watering",
            actor_type="system",
            actor_id="switchbot-plug-mini",
            decision_id=decision_id,
            watering_event_id=event_id,
            summary=f"Watering {result}: Plug Mini ran for {duration_sec} sec",
            detail={
                "deviceId": device_id,
                "durationSec": duration_sec,
                "requestedBy": requested_by,
                "startedAt": started_at,
                "finishedAt": finished_at,
                "moistureBefore": moisture_before,
                "moistureAfter": moisture_after,
                "measuredAfterAt": measured_after_at,
                "switchbot": command_detail,
            },
            correlation_id=decision["correlation_id"],
        )
        connection.commit()

        return {
            "eventId": event_id,
            "decisionId": decision_id,
            "plantId": plant_id,
            "deviceId": device_id,
            "result": result,
            "startedAt": started_at,
            "finishedAt": finished_at,
            "durationSec": duration_sec,
            "trigger": trigger,
            "moistureBefore": moisture_before,
            "moistureAfter": moisture_after,
            "measuredAfterAt": measured_after_at,
            "switchbot": command_detail,
        }
    finally:
        connection.close()


def payload_value(payload: dict[str, Any], camel_key: str, snake_key: str | None = None) -> Any:
    if camel_key in payload:
        return payload[camel_key]
    if snake_key and snake_key in payload:
        return payload[snake_key]
    return None


def append_grow_log(payload: dict[str, Any]) -> dict[str, Any]:
    plant_id = str(payload_value(payload, "plantId", "plant_id") or "").strip()
    log_kind = str(payload_value(payload, "logKind", "log_kind") or "").strip()
    actor_type = str(payload_value(payload, "actorType", "actor_type") or "").strip()
    summary = str(payload.get("summary") or "").strip()

    if not plant_id:
        raise ValueError("missing_plant_id")
    if log_kind not in {"observation", "decision", "confirmation", "watering", "report", "system"}:
        raise ValueError("invalid_log_kind")
    if actor_type not in {"ai", "human", "system"}:
        raise ValueError("invalid_actor_type")
    if not summary:
        raise ValueError("missing_summary")

    detail = payload.get("detail")
    detail_json = None if detail is None else json.dumps(detail, ensure_ascii=False)
    grow_log_id = str(payload_value(payload, "growLogId", "grow_log_id") or uuid.uuid4())
    timestamp = str(payload.get("timestamp") or utc_now())
    created_at = utc_now()

    row_values = {
        "grow_log_id": grow_log_id,
        "plant_id": plant_id,
        "timestamp": timestamp,
        "log_kind": log_kind,
        "actor_type": actor_type,
        "actor_id": payload_value(payload, "actorId", "actor_id"),
        "decision_id": payload_value(payload, "decisionId", "decision_id"),
        "confirmation_id": payload_value(payload, "confirmationId", "confirmation_id"),
        "watering_event_id": payload_value(payload, "wateringEventId", "watering_event_id"),
        "summary": summary,
        "detail_json": detail_json,
        "correlation_id": payload_value(payload, "correlationId", "correlation_id"),
        "created_at": created_at,
    }

    connection = connect_db()
    try:
        connection.execute(
            """
            INSERT INTO grow_logs (
                grow_log_id, plant_id, timestamp, log_kind, actor_type, actor_id, decision_id,
                confirmation_id, watering_event_id, summary, detail_json, correlation_id, created_at
            ) VALUES (
                :grow_log_id, :plant_id, :timestamp, :log_kind, :actor_type, :actor_id, :decision_id,
                :confirmation_id, :watering_event_id, :summary, :detail_json, :correlation_id, :created_at
            )
            """,
            row_values,
        )
        connection.commit()
    finally:
        connection.close()

    return {
        "growLogId": grow_log_id,
        "plantId": plant_id,
        "timestamp": timestamp,
        "logKind": log_kind,
        "actorType": actor_type,
        "actorId": row_values["actor_id"],
        "decisionId": row_values["decision_id"],
        "confirmationId": row_values["confirmation_id"],
        "wateringEventId": row_values["watering_event_id"],
        "summary": summary,
        "detail": detail,
        "correlationId": row_values["correlation_id"],
        "createdAt": created_at,
    }


def process_pending_line_events(limit: int = 200) -> dict[str, int]:
    connection = connect_db()
    processed = 0
    ignored = 0
    duplicates = 0
    failed = 0
    try:
        rows = connection.execute(
            """
            SELECT event_id, destination, received_at, body_json
            FROM line_webhook_events
            WHERE status = 'pending'
            ORDER BY received_at ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        cursor = connection.cursor()
        for row in rows:
            try:
                event = json.loads(row["body_json"])
                route_status, route_note = route_line_event(
                    cursor=cursor,
                    event_id=row["event_id"],
                    destination=row["destination"],
                    event=event,
                    received_at=row["received_at"],
                )
                mark_line_event_status(cursor, row["event_id"], route_status, route_note)
                if route_status == "processed":
                    processed += 1
                else:
                    ignored += 1
            except sqlite3.IntegrityError:
                duplicates += 1
                mark_line_event_status(cursor, row["event_id"], "ignored", "duplicate_command")
            except Exception as error:  # pragma: no cover - defensive recovery path
                failed += 1
                mark_line_event_status(cursor, row["event_id"], "failed", f"router_error:{error}")
        connection.commit()
    finally:
        connection.close()

    return {
        "processed": processed,
        "ignored": ignored,
        "duplicates": duplicates,
        "failed": failed,
    }


class LineWebhookHandler(BaseHTTPRequestHandler):
    server_version = "ProjectNaeLineWebhook/0.1"

    def log_message(self, format: str, *args: object) -> None:
        stamp = utc_now()
        message = format % args
        sys.stderr.write(f"[{stamp}] {self.address_string()} {message}\n")

    def respond(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json_bytes(payload)
        self.send_response(status.value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def respond_html(self, status: HTTPStatus, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def respond_file(self, path: Path) -> None:
        content = path.read_bytes()
        self.send_response(HTTPStatus.OK.value)
        self.send_header("Content-Type", guess_content_type(path))
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "public, max-age=60")
        self.end_headers()
        self.wfile.write(content)

    def resolve_media_path(self, request_path: str) -> Path | None:
        if not request_path.startswith("/media/"):
            return None

        relative = unquote(request_path.removeprefix("/media/")).lstrip("/")
        if not relative:
            return None

        candidate = (CONFIG.media_root / relative).resolve()
        media_root = CONFIG.media_root.resolve()
        try:
            candidate.relative_to(media_root)
        except ValueError:
            return None
        return candidate

    def request_view_token(self, params: dict[str, list[str]]) -> str:
        authorization = self.headers.get("Authorization", "")
        if authorization.lower().startswith("bearer "):
            return authorization[7:].strip()
        return str(params.get("token", [""])[0] or "").strip()

    def require_view_auth(self, params: dict[str, list[str]]) -> bool:
        if not CONFIG.view_token:
            self.respond(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "view_token_not_configured"})
            return False
        token = self.request_view_token(params)
        if not token or not constant_time_equal(token, CONFIG.view_token):
            self.respond(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return False
        return True

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if parsed.path in {"/view", "/view/"}:
            self.respond_html(HTTPStatus.OK, VIEW_PAGE_HTML)
            return

        if parsed.path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT.value)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        media_path = self.resolve_media_path(parsed.path)
        if media_path is not None:
            if not media_path.is_file():
                self.respond(HTTPStatus.NOT_FOUND, {"error": "media_not_found"})
                return
            self.respond_file(media_path)
            return

        if parsed.path == "/health":
            self.respond(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "service": "project-nae-line-webhook-receiver",
                    "dbPath": str(CONFIG.db_path),
                    "time": utc_now(),
                },
            )
            return

        if parsed.path == "/api/view/state":
            if not self.require_view_auth(params):
                return
            plant_id = str(params.get("plantId", params.get("plant_id", [CONFIG.plant_id]))[0] or CONFIG.plant_id).strip()
            self.respond(HTTPStatus.OK, {"ok": True, "state": get_view_state(plant_id)})
            return

        if parsed.path == "/api/agent/commands/pending":
            try:
                limit = int(params.get("limit", ["20"])[0])
            except ValueError:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "invalid_limit"})
                return
            limit = min(max(limit, 1), 100)
            self.respond(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "items": fetch_pending_commands(limit),
                },
            )
            return

        if parsed.path == "/api/agent/state/latest":
            plant_id = str(params.get("plantId", params.get("plant_id", ["default"]))[0] or "default").strip()
            self.respond(HTTPStatus.OK, {"ok": True, "state": get_latest_state(plant_id)})
            return

        self.respond(HTTPStatus.NOT_FOUND, {"error": "not_found"})
        return

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if parsed.path == "/api/view/capture":
            if not self.require_view_auth(params):
                return
            content_length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(content_length) if content_length else b"{}"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "payload_must_be_object"})
                return
            plant_id = str(payload.get("plantId") or payload.get("plant_id") or CONFIG.plant_id).strip()
            if not plant_id:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "missing_plant_id"})
                return
            try:
                captured = run_view_camera_capture(plant_id)
                state = get_view_state(plant_id)
            except subprocess.TimeoutExpired:
                self.respond(HTTPStatus.GATEWAY_TIMEOUT, {"error": "camera_capture_timeout"})
                return
            except Exception as error:
                self.respond(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "camera_capture_failed", "detail": str(error)})
                return
            self.respond(HTTPStatus.OK, {"ok": True, "captured": captured, "state": state})
            return

        if parsed.path == "/api/agent/commands/status":
            content_length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(content_length)
            try:
                payload = json.loads(body.decode("utf-8"))
            except json.JSONDecodeError:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                return

            command_id = str(payload.get("commandId") or "")
            status = str(payload.get("status") or "")
            processed_by = str(payload.get("processedBy") or "openclaw")
            note = payload.get("note")

            if status not in {"acked", "completed", "ignored", "failed"}:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "invalid_status"})
                return
            if not command_id:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "missing_command_id"})
                return

            updated = update_command_status(command_id, status, processed_by, None if note is None else str(note))
            if updated is None:
                self.respond(HTTPStatus.NOT_FOUND, {"error": "command_not_found"})
                return

            self.respond(HTTPStatus.OK, {"ok": True, "item": updated})
            return

        if parsed.path == "/api/agent/grow-logs":
            content_length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(content_length)
            try:
                payload = json.loads(body.decode("utf-8"))
            except json.JSONDecodeError:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "payload_must_be_object"})
                return

            try:
                item = append_grow_log(payload)
            except ValueError as error:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            except sqlite3.IntegrityError as error:
                self.respond(HTTPStatus.CONFLICT, {"error": "grow_log_integrity_error", "detail": str(error)})
                return

            self.respond(HTTPStatus.CREATED, {"ok": True, "growLogId": item["growLogId"], "item": item})
            return

        if parsed.path == "/api/agent/decisions/watering":
            content_length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(content_length)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "payload_must_be_object"})
                return

            try:
                decision = decide_watering(payload)
            except ValueError as error:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            except sqlite3.IntegrityError as error:
                self.respond(HTTPStatus.CONFLICT, {"error": "decision_integrity_error", "detail": str(error)})
                return

            self.respond(HTTPStatus.CREATED, {"ok": True, **decision})
            return

        if parsed.path == "/api/agent/confirmations":
            content_length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(content_length)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "payload_must_be_object"})
                return

            try:
                item = request_human_confirmation(payload, self.headers.get("Idempotency-Key"))
            except LookupError as error:
                self.respond(HTTPStatus.NOT_FOUND, {"error": str(error)})
                return
            except ValueError as error:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", errors="replace")
                self.respond(
                    HTTPStatus.BAD_GATEWAY,
                    {"error": "line_push_failed", "status": error.code, "detail": detail},
                )
                return
            except RuntimeError as error:
                self.respond(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(error)})
                return
            except sqlite3.IntegrityError as error:
                self.respond(HTTPStatus.CONFLICT, {"error": "confirmation_integrity_error", "detail": str(error)})
                return

            status = HTTPStatus.OK if item.get("idempotentReplay") else HTTPStatus.CREATED
            self.respond(status, {"ok": True, **item})
            return

        if parsed.path == "/api/agent/watering/execute":
            content_length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(content_length)
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                self.respond(HTTPStatus.BAD_REQUEST, {"error": "payload_must_be_object"})
                return

            try:
                item = execute_watering(payload, self.headers.get("Idempotency-Key"))
            except LookupError as error:
                self.respond(HTTPStatus.NOT_FOUND, {"error": str(error)})
                return
            except ValueError as error:
                self.respond(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", errors="replace")
                self.respond(
                    HTTPStatus.BAD_GATEWAY,
                    {"error": "switchbot_http_error", "status": error.code, "detail": detail},
                )
                return
            except RuntimeError as error:
                self.respond(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(error)})
                return
            except sqlite3.IntegrityError as error:
                self.respond(HTTPStatus.CONFLICT, {"error": "watering_integrity_error", "detail": str(error)})
                return

            if item.get("idempotentReplay"):
                status = HTTPStatus.OK
            elif item.get("result") == "fail":
                status = HTTPStatus.BAD_GATEWAY
            else:
                status = HTTPStatus.CREATED
            self.respond(status, {"ok": item.get("result") in {"success", "dry_run"} or item.get("idempotentReplay"), **item})
            return

        if parsed.path != "/api/line/webhook":
            self.respond(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return

        authorization = self.headers.get("Authorization", "")
        expected_auth = f"Bearer {CONFIG.forward_token}"
        if not authorization or not constant_time_equal(authorization, expected_auth):
            self.respond(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(content_length)
        received_at = self.headers.get("X-Project-Nae-Received-At", "")
        delivery_id = self.headers.get("X-Project-Nae-Delivery-Id", "")

        if not received_at or not delivery_id:
            self.respond(HTTPStatus.BAD_REQUEST, {"error": "missing_delivery_headers"})
            return

        if CONFIG.signing_secret:
            signature = self.headers.get("X-Project-Nae-Signature", "")
            expected_signature = compute_signature(CONFIG.signing_secret, received_at, body)
            if not signature or not constant_time_equal(signature, expected_signature):
                self.respond(HTTPStatus.UNAUTHORIZED, {"error": "invalid_signature"})
                return

        try:
            payload = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError:
            self.respond(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
            return

        events = payload.get("events") or []
        if not isinstance(events, list):
            self.respond(HTTPStatus.BAD_REQUEST, {"error": "events_must_be_list"})
            return

        headers_json = json.dumps({key.lower(): value for key, value in self.headers.items()}, ensure_ascii=False)
        accepted = 0
        duplicates = 0

        connection = connect_db()
        try:
            cursor = connection.cursor()
            for event in events:
                if not isinstance(event, dict):
                    continue

                line_event_id = event.get("webhookEventId")
                event_id = str(uuid.uuid4())
                row_delivery_id = line_event_id or f"{delivery_id}:{accepted + duplicates}"

                try:
                    cursor.execute(
                        """
                        INSERT INTO line_webhook_events (
                            event_id,
                            delivery_id,
                            line_event_id,
                            destination,
                            event_type,
                            source_type,
                            received_at,
                            body_json,
                            headers_json,
                            status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                        """,
                        (
                            event_id,
                            row_delivery_id,
                            line_event_id,
                            payload.get("destination"),
                            event.get("type"),
                            (event.get("source") or {}).get("type"),
                            received_at,
                            json.dumps(event, ensure_ascii=False),
                            headers_json,
                        ),
                    )
                    route_status, route_note = route_line_event(
                        cursor=cursor,
                        event_id=event_id,
                        destination=payload.get("destination"),
                        event=event,
                        received_at=received_at,
                    )
                    mark_line_event_status(cursor, event_id, route_status, route_note)
                    accepted += 1
                except sqlite3.IntegrityError:
                    duplicates += 1

            connection.commit()
        finally:
            connection.close()

        self.respond(
            HTTPStatus.ACCEPTED,
            {
                "ok": True,
                "accepted": accepted,
                "duplicates": duplicates,
                "deliveryId": delivery_id,
                "receivedAt": received_at,
            },
        )


def main() -> int:
    CONFIG.validate()
    connection = connect_db()
    connection.close()
    backlog_summary = process_pending_line_events()
    server = ThreadingHTTPServer((CONFIG.host, CONFIG.port), LineWebhookHandler)
    print(
        json.dumps(
            {
                "level": "info",
                "message": "line_webhook_receiver_started",
                "host": CONFIG.host,
                "port": CONFIG.port,
                "dbPath": str(CONFIG.db_path),
                "backlogSummary": backlog_summary,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
