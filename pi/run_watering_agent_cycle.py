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
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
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
    openclaw_assessment_enabled: bool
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
        return cls(
            base_dir=base_dir,
            db_path=db_path,
            plant_id=os.getenv("PROJECT_NAE_PLANT_ID", "default").strip() or "default",
            agent_base_url=os.getenv("PROJECT_NAE_AGENT_BASE_URL", "http://127.0.0.1:8788").rstrip("/"),
            timeout_sec=int(os.getenv("PROJECT_NAE_AGENT_TIMEOUT_SEC", "30")),
            confirm_dry_run=env_bool("PROJECT_NAE_AGENT_CONFIRM_DRY_RUN", False),
            execute_dry_run=env_bool("PROJECT_NAE_AGENT_EXECUTE_DRY_RUN", False),
            max_execute_per_run=int(os.getenv("PROJECT_NAE_AGENT_MAX_EXECUTE_PER_RUN", "3")),
            openclaw_assessment_enabled=env_bool("PROJECT_NAE_AGENT_OPENCLAW_ASSESSMENT", True),
            openclaw_bin=os.getenv("PROJECT_NAE_OPENCLAW_BIN", "openclaw").strip() or "openclaw",
            openclaw_agent=os.getenv("PROJECT_NAE_OPENCLAW_AGENT", "main").strip() or "main",
            openclaw_timeout_sec=int(os.getenv("PROJECT_NAE_OPENCLAW_TIMEOUT_SEC", "180")),
            openclaw_max_chars=int(os.getenv("PROJECT_NAE_OPENCLAW_ASSESSMENT_MAX_CHARS", "6000")),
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
        if self.openclaw_timeout_sec <= 0:
            raise RuntimeError("PROJECT_NAE_OPENCLAW_TIMEOUT_SEC must be > 0")
        if self.openclaw_max_chars <= 0:
            raise RuntimeError("PROJECT_NAE_OPENCLAW_ASSESSMENT_MAX_CHARS must be > 0")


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


def fetch_latest_state(config: Config) -> dict[str, Any]:
    query = urllib.parse.urlencode({"plantId": config.plant_id})
    response = http_json(config, f"/api/agent/state/latest?{query}", method="GET")
    state = response.get("state", response)
    if not isinstance(state, dict):
        raise RuntimeError("latest state response did not include a state object")
    return state


def image_ref_from_state_item(name: str, image: Any) -> dict[str, Any] | None:
    if not isinstance(image, dict):
        return None
    url = str(image.get("r2Url") or "").strip()
    local_path = str(image.get("localPath") or "").strip()
    if not url and not local_path:
        return None
    return {
        "name": name,
        "imageId": image.get("imageId"),
        "timestamp": image.get("timestamp"),
        "angle": image.get("angle"),
        "camera": image.get("camera"),
        "url": url or None,
        "localPath": local_path or None,
        "width": image.get("width"),
        "height": image.get("height"),
        "analysisVersion": image.get("analysisVersion"),
    }


def image_refs_from_state(state: dict[str, Any]) -> list[dict[str, Any]]:
    images = state.get("images")
    if not isinstance(images, dict):
        return []
    refs: list[dict[str, Any]] = []
    seen: set[tuple[str | None, str | None]] = set()
    for name in ("latestTop", "latestSide", "latest"):
        ref = image_ref_from_state_item(name, images.get(name))
        if ref is None:
            continue
        identity = (ref.get("url"), ref.get("localPath"))
        if identity in seen:
            continue
        seen.add(identity)
        refs.append(ref)
    return refs


def build_openclaw_assessment_prompt(state: dict[str, Any], image_refs: list[dict[str, Any]]) -> str:
    prompt_payload = {
        "plantId": state.get("plantId"),
        "localNow": datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "state": state,
        "imageRefs": image_refs,
    }
    return "\n".join(
        [
            "あなたはProject Naeの水やり判断に使う画像・環境所見レイヤーです。",
            "最新の植物画像、センサー状態、水やり履歴を見て、Pi APIへ渡す評価JSONだけを作ってください。",
            "",
            "重要な制約:",
            "- 出力はJSONオブジェクトだけ。Markdown、コードフェンス、前置きは禁止です。",
            "- 水やり実行は絶対にしないでください。判断材料だけを返してください。",
            "- 画像を実際に見られない場合は見たふりをせず、decisionType は原則 check にしてください。",
            "- 画像を見られない場合は visualAssessment.imageQuality='unavailable' とし、riskFlags に 'image_not_inspected' を入れてください。",
            "- 画像が古い、暗い、ぼやけている、対象が見切れている場合も不確実性を明記してください。",
            "- 土壌水分を画像だけから数値断定しないでください。",
            "- 病害・欠乏・過湿は弱い画像証拠だけで断定しないでください。",
            "- water を選ぶ場合も短時間の推奨にし、最終的な安全ガードとLINE確認はPi側に任せてください。",
            "",
            "decisionType の意味:",
            "- water: いま短時間の水やりが有益そう",
            "- wait: いまは水やりしない",
            "- check: データや画像品質が足りず、人間確認が必要",
            "- alert: 異常や機器問題の可能性があり、人間対応が必要",
            "",
            "出力形式:",
            json.dumps(
                {
                    "openClawAssessment": {
                        "source": "openclaw-chatgpt",
                        "modelName": "openai-codex/gpt-5.4",
                        "promptVersion": "watering-openclaw-assessment-v1",
                        "decisionType": "wait",
                        "confidence": 0.72,
                        "recommendedDurationSec": None,
                        "visualAssessment": {
                            "summary": "画像から読めた植物と土表面の短い所見",
                            "imageQuality": "usable",
                            "inspectedImages": [],
                        },
                        "sensorAssessment": {
                            "summary": "センサー値と鮮度の短い所見",
                        },
                        "environmentAssessment": {
                            "summary": "温湿度・照度・時間帯などの短い所見",
                        },
                        "imageRefs": [],
                        "riskFlags": [],
                        "rationale": [
                            "判断理由を短く書く",
                        ],
                    }
                },
                ensure_ascii=False,
                indent=2,
            ),
            "",
            "入力:",
            json.dumps(prompt_payload, ensure_ascii=False, indent=2),
        ]
    )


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


def run_openclaw_assessment(
    config: Config,
    state: dict[str, Any],
    image_refs: list[dict[str, Any]],
) -> dict[str, Any]:
    env = os.environ.copy()
    env.setdefault("OPENCLAW_NO_RESPAWN", "1")
    completed = subprocess.run(
        [
            config.openclaw_bin,
            "agent",
            "--agent",
            config.openclaw_agent,
            "--message",
            build_openclaw_assessment_prompt(state, image_refs),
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
        message = stderr or stdout or f"openclaw exited with {completed.returncode}"
        raise RuntimeError(message[: config.openclaw_max_chars])
    if not stdout:
        raise RuntimeError(stderr or "openclaw returned an empty response")

    parsed = extract_json_object(stdout)
    if parsed is None:
        raise RuntimeError(
            "openclaw assessment did not return JSON: "
            + stdout[: min(config.openclaw_max_chars, 500)]
        )

    assessment = parsed.get("openClawAssessment") or parsed.get("assessment")
    if not isinstance(assessment, dict):
        assessment = parsed
    assessment.setdefault("source", "openclaw-chatgpt")
    assessment.setdefault("promptVersion", "watering-openclaw-assessment-v1")
    assessment.setdefault("analyzedAt", utc_now())
    if image_refs and not assessment.get("imageRefs"):
        assessment["imageRefs"] = image_refs
    return assessment


def build_decision_payload(
    config: Config,
    state: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
    payload: dict[str, Any] = {
        "plantId": config.plant_id,
        "requestedBy": "ai",
    }
    if not config.openclaw_assessment_enabled:
        return payload, None, {"status": "disabled"}

    image_refs = image_refs_from_state(state)
    if not image_refs:
        return payload, None, {"status": "skipped", "reason": "no_image_refs"}

    try:
        assessment = run_openclaw_assessment(config, state, image_refs)
    except Exception as error:
        return payload, None, {"status": "failed", "error": str(error)}

    payload["openClawAssessment"] = assessment
    return payload, assessment, {"status": "completed", "imageRefCount": len(image_refs)}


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

    state = fetch_latest_state(config)
    payload, assessment, assessment_result = build_decision_payload(config, state)
    decision = http_json(
        config,
        "/api/agent/decisions/watering",
        payload=payload,
    )
    confirmation = request_confirmation_if_needed(config, decision)
    return {
        "skipped": False,
        "openClawAssessment": assessment_result,
        "decision": decision,
        "confirmation": confirmation,
        "assessmentSubmitted": assessment is not None,
    }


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
    parser.add_argument("--no-openclaw-assessment", action="store_true")
    args = parser.parse_args()

    config.plant_id = args.plant_id.strip()
    config.agent_base_url = args.agent_base_url.rstrip("/")
    config.timeout_sec = args.timeout_sec
    config.confirm_dry_run = args.confirm_dry_run
    config.execute_dry_run = args.execute_dry_run
    config.max_execute_per_run = args.max_execute_per_run
    if args.no_openclaw_assessment:
        config.openclaw_assessment_enabled = False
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
        "openClawAssessmentEnabled": config.openclaw_assessment_enabled,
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
