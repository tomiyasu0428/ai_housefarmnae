## Doc Status

- Status: `CURRENT`
- Role: Pi 側サービス実装の正本
- Last reviewed: `2026-04-10`
- Read after: [project-nae-ai-agent-interface.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-ai-agent-interface.md)

# Project Nae Pi Services

## Sensor capture

`capture_sensor_reading.py` fetches one JSON reading from a local sensor endpoint
and stores it in local SQLite `sensor_logs`.

Current deployment uses SwitchBot only. ESP32 soil moisture / light capture is
kept as an optional future path and should not be enabled until the ESP32 is
installed.

Planned sensor paths:

- ESP32: soil moisture and light
- SwitchBot 温湿度センサー + Hub Mini: temperature and humidity

### Responsibilities

- call `PROJECT_NAE_SENSOR_URL`
- accept common JSON keys such as `soil_moisture`, `soilMoisture`, `moisture`,
  `temperature`, `humidity`, `light`, `lux`
- insert one row into SQLite `sensor_logs`
- append `system_events` for capture success / failure

### Expected JSON

Any subset of these numeric fields is accepted:

```json
{
  "soil_moisture": 31.5,
  "temperature": 24.2,
  "humidity": 58.0,
  "light": 12000
}
```

### Quick example

```bash
python3 capture_sensor_reading.py \
  --plant-id basil-001 \
  --device-id esp32-001 \
  --sensor-url http://esp32-project-nae.local/sensor
```

SwitchBot values can also be captured through a small local adapter endpoint that returns
the same JSON shape, but the recommended V1 path is the dedicated SwitchBot script below:

```bash
python3 capture_sensor_reading.py \
  --plant-id basil-001 \
  --device-id switchbot-meter-001 \
  --source switchbot \
  --sensor-url http://127.0.0.1:8790/switchbot/meter
```

Latest state readers merge recent partial rows, so ESP32 rows can provide
`soil_moisture` / `light` while SwitchBot rows provide `temperature` / `humidity`.

## SwitchBot meter capture

`capture_switchbot_reading.py` calls SwitchBot API v1.1 directly, reads a
temperature / humidity device status, and inserts one `source='switchbot'` row
into local SQLite `sensor_logs`.

It uses the same `SWITCHBOT_TOKEN` / `SWITCHBOT_SECRET` credentials as the
existing Airtable ダチョウ Worker, but those values must stay in Pi config and
must not be committed.

### Find the device id

```bash
SWITCHBOT_TOKEN=... SWITCHBOT_SECRET=... \
python3 capture_switchbot_reading.py --list-devices
```

Pick the target Meter / 温湿度 device id and set it as
`PROJECT_NAE_SWITCHBOT_METER_DEVICE_ID`.

### Quick example

```bash
python3 capture_switchbot_reading.py \
  --plant-id basil-001 \
  --device-id <switchbot-meter-device-id>
```

### Hourly SwitchBot capture with systemd timer

1. Copy `capture_switchbot_reading.py` to `~/project-nae/services/`
2. Copy `switchbot-capture.env.example` to `~/project-nae/config/switchbot-capture.env`
3. Fill `SWITCHBOT_TOKEN`, `SWITCHBOT_SECRET`, `PROJECT_NAE_PLANT_ID`, and `PROJECT_NAE_SWITCHBOT_METER_DEVICE_ID`
4. Copy `project-nae-switchbot-capture.service` and `project-nae-switchbot-capture.timer`
   to `~/.config/systemd/user/`
5. Run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now project-nae-switchbot-capture.timer
systemctl --user list-timers project-nae-switchbot-capture.timer
```

### Optional ESP32 capture with systemd timer

Do not enable this timer until the ESP32 soil moisture / light device is installed.
If it was enabled during testing, disable it with:

```bash
systemctl --user disable --now project-nae-sensor-capture.timer
```

1. Copy `capture_sensor_reading.py` to `~/project-nae/services/`
2. Copy `sensor-capture.env.example` to `~/project-nae/config/sensor-capture.env`
3. Fill `PROJECT_NAE_PLANT_ID`, `PROJECT_NAE_SENSOR_DEVICE_ID`, `PROJECT_NAE_SENSOR_SOURCE`, and `PROJECT_NAE_SENSOR_URL`
4. Copy `project-nae-sensor-capture.service` and `project-nae-sensor-capture.timer`
   to `~/.config/systemd/user/`
5. After the ESP32 is installed, run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now project-nae-sensor-capture.timer
systemctl --user list-timers project-nae-sensor-capture.timer
```

