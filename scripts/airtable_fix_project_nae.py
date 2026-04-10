#!/usr/bin/env python3
"""Apply safe schema fixes to the Project Nae Airtable base.

This script intentionally avoids destructive changes.
It renames known tables/fields, creates missing fields, adjusts safe field options,
and seeds the Settings table when empty.
"""

from __future__ import annotations

import csv
import getpass
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
BASE_ID = "app1OqPwoI2wMh6eb"
API_BASE = "https://api.airtable.com/v0"


class ApiError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"status={status} body={body}")
        self.status = status
        self.body = body


def token() -> str:
    value = os.environ.get("AIRTABLE_TOKEN", "").strip()
    if value:
        return value
    value = getpass.getpass("AIRTABLE_TOKEN: ").strip()
    if not value:
        raise SystemExit("AIRTABLE_TOKEN is required.")
    return value


def api_request(tok: str, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    url = f"{API_BASE}{path}"
    data = None
    headers = {
        "Authorization": f"Bearer {tok}",
        "Content-Type": "application/json",
    }
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise ApiError(exc.code, body) from exc


def get_schema(tok: str) -> dict[str, Any]:
    return api_request(tok, "GET", f"/meta/bases/{BASE_ID}/tables")


def patch_table(tok: str, table_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    return api_request(tok, "PATCH", f"/meta/bases/{BASE_ID}/tables/{table_id}", payload)


def patch_field(tok: str, table_id: str, field_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    return api_request(tok, "PATCH", f"/meta/bases/{BASE_ID}/tables/{table_id}/fields/{field_id}", payload)


def create_field(tok: str, table_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    return api_request(tok, "POST", f"/meta/bases/{BASE_ID}/tables/{table_id}/fields", payload)


def fetch_records(tok: str, table_name: str, max_records: int = 100) -> list[dict[str, Any]]:
    encoded = urllib.parse.quote(table_name, safe="")
    data = api_request(tok, "GET", f"/{BASE_ID}/{encoded}?maxRecords={max_records}")
    return data.get("records", [])


def create_records(tok: str, table_name: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    encoded = urllib.parse.quote(table_name, safe="")
    return api_request(tok, "POST", f"/{BASE_ID}/{encoded}", {"records": records, "typecast": True})


def table_map(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {table["name"]: table for table in schema.get("tables", [])}


def field_map(table: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {field["name"]: field for field in table.get("fields", [])}


def choice_names(field: dict[str, Any]) -> list[str]:
    return [choice["name"] for choice in (field.get("options") or {}).get("choices", [])]


def rename_settings_table(tok: str, schema: dict[str, Any]) -> dict[str, Any]:
    tables = table_map(schema)
    if "Setteings" in tables and "Settings" not in tables:
        patch_table(tok, tables["Setteings"]["id"], {"name": "Settings"})
        print("[renamed table] Setteings -> Settings")
        return get_schema(tok)
    return schema


def normalize_plants(tok: str, schema: dict[str, Any]) -> dict[str, Any]:
    tables = table_map(schema)
    plants = tables.get("Plants")
    if not plants:
        print("[skip] Plants table missing")
        return schema

    table_id = plants["id"]
    fields = field_map(plants)
    rename_map = {
        "Plant ID": "plant_id",
        "名前": "name",
        "播種日": "planted_at",
        "ステータス": "status",
    }

    for current_name, desired_name in rename_map.items():
        current_field = fields.get(current_name)
        if current_field and desired_name not in fields:
            patch_field(tok, table_id, current_field["id"], {"name": desired_name})
            print(f"[renamed field] Plants.{current_name} -> {desired_name}")
            schema = get_schema(tok)
            plants = table_map(schema)["Plants"]
            fields = field_map(plants)

    if "species" not in fields:
        create_field(tok, table_id, {"name": "species", "type": "singleLineText"})
        print("[created field] Plants.species")
        schema = get_schema(tok)
        plants = table_map(schema)["Plants"]
        fields = field_map(plants)

    if "location" not in fields:
        create_field(tok, table_id, {"name": "location", "type": "singleLineText"})
        print("[created field] Plants.location")
        schema = get_schema(tok)
        plants = table_map(schema)["Plants"]
        fields = field_map(plants)

    status_field = fields.get("status")
    if status_field:
        records = fetch_records(tok, "Plants", max_records=20)
        used_statuses = set()
        for record in records:
            value = record.get("fields", {}).get("status")
            if isinstance(value, str) and value:
                used_statuses.add(value)
        if not used_statuses:
            desired_choices = [{"name": name} for name in ["growing", "harvested", "dead"]]
            try:
                patch_field(
                    tok,
                    table_id,
                    status_field["id"],
                    {"name": "status", "type": "singleSelect", "options": {"choices": desired_choices}},
                )
                print("[updated field options] Plants.status choices -> growing/harvested/dead")
                schema = get_schema(tok)
            except ApiError as exc:
                print(f"[skipped options] Plants.status choices update failed: status={exc.status}")
        else:
            print(f"[skipped options] Plants.status has existing values: {sorted(used_statuses)}")

    return schema


def patch_number_precision(tok: str, table_id: str, field: dict[str, Any], precision: int, fq_name: str) -> None:
    current_precision = (field.get("options") or {}).get("precision")
    if current_precision == precision:
        return
    try:
        patch_field(tok, table_id, field["id"], {"name": field["name"], "type": "number", "options": {"precision": precision}})
        print(f"[updated precision] {fq_name} -> {precision}")
    except ApiError as exc:
        print(f"[skipped precision] {fq_name} failed: status={exc.status}")


def normalize_precisions(tok: str, schema: dict[str, Any]) -> None:
    tables = table_map(schema)

    summary_fields = {
        "avg_soil_moisture": 2,
        "min_soil_moisture": 2,
        "max_soil_moisture": 2,
        "avg_temperature": 2,
        "avg_humidity": 2,
        "avg_light": 2,
    }
    summary = tables.get("Daily Summaries")
    if summary:
        fields = field_map(summary)
        for name, precision in summary_fields.items():
            field = fields.get(name)
            if field and field.get("type") == "number":
                patch_number_precision(tok, summary["id"], field, precision, f"Daily Summaries.{name}")

    ai = tables.get("AI Decisions")
    if ai:
        fields = field_map(ai)
        if fields.get("health_score", {}).get("type") == "number":
            patch_number_precision(tok, ai["id"], fields["health_score"], 1, "AI Decisions.health_score")
        if fields.get("confidence", {}).get("type") == "number":
            patch_number_precision(tok, ai["id"], fields["confidence"], 2, "AI Decisions.confidence")


def seed_settings(tok: str, schema: dict[str, Any]) -> None:
    tables = table_map(schema)
    if "Settings" not in tables:
        return
    existing = fetch_records(tok, "Settings", max_records=20)
    if existing:
        print(f"[skipped seed] Settings already has {len(existing)} record(s)")
        return

    csv_path = ROOT / "db" / "airtable" / "templates" / "settings.csv"
    with csv_path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    records = [{"fields": row} for row in rows]
    if records:
        create_records(tok, "Settings", records)
        print(f"[seeded records] Settings x{len(records)}")


def main() -> int:
    tok = token()
    schema = get_schema(tok)
    schema = rename_settings_table(tok, schema)
    schema = normalize_plants(tok, schema)
    normalize_precisions(tok, schema)
    schema = get_schema(tok)
    seed_settings(tok, schema)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
