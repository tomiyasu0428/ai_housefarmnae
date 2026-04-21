#!/usr/bin/env python3
"""Send Project Nae status reports to LINE from Raspberry Pi."""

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
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_timestamp(raw: str | None) -> datetime | None:
    if not raw:
        return None
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def format_local_timestamp(raw: str | None) -> str:
    timestamp = parse_timestamp(raw)
    if timestamp is None:
        return "未取得"
    return timestamp.astimezone().strftime("%Y-%m-%d %H:%M")


def format_optional_float(value: float | None, unit: str, digits: int = 1) -> str:
    if value is None:
        return "未取得"
    return f"{value:.{digits}f}{unit}"


def format_soil_moisture(value: float | None) -> str:
    if value is None:
        return "未取得"
    normalized = value * 100 if 0 <= value <= 1 else value
    return f"{normalized:.1f}%"


def trim_text(text: str, max_chars: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(0, max_chars - 1)].rstrip() + "…"


def parse_csv_values(raw: str | None) -> list[str]:
    if not raw:
        return []
    values: list[str] = []
    for item in raw.split(","):
        value = item.strip()
        if value and value not in values:
            values.append(value)
    return values


GERMINATION_TARGET_TEMP_SUM_C = 100.0
GERMINATION_TARGET_TEMP_SUM_LOWER_C = 80.0
GERMINATION_TARGET_TEMP_SUM_UPPER_C = 120.0
GERMINATION_RECENT_DAYS = 3
GERMINATION_EVENT_TYPES = {"germination", "sprouting", "発芽"}
GERMINATION_PHASES = {"germinated", "sprouted", "発芽済み"}
GERMINATION_OUTCOME_LIMIT = 5


@dataclass
class Config:
    base_dir: Path
    db_path: Path
    media_root: Path
    plant_id: str
    plant_ids: list[str]
    recipient_id: str
    report_type: str
    camera_stale_minutes: int
    access_token: str
    line_push_url: str
    report_date: str
    public_base_url: str
    cloudflared_log_path: Path
    include_latest_image: bool
    openclaw_report_enabled: bool
    openclaw_bin: str
    openclaw_agent: str
    openclaw_timeout_sec: int
    openclaw_max_chars: int

    @classmethod
    def from_env(cls) -> "Config":
        base_dir = Path(os.getenv("PROJECT_NAE_HOME", str(Path.home() / "project-nae"))).expanduser()
        db_path = Path(
            os.getenv("PROJECT_NAE_DB_PATH", str(base_dir / "db" / "project-nae.sqlite"))
        ).expanduser()
        media_root = Path(
            os.getenv("PROJECT_NAE_MEDIA_ROOT", str(base_dir / "media"))
        ).expanduser()
        today_local = datetime.now().astimezone().strftime("%Y-%m-%d")
        plant_id = os.getenv("PROJECT_NAE_PLANT_ID", "").strip()
        plant_ids = parse_csv_values(os.getenv("PROJECT_NAE_REPORT_PLANT_IDS", "")) or ([plant_id] if plant_id else [])
        return cls(
            base_dir=base_dir,
            db_path=db_path,
            media_root=media_root,
            plant_id=plant_id,
            plant_ids=plant_ids,
            recipient_id=os.getenv("PROJECT_NAE_LINE_RECIPIENT_ID", "").strip(),
            report_type=os.getenv("PROJECT_NAE_REPORT_TYPE", "status_snapshot").strip() or "status_snapshot",
            camera_stale_minutes=int(os.getenv("PROJECT_NAE_CAMERA_STALE_MINUTES", "90")),
            access_token=os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip(),
            line_push_url=os.getenv("PROJECT_NAE_LINE_PUSH_URL", "https://api.line.me/v2/bot/message/push").strip(),
            report_date=os.getenv("PROJECT_NAE_REPORT_DATE", today_local).strip() or today_local,
            public_base_url=os.getenv("PROJECT_NAE_PUBLIC_BASE_URL", "").strip(),
            cloudflared_log_path=Path(
                os.getenv(
                    "PROJECT_NAE_CLOUDFLARED_LOG_PATH",
                    str(base_dir / "logs" / "cloudflared-quick-tunnel.log"),
                )
            ).expanduser(),
            include_latest_image=os.getenv("PROJECT_NAE_INCLUDE_LATEST_IMAGE", "1").strip() not in {"0", "false", "False"},
            openclaw_report_enabled=os.getenv("PROJECT_NAE_REPORT_OPENCLAW", "1").strip() not in {"0", "false", "False"},
            openclaw_bin=os.getenv("PROJECT_NAE_OPENCLAW_BIN", "openclaw").strip() or "openclaw",
            openclaw_agent=os.getenv("PROJECT_NAE_OPENCLAW_AGENT", "main").strip() or "main",
            openclaw_timeout_sec=int(os.getenv("PROJECT_NAE_OPENCLAW_TIMEOUT_SEC", "180")),
            openclaw_max_chars=int(os.getenv("PROJECT_NAE_REPORT_OPENCLAW_MAX_CHARS", "900")),
        )

    def validate(self) -> None:
        if not self.plant_ids:
            raise RuntimeError("PROJECT_NAE_REPORT_PLANT_IDS, PROJECT_NAE_PLANT_ID, --plant-ids, or --plant-id is required")
        self.plant_id = self.plant_ids[0]
        if not self.recipient_id:
            raise RuntimeError("PROJECT_NAE_LINE_RECIPIENT_ID or --recipient-id is required")
        if not self.access_token:
            raise RuntimeError("LINE_CHANNEL_ACCESS_TOKEN is required")
        if self.camera_stale_minutes <= 0:
            raise RuntimeError("camera stale minutes must be > 0")
        if self.openclaw_timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_OPENCLAW_TIMEOUT_SEC must be > 0")
        if self.openclaw_max_chars <= 0:
            raise RuntimeError("PROJECT_NAE_REPORT_OPENCLAW_MAX_CHARS must be > 0")


def connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS line_report_history (
            report_id TEXT PRIMARY KEY,
            report_key TEXT UNIQUE,
            plant_id TEXT NOT NULL,
            recipient_id TEXT NOT NULL,
            report_type TEXT NOT NULL,
            message_text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            sent_at TEXT,
            status TEXT NOT NULL
                CHECK (status IN ('pending', 'sent', 'skipped', 'failed')),
            response_json TEXT
        )
        """
    )
    connection.commit()
    return connection


def table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def fetch_latest_sensor(connection: sqlite3.Connection, plant_id: str) -> dict[str, object] | None:
    if not table_exists(connection, "sensor_logs"):
        return None
    row = connection.execute(
        """
        SELECT
            (SELECT timestamp FROM sensor_logs WHERE plant_id = ? ORDER BY timestamp DESC LIMIT 1) AS timestamp,
            (SELECT soil_moisture FROM sensor_logs WHERE plant_id = ? AND soil_moisture IS NOT NULL ORDER BY timestamp DESC LIMIT 1) AS soil_moisture,
            (SELECT temperature FROM sensor_logs WHERE plant_id = ? AND temperature IS NOT NULL ORDER BY timestamp DESC LIMIT 1) AS temperature,
            (SELECT humidity FROM sensor_logs WHERE plant_id = ? AND humidity IS NOT NULL ORDER BY timestamp DESC LIMIT 1) AS humidity,
            (SELECT light FROM sensor_logs WHERE plant_id = ? AND light IS NOT NULL ORDER BY timestamp DESC LIMIT 1) AS light
        """,
        (plant_id, plant_id, plant_id, plant_id, plant_id),
    ).fetchone()
    if row is None or row["timestamp"] is None:
        return None
    return dict(row)


def fetch_latest_image(connection: sqlite3.Connection, plant_id: str) -> sqlite3.Row | None:
    if not table_exists(connection, "image_metadata"):
        return None
    return connection.execute(
        """
        SELECT timestamp, camera, angle, local_path, r2_url
        FROM image_metadata
        WHERE plant_id = ?
          AND is_resized = 1
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        (plant_id,),
    ).fetchone()


def fetch_watering_rollup(connection: sqlite3.Connection, plant_id: str) -> sqlite3.Row | None:
    if not table_exists(connection, "watering_events"):
        return None
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return connection.execute(
        """
        SELECT
            MAX(timestamp) AS last_event_at,
            COUNT(*) AS count_24h,
            COALESCE(SUM(duration_sec), 0) AS total_duration_sec_24h
        FROM watering_events
        WHERE plant_id = ?
          AND timestamp >= ?
        """,
        (plant_id, cutoff),
    ).fetchone()