## Watering agent cycle

`run_watering_agent_cycle.py` ties the local OpenClaw-facing APIs into one
scheduled loop:

- execute already approved `water` decisions through `POST /api/agent/watering/execute`
- skip creating a new watering decision while another `water` decision is waiting for confirmation
- read `GET /api/agent/state/latest`, ask OpenClaw / ChatGPT for an image and context assessment when images are available, then call `POST /api/agent/decisions/watering`
- when the result is `water`, call `POST /api/agent/confirmations` to ask LINE
- write a `system_events` summary for each run

The decision timer runs every 6 hours at `00:10`, `06:10`, `12:10`, and `18:10`,
after the hourly SwitchBot capture at `*:05`. A second executor timer checks
approved decisions every 5 minutes so a LINE approval does not have to wait for
the next 6-hour decision cycle. Actual pump execution is still guarded by
`PROJECT_NAE_MIN_WATERING_INTERVAL_MIN`.

OpenClaw assessment is enabled by default with `PROJECT_NAE_AGENT_OPENCLAW_ASSESSMENT=1`.
The cycle sends the latest state plus image references to OpenClaw and submits the
returned `openClawAssessment` to the local decision API. If OpenClaw fails or no
image reference is available, the cycle falls back to the existing local safety
rules without stopping the run.

### Quick examples

Run the full cycle without sending LINE or turning on the pump:

```bash
python3 run_watering_agent_cycle.py --confirm-dry-run --execute-dry-run
```

Run the decision cycle with local rules only:

```bash
python3 run_watering_agent_cycle.py --confirm-dry-run --no-openclaw-assessment
```

Only check for approved decisions and execute them:

```bash
python3 run_watering_agent_cycle.py --skip-decide
```

### Scheduled agent loop with systemd timer

1. Copy `run_watering_agent_cycle.py` to `~/project-nae/services/`
2. Copy `agent-cycle.env.example` to `~/project-nae/config/agent-cycle.env`
3. Fill `PROJECT_NAE_PLANT_ID` and leave `PROJECT_NAE_AGENT_BASE_URL` pointed at the local webhook service
4. Copy these files to `~/.config/systemd/user/`:
   - `project-nae-agent-cycle.service`
   - `project-nae-agent-cycle.timer`
   - `project-nae-approved-watering-executor.service`
   - `project-nae-approved-watering-executor.timer`
5. Run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now project-nae-agent-cycle.timer
systemctl --user enable --now project-nae-approved-watering-executor.timer
systemctl --user list-timers 'project-nae-*watering*' project-nae-agent-cycle.timer
```

## USB / RTSP camera capture

`capture_usb_camera.py` captures a single frame from a UVC / USB camera or an
RTSP camera such as ATOM Cam on Raspberry Pi, saves both the original image and
a resized image locally, and records both rows in local SQLite `image_metadata`.
When Cloudflare is configured, it also uploads the resized image to R2 and
stores the returned `r2_key` / `r2_url`.

### Responsibilities

- capture from `/dev/video*` or `rtsp://...` using `ffmpeg`
- save `{timestamp}_original.jpg` and `{timestamp}_resized.jpg`
- insert original and resized metadata rows into SQLite
- upload the resized image to Cloudflare R2 through the Worker upload endpoint
- append `system_events` for capture success / failure

### Requirements

- Raspberry Pi side database initialized with `db/sqlite/schema.sql`
- `ffmpeg` installed

Example:

```bash
sudo apt install -y ffmpeg
python3 capture_usb_camera.py --plant-id basil-001
```

ATOM Cam example:

```bash
python3 capture_usb_camera.py \
  --plant-id basil-001 \
  --camera-name atom_cam \
  --angle side \
  --camera-device 'rtsp://user:password@192.168.1.50/live' \
  --input-format '' \
  --analysis-version atom-cam-rtsp-v1
```

### Expected deploy layout on Raspberry Pi

```text
~/project-nae/
  config/
    camera-capture.env
  db/
    project-nae.sqlite
  media/
    images/
  services/
    capture_usb_camera.py
```

### Three-hour capture with systemd timer

1. Copy `capture_usb_camera.py` to `~/project-nae/services/`
2. Copy `camera-capture.env.example` to `~/project-nae/config/camera-capture.env`
3. Fill `PROJECT_NAE_PLANT_ID`, camera settings, and the Worker upload URL/token
4. Copy `project-nae-camera-capture.service` and `project-nae-camera-capture.timer`
   to `~/.config/systemd/user/`
