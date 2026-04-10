## Doc Status

- Status: `CURRENT`
- Role: DB 構成と setup / migration の正本
- Last reviewed: `2026-04-10`
- Read after: [project-nae-ai-agent-interface.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-ai-agent-interface.md)

# Project Nae Database Setup

This directory turns the schema notes into runnable setup assets.

## Layout

- `d1/`
  Cloudflare D1 migrations and scheduled SQL
- `sqlite/`
  Raspberry Pi local SQLite schema and maintenance SQL
- `airtable/`
  Airtable base definition and CSV templates

## Recommended V1 topology

- Raspberry Pi SQLite:
  primary store for high-frequency sensor, watering, image, and system events
- Airtable:
  human-facing management data and synced daily summaries
- Cloudflare D1:
  optional future mirror only when you intentionally add a cloud-side copy

## D1

Create the initial schema:

```bash
wrangler d1 execute project-nae --file db/d1/migrations/0001_initial.sql
```

Refresh one daily aggregate row for a target date:

```bash
wrangler d1 execute project-nae --file db/d1/queries/refresh_daily_aggregate.sql
```

Run cleanup:

```bash
wrangler d1 execute project-nae --file db/d1/maintenance/cleanup_old_data.sql
```

## Raspberry Pi SQLite

Create the local database:

```bash
mkdir -p ~/project-nae/db
sqlite3 ~/project-nae/db/project-nae.sqlite < db/sqlite/schema.sql
```

Refresh daily aggregates:

```bash
sqlite3 ~/project-nae/db/project-nae.sqlite < db/sqlite/queries/refresh_daily_aggregate.sql
```

Run cleanup:

```bash
sqlite3 ~/project-nae/db/project-nae.sqlite < db/sqlite/maintenance/cleanup_old_data.sql
```

Apply the LINE webhook receiver table to an existing local database:

```bash
sqlite3 ~/project-nae/db/project-nae.sqlite < db/sqlite/migrations/0002_line_webhook_events.sql
```

Apply the V1 LINE command queue used by OpenClaw intake:

```bash
sqlite3 ~/project-nae/db/project-nae.sqlite < db/sqlite/migrations/0003_agent_command_queue.sql
```

Apply the outbound LINE report history table used by periodic status reports:

```bash
sqlite3 ~/project-nae/db/project-nae.sqlite < db/sqlite/migrations/0004_line_report_history.sql
```

Apply the V1 AI agent tables used by OpenClaw state, decisions, confirmations, and grow logs:

```bash
sqlite3 ~/project-nae/db/project-nae.sqlite < db/sqlite/migrations/0005_ai_agent_tables.sql
```

## Airtable

`db/airtable/project-nae-base.json` is the source of truth for table and field design.

Because Airtable base creation is not fully automatable from this workspace, use the JSON definition plus CSV templates to create/import tables manually:

1. Create a new base named `Project Nae`
2. Recreate tables and fields from `db/airtable/project-nae-base.json`
3. Import seed CSVs from `db/airtable/templates/`
4. Convert link placeholder text columns into linked-record fields after the target tables exist

## Notes

- All timestamps are stored in UTC ISO 8601.
- `plant_id` is the shared key across SQLite, D1, and Airtable.
- V1 source of truth is SQLite on Raspberry Pi.
- `sensor_logs` may contain partial rows from different devices: ESP32 for `soil_moisture` / `light`, SwitchBot for `temperature` / `humidity`.
- `watering_events.device_id` should identify the actuator, e.g. a SwitchBot Plug Mini device id, not only an ESP32.
- SQLite and D1 intentionally keep similar high-frequency schemas so a future mirror/sync path stays simple.
- Current Pi services default to `~/project-nae/db/project-nae.sqlite` unless `PROJECT_NAE_DB_PATH` is overridden.
- OpenClaw-facing state and memory start in SQLite with `ai_decisions`, `human_confirmations`, and `grow_logs`.