def fetch_daily_summary(connection: sqlite3.Connection, plant_id: str, date_value: str) -> sqlite3.Row | None:
    if not table_exists(connection, "daily_aggregates"):
        return None
    row = connection.execute(
        """
        SELECT
            date,
            avg_soil_moisture,
            avg_temperature,
            avg_humidity,
            avg_light,
            total_watering_count,
            total_watering_sec,
            image_count,
            sensor_reading_count
        FROM daily_aggregates
        WHERE plant_id = ?
          AND date = ?
        LIMIT 1
        """,
        (plant_id, date_value),
    ).fetchone()
    if row is not None:
        return row

    return connection.execute(
        """
        WITH sensor_rollup AS (
            SELECT
                AVG(soil_moisture) AS avg_soil_moisture,
                AVG(temperature) AS avg_temperature,
                AVG(humidity) AS avg_humidity,
                AVG(light) AS avg_light,
                COUNT(*) AS sensor_reading_count
            FROM sensor_logs
            WHERE plant_id = ?
              AND DATE(timestamp) = ?
        ),
        watering_rollup AS (
            SELECT
                COUNT(*) AS total_watering_count,
                COALESCE(SUM(duration_sec), 0) AS total_watering_sec
            FROM watering_events
            WHERE plant_id = ?
              AND DATE(timestamp) = ?
        ),
        image_rollup AS (
            SELECT COUNT(*) AS image_count
            FROM image_metadata
            WHERE plant_id = ?
              AND DATE(timestamp) = ?
        )
        SELECT
            ? AS date,
            sensor_rollup.avg_soil_moisture,
            sensor_rollup.avg_temperature,
            sensor_rollup.avg_humidity,
            sensor_rollup.avg_light,
            watering_rollup.total_watering_count,
            watering_rollup.total_watering_sec,
            image_rollup.image_count,
            sensor_rollup.sensor_reading_count
        FROM sensor_rollup
        CROSS JOIN watering_rollup
        CROSS JOIN image_rollup
        """,
        (plant_id, date_value, plant_id, date_value, plant_id, date_value, date_value),
    ).fetchone()


def load_json_field(value: str | None) -> object:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def is_sowing_detail(detail: object) -> bool:
    if not isinstance(detail, dict):
        return False
    event_type = str(detail.get("eventType") or detail.get("event_type") or "").strip().lower()
    phase = str(detail.get("phase") or "").strip().lower()
    return event_type in {"sowing", "seed_sowing", "播種", "種まき"} or phase in {
        "sown",
        "seeded",
        "播種済み",
        "種まき済み",
    }


def is_germination_detail(detail: object) -> bool:
    if not isinstance(detail, dict):
        return False
    event_type = str(detail.get("eventType") or detail.get("event_type") or "").strip().lower()
    phase = str(detail.get("phase") or "").strip().lower()
    return event_type in GERMINATION_EVENT_TYPES or phase in GERMINATION_PHASES


def optional_float(value: object) -> float | None:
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
) -> list[dict[str, object]]:
    if not table_exists(connection, "grow_logs"):
        return []
    rows = connection.execute(
        """
        SELECT plant_id, timestamp, summary, detail_json
        FROM grow_logs
        WHERE log_kind = 'observation'
        ORDER BY timestamp DESC
        LIMIT 200
        """
    ).fetchall()

    outcomes: list[dict[str, object]] = []
    for row in rows:
        detail = load_json_field(row["detail_json"])
        if not is_germination_detail(detail):
            continue
        detail_crop = str(detail.get("crop") or "").strip().lower() if isinstance(detail, dict) else ""
        if crop and detail_crop and detail_crop != crop.lower():
            continue
        temperature_sum = optional_float(
            (
                detail.get("temperatureSumAtGerminationCelsiusDays")
                or detail.get("observedCelsiusDaysAtGermination")
                or detail.get("observedCelsiusDays")
            )
            if isinstance(detail, dict)
            else None
        )
        outcomes.append(
            {
                "plantId": row["plant_id"],
                "recordedAt": row["timestamp"],
                "observedLocalDate": (
                    detail.get("germinatedOnLocalDate") or detail.get("observedLocalDate")
                    if isinstance(detail, dict)
                    else None
                ),
                "daysSinceSowing": detail.get("daysSinceSowing") if isinstance(detail, dict) else None,
                "temperatureSumAtGerminationCelsiusDays": (
                    round(temperature_sum, 1) if temperature_sum is not None else None
                ),
                "summary": row["summary"],
            }
        )
        if len(outcomes) >= limit:
            break
    return outcomes


def whole_days_since(start: datetime, end: datetime | None = None) -> int:
    reference = end or datetime.now(timezone.utc)
    return max(0, (reference.astimezone().date() - start.astimezone().date()).days)


def local_iso(value: datetime | str | None) -> str | None:
    parsed = parse_timestamp(value) if isinstance(value, str) else value
    if parsed is None:
        return None
    return parsed.astimezone().replace(microsecond=0).isoformat()


def local_date(value: datetime | str | None) -> str | None:
    parsed = parse_timestamp(value) if isinstance(value, str) else value
    if parsed is None:
        return None
    return parsed.astimezone().date().isoformat()


