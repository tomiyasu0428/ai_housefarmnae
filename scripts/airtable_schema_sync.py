#!/usr/bin/env python3
"""Inspect and partially sync the Airtable schema for Project Nae.

Usage:
  python scripts/airtable_schema_sync.py diff --base-id appXXXX
  python scripts/airtable_schema_sync.py apply --base-id appXXXX

Behavior:
  - Reads the desired schema from db/airtable/project-nae-base.json
  - Prompts for AIRTABLE_TOKEN if the env var is missing
  - Fetches the current base schema via Airtable Meta API
  - `diff` prints table/field differences
  - `apply` creates missing tables and missing non-link fields

Safe by default:
  - Does not delete tables or fields
  - Does not change existing field types
  - Does not rename existing fields
  - Reports select-choice and type mismatches for manual review
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DESIRED_SCHEMA_PATH = ROOT / "db" / "airtable" / "project-nae-base.json"
DEFAULT_BASE_ID = "appVOfnvJwWYV4bM2"
API_BASE = "https://api.airtable.com/v0"


@dataclass
class ApiError(RuntimeError):
    status: int
    body: str


def read_token() -> str:
    token = os.environ.get("AIRTABLE_TOKEN")
    if token:
        return token.strip()
    token = getpass.getpass("AIRTABLE_TOKEN: ").strip()
    if not token:
        raise SystemExit("AIRTABLE_TOKEN is required.")
    return token


def api_request(token: str, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    url = f"{API_BASE}{path}"
    data = None
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise ApiError(exc.code, body) from exc


def load_desired_schema() -> dict[str, Any]:
    return json.loads(DESIRED_SCHEMA_PATH.read_text())


def get_current_schema(token: str, base_id: str) -> dict[str, Any]:
    return api_request(token, "GET", f"/meta/bases/{base_id}/tables")


def create_table(token: str, base_id: str, name: str, fields: list[dict[str, Any]]) -> dict[str, Any]:
    payload = {"name": name, "fields": fields}
    return api_request(token, "POST", f"/meta/bases/{base_id}/tables", payload)


def create_field(token: str, base_id: str, table_id: str, field: dict[str, Any]) -> dict[str, Any]:
    return api_request(token, "POST", f"/meta/bases/{base_id}/tables/{table_id}/fields", field)


def create_records(token: str, base_id: str, table_name: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    encoded = urllib.parse.quote(table_name, safe="")
    return api_request(token, "POST", f"/{base_id}/{encoded}", {"records": records, "typecast": True})


def airtable_choice_options(choice_names: list[str]) -> dict[str, Any]:
    return {"choices": [{"name": name} for name in choice_names]}


def desired_field_to_api(field: dict[str, Any], linked_table_id: str | None = None) -> dict[str, Any] | None:
    field_type = field["type"]
    name = field["name"]

    if field_type == "linkedRecord":
        if not linked_table_id:
            return None
        return {
            "name": name,
            "type": "multipleRecordLinks",
            "options": {
                "linkedTableId": linked_table_id,
                "prefersSingleRecordLink": False,
            },
        }

    api_field: dict[str, Any] = {"name": name, "type": field_type}

    options = field.get("options") or {}
    if field_type == "singleSelect":
        api_field["options"] = airtable_choice_options(options.get("choices", []))
    elif field_type == "number":
        precision = options.get("precision")
        if precision is not None:
            api_field["options"] = {"precision": precision}
    elif field_type == "date":
        api_field["options"] = {"dateFormat": {"name": "iso"}}
    elif field_type == "dateTime":
        api_field["options"] = {
            "timeZone": "utc",
            "dateFormat": {"name": "iso"},
            "timeFormat": {"name": "24hour"},
        }
    return api_field


def current_choice_names(field: dict[str, Any]) -> list[str]:
    choices = ((field.get("options") or {}).get("choices") or [])
    return [choice.get("name", "") for choice in choices]


def desired_choice_names(field: dict[str, Any]) -> list[str]:
    options = field.get("options") or {}
    return list(options.get("choices", []))


def normalize_current_type(field: dict[str, Any]) -> str:
    field_type = field.get("type")
    if field_type == "multipleRecordLinks":
        return "linkedRecord"
    return field_type


def compare_schema(desired: dict[str, Any], current: dict[str, Any]) -> tuple[list[str], list[str], list[str]]:
    creates: list[str] = []
    warnings: list[str] = []
    notes: list[str] = []

    current_tables = {table["name"]: table for table in current.get("tables", [])}

    for desired_table in desired["tables"]:
        table_name = desired_table["name"]
        current_table = current_tables.get(table_name)
        if not current_table:
            creates.append(f"Missing table: {table_name}")
            continue

        current_fields = {field["name"]: field for field in current_table.get("fields", [])}
        for desired_field in desired_table["fields"]:
            field_name = desired_field["name"]
            current_field = current_fields.get(field_name)
            if not current_field:
                creates.append(f"Missing field: {table_name}.{field_name}")
                continue

            desired_type = desired_field["type"]
            current_type = normalize_current_type(current_field)
            if desired_type != current_type:
                warnings.append(
                    f"Type mismatch: {table_name}.{field_name} desired={desired_type} current={current_type}"
                )
                continue

            if desired_type == "singleSelect":
                desired_choices = desired_choice_names(desired_field)
                current_choices = current_choice_names(current_field)
                if desired_choices != current_choices:
                    warnings.append(
                        f"Select options differ: {table_name}.{field_name} desired={desired_choices} current={current_choices}"
                    )

        desired_field_names = {field["name"] for field in desired_table["fields"]}
        extra_fields = [field["name"] for field in current_table.get("fields", []) if field["name"] not in desired_field_names]
        if extra_fields:
            notes.append(f"Extra fields in {table_name}: {', '.join(extra_fields)}")

    desired_table_names = {table["name"] for table in desired["tables"]}
    extra_tables = [table["name"] for table in current.get("tables", []) if table["name"] not in desired_table_names]
    if extra_tables:
        notes.append(f"Extra tables in base: {', '.join(extra_tables)}")

    return creates, warnings, notes


def ensure_tables_and_fields(token: str, base_id: str, desired: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    current_tables = {table["name"]: table for table in current.get("tables", [])}

    # First pass: create missing tables with non-link fields only.
    for desired_table in desired["tables"]:
        table_name = desired_table["name"]
        if table_name in current_tables:
            continue

        non_link_fields: list[dict[str, Any]] = []
        for desired_field in desired_table["fields"]:
            if desired_field["type"] == "linkedRecord":
                continue
            api_field = desired_field_to_api(desired_field)
            if api_field:
                non_link_fields.append(api_field)

        # Airtable requires the first field to be the primary field.
        primary_name = desired_table["primary_field"]
        non_link_fields.sort(key=lambda item: 0 if item["name"] == primary_name else 1)
        created = create_table(token, base_id, table_name, non_link_fields)
        current_tables[table_name] = created
        print(f"[created table] {table_name}")

    # Refresh current schema to get real table IDs and field lists after table creation.
    current = get_current_schema(token, base_id)
    current_tables = {table["name"]: table for table in current.get("tables", [])}

    # Second pass: create missing fields, including links.
    for desired_table in desired["tables"]:
        current_table = current_tables[desired_table["name"]]
        current_fields = {field["name"]: field for field in current_table.get("fields", [])}
        for desired_field in desired_table["fields"]:
            if desired_field["name"] in current_fields:
                continue

            linked_table_id = None
            if desired_field["type"] == "linkedRecord":
                linked_table_name = desired_field["linked_table"]
                linked_table = current_tables.get(linked_table_name)
                if not linked_table:
                    print(f"[skip link field] {desired_table['name']}.{desired_field['name']} target table missing")
                    continue
                linked_table_id = linked_table["id"]

            api_field = desired_field_to_api(desired_field, linked_table_id=linked_table_id)
            if not api_field:
                print(f"[skip field] {desired_table['name']}.{desired_field['name']}")
                continue

            try:
                create_field(token, base_id, current_table["id"], api_field)
                print(f"[created field] {desired_table['name']}.{desired_field['name']}")
            except ApiError as exc:
                print(f"[failed field] {desired_table['name']}.{desired_field['name']} status={exc.status}")
                print(exc.body)

    return get_current_schema(token, base_id)


def ensure_settings_seed(token: str, base_id: str, current: dict[str, Any]) -> None:
    table_names = {table["name"] for table in current.get("tables", [])}
    if "Settings" not in table_names:
        return
    seeds_path = ROOT / "db" / "airtable" / "templates" / "settings.csv"
    lines = [line.strip() for line in seeds_path.read_text().splitlines() if line.strip()]
    header = lines[0].split(",")
    records = []
    for line in lines[1:]:
        values = line.split(",", 2)
        fields = dict(zip(header, values))
        records.append({"fields": fields})
    if not records:
        return
    create_records(token, base_id, "Settings", records)
    print(f"[seeded records] Settings x{len(records)}")


def print_diff(creates: list[str], warnings: list[str], notes: list[str]) -> None:
    if creates:
        print("Create:")
        for item in creates:
            print(f"  - {item}")
    if warnings:
        print("Warnings:")
        for item in warnings:
            print(f"  - {item}")
    if notes:
        print("Notes:")
        for item in notes:
            print(f"  - {item}")
    if not creates and not warnings and not notes:
        print("Schema matches the desired definition.")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["diff", "apply"])
    parser.add_argument("--base-id", default=DEFAULT_BASE_ID)
    parser.add_argument("--seed-settings", action="store_true")
    args = parser.parse_args()

    token = read_token()
    desired = load_desired_schema()

    try:
        current = get_current_schema(token, args.base_id)
    except ApiError as exc:
        print(f"Failed to fetch schema: status={exc.status}")
        print(exc.body)
        return 1

    creates, warnings, notes = compare_schema(desired, current)
    print_diff(creates, warnings, notes)

    if args.mode == "diff":
        return 0

    current = ensure_tables_and_fields(token, args.base_id, desired, current)
    if args.seed_settings:
        try:
            ensure_settings_seed(token, args.base_id, current)
        except ApiError as exc:
            print(f"[failed seed] Settings status={exc.status}")
            print(exc.body)

    print("\nAfter apply:")
    creates, warnings, notes = compare_schema(desired, current)
    print_diff(creates, warnings, notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