5. Run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now project-nae-camera-capture.timer
systemctl --user list-timers project-nae-camera-capture.timer
```

## LINE webhook receiver

`line_webhook_receiver.py` is the Raspberry Pi-side ingress for LINE webhook payloads
that have already been verified and forwarded by Cloudflare Workers.

### Responsibilities

- accept `POST /api/line/webhook`
- verify `Authorization: Bearer <PI_FORWARD_TOKEN>`
- verify optional `x-project-nae-signature`
- store raw LINE events into local SQLite `line_webhook_events`
- classify text messages into Nae operation intents
- enqueue normalized commands into local SQLite `agent_command_queue`
- expose `GET /api/agent/commands/pending`
- expose `POST /api/agent/commands/status`
- expose `GET /api/agent/state/latest`
- expose `POST /api/agent/decisions/watering`
- expose `POST /api/agent/confirmations`
- expose `POST /api/agent/watering/execute`
- expose `POST /api/agent/grow-logs`
- expose `GET /media/...` for locally stored images under `PROJECT_NAE_MEDIA_ROOT`
- expose `GET /health`

### Expected deploy layout on Raspberry Pi

```text
~/project-nae/
  config/
    line-webhook.env
    switchbot-capture.env
  db/
    project-nae.sqlite
  media/
  services/
    line_webhook_receiver.py
```

### Install outline

1. Copy `line_webhook_receiver.py` to `~/project-nae/services/`
2. Copy `line-webhook.env.example` to `~/project-nae/config/line-webhook.env` and fill values
   The service also reads `~/project-nae/config/switchbot-capture.env` for existing SwitchBot credentials.
3. Initialize SQLite with `db/sqlite/schema.sql`
   or apply migrations up to `db/sqlite/migrations/0005_ai_agent_tables.sql`
4. Copy `project-nae-line-webhook.service` to `~/.config/systemd/user/`
5. Run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now project-nae-line-webhook.service
```

### Local health check

```bash
curl http://127.0.0.1:8788/health
```

### Pending commands for OpenClaw

```bash
curl http://127.0.0.1:8788/api/agent/commands/pending
```

Expected V1 `command_type` values:

- `status_query`
- `decision_rationale_query`
- `task_query`
- `completion_report`
- `memo`
- `action_request`
- `confirmation_response`
- `unknown`

### Command status update

```bash
curl -X POST http://127.0.0.1:8788/api/agent/commands/status \
  -H "Content-Type: application/json" \
  -d '{
    "commandId": "cmd-123",
    "status": "acked",
    "processedBy": "openclaw",
    "note": "Picked up for reply generation"
  }'
```

### LINE to OpenClaw bridge

`process_line_openclaw_commands.py` picks up pending `agent_command_queue` rows,
builds a compact Project Nae context, asks OpenClaw for a LINE reply, sends the
reply via LINE push, and marks the command completed.

OpenClaw is asked to return structured JSON with:

- `reply`: the Japanese LINE reply
- `actions`: optional allowed operations for the Pi to execute
- `growLogs`: optional cultivation journal entries to save into SQLite

This makes LINE work as the cultivation journal input surface. For example,
when the user writes that basil seeds were sown, germination started, leaves
look weak, soil was moistened, or the pot was moved, the bridge validates the
structured `growLogs` payload and saves it to `grow_logs`. The saved journal
then becomes part of the context for later OpenClaw replies and watering
decisions.

The bridge only executes an allowlist of actions:

- `append_grow_log`: save a validated cultivation journal entry
- `capture_image`: take a fresh camera image and return it on LINE
- `read_sensor`: fetch the latest SwitchBot temperature / humidity and save it
- `send_status_summary`: summarize the current sensor-backed state
- `request_watering_confirmation`: create a LINE confirmation for a watering decision

Watering execution, SwitchBot Plug on/off, settings changes, and deletion are
not valid LINE/OpenClaw actions. Those stay behind the existing decision,
confirmation, and safety-guard APIs.

Sowing logs are also used as the growth-day anchor. When a `growLogs` item has
`detail.eventType = "sowing"` or `detail.phase = "sown"`, the bridge fills
`detail.sownAt` and `detail.daysSinceSowing = 0` if OpenClaw omits them. Later
observation logs are enriched with `sownAt` and `daysSinceSowing` from the first
sowing log, so OpenClaw can reason about germination and care by day count.