def fetch_sowing_context(connection: sqlite3.Connection, plant_id: str) -> dict[str, object] | None:
    if not table_exists(connection, "grow_logs"):
        return None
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
        detail = load_json_field(row["detail_json"])
        if not is_sowing_detail(detail):
            continue
        if isinstance(detail, dict):
            sown_at_raw = detail.get("sownAt") or detail.get("sown_at") or row["timestamp"]
        else:
            sown_at_raw = row["timestamp"]
        sown_at = parse_timestamp(str(sown_at_raw))
        if sown_at is None:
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
    sowing_context: dict[str, object] | None,
) -> dict[str, object] | None:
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

    daily: list[dict[str, object]] = []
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
        float(item["temperatureCelsiusDays"])
        for item in daily[-GERMINATION_RECENT_DAYS:]
        if float(item["temperatureCelsiusDays"]) > 0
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


def fetch_recent_grow_logs(connection: sqlite3.Connection, plant_id: str, limit: int = 8) -> list[dict[str, object]]:
    if not table_exists(connection, "grow_logs"):
        return []
    rows = connection.execute(
        """
        SELECT grow_log_id, timestamp, log_kind, actor_type, summary, detail_json
        FROM grow_logs
        WHERE plant_id = ?
          AND log_kind != 'report'
        ORDER BY timestamp DESC
        LIMIT ?
        """,
        (plant_id, limit),
    ).fetchall()
    return [
        {
            "growLogId": row["grow_log_id"],
            "timestamp": row["timestamp"],
            "logKind": row["log_kind"],
            "actorType": row["actor_type"],
            "summary": row["summary"],
            "detail": load_json_field(row["detail_json"]),
        }
        for row in rows
    ]


