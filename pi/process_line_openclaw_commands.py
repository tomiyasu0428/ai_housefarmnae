#!/usr/bin/env python3
"""Process queued LINE commands with OpenClaw and send LINE replies."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import line_webhook_receiver as nae


BRIDGE_NAME = "openclaw-line-bridge"
DEFAULT_MAX_REPLY_CHARS = 1200
ALLOWED_GROW_LOG_KINDS = {"observation", "decision", "confirmation", "watering", "report", "system"}
ALLOWED_ACTOR_TYPES = {"ai", "human", "system"}
MAX_EXTRACTED_GROW_LOGS = 4
MAX_ACTIONS = 6
ALLOWED_ACTION_TYPES = {
    "reply",
    "append_grow_log",
    "capture_image",
    "read_sensor",
    "send_status_summary",
    "request_watering_confirmation",
}
DISALLOWED_ACTION_TYPES = {
    "execute_watering",
    "switchbot_plug_on",
    "switchbot_plug_off",
    "delete_logs",
    "change_settings",
}
SOWING_EVENT_TYPES = {"sowing", "seed_sowing", "播種", "種まき"}
GERMINATION_EVENT_TYPES = {"germination", "sprouting", "発芽"}
GERMINATION_PHASES = {"germinated", "sprouted", "発芽済み"}
GERMINATION_TARGET_TEMP_SUM_C = 100.0
GERMINATION_TARGET_TEMP_SUM_LOWER_C = 80.0
GERMINATION_TARGET_TEMP_SUM_UPPER_C = 120.0
GERMINATION_RECENT_DAYS = 3
GERMINATION_OUTCOME_LIMIT = 5
KNOWN_PLANTS = {
    "basil-001": {
        "label": "バジル",
        "soilSensor": False,
        "soilSensorNote": "土壌水分センサーは未設置",
    },
    "strawberry-001": {
        "label": "イチゴ",
        "soilSensor": True,
        "soilSensorNote": "土壌水分センサーあり",
        "soilCalibrationStatus": "tentative",
    },
}
CAMERA_ENV_KEYS = {
    "PROJECT_NAE_PLANT_ID",
    "PROJECT_NAE_CAMERA_DEVICE",
    "PROJECT_NAE_CAMERA_INPUT_FORMAT",
    "PROJECT_NAE_CAPTURE_WIDTH",
    "PROJECT_NAE_CAPTURE_HEIGHT",
    "PROJECT_NAE_IMAGE_CROP_X",
    "PROJECT_NAE_IMAGE_CROP_Y",
    "PROJECT_NAE_IMAGE_CROP_WIDTH",
    "PROJECT_NAE_IMAGE_CROP_HEIGHT",
    "PROJECT_NAE_RESIZED_WIDTH",
    "PROJECT_NAE_IMAGE_PROCESSOR",
    "PROJECT_NAE_OPENCV_CLAHE_CLIP_LIMIT",
    "PROJECT_NAE_OPENCV_SHARPEN_AMOUNT",
    "PROJECT_NAE_OPENCV_JPEG_QUALITY",
    "PROJECT_NAE_ANALYSIS_VERSION",
    "PROJECT_NAE_CAMERA_ANGLE",
    "PROJECT_NAE_CAMERA_NAME",
    "PROJECT_NAE_RTSP_TRANSPORT",
    "PROJECT_NAE_FFMPEG_BIN",
    "PROJECT_NAE_IMAGE_UPLOAD_URL",
    "PROJECT_NAE_IMAGE_UPLOAD_TOKEN",
    "PROJECT_NAE_IMAGE_UPLOAD_TIMEOUT_SEC",
}


class BridgeConfig:
    def __init__(self) -> None:
        self.openclaw_bin = os.getenv("PROJECT_NAE_OPENCLAW_BIN", "openclaw").strip() or "openclaw"
        self.openclaw_agent = os.getenv("PROJECT_NAE_OPENCLAW_AGENT", "main").strip() or "main"
        self.openclaw_timeout_sec = int(os.getenv("PROJECT_NAE_OPENCLAW_TIMEOUT_SEC", "180"))
        self.camera_capture_timeout_sec = int(os.getenv("PROJECT_NAE_CAMERA_CAPTURE_TIMEOUT_SEC", "60"))
        self.sensor_capture_timeout_sec = int(os.getenv("PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC", "15")) + 10
        self.max_per_run = int(os.getenv("PROJECT_NAE_LINE_COMMAND_MAX_PER_RUN", "3"))
        self.max_reply_chars = int(os.getenv("PROJECT_NAE_LINE_COMMAND_MAX_REPLY_CHARS", str(DEFAULT_MAX_REPLY_CHARS)))
        self.intent_confidence_threshold = float(
            os.getenv("PROJECT_NAE_OPENCLAW_INTENT_CONFIDENCE_THRESHOLD", "0.65")
        )
        self.dry_run = os.getenv("PROJECT_NAE_LINE_COMMAND_DRY_RUN", "0").strip() == "1"

    def validate(self) -> None:
        if self.openclaw_timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_OPENCLAW_TIMEOUT_SEC must be > 0")
        if self.camera_capture_timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_CAMERA_CAPTURE_TIMEOUT_SEC must be > 0")
        if self.sensor_capture_timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC must produce a positive timeout")
        if self.max_per_run <= 0:
            raise RuntimeError("PROJECT_NAE_LINE_COMMAND_MAX_PER_RUN must be > 0")
        if self.max_reply_chars <= 0:
            raise RuntimeError("PROJECT_NAE_LINE_COMMAND_MAX_REPLY_CHARS must be > 0")
        if not 0 <= self.intent_confidence_threshold <= 1:
            raise RuntimeError("PROJECT_NAE_OPENCLAW_INTENT_CONFIDENCE_THRESHOLD must be between 0 and 1")


CONFIG = BridgeConfig()


def load_json_field(value: str | None) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def command_row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["requires_confirmation"] = bool(item["requires_confirmation"])
    item["payload"] = load_json_field(item.pop("payload_json")) or {}
    return item


def claim_pending_commands(limit: int) -> list[dict[str, Any]]:
    now = nae.utc_now()
    connection = nae.connect_db()
    try:
        cursor = connection.cursor()
        rows = cursor.execute(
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

        claimed: list[dict[str, Any]] = []
        for row in rows:
            cursor.execute(
                """
                UPDATE agent_command_queue
                SET status = 'acked',
                    updated_at = ?,
                    acked_at = COALESCE(acked_at, ?),
                    processed_by = ?,
                    process_note = ?
                WHERE command_id = ?
                  AND status = 'pending'
                """,
                (now, now, BRIDGE_NAME, "claimed for OpenClaw reply", row["command_id"]),
            )
            if cursor.rowcount == 1:
                claimed.append(command_row_to_item(row))
        connection.commit()
        return claimed
    finally:
        connection.close()


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def whole_days_since(start: datetime, end: datetime | None = None) -> int:
    reference = end or datetime.now(timezone.utc)
    return max(0, (reference.astimezone().date() - start.astimezone().date()).days)


def local_iso(value: datetime | str | None) -> str | None:
    parsed = parse_timestamp(value if isinstance(value, str) else None) if not isinstance(value, datetime) else value
    if parsed is None:
        return None
    return parsed.astimezone().replace(microsecond=0).isoformat()


def local_date(value: datetime | str | None) -> str | None:
    parsed = parse_timestamp(value if isinstance(value, str) else None) if not isinstance(value, datetime) else value
    if parsed is None:
        return None
    return parsed.astimezone().date().isoformat()


def local_time_label(value: datetime | str | None) -> str | None:
    parsed = parse_timestamp(value if isinstance(value, str) else None) if not isinstance(value, datetime) else value
    if parsed is None:
        return None
    return parsed.astimezone().strftime("%H:%M")


def is_sowing_detail(detail: Any) -> bool:
    if not isinstance(detail, dict):
        return False
    event_type = str(detail.get("eventType") or detail.get("event_type") or "").strip().lower()
    phase = str(detail.get("phase") or "").strip().lower()
    if event_type in SOWING_EVENT_TYPES:
        return True
    return phase in {"sown", "seeded", "播種済み", "種まき済み"}


def is_germination_detail(detail: Any) -> bool:
    if not isinstance(detail, dict):
        return False
    event_type = str(detail.get("eventType") or detail.get("event_type") or "").strip().lower()
    phase = str(detail.get("phase") or "").strip().lower()
    return event_type in GERMINATION_EVENT_TYPES or phase in GERMINATION_PHASES


def optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def fetch_germination_outcomes(
    connection: sqlite3.Connection,
    crop: str,
    limit: int = GERMINATION_OUTCOME_LIMIT,
) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT plant_id, timestamp, summary, detail_json
        FROM grow_logs
        WHERE log_kind = 'observation'
        ORDER BY timestamp DESC
        LIMIT 200
        """
    ).fetchall()

    outcomes: list[dict[str, Any]] = []
    for row in rows:
        detail = load_json_field(row["detail_json"]) or {}
        if not is_germination_detail(detail):
            continue
        detail_crop = str(detail.get("crop") or "").strip().lower()
        if crop and detail_crop and detail_crop != crop.lower():
            continue
        temperature_sum = optional_float(
            detail.get("temperatureSumAtGerminationCelsiusDays")
            or detail.get("observedCelsiusDaysAtGermination")
            or detail.get("observedCelsiusDays")
        )
        outcomes.append(
            {
                "plantId": row["plant_id"],
                "recordedAt": row["timestamp"],
                "observedLocalDate": detail.get("germinatedOnLocalDate") or detail.get("observedLocalDate"),
                "daysSinceSowing": detail.get("daysSinceSowing"),
                "temperatureSumAtGerminationCelsiusDays": (
                    round(temperature_sum, 1) if temperature_sum is not None else None
                ),
                "summary": row["summary"],
            }
        )
        if len(outcomes) >= limit:
            break
    return outcomes