Camera snapshot requests are handled directly by the bridge before asking
OpenClaw. Messages such as `画像見せて`, `写真送って`, or `カメラ撮って`
run `capture_usb_camera.py`, save the fresh image to `image_metadata`, build a
public `/media/...` URL from the current tunnel, and send a LINE image message.
This returns the current camera frame instead of only the latest stored image.

It is intentionally separate from the webhook receiver so LINE webhook handling
stays fast and OpenClaw latency does not cause duplicate webhook delivery.

```bash
python3 process_line_openclaw_commands.py --dry-run
```

Deploy with:

```bash
cp project-nae-line-openclaw-bridge.service ~/.config/systemd/user/
cp project-nae-line-openclaw-bridge.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now project-nae-line-openclaw-bridge.timer
```

Required for real LINE replies:

- `LINE_CHANNEL_ACCESS_TOKEN`

Optional settings:

- `PROJECT_NAE_OPENCLAW_BIN`: default `openclaw`
- `PROJECT_NAE_OPENCLAW_AGENT`: default `main`
- `PROJECT_NAE_OPENCLAW_TIMEOUT_SEC`: default `180`
- `PROJECT_NAE_CAMERA_CAPTURE_TIMEOUT_SEC`: default `60`
- `PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC`: default `15`
- `PROJECT_NAE_LINE_COMMAND_MAX_PER_RUN`: default `3`
- `PROJECT_NAE_LINE_COMMAND_MAX_REPLY_CHARS`: default `1200`
- `PROJECT_NAE_LINE_COMMAND_DRY_RUN`: set `1` to complete commands without sending LINE

## OpenClaw agent state, decisions, and grow logs

`line_webhook_receiver.py` also exposes the first local OpenClaw-facing agent APIs.
These APIs let OpenClaw read a structured plant state, create watering decisions,
and append grow-log memory without reading raw SQLite tables directly.

### Latest state

```bash
curl "http://127.0.0.1:8788/api/agent/state/latest?plantId=basil-001"
```

Response shape:

- `sensor`: latest soil moisture, temperature, humidity, light, source, freshness
- `watering`: latest watering event plus 24-hour count and duration
- `images`: latest image overall, latest top image, latest side image
- `alerts`: computed freshness alerts such as stale sensor or stale image
- `pendingDecision`: latest proposed/approved/executing AI decision, if any

### Decide watering

V1 does not call the OpenAI API from the Pi service. It uses a local safety rule
engine, but the request can include an OpenClaw / ChatGPT image and environment
assessment. When provided, that assessment can choose `water`, `wait`, `check`,
or `alert`; local safety guards still block unsafe watering.

```bash
curl -X POST http://127.0.0.1:8788/api/agent/decisions/watering \
  -H "Content-Type: application/json" \
  -d '{
    "plantId": "basil-001",
    "requestedBy": "ai"
  }'
```

OpenClaw / ChatGPT can attach the image assessment after reading the latest
state and image URLs:

```bash
curl -X POST http://127.0.0.1:8788/api/agent/decisions/watering \
  -H "Content-Type: application/json" \
  -d '{
    "plantId": "basil-001",
    "requestedBy": "ai",
    "openClawAssessment": {
      "source": "openclaw-chatgpt",
      "modelName": "openai-codex/gpt-5.4",
      "promptVersion": "watering-openclaw-assessment-v1",
      "decisionType": "water",
      "confidence": 0.78,
      "recommendedDurationSec": 10,
      "visualAssessment": {
        "leafTurgor": "slightly_wilted",
        "leafColor": "normal",
        "soilSurface": "dry",
        "imageQuality": "usable"
      },
      "sensorAssessment": {
        "soilMoisture": "below_threshold",
        "temperature": "moderate",
        "humidity": "normal",
        "light": "active_daytime"
      },
      "riskFlags": [],
      "rationale": [
        "Top image shows a dry soil surface.",
        "Leaves look slightly drooped but not damaged.",
        "Temperature and light suggest active daytime water demand."
      ]
    }
  }'
```

Rule settings come from `line-webhook.env`:

- `PROJECT_NAE_MOISTURE_THRESHOLD`: default `30`
- `PROJECT_NAE_WATERING_DURATION_SEC`: default `10`
- `PROJECT_NAE_MIN_WATERING_INTERVAL_MIN`: default `360`
- `PROJECT_NAE_DECISION_EXPIRES_MIN`: default `60`
- `PROJECT_NAE_MAX_WATERING_SEC`: default `30`
- `PROJECT_NAE_MAX_DAILY_WATERING`: default `4`

