#!/usr/bin/env python3
"""Process queued LINE commands with OpenClaw and send LINE replies."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import urllib.error
from typing import Any

import line_webhook_receiver as nae


BRIDGE_NAME = "openclaw-line-bridge"
DEFAULT_MAX_REPLY_CHARS = 1200


class BridgeConfig:
    def __init__(self) -> None:
        self.openclaw_bin = os.getenv("PROJECT_NAE_OPENCLAW_BIN", "openclaw").strip() or "openclaw"
        self.openclaw_agent = os.getenv("PROJECT_NAE_OPENCLAW_AGENT", "main").strip() or "main"
        self.openclaw_timeout_sec = int(os.getenv("PROJECT_NAE_OPENCLAW_TIMEOUT_SEC", "180"))
        self.max_per_run = int(os.getenv("PROJECT_NAE_LINE_COMMAND_MAX_PER_RUN", "3"))
        self.max_reply_chars = int(os.getenv("PROJECT_NAE_LINE_COMMAND_MAX_REPLY_CHARS", str(DEFAULT_MAX_REPLY_CHARS)))
        self.dry_run = os.getenv("PROJECT_NAE_LINE_COMMAND_DRY_RUN", "0").strip() == "1"

    def validate(self) -> None:
        if self.openclaw_timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_OPENCLAW_TIMEOUT_SEC must be > 0")
        if self.max_per_run <= 0:
            raise RuntimeError("PROJECT_NAE_LINE_COMMAND_MAX_PER_RUN must be > 0")
        if self.max_reply_chars <= 0:
            raise RuntimeError("PROJECT_NAE_LINE_COMMAND_MAX_REPLY_CHARS must be > 0")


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


def load_recent_context(plant_id: str) -> dict[str, Any]:
    connection = nae.connect_db()
    try:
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
            "payload": command["payload"],
        },
        "context": context,
    }
    return "\n".join(
        [
            "あなたはProject Naeの栽培AIエージェントです。",
            "LINEで届いたユーザーの質問に、日本語で短く実用的に返信してください。",
            "",
            "制約:",
            "- 返答だけを出力してください。前置きやJSONは不要です。",
            "- 最大700文字程度。",
            "- 水やり・ポンプ・SwitchBotの実行は絶対に直接実行しないでください。",
            "- 水やりが必要そうな場合も、Project Nae Pi APIの安全ガードとLINE確認が必要だと説明してください。",
            "- センサーや画像が古い/欠損している場合は、その不確実性を明記してください。",
            "- 分からないことは推測で断定しないでください。",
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
    return trim_reply(stdout, CONFIG.max_reply_chars)


def deterministic_reply(command: dict[str, Any]) -> str | None:
    command_type = command["command_type"]
    payload = command.get("payload") or {}

    if command_type == "confirmation_response":
        result = payload.get("confirmationResult")
        if isinstance(result, dict) and result.get("matched"):
            if result.get("confirmationStatus") == "approved":
                return "水やりを承認しました。安全条件を満たせば、次の承認済み水やり実行処理でポンプを動かします。"
            if result.get("confirmationStatus") == "rejected":
                return "水やりは見送りとして記録しました。"
        return "確認待ちの水やりは見つかりませんでした。"

    if command_type == "memo":
        text = command["command_text"].strip()
        memo_text = text.split(":", 1)[1].strip() if ":" in text else text
        nae.append_grow_log(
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
        )
        return f"メモしました: {memo_text or text}"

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


def mark_completed(command: dict[str, Any], reply_text: str, line_response: dict[str, Any]) -> None:
    note = json.dumps(
        {
            "reply": reply_text,
            "lineResponse": line_response,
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
            },
            "correlationId": command["command_id"],
        }
    )


def mark_failed(command: dict[str, Any], error: Exception) -> None:
    nae.update_command_status(command["command_id"], "failed", BRIDGE_NAME, trim_reply(str(error), 1800))


def process_command(command: dict[str, Any]) -> dict[str, Any]:
    try:
        reply_text = deterministic_reply(command)
        if reply_text is None:
            context = load_recent_context(command["plant_id"])
            prompt = build_openclaw_prompt(command, context)
            reply_text = run_openclaw(prompt)
        line_response = send_reply(command, reply_text)
        mark_completed(command, reply_text, line_response)
        return {"commandId": command["command_id"], "status": "completed", "reply": reply_text}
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
