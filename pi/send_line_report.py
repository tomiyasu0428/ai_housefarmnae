#!/usr/bin/env python3
"""Send Project Nae status reports to LINE from Raspberry Pi."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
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


@dataclass
class Config:
    base_dir: Path
    db_path: Path
    media_root: Path
    plant_id: str
    recipient_id: str
    report_type: str
    camera_stale_minutes: int
    access_token: str
    line_push_url: str
    report_date: str
    public_base_url: str
    cloudflared_log_path: Path
    include_latest_image: bool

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
        return cls(
            base_dir=base_dir,
            db_path=db_path,
            media_root=media_root,
            plant_id=os.getenv("PROJECT_NAE_PLANT_ID", "").strip(),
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
        )

    def validate(self) -> None:
        if not self.plant_id:
            raise RuntimeError("PROJECT_NAE_PLANT_ID or --plant-id is required")
        if not self.recipient_id:
            raise RuntimeError("PROJECT_NAE_LINE_RECIPIENT_ID or --recipient-id is required")
        if not self.access_token:
            raise RuntimeError("LINE_CHANNEL_ACCESS_TOKEN is required")
        if self.camera_stale_minutes <= 0:
            raise RuntimeError("camera stale minutes must be > 0")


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
          AND angle = 'top'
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


def build_status_snapshot(
    *,
    plant_id: str,
    sensor_row: sqlite3.Row | None,
    image_row: sqlite3.Row | None,
    watering_row: sqlite3.Row | None,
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


def build_line_messages(
    message_text: str | None,
    image_url: str | None,
    preview_image_url: str | None,
) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    if message_text:
        messages.append({"type": "text", "text": message_text})
    if image_url:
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

    config.plant_id = args.plant_id.strip()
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
    sensor_row = fetch_latest_sensor(connection, config.plant_id)
    image_row = fetch_latest_image(connection, config.plant_id)
    watering_row = fetch_watering_rollup(connection, config.plant_id)

    if config.report_type == "status_snapshot":
        return build_status_snapshot(
            plant_id=config.plant_id,
            sensor_row=sensor_row,
            image_row=image_row,
            watering_row=watering_row,
        )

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
        latest_image_row = fetch_latest_image(connection, config.plant_id)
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
        if image_url is None and config.include_latest_image:
            image_url = None if latest_image_row is None else latest_image_row["r2_url"]
            if not image_url:
                image_url = build_public_media_url(
                    config,
                    None if latest_image_row is None else latest_image_row["local_path"],
                )
        if preview_image_url is None:
            preview_image_url = image_url
        messages = build_line_messages(message_text, image_url, preview_image_url)
        report_id = str(uuid.uuid4())

        if report_key:
            insert_pending_report(
                connection,
                report_id=report_id,
                report_key=report_key,
                plant_id=config.plant_id,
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