Decision behavior:

- stale or missing sensor data -> `check`
- recent watering within the guard interval -> `wait`
- 3 recent failed/timeout watering events -> `alert`
- soil moisture below threshold -> `water` with `requiresConfirmation: true`
- otherwise -> `wait`
- OpenClaw / ChatGPT assessment may override non-blocking local decisions
- local hard guards still block a `water` recommendation when sensor data is
  missing/stale, recent watering is inside the guard interval, or recent
  executions have failed repeatedly

The endpoint writes both:

- `ai_decisions`: structured decision, rationale, confidence, input snapshot,
  and any OpenClaw / ChatGPT assessment payload
- `grow_logs`: human-readable decision event

### Request human confirmation

For a `water` decision, request LINE confirmation and store a pending
`human_confirmations` row. Use `dryRun: true` for local tests without sending LINE.

```bash
curl -X POST http://127.0.0.1:8788/api/agent/confirmations \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: confirm-dec_001" \
  -d '{
    "decisionId": "dec_001",
    "plantId": "basil-001",
    "channel": "line",
    "messageType": "confirm_watering",
    "dryRun": true
  }'
```

If `recipientId` is omitted, the service uses `PROJECT_NAE_LINE_RECIPIENT_ID`.
Real LINE sending requires:

- `LINE_CHANNEL_ACCESS_TOKEN`
- `PROJECT_NAE_LINE_RECIPIENT_ID`
- `PROJECT_NAE_LINE_PUSH_URL` if overriding LINE's default push endpoint

The endpoint writes both:

- `human_confirmations`: pending confirmation request and LINE response payload
- `grow_logs`: confirmation request event

### Confirmation response handling

When LINE sends a text reply such as `はい`, `yes`, `見送る`, or `no`, the
webhook receiver classifies it as `confirmation_response`.

If the sender matches the latest pending `human_confirmations.recipient_id`, it
updates:

- `human_confirmations.status`: `approved` or `rejected`
- `ai_decisions.status`: `approved` or `rejected`
- `grow_logs`: human confirmation response event
- `agent_command_queue.payload.confirmationResult`: matched confirmation details

The command is still queued so OpenClaw can react to the approval or rejection.

### Execute watering

After a decision becomes `approved`, execute the USB pump through SwitchBot Plug Mini.
Use `dryRun: true` to validate the execution plan without sending Plug Mini commands.

```bash
curl -X POST http://127.0.0.1:8788/api/agent/watering/execute \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: execute-dec_001" \
  -d '{
    "decisionId": "dec_001",
    "plantId": "basil-001",
    "requestedBy": "ai",
    "dryRun": true
  }'
```

Real execution requires:

- `SWITCHBOT_TOKEN`
- `SWITCHBOT_SECRET`
- `PROJECT_NAE_SWITCHBOT_PLUG_DEVICE_ID`
- `PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC`

Execution behavior:

- only `water` decisions with `status = approved` execute by default
- expired decisions are marked `expired`
- a recent successful watering event blocks execution until the guard interval passes
- the 24-hour success count is capped by `PROJECT_NAE_MAX_DAILY_WATERING`
- the Plug Mini must report `power = off` before execution
- the service sends `turnOn`, waits `durationSec`, then sends `turnOff`
- success and failure attempts are written to `watering_events` and `grow_logs`
- an already successful `decisionId` returns an idempotent replay instead of running again

### Append grow log

```bash
curl -X POST http://127.0.0.1:8788/api/agent/grow-logs \
  -H "Content-Type: application/json" \
  -d '{
    "plantId": "basil-001",
    "logKind": "observation",
    "actorType": "ai",
    "actorId": "openclaw",
    "summary": "Initial context snapshot reviewed",
    "detail": {
      "source": "manual-test"
    }
  }'
```

Expected `logKind` values:

- `observation`
- `decision`
- `confirmation`
- `watering`
- `report`
- `system`

Expected `actorType` values:

- `ai`
- `human`
- `system`

## Airtable sync

`sync_airtable_records.py` syncs the human-facing records from local SQLite to
the Project Nae Airtable base.

Sync mapping:

- `daily_aggregates` -> `Daily Summaries`
- `ai_decisions` -> `AI Decisions`
- `grow_logs` -> `Nae Logs`
- `watering_events` -> `Nae Logs` as `type = watering`