def load_sowing_context(connection: sqlite3.Connection, plant_id: str) -> dict[str, Any] | None:
    rows = connection.execute(
        """
        SELECT grow_log_id, timestamp, summary, detail_json
        FROM grow_logs
        WHERE plant_id = ?
          AND log_kind IN ('observation', 'watering')
        ORDER BY timestamp ASC
        """,
        (plant_id,),
    ).fetchall()
    for row in rows:
        detail = load_json_field(row["detail_json"]) or {}
        if not is_sowing_detail(detail):
            continue
        sown_at = parse_timestamp(str(detail.get("sownAt") or detail.get("sown_at") or row["timestamp"]))
        if not sown_at:
            continue
        return {
            "growLogId": row["grow_log_id"],
            "sownAt": sown_at.isoformat().replace("+00:00", "Z"),
            "sownLocalDate": local_date(sown_at),
            "daysSinceSowing": whole_days_since(sown_at),
            "summary": row["summary"],
        }
    return None


def fetch_germination_context(
    connection: sqlite3.Connection,
    plant_id: str,
    sowing_context: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not sowing_context:
        return None
    sown_at = parse_timestamp(str(sowing_context.get("sownAt") or ""))
    if sown_at is None:
        return None
    historical_outcomes = fetch_germination_outcomes(connection, "basil")

    rows = connection.execute(
        """
        SELECT timestamp, temperature
        FROM sensor_logs
        WHERE plant_id = ?
          AND temperature IS NOT NULL
          AND timestamp >= ?
        ORDER BY timestamp ASC
        """,
        (plant_id, sown_at.isoformat().replace("+00:00", "Z")),
    ).fetchall()

    daily_temps: dict[str, list[float]] = {}
    for row in rows:
        observed_at = parse_timestamp(row["timestamp"])
        if observed_at is None:
            continue
        try:
            temperature = float(row["temperature"])
        except (TypeError, ValueError):
            continue
        local_day = observed_at.astimezone().date().isoformat()
        daily_temps.setdefault(local_day, []).append(temperature)

    if not daily_temps:
        return {
            "modelVersion": "basil-germination-temperature-sum-v1",
            "method": "simple_temperature_sum",
            "targetCelsiusDays": GERMINATION_TARGET_TEMP_SUM_C,
            "targetRangeCelsiusDays": [
                GERMINATION_TARGET_TEMP_SUM_LOWER_C,
                GERMINATION_TARGET_TEMP_SUM_UPPER_C,
            ],
            "historicalOutcomes": historical_outcomes,
            "status": "insufficient_temperature_data",
            "note": "播種後の温度データがまだないため発芽予測は保留。",
        }

    daily: list[dict[str, Any]] = []
    observed_temp_sum = 0.0
    for day, values in sorted(daily_temps.items()):
        avg_temperature = sum(values) / len(values)
        observed_temp_sum += avg_temperature
        daily.append(
            {
                "date": day,
                "avgTemperatureC": round(avg_temperature, 1),
                "temperatureCelsiusDays": round(avg_temperature, 1),
                "readingCount": len(values),
            }
        )

    recent_temp_sums = [
        item["temperatureCelsiusDays"]
        for item in daily[-GERMINATION_RECENT_DAYS:]
        if item["temperatureCelsiusDays"] > 0
    ]
    projected_daily_temp_sum = (sum(recent_temp_sums) / len(recent_temp_sums)) if recent_temp_sums else 0.0

    def days_until(target_value: float, observed_value: float, projected_daily_value: float) -> int | None:
        remaining = max(0.0, target_value - observed_value)
        if remaining <= 0:
            return 0
        if projected_daily_value <= 0:
            return None
        return int((remaining + projected_daily_value - 0.000001) // projected_daily_value)

    lower_days = days_until(
        GERMINATION_TARGET_TEMP_SUM_LOWER_C,
        observed_temp_sum,
        projected_daily_temp_sum,
    )
    target_days = days_until(
        GERMINATION_TARGET_TEMP_SUM_C,
        observed_temp_sum,
        projected_daily_temp_sum,
    )
    upper_days = days_until(
        GERMINATION_TARGET_TEMP_SUM_UPPER_C,
        observed_temp_sum,
        projected_daily_temp_sum,
    )
    status = "approaching" if observed_temp_sum >= GERMINATION_TARGET_TEMP_SUM_LOWER_C else "warming"
    if observed_temp_sum >= GERMINATION_TARGET_TEMP_SUM_UPPER_C:
        status = "expected_any_time"

    return {
        "modelVersion": "basil-germination-temperature-sum-v1",
        "method": "simple_temperature_sum",
        "targetCelsiusDays": GERMINATION_TARGET_TEMP_SUM_C,
        "targetRangeCelsiusDays": [
            GERMINATION_TARGET_TEMP_SUM_LOWER_C,
            GERMINATION_TARGET_TEMP_SUM_UPPER_C,
        ],
        "observedCelsiusDays": round(observed_temp_sum, 1),
        "remainingToTargetCelsiusDays": round(max(0.0, GERMINATION_TARGET_TEMP_SUM_C - observed_temp_sum), 1),
        "projectedDailyCelsiusDays": round(projected_daily_temp_sum, 1),
        "estimatedDaysRemaining": target_days,
        "estimatedDaysRemainingRange": [lower_days, upper_days],
        "status": status,
        "daily": daily,
        "historicalOutcomes": historical_outcomes,
        "note": "SwitchBotの室温の日平均を単純合算した仮説。発芽は本来、培地温の影響を強く受ける。",
    }


def load_recent_context(plant_id: str) -> dict[str, Any]:
    connection = nae.connect_db()
    try:
        sowing_context = load_sowing_context(connection, plant_id)
        germination_context = fetch_germination_context(connection, plant_id, sowing_context)
        decisions = connection.execute(
            """
            SELECT decision_id, decision_type, status, confidence, recommended_duration_sec,
                   created_at, rationale_text
            FROM ai_decisions
            WHERE plant_id = ?
            ORDER BY created_at DESC
            LIMIT 5
            """,
            (plant_id,),
        ).fetchall()
        grow_logs = connection.execute(
            """
            SELECT grow_log_id, timestamp, log_kind, actor_type, summary
            FROM grow_logs
            WHERE plant_id = ?
            ORDER BY timestamp DESC
            LIMIT 8
            """,
            (plant_id,),
        ).fetchall()
    finally:
        connection.close()

    return {
        "latestState": nae.get_latest_state(plant_id),
        "sowing": sowing_context,
        "germination": germination_context,
        "recentDecisions": [dict(row) for row in decisions],
        "recentGrowLogs": [dict(row) for row in grow_logs],
    }


def build_openclaw_prompt(command: dict[str, Any], context: dict[str, Any]) -> str:
    prompt_payload = {
        "command": {
            "commandId": command["command_id"],
            "commandType": command["command_type"],
            "plantId": command["plant_id"],
            "text": command["command_text"],
            "normalizedText": command["normalized_text"],
            "createdAt": command["created_at"],
            "localCreatedAt": local_iso(command["created_at"]),
            "localCreatedDate": local_date(command["created_at"]),
            "payload": command["payload"],
        },
        "localNow": datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "localDate": datetime.now().astimezone().date().isoformat(),
        "context": context,
    }
    return "\n".join(
        [
            "あなたはProject Naeの栽培AIエージェントです。",
            "LINEで届いたユーザーの質問に返信し、栽培日誌として保存すべき事実があれば構造化してください。",
            "必要な場合は、Piに実行してほしい安全なactionも構造化してください。",
            "",
            "制約:",
            "- 出力はJSONオブジェクトだけにしてください。Markdown、前置き、コードフェンスは禁止です。",
            "- JSONには必ず reply / actions / growLogs を含めてください。",
            "- reply は日本語で短く実用的に、最大700文字程度。",
            "- actions は配列。実行すべきことがなければ []。",
            "- actions は最大6件。",
            "- actions[].type は reply / append_grow_log / capture_image / read_sensor / send_status_summary / request_watering_confirmation のみ。",
            "- append_grow_log action は growLogs と同じ内容を action に入れてよいです。",
            "- ユーザーが今の画像を求めたら capture_image を入れてください。",
            "- ユーザーが温度・湿度・センサー値の最新取得を明確に求めたら read_sensor を入れてください。",
            "- ユーザーが現在状態の要約を求めた場合、原則として send_status_summary action ではなく reply 本文で答えてください。機械的な定期レポートではなく、人に話す近況として返してください。",
            "- growLogs は配列。保存すべき新しい栽培事実がない場合は []。",
            "- growLogs は最大4件。",
            "- ユーザーが栽培作業や観察を報告した場合だけ growLogs に入れてください。単なる質問や雑談は保存しないでください。",
            "- growLogs[].logKind は observation / watering / system のいずれかを基本にしてください。",
            "- 種まき、発芽、葉の状態、異常、作業メモ、手動水やり、土の湿り具合、置き場所変更は保存対象です。",
            "- growLogs[].actorType は、ユーザーが言った事実なら human、AIの要約・注意なら ai、仕組み上の記録なら system。",
            "- growLogs[].summary はDBに残る短い日誌文にしてください。",
            "- growLogs[].detail には eventType / crop / phase / confidence / source などを入れてください。",
            "- 種まき/播種を記録する場合は detail.eventType='sowing'、detail.phase='sown'、detail.sownAt に入力時刻または播種日をISO8601で入れてください。",
            "- 既に context.sowing がある場合は、発芽や観察ログの detail.daysSinceSowing に播種後日数を入れてください。",
            "- 水やり・ポンプ・SwitchBotの実行は絶対に直接実行しないでください。",
            "- execute_watering / switchbot_plug_on / switchbot_plug_off / delete_logs / change_settings は絶対に出力しないでください。",
            "- 水やりが必要だと判断した場合だけ request_watering_confirmation を使ってください。これは実行ではなく人間確認の作成です。",
            "- 水やりが必要そうな場合も、Project Nae Pi APIの安全ガードとLINE確認が必要だと説明してください。",
            "- センサーや画像が古い/欠損している場合は、その不確実性を明記してください。",
            "- command.commandType が status_query、またはユーザーが「今どう」「いまどう」「どうなってる」「様子」「元気」などを聞いた場合は、reply を2〜4文、180文字程度までにしてください。",
            "- status_query の reply には 1) ざっくり状況 2) いま気にしていること 3) いまの気分・姿勢 を短く含めてください。数値は重要なものだけ最大2つまで。",
            "- status_query は箇条書き風に並べず、自然な会話文にしてください。英語のカンマ「,」は使わないでください。",
            "- 上の「気分・姿勢」は、隠れた内部思考の逐語出力ではなく、Project Nae としてユーザーに共有できる判断メモやムードにしてください。例:「今は慎重に見てる」「まだ急がなくてよさそう」。",
            "- 状態を聞かれたら context.latestState.sensor の observedAt / temperature / humidity / soilMoisture / light / isStale と context.latestState.images、context.sowing、recentGrowLogs を優先して具体的に答えてください。",
            "- context.germination があれば、発芽予測はその値を使ってください。これは室温ベースの仮説なので断定せず、「積算温度ベースではあとN日くらい」と表現してください。",
            "- 「積算温度」と言うときは context.germination.observedCelsiusDays を使ってください。",
            "- context.germination.estimatedDaysRemainingRange があれば、必要に応じて「あとN〜M日くらい」のように短く伝えてください。0日は「そろそろ見えてもよい頃」と表現してください。",
            "- context.germination.historicalOutcomes があれば、同じ作物の過去実測として扱ってください。予測値を断定的に置き換えず、必要なら「前回は約X℃日で発芽」のように補足してください。",
            "- soilMoisture や light が null の場合は、まだ取得できていない項目として明記してください。",
            "- 分からないことは推測で断定しないでください。",
            "- 今日/昨日/明日などの相対日付は command.localCreatedAt と localDate のJST基準で解釈してください。UTC日付を今日として扱わないでください。",
            "- context.sowing.daysSinceSowing はJSTの暦日で計算済みです。播種が昨日なら「昨日播種」「播種後1日目」と表現してください。",
            "",
            "出力形式:",
            json.dumps(
                {
                    "reply": "LINEへ送る返事",
                    "actions": [
                        {
                            "type": "append_grow_log",
                            "reason": "ユーザーが播種完了を報告したため",
                            "logKind": "observation",
                            "actorType": "human",
                            "summary": "バジルの種まき完了。土を軽く湿らせた。",
                            "detail": {
                                "eventType": "sowing",
                                "crop": "basil",
                                "phase": "sown",
                                "sownAt": "2026-04-10T12:00:00Z",
                                "daysSinceSowing": 0,
                                "source": "line",
                                "confidence": 0.95,
                            },
                        },
                        {
                            "type": "read_sensor",
                            "reason": "ユーザーが最新の温湿度を求めたため",
                        },
                    ],
                    "growLogs": [
                        {
                            "logKind": "observation",
                            "actorType": "human",
                            "summary": "バジルの種まき完了。土を軽く湿らせた。",
                            "detail": {
                                "eventType": "sowing",
                                "crop": "basil",
                                "phase": "sown",
                                "sownAt": "2026-04-10T12:00:00Z",
                                "daysSinceSowing": 0,
                                "source": "line",
                                "confidence": 0.95,
                            },
                        }
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            "",
            "入力:",
            json.dumps(prompt_payload, ensure_ascii=False, indent=2),
        ]
    )


def trim_reply(text: str, max_chars: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(0, max_chars - 1)].rstrip() + "…"


def contains_any(text: str, keywords: set[str]) -> bool:
    return any(keyword in text for keyword in keywords)


def is_camera_snapshot_request(command: dict[str, Any]) -> bool:
    text = str(command.get("normalized_text") or command.get("command_text") or "").lower()
    image_words = {"画像", "写真", "カメラ", "photo", "image", "picture"}
    request_words = {
        "見せて",
        "見して",
        "みせて",
        "みして",
        "送って",
        "おくって",
        "撮って",
        "とって",
        "撮影",
        "撮る",
        "とる",
        "今",
        "いま",
        "現在",
    }
    return contains_any(text, image_words) and contains_any(text, request_words)


def is_mobile_view_url_request(command: dict[str, Any]) -> bool:
    text = str(command.get("normalized_text") or command.get("command_text") or "").lower()
    view_words = {"閲覧", "画面", "ページ", "リンク", "url", "URL", "スマホ", "web", "Web", "ブラウザ"}
    request_words = {"送って", "おくって", "教えて", "ちょうだい", "見たい", "見れる", "見られる", "開く", "ひらく"}
    return contains_any(text, view_words) and contains_any(text, request_words)


def should_classify_intent_with_openclaw(command: dict[str, Any]) -> bool:
    command_type = str(command.get("command_type") or "")
    if command_type in {"confirmation_response", "completion_report", "memo", "action_request"}:
        return False

    text = str(command.get("normalized_text") or command.get("command_text") or "").lower()
    visual_cues = {
        "画像",
        "写真",
        "カメラ",
        "映像",
        "見せ",
        "みせ",
        "見たい",
        "みたい",
        "送っ",
        "おくっ",
        "撮",
        "とって",
        "とる",
        "様子",
        "ようす",
        "今の",
        "いまの",
        "現在の",
        "photo",
        "image",
        "picture",
        "camera",
    }
    return contains_any(text, visual_cues)


def discover_public_base_url() -> str | None:
    configured = os.getenv("PROJECT_NAE_PUBLIC_BASE_URL", "").strip()
    if configured:
        return configured.rstrip("/")
    log_path = Path(
        os.getenv(
            "PROJECT_NAE_CLOUDFLARED_LOG_PATH",
            str(nae.CONFIG.base_dir / "logs" / "cloudflared-quick-tunnel.log"),
        )
    ).expanduser()
    if not log_path.is_file():
        return None
    text = log_path.read_text(encoding="utf-8", errors="ignore")
    matches = re.findall(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", text)
    if not matches:
        return None
    return matches[-1].rstrip("/")


def build_public_media_url(local_path: str | None) -> str | None:
    if not local_path:
        return None
    base_url = discover_public_base_url()
    if not base_url:
        return None
    candidate = Path(local_path).expanduser().resolve()
    media_root = nae.CONFIG.media_root.resolve()
    try:
        relative = candidate.relative_to(media_root)
    except ValueError:
        return None
    encoded_relative = "/".join(urllib.parse.quote(part) for part in relative.parts)
    return f"{base_url}/media/{encoded_relative}"


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


def camera_env_path_for_plant(plant_id: str) -> Path | None:
    safe_name = re.sub(r"[^A-Za-z0-9]", "_", plant_id).upper()
    configured = os.getenv(f"PROJECT_NAE_CAMERA_CAPTURE_ENV_{safe_name}", "").strip()
    if configured:
        return Path(configured).expanduser()

    candidate = nae.CONFIG.base_dir / "config" / f"camera-capture-{plant_id}.env"
    if candidate.is_file():
        return candidate

    fallback = nae.CONFIG.base_dir / "config" / "camera-capture.env"
    if fallback.is_file():
        return fallback

    return None


def build_mobile_view_url(command: dict[str, Any]) -> str:
    base_url = discover_public_base_url()
    if not base_url:
        raise RuntimeError("PROJECT_NAE_PUBLIC_BASE_URL or cloudflared quick tunnel URL is required")
    if not nae.CONFIG.view_token:
        raise RuntimeError("PROJECT_NAE_VIEW_TOKEN is required")
    query = urllib.parse.urlencode(
        {
            "token": nae.CONFIG.view_token,
            "plantId": command["plant_id"],
        }
    )
    return f"{base_url}/view?{query}"


def build_mobile_view_reply(command: dict[str, Any], view_url: str) -> str:
    label = KNOWN_PLANTS.get(command["plant_id"], {}).get("label") or command["plant_id"]
    return "\n".join(
        [
            f"{label}の閲覧ページです。",
            view_url,
            "",
            "開くと最新画像、温湿度、土壌水分、撮影ボタンを確認できます。",
        ]
    )


def capture_usb_camera(command: dict[str, Any]) -> dict[str, Any]:
    env = os.environ.copy()
    plant_id = command["plant_id"]
    camera_env_path = camera_env_path_for_plant(plant_id)
    if camera_env_path is not None:
        for key in CAMERA_ENV_KEYS:
            env.pop(key, None)
        env.update(parse_env_file(camera_env_path))
    env["PROJECT_NAE_PLANT_ID"] = plant_id
    script_path = nae.CONFIG.base_dir / "services" / "capture_usb_camera.py"
    completed = subprocess.run(
        [sys.executable, str(script_path), "--plant-id", plant_id],
        cwd=str(nae.CONFIG.base_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=CONFIG.camera_capture_timeout_sec,
        check=False,
    )
    stdout = completed.stdout.strip()
    stderr = completed.stderr.strip()
    raw = stdout or stderr
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        parsed = {"rawOutput": raw}
    if completed.returncode != 0 or not parsed.get("ok"):
        raise RuntimeError(str(parsed.get("error") or stderr or stdout or "camera capture failed"))
    return parsed


def capture_switchbot_sensor(command: dict[str, Any]) -> dict[str, Any]:
    env = os.environ.copy()
    env["PROJECT_NAE_PLANT_ID"] = command["plant_id"]
    script_path = nae.CONFIG.base_dir / "services" / "capture_switchbot_reading.py"
    completed = subprocess.run(
        [sys.executable, str(script_path), "--plant-id", command["plant_id"]],
        cwd=str(nae.CONFIG.base_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=CONFIG.sensor_capture_timeout_sec,
        check=False,
    )
    stdout = completed.stdout.strip()
    stderr = completed.stderr.strip()
    raw = stdout or stderr
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        parsed = {"rawOutput": raw}
    if completed.returncode != 0 or not parsed.get("ok"):
        raise RuntimeError(str(parsed.get("error") or stderr or stdout or "sensor capture failed"))
    return parsed


def format_sensor_summary(sensor: dict[str, Any] | None) -> str:
    if not isinstance(sensor, dict) or not sensor:
        return "センサー値はまだ取得できていません。"

    observed_at = sensor.get("observedAt") or sensor.get("timestamp") or "時刻不明"
    values: list[str] = []
    temperature = sensor.get("temperature")
    humidity = sensor.get("humidity")
    soil_moisture = sensor.get("soilMoisture")
    light = sensor.get("light")
    if temperature is not None:
        values.append(f"温度 {float(temperature):g}℃")
    if humidity is not None:
        values.append(f"湿度 {float(humidity):g}%")
    if soil_moisture is not None:
        values.append(f"土壌水分 {float(soil_moisture):g}%")
    if light is not None:
        values.append(f"照度 {float(light):g}")
    if not values:
        values.append("取得済みの数値なし")
    stale_note = " 古い可能性があります。" if sensor.get("isStale") else ""
    return f"最新センサー: {' / '.join(values)}。観測時刻: {observed_at}。{stale_note}"


def command_has_explicit_plant_match(command: dict[str, Any]) -> bool:
    payload = command.get("payload")
    if not isinstance(payload, dict):
        return False
    matches = payload.get("plantMatches")
    return isinstance(matches, list) and len(matches) > 0


def explicit_plant_matches(command: dict[str, Any]) -> list[str]:
    payload = command.get("payload")
    if not isinstance(payload, dict):
        return []
    matches = payload.get("plantMatches")
    if not isinstance(matches, list):
        return []

    plant_ids: list[str] = []
    for item in matches:
        if not isinstance(item, dict):
            continue
        plant_id = str(item.get("plantId") or "").strip()
        if plant_id and plant_id not in plant_ids:
            plant_ids.append(plant_id)
    return plant_ids


def target_plants_for_status(command: dict[str, Any]) -> list[str]:
    explicit_matches = explicit_plant_matches(command)
    if explicit_matches:
        return explicit_matches
    default_plant_id = str(command.get("plant_id") or "").strip()
    plant_ids = ["basil-001", "strawberry-001"]
    if default_plant_id and default_plant_id not in plant_ids:
        plant_ids.insert(0, default_plant_id)
    return plant_ids


def latest_observation_summary(context: dict[str, Any]) -> str | None:
    for item in context.get("recentGrowLogs") or []:
        if not isinstance(item, dict):
            continue
        if item.get("log_kind") not in {None, "observation", "watering"}:
            continue
        summary = str(item.get("summary") or "").strip()
        if summary:
            return summary
    return None


def clean_observation_for_status(label: str, observation: str) -> str:
    cleaned = observation.strip()
    for prefix in (f"{label}の", f"{label}は", f"{label}:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :].strip()
            break
    return cleaned.rstrip("。.")


def sentence(text: str) -> str:
    cleaned = text.strip().rstrip("。.")
    return f"{cleaned}。"


def soil_moisture_label(value: float) -> str:
    if value < 10:
        return "かなり乾き寄り"
    if value < 25:
        return "乾き寄り"
    if value <= 60:
        return "ほどよい範囲"
    if value <= 80:
        return "湿り気多め"
    return "かなり湿り気多め"


def format_soil_moisture_for_status(plant_id: str, sensor: dict[str, Any] | None) -> str:
    profile = KNOWN_PLANTS.get(plant_id, {})
    if not profile.get("soilSensor", True):
        return str(profile.get("soilSensorNote") or "土壌水分センサーなし")

    if not isinstance(sensor, dict) or sensor.get("soilMoisture") is None:
        return "土壌水分は未取得"

    value = float(sensor["soilMoisture"])
    label = soil_moisture_label(value)
    observed_time = local_time_label(str(sensor.get("observedAt") or sensor.get("timestamp") or ""))
    time_note = f" {observed_time}時点" if observed_time else ""
    stale_note = " 古い可能性あり" if sensor.get("isStale") else ""
    if profile.get("soilCalibrationStatus") == "tentative":
        return f"土壌水分: {value:g}%（{label}・調整中の表示値）{time_note}{stale_note}"

    return f"土壌水分: {value:g}%（{label}）{time_note}{stale_note}"


def build_single_status_line(plant_id: str) -> str:
    profile = KNOWN_PLANTS.get(plant_id, {})
    label = str(profile.get("label") or plant_id)
    context = load_recent_context(plant_id)
    latest_state = context.get("latestState") if isinstance(context.get("latestState"), dict) else {}
    sensor = latest_state.get("sensor") if isinstance(latest_state, dict) else None
    observation = latest_observation_summary(context)
    soil = format_soil_moisture_for_status(plant_id, sensor if isinstance(sensor, dict) else None)

    if profile.get("soilSensor"):
        parts = [f"{label}: {sentence(soil)}"]
        if observation:
            cleaned_observation = clean_observation_for_status(label, observation)
            parts.append(f"直近メモ: {sentence(cleaned_observation)}")
        return "".join(parts)

    if observation:
        cleaned_observation = clean_observation_for_status(label, observation)
        parts = [f"{label}: {sentence(cleaned_observation)}"]
        if "土壌水分センサー" not in cleaned_observation:
            parts.append(sentence(soil))
        return "".join(parts)
    return f"{label}: 直近の観察メモがまだ少ないです。{sentence(soil)}"


def deterministic_status_result(command: dict[str, Any]) -> dict[str, Any]:
    plant_ids = target_plants_for_status(command)
    lines = [build_single_status_line(plant_id) for plant_id in plant_ids]
    if len(lines) > 1:
        reply_text = "\n".join(lines)
    else:
        reply_text = lines[0]
    return {
        "replyText": trim_reply(reply_text, CONFIG.max_reply_chars),
        "growLogs": [],
        "actions": [],
        "structured": True,
    }


def request_watering_confirmation(command: dict[str, Any], action: dict[str, Any]) -> dict[str, Any]:
    assessment = action.get("assessment")
    if not isinstance(assessment, dict):
        assessment = {}
    decision = nae.decide_watering(
        {
            "plantId": command["plant_id"],
            "requestedBy": "ai",
            "correlationId": command["command_id"],
            "openClawAssessment": {
                **assessment,
                "source": assessment.get("source") or "line_openclaw_action",
            },
        }
    )
    if decision.get("decisionType") != "water":
        return {
            "type": "request_watering_confirmation",
            "status": "skipped",
            "decisionId": decision.get("decisionId"),
            "summary": "安全判定では今すぐの水やり確認は作成しませんでした。",
            "decision": decision,
        }

    confirmation = nae.request_human_confirmation(
        {
            "plantId": command["plant_id"],
            "decisionId": decision["decisionId"],
            "channel": "line",
            "recipientId": resolve_reply_recipient(command),
            "messageType": "confirm_watering",
            "dryRun": CONFIG.dry_run,
        },
        f"line-action-confirm-{command['command_id']}-{decision['decisionId']}",
    )
    return {
        "type": "request_watering_confirmation",
        "status": "completed",
        "decisionId": decision.get("decisionId"),
        "confirmationId": confirmation.get("confirmationId"),
        "summary": "水やり確認をLINEで作成しました。実行は承認後だけです。",
    }


def build_line_image_messages(reply_text: str, image_url: str) -> list[dict[str, str]]:
    return [
        {"type": "text", "text": reply_text},
        {
            "type": "image",
            "originalContentUrl": image_url,
            "previewImageUrl": image_url,
        },
    ]


def build_line_multi_image_messages(reply_text: str, image_urls: list[str]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [{"type": "text", "text": reply_text}]
    for image_url in image_urls[:4]:
        messages.append(
            {
                "type": "image",
                "originalContentUrl": image_url,
                "previewImageUrl": image_url,
            }
        )
    return messages


def send_line_messages(command: dict[str, Any], messages: list[dict[str, str]]) -> dict[str, Any]:
    recipient_id = resolve_reply_recipient(command)
    if CONFIG.dry_run:
        return {
            "dryRun": True,
            "recipientId": recipient_id,
            "messages": messages,
        }
    if not nae.CONFIG.line_access_token:
        raise RuntimeError("LINE_CHANNEL_ACCESS_TOKEN is required")
    payload = json.dumps(
        {
            "to": recipient_id,
            "messages": messages,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        nae.CONFIG.line_push_url,
        data=payload,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {nae.CONFIG.line_access_token}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        body = response.read().decode("utf-8")
        return {"status": response.status, "body": body}


def label_for_plant(plant_id: str) -> str:
    return str(KNOWN_PLANTS.get(plant_id, {}).get("label") or plant_id)


def target_plants_for_snapshot(command: dict[str, Any]) -> list[str]:
    explicit_matches = explicit_plant_matches(command)
    if explicit_matches:
        return explicit_matches
    return ["basil-001", "strawberry-001"]


def with_command_plant(command: dict[str, Any], plant_id: str) -> dict[str, Any]:
    scoped = dict(command)
    scoped["plant_id"] = plant_id
    return scoped


def build_intent_classification_prompt(command: dict[str, Any]) -> str:
    payload = {
        "command": {
            "text": command["command_text"],
            "normalizedText": command.get("normalized_text"),
            "commandTypeFromRuleRouter": command.get("command_type"),
            "defaultPlantId": command.get("plant_id"),
            "localCreatedAt": local_iso(command.get("created_at")),
            "plantMatchesFromRouter": explicit_plant_matches(command),
        },
        "knownPlants": [
            {"plantId": plant_id, "label": profile.get("label")}
            for plant_id, profile in KNOWN_PLANTS.items()
        ],
    }
    return "\n".join(
        [
            "あなたはProject NaeのLINEコマンド意図分類器です。",
            "ユーザー文が写真・画像・カメラ取得を求めているかを判定してください。",
            "",
            "制約:",
            "- 出力はJSONオブジェクトだけ。Markdown、前置き、コードフェンスは禁止です。",
            "- 実行や返信文の生成はしないでください。分類だけしてください。",
            "- intent は camera_snapshot / status_query / mobile_view_url / memo / unknown のいずれか。",
            "- ユーザーが写真、画像、カメラ、映像、見せて、送って、撮って、今の様子を写真で、などを求めていれば camera_snapshot。",
            "- ユーザーが状態説明だけを求め、写真や画像の取得を求めていない場合は status_query。",
            "- plants は plantId の配列。バジルだけなら basil-001、イチゴだけなら strawberry-001、指定なし・両方・全体なら両方を入れてください。",
            "- confidence は0〜1。曖昧なら低めにしてください。",
            "- 日本語の表記ゆれ、ひらがな、口語を考慮してください。",
            "",
            "例:",
            json.dumps(
                [
                    {
                        "text": "今の写真ほしい",
                        "result": {
                            "intent": "camera_snapshot",
                            "plants": ["basil-001", "strawberry-001"],
                            "confidence": 0.93,
                        },
                    },
                    {
                        "text": "イチゴだけ見たい",
                        "result": {
                            "intent": "camera_snapshot",
                            "plants": ["strawberry-001"],
                            "confidence": 0.9,
                        },
                    },
                    {
                        "text": "今どう？",
                        "result": {
                            "intent": "status_query",
                            "plants": ["basil-001", "strawberry-001"],
                            "confidence": 0.86,
                        },
                    },
                ],
                ensure_ascii=False,
                indent=2,
            ),
            "",
            "出力形式:",
            json.dumps(
                {
                    "intent": "camera_snapshot",
                    "plants": ["basil-001", "strawberry-001"],
                    "confidence": 0.9,
                    "reason": "短い理由",
                },
                ensure_ascii=False,
                indent=2,
            ),
            "",
            "入力:",
            json.dumps(payload, ensure_ascii=False, indent=2),
        ]
    )


def normalize_classified_plant_ids(raw_plants: Any) -> list[str]:
    if raw_plants is None:
        return []

    values = raw_plants if isinstance(raw_plants, list) else [raw_plants]
    plant_ids: list[str] = []
    for raw in values:
        text = str(raw or "").strip().lower()
        if not text:
            continue
        if text in {"both", "all", "全部", "全体", "両方", "all_plants"}:
            return ["basil-001", "strawberry-001"]
        if text in {"basil", "バジル", "basil-001"}:
            plant_id = "basil-001"
        elif text in {"strawberry", "ichigo", "イチゴ", "いちご", "苺", "strawberry-001"}:
            plant_id = "strawberry-001"
        else:
            plant_id = text
        if plant_id in KNOWN_PLANTS and plant_id not in plant_ids:
            plant_ids.append(plant_id)
    return plant_ids


def command_with_classified_plant_matches(
    command: dict[str, Any],
    plant_ids: list[str],
    classification: dict[str, Any],
) -> dict[str, Any]:
    if not plant_ids:
        return command
    scoped = dict(command)
    payload = dict(command.get("payload") or {})
    payload["plantMatches"] = [
        {
            "plantId": plant_id,
            "aliases": ["openclaw_intent_classifier"],
        }
        for plant_id in plant_ids
    ]
    payload["openclawIntentClassification"] = classification
    scoped["payload"] = payload
    scoped["plant_id"] = plant_ids[0]
    return scoped


def classify_command_intent_with_openclaw(command: dict[str, Any]) -> dict[str, Any] | None:
    if not should_classify_intent_with_openclaw(command):
        return None

    try:
        raw_reply = run_openclaw(build_intent_classification_prompt(command))
        parsed = extract_json_object(raw_reply)
    except Exception:
        return None

    if not isinstance(parsed, dict):
        return None

    intent = str(parsed.get("intent") or "").strip().lower()
    confidence = optional_float(parsed.get("confidence"))
    if confidence is None:
        confidence = 0.0
    plant_ids = normalize_classified_plant_ids(parsed.get("plants") or parsed.get("plantIds"))
    if not plant_ids and intent == "camera_snapshot":
        plant_ids = ["basil-001", "strawberry-001"]

    return {
        "intent": intent,
        "plants": plant_ids,
        "confidence": max(0.0, min(1.0, confidence)),
        "reason": str(parsed.get("reason") or "").strip(),
        "raw": parsed,
    }


def process_camera_snapshot_command(command: dict[str, Any]) -> dict[str, Any]:
    target_plants = target_plants_for_snapshot(command)
    captures: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []

    for plant_id in target_plants:
        scoped_command = with_command_plant(command, plant_id)
        try:
            captured = capture_usb_camera(scoped_command)
            image_url = str(captured.get("r2Url") or "").strip() or build_public_media_url(captured.get("resizedPath"))
            if not image_url:
                raise RuntimeError("captured image has no public URL")
            captures.append(
                {
                    "plantId": plant_id,
                    "label": label_for_plant(plant_id),
                    "captured": captured,
                    "imageUrl": image_url,
                }
            )
        except Exception as error:
            failures.append({"plantId": plant_id, "label": label_for_plant(plant_id), "error": str(error)})

    if not captures:
        detail = "; ".join(f"{item['label']}: {item['error']}" for item in failures)
        raise RuntimeError(f"camera capture failed for all targets: {detail}")

    if len(captures) == 1 and not failures:
        captured = captures[0]["captured"]
        image_url = captures[0]["imageUrl"]
        reply_text = build_camera_snapshot_reply(with_command_plant(command, captures[0]["plantId"]), captured, image_url)
        messages = build_line_image_messages(reply_text, image_url)
    else:
        lines = ["いま撮影しました。"]
        lines.extend(
            f"{item['label']}: {item['captured'].get('angle', '-')}/{item['captured'].get('camera', '-')}"
            for item in captures
        )
        for item in failures:
            lines.append(f"{item['label']}: 撮影失敗（{trim_reply(item['error'], 80)}）")
        reply_text = trim_reply("\n".join(lines), CONFIG.max_reply_chars)
        messages = build_line_multi_image_messages(reply_text, [str(item["imageUrl"]) for item in captures])

    line_response = send_line_messages(command, messages)
    action_results = [
        {
            "type": "capture_image",
            "status": "completed",
            "plantId": item["plantId"],
            "summary": f"{item['label']}の画像を撮影しました。",
            "imageUrl": item["imageUrl"],
            "capturedAt": item["captured"].get("capturedAt"),
            "angle": item["captured"].get("angle"),
            "camera": item["captured"].get("camera"),
        }
        for item in captures
    ]
    action_results.extend(
        {
            "type": "capture_image",
            "status": "failed",
            "plantId": item["plantId"],
            "summary": f"{item['label']}の撮影に失敗しました。",
            "error": item["error"],
        }
        for item in failures
    )
    mark_completed(command, reply_text, line_response, [], True, action_results)
    return {
        "commandId": command["command_id"],
        "status": "completed",
        "reply": reply_text,
        "imageUrls": [item["imageUrl"] for item in captures],
        "capturedAt": captures[-1]["captured"].get("capturedAt"),
        "failures": failures,
        "savedGrowLogs": 0,
    }


def process_mobile_view_url_command(command: dict[str, Any]) -> dict[str, Any]:
    view_url = build_mobile_view_url(command)
    reply_text = build_mobile_view_reply(command, view_url)
    line_response = send_reply(command, reply_text)
    mark_completed(command, reply_text, line_response, [], True)
    return {
        "commandId": command["command_id"],
        "status": "completed",
        "reply": reply_text,
        "viewUrl": view_url,
        "savedGrowLogs": 0,
    }


def fallback_camera_snapshot_reply(captured: dict[str, Any]) -> str:
    return (
        f"いま撮影しました。{captured.get('angle', 'top')} カメラの画像です。"
        "画像が古くならないよう、このリクエスト時点で撮り直しています。"
    )


def build_camera_snapshot_comment_prompt(
    command: dict[str, Any],
    captured: dict[str, Any],
    image_url: str,
    context: dict[str, Any],
) -> str:
    payload = {
        "command": {
            "text": command["command_text"],
            "plantId": command["plant_id"],
            "localCreatedAt": local_iso(command["created_at"]),
        },
        "capturedImage": {
            "capturedAt": captured.get("capturedAt"),
            "camera": captured.get("camera"),
            "angle": captured.get("angle"),
            "localPath": captured.get("resizedPath"),
            "publicUrl": image_url,
        },
        "context": {
            "sensor": (context.get("latestState") or {}).get("sensor") if isinstance(context.get("latestState"), dict) else None,
            "sowing": context.get("sowing"),
            "recentGrowLogs": context.get("recentGrowLogs", [])[:3],
        },
    }
    return "\n".join(
        [
            "あなたはProject Naeの栽培AIエージェントです。",
            "いま撮影した画像を見て、LINEで画像と一緒に送る短いコメントを作ってください。",
            "",
            "制約:",
            "- 出力はJSONオブジェクトだけ。Markdown、前置き、コードフェンスは禁止です。",
            "- message は日本語で2〜3文、160文字程度まで。",
            "- 実際に画像で見えることだけを言ってください。土や芽が見えないなら、見えないと短く言ってください。",
            "- 病害・欠乏・水切れ・過湿は弱い画像証拠だけで断定しないでください。",
            "- 水やり実行は提案しないでください。必要なら「確認したい」程度にしてください。",
            "- ユーザーが知りたいのは、写真そのものへのざっくり所見と、今こちらが気にしていることです。",
            "- 英語のカンマ「,」は使わないでください。",
            "",
            "出力形式:",
            json.dumps(
                {
                    "message": "いま撮った写真です。フタ越しで土や芽はまだ見えないので、今は水やりより確認材料を増やしたいです。",
                },
                ensure_ascii=False,
                indent=2,
            ),
            "",
            "入力:",
            json.dumps(payload, ensure_ascii=False, indent=2),
        ]
    )


def build_camera_snapshot_reply(command: dict[str, Any], captured: dict[str, Any], image_url: str) -> str:
    try:
        context = load_recent_context(command["plant_id"])
        raw_reply = run_openclaw(build_camera_snapshot_comment_prompt(command, captured, image_url, context))
        parsed = extract_json_object(raw_reply)
        if parsed is None:
            return trim_reply(raw_reply, 220)
        message = str(parsed.get("message") or parsed.get("reply") or "").strip()
        if not message:
            return fallback_camera_snapshot_reply(captured)
        return trim_reply(message, 220)
    except Exception:
        return fallback_camera_snapshot_reply(captured)


def run_openclaw(prompt: str) -> str:
    env = os.environ.copy()
    env.setdefault("OPENCLAW_NO_RESPAWN", "1")
    completed = subprocess.run(
        [
            CONFIG.openclaw_bin,
            "agent",
            "--agent",
            CONFIG.openclaw_agent,
            "--message",
            prompt,
        ],
        cwd=str(nae.CONFIG.base_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=CONFIG.openclaw_timeout_sec,
        check=False,
    )
    stdout = completed.stdout.strip()
    stderr = completed.stderr.strip()
    if completed.returncode != 0:
        detail = stderr or stdout or f"openclaw exited with {completed.returncode}"
        raise RuntimeError(detail)
    if not stdout:
        raise RuntimeError(stderr or "openclaw returned an empty response")
    return stdout


def extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def enrich_days_since_sowing(item: dict[str, Any], sowing_context: dict[str, Any] | None) -> None:
    detail = item.get("detail")
    if not isinstance(detail, dict) or not sowing_context:
        return
    if "daysSinceSowing" in detail or is_sowing_detail(detail):
        return
    sown_at = parse_timestamp(str(sowing_context.get("sownAt") or ""))
    item_time = parse_timestamp(str(item.get("timestamp") or "")) or datetime.now(timezone.utc)
    if sown_at:
        detail["sownAt"] = sowing_context["sownAt"]
        detail["daysSinceSowing"] = whole_days_since(sown_at, item_time)


def sanitize_extracted_grow_logs(
    command: dict[str, Any],
    grow_logs: Any,
    sowing_context: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(grow_logs, list):
        return []

    sanitized: list[dict[str, Any]] = []
    for item in grow_logs[:MAX_EXTRACTED_GROW_LOGS]:
        if not isinstance(item, dict):
            continue
        log_kind = str(item.get("logKind") or item.get("log_kind") or "observation").strip()
        actor_type = str(item.get("actorType") or item.get("actor_type") or "human").strip()
        summary = str(item.get("summary") or "").strip()
        if log_kind not in ALLOWED_GROW_LOG_KINDS:
            continue
        if actor_type not in ALLOWED_ACTOR_TYPES:
            continue
        if not summary:
            continue
        detail = item.get("detail")
        if not isinstance(detail, dict):
            detail = {}
        timestamp = str(item.get("timestamp") or command["created_at"] or nae.utc_now())
        parsed_timestamp = parse_timestamp(timestamp) or datetime.now(timezone.utc)
        if is_sowing_detail(detail):
            detail.setdefault("eventType", "sowing")
            detail.setdefault("phase", "sown")
            detail.setdefault("sownAt", parsed_timestamp.isoformat().replace("+00:00", "Z"))
            detail.setdefault("daysSinceSowing", 0)
        detail = {
            **detail,
            "source": detail.get("source") or "line_openclaw_extraction",
            "commandId": command["command_id"],
            "commandType": command["command_type"],
            "rawText": command["command_text"],
        }
        sanitized_item = {
            "plantId": command["plant_id"],
            "logKind": log_kind,
            "actorType": actor_type,
            "actorId": command.get("source_user_id") or "line",
            "timestamp": timestamp,
            "summary": trim_reply(summary, 700),
            "detail": detail,
            "correlationId": command["command_id"],
        }
        enrich_days_since_sowing(sanitized_item, sowing_context)
        sanitized.append(sanitized_item)
    return sanitized


def sanitize_actions(
    command: dict[str, Any],
    actions: Any,
    sowing_context: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(actions, list):
        return []

    sanitized: list[dict[str, Any]] = []
    for item in actions[:MAX_ACTIONS]:
        if not isinstance(item, dict):
            continue
        action_type = str(item.get("type") or item.get("actionType") or "").strip()
        if not action_type:
            continue
        action_type = re.sub(r"[^a-zA-Z0-9_]+", "_", action_type).lower()
        reason = str(item.get("reason") or "").strip()

        if action_type in DISALLOWED_ACTION_TYPES:
            sanitized.append(
                {
                    "type": action_type,
                    "status": "rejected",
                    "reason": reason or "disallowed action",
                }
            )
            continue
        if action_type not in ALLOWED_ACTION_TYPES:
            continue
        if action_type == "reply":
            continue

        if action_type == "append_grow_log":
            grow_logs = sanitize_extracted_grow_logs(command, [item], sowing_context)
            if not grow_logs:
                continue
            sanitized.append(
                {
                    "type": "append_grow_log",
                    "reason": reason,
                    "growLog": grow_logs[0],
                }
            )
            continue

        sanitized.append(
            {
                "type": action_type,
                "reason": reason,
                "payload": item,
            }
        )
    return sanitized


def dedupe_grow_logs(grow_logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for item in grow_logs:
        detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
        key = json.dumps(
            {
                "kind": item.get("logKind"),
                "actor": item.get("actorType"),
                "summary": item.get("summary"),
                "eventType": detail.get("eventType"),
                "phase": detail.get("phase"),
                "timestamp": item.get("timestamp"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def parse_openclaw_response(
    raw_text: str,
    command: dict[str, Any],
    sowing_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    parsed = extract_json_object(raw_text)
    if not parsed:
        return {
            "replyText": trim_reply(raw_text, CONFIG.max_reply_chars),
            "growLogs": [],
            "actions": [],
            "structured": False,
        }

    reply = str(parsed.get("reply") or parsed.get("message") or "").strip()
    if not reply:
        reply = "確認しました。"
    grow_logs = sanitize_extracted_grow_logs(
        command,
        parsed.get("growLogs") or parsed.get("grow_logs"),
        sowing_context,
    )
    actions = sanitize_actions(
        command,
        parsed.get("actions") or [],
        sowing_context,
    )
    return {
        "replyText": trim_reply(reply, CONFIG.max_reply_chars),
        "growLogs": grow_logs,
        "actions": actions,
        "structured": True,
    }


def append_extracted_grow_logs(grow_logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    saved: list[dict[str, Any]] = []
    for item in grow_logs:
        saved.append(nae.append_grow_log(item))
    return saved


def execute_actions(command: dict[str, Any], actions: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    action_results: list[dict[str, Any]] = []
    grow_logs_to_save: list[dict[str, Any]] = []

    for action in actions:
        action_type = action["type"]
        try:
            if action.get("status") == "rejected":
                action_results.append(
                    {
                        "type": action_type,
                        "status": "rejected",
                        "summary": "許可されていないactionなので実行しませんでした。",
                    }
                )
                continue

            if action_type == "append_grow_log":
                grow_log = action.get("growLog")
                if isinstance(grow_log, dict):
                    grow_logs_to_save.append(grow_log)
                    action_results.append(
                        {
                            "type": action_type,
                            "status": "queued",
                            "summary": "栽培日誌へ保存します。",
                        }
                    )
                continue

            if action_type == "capture_image":
                for plant_id in target_plants_for_snapshot(command):
                    scoped_command = with_command_plant(command, plant_id)
                    captured = capture_usb_camera(scoped_command)
                    image_url = str(captured.get("r2Url") or "").strip() or build_public_media_url(
                        captured.get("resizedPath")
                    )
                    if not image_url:
                        raise RuntimeError("captured image has no public URL")
                    action_results.append(
                        {
                            "type": action_type,
                            "status": "completed",
                            "plantId": plant_id,
                            "summary": f"{label_for_plant(plant_id)}の画像を撮影しました。",
                            "imageUrl": image_url,
                            "capturedAt": captured.get("capturedAt"),
                            "angle": captured.get("angle"),
                            "camera": captured.get("camera"),
                        }
                    )
                continue

            if action_type == "read_sensor":
                captured = capture_switchbot_sensor(command)
                latest_state = nae.get_latest_state(command["plant_id"])
                summary = format_sensor_summary(latest_state.get("sensor"))
                action_results.append(
                    {
                        "type": action_type,
                        "status": "completed",
                        "summary": summary,
                        "capture": {
                            "logId": captured.get("logId"),
                            "timestamp": captured.get("timestamp"),
                            "temperature": captured.get("temperature"),
                            "humidity": captured.get("humidity"),
                        },
                    }
                )
                continue

            if action_type == "send_status_summary":
                latest_state = nae.get_latest_state(command["plant_id"])
                action_results.append(
                    {
                        "type": action_type,
                        "status": "completed",
                        "summary": format_sensor_summary(latest_state.get("sensor")),
                        "state": latest_state,
                    }
                )
                continue

            if action_type == "request_watering_confirmation":
                action_results.append(request_watering_confirmation(command, action.get("payload") or {}))
                continue

        except Exception as error:  # pragma: no cover - isolate a single action failure
            action_results.append(
                {
                    "type": action_type,
                    "status": "failed",
                    "summary": f"action failed: {error}",
                }
            )

    return action_results, grow_logs_to_save


def compose_reply(
    reply_text: str,
    *,
    saved_grow_logs: list[dict[str, Any]],
    action_results: list[dict[str, Any]],
) -> str:
    lines = [reply_text.strip() or "確認しました。"]
    action_summaries: list[str] = []
    for result in action_results:
        summary = str(result.get("summary") or "").strip()
        if not summary:
            continue
        if result.get("type") == "append_grow_log":
            continue
        if result.get("status") == "rejected":
            continue
        if summary in lines[0] or summary in action_summaries:
            continue
        action_summaries.append(summary)
    if action_summaries:
        lines.extend(["", *action_summaries[:3]])
    if saved_grow_logs:
        lines.extend(["", f"記録しました: {len(saved_grow_logs)}件"])
    return trim_reply("\n".join(lines), CONFIG.max_reply_chars)


def send_reply_with_action_results(
    command: dict[str, Any],
    reply_text: str,
    action_results: list[dict[str, Any]],
) -> dict[str, Any]:
    image_urls = [
        str(item.get("imageUrl"))
        for item in action_results
        if item.get("status") == "completed" and item.get("type") == "capture_image" and item.get("imageUrl")
    ]
    if not image_urls:
        return send_reply(command, reply_text)

    messages: list[dict[str, str]] = [{"type": "text", "text": reply_text}]
    for image_url in image_urls[:4]:
        messages.append(
            {
                "type": "image",
                "originalContentUrl": image_url,
                "previewImageUrl": image_url,
            }
        )
    return send_line_messages(command, messages)


def deterministic_result(command: dict[str, Any]) -> dict[str, Any] | None:
    command_type = command["command_type"]
    payload = command.get("payload") or {}

    if command_type == "status_query":
        return deterministic_status_result(command)

    if command_type == "confirmation_response":
        result = payload.get("confirmationResult")
        if isinstance(result, dict) and result.get("matched"):
            if result.get("confirmationStatus") == "approved":
                return {
                    "replyText": "水やりを承認しました。安全条件を満たせば、次の承認済み水やり実行処理でポンプを動かします。",
                    "growLogs": [],
                    "actions": [],
                    "structured": True,
                }
            if result.get("confirmationStatus") == "rejected":
                return {
                    "replyText": "水やりは見送りとして記録しました。",
                    "growLogs": [],
                    "actions": [],
                    "structured": True,
                }
        return {
            "replyText": "確認待ちの水やりは見つかりませんでした。",
            "growLogs": [],
            "actions": [],
            "structured": True,
        }

    if command_type == "memo":
        text = command["command_text"].strip()
        memo_text = text.split(":", 1)[1].strip() if ":" in text else text
        return {
            "replyText": f"メモしました: {memo_text or text}",
            "growLogs": [
                {
                    "plantId": command["plant_id"],
                    "logKind": "observation",
                    "actorType": "human",
                    "actorId": command.get("source_user_id") or "line",
                    "summary": memo_text or text,
                    "detail": {
                        "source": "line",
                        "commandId": command["command_id"],
                        "rawText": text,
                    },
                    "correlationId": command["command_id"],
                }
            ],
            "actions": [],
            "structured": True,
        }

    return None


def resolve_reply_recipient(command: dict[str, Any]) -> str:
    for key in ("source_user_id", "source_group_id", "source_room_id"):
        value = str(command.get(key) or "").strip()
        if value:
            return value
    if nae.CONFIG.line_recipient_id:
        return nae.CONFIG.line_recipient_id
    raise RuntimeError("LINE recipient is missing")


def send_reply(command: dict[str, Any], reply_text: str) -> dict[str, Any]:
    recipient_id = resolve_reply_recipient(command)
    if CONFIG.dry_run:
        return {
            "dryRun": True,
            "recipientId": recipient_id,
            "messageText": reply_text,
        }
    return nae.send_line_push_message(recipient_id, reply_text)


def mark_completed(
    command: dict[str, Any],
    reply_text: str,
    line_response: dict[str, Any],
    saved_grow_logs: list[dict[str, Any]],
    structured: bool,
    action_results: list[dict[str, Any]] | None = None,
) -> None:
    action_results = action_results or []
    note = json.dumps(
        {
            "reply": reply_text,
            "lineResponse": line_response,
            "savedGrowLogIds": [item.get("growLogId") for item in saved_grow_logs],
            "actionResults": action_results,
            "structuredOpenClawResponse": structured,
        },
        ensure_ascii=False,
    )
    nae.update_command_status(command["command_id"], "completed", BRIDGE_NAME, trim_reply(note, 1800))
    nae.append_grow_log(
        {
            "plantId": command["plant_id"],
            "logKind": "report",
            "actorType": "ai",
            "actorId": BRIDGE_NAME,
            "summary": reply_text,
            "detail": {
                "source": "line_command_reply",
                "commandId": command["command_id"],
                "commandType": command["command_type"],
                "lineResponse": line_response,
                "savedGrowLogIds": [item.get("growLogId") for item in saved_grow_logs],
                "actionResults": action_results,
                "structuredOpenClawResponse": structured,
            },
            "correlationId": command["command_id"],
        }
    )


def mark_failed(command: dict[str, Any], error: Exception) -> None:
    nae.update_command_status(command["command_id"], "failed", BRIDGE_NAME, trim_reply(str(error), 1800))


def process_command(command: dict[str, Any]) -> dict[str, Any]:
    try:
        if is_mobile_view_url_request(command):
            return process_mobile_view_url_command(command)
        if is_camera_snapshot_request(command):
            return process_camera_snapshot_command(command)
        classified_intent = classify_command_intent_with_openclaw(command)
        if (
            classified_intent
            and classified_intent["intent"] == "camera_snapshot"
            and classified_intent["confidence"] >= CONFIG.intent_confidence_threshold
        ):
            return process_camera_snapshot_command(
                command_with_classified_plant_matches(
                    command,
                    classified_intent["plants"],
                    classified_intent,
                )
            )
        result = deterministic_result(command)
        if result is None:
            context = load_recent_context(command["plant_id"])
            prompt = build_openclaw_prompt(command, context)
            raw_reply = run_openclaw(prompt)
            result = parse_openclaw_response(raw_reply, command, context.get("sowing"))
        action_results, action_grow_logs = execute_actions(command, result.get("actions") or [])
        grow_logs = dedupe_grow_logs([*action_grow_logs, *result["growLogs"]])
        saved_grow_logs = append_extracted_grow_logs(grow_logs)
        reply_text = compose_reply(
            result["replyText"],
            saved_grow_logs=saved_grow_logs,
            action_results=action_results,
        )
        line_response = send_reply_with_action_results(command, reply_text, action_results)
        mark_completed(
            command,
            reply_text,
            line_response,
            saved_grow_logs,
            bool(result.get("structured")),
            action_results,
        )
        return {
            "commandId": command["command_id"],
            "status": "completed",
            "reply": reply_text,
            "savedGrowLogs": len(saved_grow_logs),
            "actionResults": action_results,
        }
    except Exception as error:  # pragma: no cover - defensive command isolation
        mark_failed(command, error)
        return {"commandId": command["command_id"], "status": "failed", "error": str(error)}


def process_pending(limit: int) -> dict[str, Any]:
    commands = claim_pending_commands(limit)
    results = [process_command(command) for command in commands]
    return {
        "claimed": len(commands),
        "completed": sum(1 for item in results if item["status"] == "completed"),
        "failed": sum(1 for item in results if item["status"] == "failed"),
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Process Project Nae LINE commands with OpenClaw.")
    parser.add_argument("--limit", type=int, default=CONFIG.max_per_run)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.dry_run:
        CONFIG.dry_run = True
    CONFIG.validate()

    summary = process_pending(args.limit)
    print(json.dumps({"ok": True, **summary}, ensure_ascii=False))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