def fetch_recent_decisions(connection: sqlite3.Connection, plant_id: str, limit: int = 3) -> list[dict[str, object]]:
    if not table_exists(connection, "ai_decisions"):
        return []
    rows = connection.execute(
        """
        SELECT decision_id, decision_type, status, confidence, recommended_duration_sec,
               created_at, rationale_text
        FROM ai_decisions
        WHERE plant_id = ?
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (plant_id, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def build_status_snapshot(
    *,
    plant_id: str,
    sensor_row: sqlite3.Row | None,
    image_row: sqlite3.Row | None,
    watering_row: sqlite3.Row | None,
    germination_context: dict[str, object] | None,
) -> str:
    lines = [
        f"ナエ定期報告 {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')}",
        f"株: {plant_id}",
    ]
    if sensor_row is None:
        lines.append("センサー: 未取得")
    else:
        lines.extend(
            [
                f"土壌水分: {format_soil_moisture(sensor_row['soil_moisture'])}",
                "気温/湿度: "
                + f"{format_optional_float(sensor_row['temperature'], 'C')} / "
                + f"{format_optional_float(sensor_row['humidity'], '%')}",
                f"照度: {format_optional_float(sensor_row['light'], ' lux', digits=0)}",
                f"最終センサー時刻: {format_local_timestamp(sensor_row['timestamp'])}",
            ]
        )

    if watering_row is None or watering_row["count_24h"] in {None, 0}:
        lines.append("直近24hの給水: なし")
    else:
        lines.append(
            "直近24hの給水: "
            + f"{watering_row['count_24h']}回 / 合計{watering_row['total_duration_sec_24h']}秒"
        )
        lines.append(f"最終給水: {format_local_timestamp(watering_row['last_event_at'])}")

    if image_row is None:
        lines.append("最新画像: 未取得")
    else:
        lines.append(f"最新画像: {format_local_timestamp(image_row['timestamp'])} ({image_row['angle']})")

    if germination_context:
        estimated_days = germination_context.get("estimatedDaysRemaining")
        observed_temp_sum = germination_context.get("observedCelsiusDays")
        if estimated_days is None:
            lines.append(f"発芽予測: 積算温度 {observed_temp_sum}℃日、予測は保留")
        elif estimated_days == 0:
            lines.append(f"発芽予測: 積算温度 {observed_temp_sum}℃日、そろそろ見えてもよい頃")
        else:
            lines.append(f"発芽予測: 積算温度 {observed_temp_sum}℃日、あと約{estimated_days}日")

    return "\n".join(lines)


def build_daily_summary(plant_id: str, date_value: str, summary_row: sqlite3.Row | None) -> str:
    lines = [
        f"ナエ日次サマリー {date_value}",
        f"株: {plant_id}",
    ]
    if summary_row is None or summary_row["sensor_reading_count"] in {None, 0}:
        lines.append("当日の集計データはまだありません。")
        return "\n".join(lines)

    lines.extend(
        [
            f"平均土壌水分: {format_soil_moisture(summary_row['avg_soil_moisture'])}",
            "平均気温/湿度: "
            + f"{format_optional_float(summary_row['avg_temperature'], 'C')} / "
            + f"{format_optional_float(summary_row['avg_humidity'], '%')}",
            f"平均照度: {format_optional_float(summary_row['avg_light'], ' lux', digits=0)}",
            f"給水: {summary_row['total_watering_count'] or 0}回 / 合計{summary_row['total_watering_sec'] or 0}秒",
            f"撮影枚数: {summary_row['image_count'] or 0}枚",
            f"センサー取得回数: {summary_row['sensor_reading_count'] or 0}回",
        ]
    )
    return "\n".join(lines)


def build_camera_missing(plant_id: str, image_row: sqlite3.Row | None, stale_minutes: int) -> str:
    lines = [
        f"ナエ異常通知 {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')}",
        f"株: {plant_id}",
        f"カメラ画像が {stale_minutes} 分以上更新されていません。",
    ]
    if image_row is None:
        lines.append("最新画像: 一度も記録されていません。")
    else:
        lines.append(f"最後の画像: {format_local_timestamp(image_row['timestamp'])}")
    return "\n".join(lines)


def row_to_dict(row: sqlite3.Row | dict[str, object] | None) -> dict[str, object] | None:
    if row is None:
        return None
    if isinstance(row, dict):
        return row
    return dict(row)


def build_report_context(
    *,
    connection: sqlite3.Connection,
    config: Config,
    sensor_row: dict[str, object] | None,
    image_row: sqlite3.Row | None,
    watering_row: sqlite3.Row | None,
    template_message: str,
    sowing_context: dict[str, object] | None,
    germination_context: dict[str, object] | None,
) -> dict[str, object]:
    return {
        "plantId": config.plant_id,
        "reportType": config.report_type,
        "reportDate": config.report_date,
        "generatedAt": utc_now(),
        "localGeneratedAt": datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "localDate": datetime.now().astimezone().date().isoformat(),
        "templateMessage": template_message,
        "sensor": sensor_row,
        "latestImage": row_to_dict(image_row),
        "watering24h": row_to_dict(watering_row),
        "sowing": sowing_context,
        "germination": germination_context,
        "recentGrowLogs": fetch_recent_grow_logs(connection, config.plant_id),
        "recentDecisions": fetch_recent_decisions(connection, config.plant_id),
    }


def build_single_plant_report_context(
    *,
    connection: sqlite3.Connection,
    config: Config,
    plant_id: str,
) -> dict[str, object]:
    sensor_row = fetch_latest_sensor(connection, plant_id)
    image_row = fetch_latest_image(connection, plant_id)
    watering_row = fetch_watering_rollup(connection, plant_id)
    sowing_context = fetch_sowing_context(connection, plant_id)
    germination_context = fetch_germination_context(connection, plant_id, sowing_context)
    template_message = build_status_snapshot(
        plant_id=plant_id,
        sensor_row=sensor_row,
        image_row=image_row,
        watering_row=watering_row,
        germination_context=germination_context,
    )
    return {
        "plantId": plant_id,
        "templateMessage": template_message,
        "sensor": sensor_row,
        "latestImage": row_to_dict(image_row),
        "watering24h": row_to_dict(watering_row),
        "sowing": sowing_context,
        "germination": germination_context,
        "recentGrowLogs": fetch_recent_grow_logs(connection, plant_id),
        "recentDecisions": fetch_recent_decisions(connection, plant_id),
    }


def build_multi_report_context(
    *,
    connection: sqlite3.Connection,
    config: Config,
) -> dict[str, object]:
    plant_contexts = [
        build_single_plant_report_context(
            connection=connection,
            config=config,
            plant_id=plant_id,
        )
        for plant_id in config.plant_ids
    ]
    return {
        "plantId": config.plant_id,
        "plantIds": config.plant_ids,
        "reportType": config.report_type,
        "reportDate": config.report_date,
        "generatedAt": utc_now(),
        "localGeneratedAt": datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "localDate": datetime.now().astimezone().date().isoformat(),
        "templateMessage": "\n\n".join(str(item["templateMessage"]) for item in plant_contexts),
        "plants": plant_contexts,
    }


def build_openclaw_report_prompt(context: dict[str, object]) -> str:
    return "\n".join(
        [
            "あなたはProject Naeの栽培AIエージェントです。",
            "LINEで朝昼夕に送る短い定期レポートを作ってください。",
            "",
            "方針:",
            "- 日本語で、LINEで読みやすく短く。",
            "- 単なる数値一覧ではなく、播種後日数、直近作業ログ、センサー値、画像更新、水やり状況を統合してください。",
            "- context.plants がある場合は、各 plantId を別々の株として扱い、バジルとイチゴの両方に短く触れてください。",
            "- context.plants[].latestImage がある場合は、その株の最新画像時刻と camera/angle を使ってください。",
            "- 事実と推測を混ぜないでください。未取得の項目は未取得と書いてください。",
            "- 今日/昨日/明日などの相対日付は context.localGeneratedAt と context.localDate のJST基準で解釈してください。UTC日付を今日として扱わないでください。",
            "- 温湿度などの数値は context.sensor の値を優先してください。",
            "- context.sowing があれば、context.sowing.daysSinceSowing と context.sowing.sownLocalDate を使って播種後N日目を入れてください。",
            "- context.germination があれば、発芽予測はその値を使ってください。これは室温ベースの仮説なので断定せず、「積算温度ベースではあとN日くらい」と短く書いてください。",
            "- 「積算温度」と言うときは context.germination.observedCelsiusDays を使ってください。",
            "- context.germination.estimatedDaysRemainingRange があれば、必要に応じて「あとN〜M日くらい」のように表現してください。0日は「そろそろ見えてもよい頃」と表現してください。",
            "- context.germination.historicalOutcomes があれば、同じ作物の過去実測として扱ってください。予測値を断定的に置き換えず、必要なら「前回は約X℃日で発芽」のように補足してください。",
            "- recentGrowLogs から直近の人間作業や観察を1つか2つだけ拾ってください。",
            "- 水やり実行は提案しないでください。必要なら「確認して」とだけ書いてください。",
            "- 最大600文字程度。",
            "- 出力はJSONオブジェクトだけ。Markdown、コードフェンス、前置きは禁止。",
            "",
            "出力形式:",
            json.dumps({"message": "LINEに送る定期レポート本文"}, ensure_ascii=False, indent=2),
            "",
            "context:",
            json.dumps(context, ensure_ascii=False, indent=2),
        ]
    )


def extract_json_object(text: str) -> dict[str, object] | None:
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


def run_openclaw_report(config: Config, context: dict[str, object]) -> str:
    env = os.environ.copy()
    env.setdefault("OPENCLAW_NO_RESPAWN", "1")
    completed = subprocess.run(
        [
            config.openclaw_bin,
            "agent",
            "--agent",
            config.openclaw_agent,
            "--message",
            build_openclaw_report_prompt(context),
        ],
        cwd=str(config.base_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=config.openclaw_timeout_sec,
        check=False,
    )
    stdout = completed.stdout.strip()
    stderr = completed.stderr.strip()
    if completed.returncode != 0:
        raise RuntimeError(stderr or stdout or f"openclaw exited with {completed.returncode}")
    if not stdout:
        raise RuntimeError(stderr or "openclaw returned an empty response")

    parsed = extract_json_object(stdout)
    if parsed is None:
        return trim_text(stdout, config.openclaw_max_chars)
    message = str(parsed.get("message") or parsed.get("reply") or "").strip()
    if not message:
        raise RuntimeError("openclaw report did not include message")
    return trim_text(message, config.openclaw_max_chars)


def discover_public_base_url(config: Config) -> str | None:
    if config.public_base_url:
        return config.public_base_url.rstrip("/")
    if not config.cloudflared_log_path.is_file():
        return None
    text = config.cloudflared_log_path.read_text(encoding="utf-8", errors="ignore")
    matches = re.findall(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com", text)
    if not matches:
        return None
    return matches[-1].rstrip("/")


def build_public_media_url(config: Config, local_path: str | None) -> str | None:
    if not local_path:
        return None
    base_url = discover_public_base_url(config)
    if not base_url:
        return None
    candidate = Path(local_path).expanduser().resolve()
    media_root = config.media_root.resolve()
    try:
        relative = candidate.relative_to(media_root)
    except ValueError:
        return None
    encoded_relative = "/".join(urllib.parse.quote(part) for part in relative.parts)
    return f"{base_url}/media/{encoded_relative}"


def image_url_for_row(config: Config, image_row: sqlite3.Row | None) -> str | None:
    if image_row is None:
        return None
    image_url = image_row["r2_url"]
    if image_url:
        return image_url
    return build_public_media_url(config, image_row["local_path"])


def latest_image_urls_for_report(connection: sqlite3.Connection, config: Config) -> list[str]:
    image_urls: list[str] = []
    for plant_id in config.plant_ids:
        image_url = image_url_for_row(config, fetch_latest_image(connection, plant_id))
        if image_url and image_url not in image_urls:
            image_urls.append(image_url)
    return image_urls


def build_line_messages(
    message_text: str | None,
    image_url: str | None,
    preview_image_url: str | None,
) -> list[dict[str, str]]:
    image_urls = [image_url] if image_url else []
    preview_image_urls = [preview_image_url] if preview_image_url else []
    return build_line_messages_multi(message_text, image_urls, preview_image_urls)


def build_line_messages_multi(
    message_text: str | None,
    image_urls: list[str],
    preview_image_urls: list[str] | None = None,
) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    if message_text:
        messages.append({"type": "text", "text": message_text})
    preview_image_urls = preview_image_urls or []
    for index, image_url in enumerate(image_urls[:4]):
        preview_image_url = preview_image_urls[index] if index < len(preview_image_urls) else image_url
        messages.append(
            {
                "type": "image",
                "originalContentUrl": image_url,
                "previewImageUrl": preview_image_url or image_url,
            }
        )
    if not messages:
        raise RuntimeError("either message text or image url is required")
    return messages


def send_line_push(
    access_token: str,
    push_url: str,
    recipient_id: str,
    messages: list[dict[str, str]],
) -> dict[str, object]:
    payload = json.dumps(
        {
            "to": recipient_id,
            "messages": messages,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        push_url,
        data=payload,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {access_token}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        body = response.read().decode("utf-8")
        return {
            "status": response.status,
            "body": body,
        }


def parse_args(
    config: Config,
) -> tuple[Config, str | None, str | None, str | None, str | None, bool]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plant-id", default=config.plant_id)
    parser.add_argument("--plant-ids", default=",".join(config.plant_ids))
    parser.add_argument("--recipient-id", default=config.recipient_id)
    parser.add_argument("--report-type", default=config.report_type)
    parser.add_argument("--report-date", default=config.report_date)
    parser.add_argument("--camera-stale-minutes", type=int, default=config.camera_stale_minutes)
    parser.add_argument("--message-text")
    parser.add_argument("--image-url")
    parser.add_argument("--preview-image-url")
    parser.add_argument("--public-base-url", default=config.public_base_url)
    parser.add_argument("--no-latest-image", action="store_true")
    parser.add_argument("--idempotency-key")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    config.plant_ids = parse_csv_values(args.plant_ids) or parse_csv_values(args.plant_id)
    config.plant_id = config.plant_ids[0] if config.plant_ids else args.plant_id.strip()
    config.recipient_id = args.recipient_id.strip()
    config.report_type = args.report_type.strip() or config.report_type
    config.report_date = args.report_date.strip() or config.report_date
    config.camera_stale_minutes = args.camera_stale_minutes
    config.public_base_url = args.public_base_url.strip()
    if args.no_latest_image:
        config.include_latest_image = False
    return (
        config,
        args.message_text,
        args.image_url,
        args.preview_image_url,
        args.idempotency_key,
        bool(args.dry_run),
    )


def existing_report(connection: sqlite3.Connection, report_key: str | None) -> sqlite3.Row | None:
    if not report_key:
        return None
    return connection.execute(
        """
        SELECT report_id, report_key, report_type, sent_at, status, response_json
        FROM line_report_history
        WHERE report_key = ?
        LIMIT 1
        """,
        (report_key,),
    ).fetchone()


def insert_pending_report(
    connection: sqlite3.Connection,
    *,
    report_id: str,
    report_key: str | None,
    plant_id: str,
    recipient_id: str,
    report_type: str,
    message_text: str,
) -> None:
    connection.execute(
        """
        INSERT INTO line_report_history (
            report_id,
            report_key,
            plant_id,
            recipient_id,
            report_type,
            message_text,
            created_at,
            sent_at,
            status,
            response_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'pending', NULL)
        """,
        (report_id, report_key, plant_id, recipient_id, report_type, message_text, utc_now()),
    )
    connection.commit()


def update_report_result(
    connection: sqlite3.Connection,
    *,
    report_id: str,
    status: str,
    response_json: dict[str, object],
) -> None:
    sent_at = utc_now() if status == "sent" else None
    connection.execute(
        """
        UPDATE line_report_history
        SET status = ?, sent_at = ?, response_json = ?
        WHERE report_id = ?
        """,
        (status, sent_at, json.dumps(response_json, ensure_ascii=False), report_id),
    )
    connection.commit()


def build_message(connection: sqlite3.Connection, config: Config) -> str:
    if len(config.plant_ids) > 1 and config.report_type == "status_snapshot":
        context = build_multi_report_context(connection=connection, config=config)
        template_message = str(context["templateMessage"])
        if not config.openclaw_report_enabled:
            return trim_text(template_message, config.openclaw_max_chars)
        try:
            return run_openclaw_report(config, context)
        except Exception as error:
            fallback_note = f"AI所見は一時的に省略しました: {error}"
            return trim_text(f"{template_message}\n{fallback_note}", config.openclaw_max_chars)

    if len(config.plant_ids) > 1 and config.report_type == "daily_summary":
        lines = []
        for plant_id in config.plant_ids:
            summary_row = fetch_daily_summary(connection, plant_id, config.report_date)
            lines.append(build_daily_summary(plant_id, config.report_date, summary_row))
        return trim_text("\n\n".join(lines), config.openclaw_max_chars)

    if len(config.plant_ids) > 1 and config.report_type == "camera_missing":
        lines = []
        for plant_id in config.plant_ids:
            image_row = fetch_latest_image(connection, plant_id)
            lines.append(build_camera_missing(plant_id, image_row, config.camera_stale_minutes))
        return trim_text("\n\n".join(lines), config.openclaw_max_chars)

    sensor_row = fetch_latest_sensor(connection, config.plant_id)
    image_row = fetch_latest_image(connection, config.plant_id)
    watering_row = fetch_watering_rollup(connection, config.plant_id)
    sowing_context = fetch_sowing_context(connection, config.plant_id)
    germination_context = fetch_germination_context(connection, config.plant_id, sowing_context)

    if config.report_type == "status_snapshot":
        template_message = build_status_snapshot(
            plant_id=config.plant_id,
            sensor_row=sensor_row,
            image_row=image_row,
            watering_row=watering_row,
            germination_context=germination_context,
        )
        if not config.openclaw_report_enabled:
            return template_message
        context = build_report_context(
            connection=connection,
            config=config,
            sensor_row=sensor_row,
            image_row=image_row,
            watering_row=watering_row,
            template_message=template_message,
            sowing_context=sowing_context,
            germination_context=germination_context,
        )
        try:
            return run_openclaw_report(config, context)
        except Exception as error:
            fallback_note = f"AI所見は一時的に省略しました: {error}"
            return trim_text(f"{template_message}\n{fallback_note}", config.openclaw_max_chars)

    if config.report_type == "daily_summary":
        summary_row = fetch_daily_summary(connection, config.plant_id, config.report_date)
        return build_daily_summary(config.plant_id, config.report_date, summary_row)

    if config.report_type == "camera_missing":
        return build_camera_missing(config.plant_id, image_row, config.camera_stale_minutes)

    raise RuntimeError(f"unsupported report type: {config.report_type}")


def main() -> int:
    (
        config,
        message_text_override,
        image_url,
        preview_image_url,
        report_key,
        dry_run,
    ) = parse_args(Config.from_env())

    try:
        config.validate()
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1

    connection = connect_db(config.db_path)
    try:
        existing = existing_report(connection, report_key)
        if existing is not None:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "skipped": True,
                        "reason": "duplicate_report_key",
                        "reportKey": report_key,
                        "status": existing["status"],
                        "sentAt": existing["sent_at"],
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        message_text = message_text_override or (None if image_url else build_message(connection, config))
        image_urls: list[str] = []
        if image_url is None and config.include_latest_image:
            image_urls = latest_image_urls_for_report(connection, config)
            image_url = image_urls[0] if image_urls else None
        elif image_url:
            image_urls = [image_url]
        if preview_image_url is None:
            preview_image_url = image_url
        preview_image_urls = [preview_image_url] if preview_image_url else []
        messages = build_line_messages_multi(message_text, image_urls, preview_image_urls)
        report_id = str(uuid.uuid4())

        if report_key:
            insert_pending_report(
                connection,
                report_id=report_id,
                report_key=report_key,
                plant_id=",".join(config.plant_ids),
                recipient_id=config.recipient_id,
                report_type=config.report_type,
                message_text=message_text,
            )

        if dry_run:
            if report_key:
                update_report_result(
                    connection,
                    report_id=report_id,
                    status="skipped",
                    response_json={"dryRun": True},
                )
            print(
                json.dumps(
                    {
                        "ok": True,
                        "dryRun": True,
                        "messages": messages,
                        "plantIds": config.plant_ids,
                    },
                    ensure_ascii=False,
                )
            )
            return 0

        response_json = send_line_push(
            access_token=config.access_token,
            push_url=config.line_push_url,
            recipient_id=config.recipient_id,
            messages=messages,
        )

        if report_key:
            update_report_result(
                connection,
                report_id=report_id,
                status="sent",
                response_json=response_json,
            )

        print(
            json.dumps(
                {
                    "ok": True,
                    "reportType": config.report_type,
                    "plantIds": config.plant_ids,
                    "recipientId": config.recipient_id,
                    "sentAt": utc_now(),
                },
                ensure_ascii=False,
            )
        )
        return 0
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8")
        if report_key:
            update_report_result(
                connection,
                report_id=report_id,
                status="failed",
                response_json={"status": error.code, "body": detail},
            )
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "line_push_failed",
                    "status": error.code,
                    "detail": detail,
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as error:
        if report_key and "report_id" in locals():
            update_report_result(
                connection,
                report_id=report_id,
                status="failed",
                response_json={"error": str(error)},
            )
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