`watering` grow logs that already reference a `watering_event_id` are skipped so
the same pump run is represented once through `watering_events`.

The script stores sync state in local SQLite `airtable_sync_state`, so repeated
runs update existing Airtable records instead of creating duplicates.

### Quick examples

Inspect payloads without writing Airtable:

```bash
python3 sync_airtable_records.py --dry-run
```

Refresh the previous day's daily aggregate and inspect its Airtable payload:

```bash
python3 sync_airtable_records.py --refresh-daily --only daily_aggregates --dry-run
```

Sync only AI decisions:

```bash
python3 sync_airtable_records.py --only ai_decisions
```

### Hourly Airtable sync with systemd timer

1. Copy `sync_airtable_records.py` to `~/project-nae/services/`
2. Copy `airtable-sync.env.example` to `~/project-nae/config/airtable-sync.env`
3. Fill `PROJECT_NAE_AIRTABLE_BASE_ID` and `AIRTABLE_TOKEN`
4. Copy `project-nae-airtable-sync.service` and `project-nae-airtable-sync.timer`
   to `~/.config/systemd/user/`
   For daily summary refresh, also copy:
   - `project-nae-daily-summary-sync.service`
   - `project-nae-daily-summary-sync.timer`
5. Run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now project-nae-airtable-sync.timer
systemctl --user enable --now project-nae-daily-summary-sync.timer
systemctl --user list-timers project-nae-airtable-sync.timer
```

## Public tunnel for Cloudflare forwarding

If you do not yet have a Cloudflare Zone, use a quick tunnel temporarily.

1. Install `cloudflared` in `~/bin/cloudflared`
2. Copy `project-nae-cloudflared-quick-tunnel.service` to `~/.config/systemd/user/`
3. Run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now project-nae-cloudflared-quick-tunnel.service
journalctl --user -u project-nae-cloudflared-quick-tunnel.service -n 50 --no-pager
```

The resulting `https://<random>.trycloudflare.com` hostname can be used to form:

```text
https://<random>.trycloudflare.com/api/line/webhook
```

This is for testing only. The hostname changes whenever the tunnel restarts.

## LINE status report sender

`send_line_report.py` sends a push message to LINE from Raspberry Pi using the latest
SQLite data. This is the current base for "AI agent shares the plant status on LINE
periodically".

### Responsibilities

- read latest sensor, watering, and image state from SQLite
- generate a `status_snapshot`, `daily_summary`, or `camera_missing` message
- for `status_snapshot`, pass sensor/image/watering state plus sowing context and recent `grow_logs` to OpenClaw for a short field-agent style report
- send the message with LINE Messaging API push
- attach the latest image automatically, preferring `r2_url` and falling back to a local public media URL
- store idempotent send history in local SQLite `line_report_history`

If OpenClaw is unavailable, `status_snapshot` falls back to the older templated
numeric report instead of failing the scheduled LINE send.

### Quick example

```bash
python3 send_line_report.py \
  --plant-id basil-001 \
  --recipient-id Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx \
  --report-type status_snapshot \
  --dry-run
```

### Periodic report with systemd timer

1. Copy `send_line_report.py` to `~/project-nae/services/`
2. Copy `line-report.env.example` to `~/project-nae/config/line-report.env`
3. Fill `PROJECT_NAE_PLANT_ID`, `PROJECT_NAE_LINE_RECIPIENT_ID`, and `LINE_CHANNEL_ACCESS_TOKEN`
4. Copy `project-nae-line-report.service` and `project-nae-line-report.timer`
   to `~/.config/systemd/user/`
5. Run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now project-nae-line-report.timer
systemctl --user list-timers project-nae-line-report.timer
```

### Suggested usage

- SwitchBot temperature / humidity timer: every hour
- ESP32 sensor timer: optional, do not enable until ESP32 is installed
- watering decision timer: every 6 hours
- Airtable sync timer: every hour
- camera timer: every 3 hours
- LINE report timer: 07:00 / 12:00 / 18:00 JST
- set `PROJECT_NAE_REPORT_OPENCLAW=0` to temporarily return to the pure template report

If the latest image row already has `r2_url`, `send_line_report.py` uses it directly.
If not, and `PROJECT_NAE_PUBLIC_BASE_URL` is not set, it will try to read the latest
`trycloudflare.com` URL from `~/project-nae/logs/cloudflared-quick-tunnel.log`.
