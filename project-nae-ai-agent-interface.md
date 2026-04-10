## Doc Status

- Status: `CURRENT`
- Role: Nae / OpenClaw 実装インターフェースの正本
- Last reviewed: `2026-04-10`
- Read after: [project-nae-pi-cloudflare-role-split.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-pi-cloudflare-role-split.md)

# Project Nae AI Agent Interface

## Goal

AI家庭菜園の将来運用に向けて、AIが安全に使える最小インターフェースを定義する。

この文書の前提は次の通り。

- Raspberry Pi + SQLite が高頻度データの正本
- Cloudflare Workers は公開入口とWebhook中継
- AIは DB や GPIO を直接触らず、専用 API / SDK / MCP だけを使う
- 読み取りと実行を分離する
- すべての判断、承認、実行をログに残す

対象ツールは次の 7 個。

- `get_latest_state`
- `list_recent_observations`
- `decide_watering`
- `request_human_confirmation`
- `execute_watering`
- `send_line_report`
- `append_grow_log`

補足として、LINE webhook の生イベントはそのまま AI に渡さず、
まず Raspberry Pi 側で `agent_command_queue` に正規化する。
OpenClaw はこの queue を入口として扱う。

---

## Design Rules

1. `decide_watering` は提案だけを返す。実機制御しない。
2. 実機制御は `execute_watering` だけに閉じ込める。
3. `execute_watering` は承認済み、または安全条件を満たす場合だけ動く。
4. AIには生テーブルではなく整形済みの状態を返す。
5. すべてのアクションは `grow_logs` に残す。
6. 実行系 API はすべて冪等にする。
7. 将来の Claude Code / OpenAI / MCP 利用を見据えて、HTTP API と MCP の名前を一致させる。

---

## Existing Tables To Reuse

既存の SQLite テーブルはそのまま使う。

- `sensor_logs`
- `watering_events`
- `image_metadata`
- `system_events`
- `daily_aggregates`
- `line_webhook_events`

参照元: [db/sqlite/schema.sql](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/db/sqlite/schema.sql)

---

## New Tables

### `ai_decisions`

AIの提案結果を保存する。`decide_watering` の出力先。

```sql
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
```

### `agent_command_queue`

LINE などの対話チャネルから入った生イベントを、OpenClaw が扱いやすい運用コマンドに正規化して積む。

```sql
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
);
```

V1 の分類ルールは会話AI寄りではなく、運用チャット寄りで始める。

- `status_query`: 状態確認。例: `いまどう？`
- `decision_rationale_query`: 判断理由確認。例: `なぜ wait？`
- `task_query`: 今日のタスク確認。例: `今日のタスク`
- `completion_report`: 人間の実施報告。例: `水やりした`
- `memo`: 手動メモ。例: `メモ: 葉が少し下がっている`
- `action_request`: 実行要求。例: `水やりして`
- `confirmation_response`: 承認/拒否の返答。例: `はい`, `見送る`
- `unknown`: 上記に当てはまらないもの

### `human_confirmations`

LINE などを通じた承認依頼を保存する。`request_human_confirmation` の出力先。

```sql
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
```

### `grow_logs`

AI判断、人の判断、実行、レポート送信を一本化して追記する。`append_grow_log` の出力先。

```sql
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
```

---

## API Surface

API は Pi 側のローカルサービスとして実装する。例:

- `GET /api/agent/commands/pending`
- `POST /api/agent/commands/status`
- `GET /api/agent/state/latest`
- `GET /api/agent/observations`
- `POST /api/agent/decisions/watering`
- `POST /api/agent/confirmations`
- `POST /api/agent/watering/execute`
- `POST /api/agent/line/report`
- `POST /api/agent/grow-logs`

認証方針:

- Cloudflare から Pi の webhook 入口に入る経路だけ Bearer token
- Pi 内部の read-only queue API は localhost 前提で開始してよい
- 外部公開が必要なら Cloudflare Worker から中継
- 実行系 POST は `Idempotency-Key` を必須にする

---

## LINE Intake API

### `list_pending_agent_commands`

目的:
OpenClaw が LINE 由来の pending command を読むための入口。

HTTP:

```http
GET /api/agent/commands/pending?limit=20
```

レスポンス例:

```json
{
  "ok": true,
  "items": [
    {
      "command_id": "cmd_001",
      "command_type": "status_query",
      "command_text": "いまどう？",
      "priority": 55,
      "requires_confirmation": false,
      "payload": {
        "lineEventId": "01KNS59PQE60DG27GG2PPG04F4",
        "sourceUserId": "U123",
        "rawText": "いまどう？"
      }
    }
  ]
}
```

### `update_agent_command_status`

目的:
OpenClaw が queue の取得・応答後に処理状態を反映する。

HTTP:

```http
POST /api/agent/commands/status
Content-Type: application/json
```

リクエスト例:

```json
{
  "commandId": "cmd_001",
  "status": "acked",
  "processedBy": "openclaw",
  "note": "Generating reply"
}
```

---

## Tool Specs

### `get_latest_state`

目的:
植物の現在状態を AI に渡すための整形済みスナップショットを返す。

HTTP:

```http
GET /api/agent/state/latest?plantId=basil-001
```

返すべき情報:

- `plantId`
- `capturedAt`
- 最新の土壌水分、温度、湿度、照度
- センサーデータの鮮度
- 直近 24 時間の給水件数と最終給水時刻
- 最新画像メタデータ
- 異常フラグ
- 直近の未完了AI判断

レスポンス例:

```json
{
  "plantId": "basil-001",
  "capturedAt": "2026-04-09T08:15:00Z",
  "sensor": {
    "soilMoisture": 0.21,
    "temperature": 24.1,
    "humidity": 57.3,
    "light": 14850,
    "observedAt": "2026-04-09T08:14:52Z",
    "isStale": false
  },
  "watering": {
    "lastEventAt": "2026-04-08T21:02:10Z",
    "count24h": 1,
    "totalDurationSec24h": 12
  },
  "images": {
    "latestTop": {
      "imageId": "img_top_001",
      "timestamp": "2026-04-09T08:10:00Z",
      "r2Url": "https://example.com/top.jpg"
    },
    "latestSide": {
      "imageId": "img_side_001",
      "timestamp": "2026-04-09T08:10:04Z",
      "r2Url": "https://example.com/side.jpg"
    }
  },
  "alerts": [
    {
      "type": "none"
    }
  ],
  "pendingDecision": null
}
```

実装メモ:

- `sensor_logs` から plant 単位の最新レコードを取る
- `watering_events` から 24h 集計
- `image_metadata` から angle ごとの最新
- stale 判定は閾値で計算する
  - センサー取得周期: 1時間
  - センサー stale: 90分
  - カメラ取得周期: 3時間
  - カメラ stale: 4時間

### `list_recent_observations`

目的:
AI が直近の推移を見るための観察タイムラインを返す。

HTTP:

```http
GET /api/agent/observations?plantId=basil-001&limit=20
```

観察イベントに含める候補:

- センサーログ変化
- 給水イベント
- 画像取得
- AI判断
- 人の承認/拒否
- 手動メモ

レスポンス例:

```json
{
  "plantId": "basil-001",
  "items": [
    {
      "timestamp": "2026-04-09T08:10:00Z",
      "kind": "image",
      "summary": "Top image captured",
      "detail": {
        "imageId": "img_top_001",
        "angle": "top"
      }
    },
    {
      "timestamp": "2026-04-09T08:14:52Z",
      "kind": "sensor",
      "summary": "Soil moisture dropped to 0.21",
      "detail": {
        "soilMoisture": 0.21
      }
    }
  ],
  "nextCursor": null
}
```

実装メモ:

- 最初は SQL の `UNION ALL` で十分
- 元データは `sensor_logs`, `watering_events`, `image_metadata`, `grow_logs`, `ai_decisions`, `human_confirmations`
- 人に見せるより AI に見せる用途なので、文量は短くする

### `decide_watering`

目的:
状態を読んで、水やりの提案を返す。実行しない。

OpenClaw / ChatGPT が画像を読める場合は、画像所見と温湿度・照度の評価を
`openClawAssessment` として渡せる。Pi 側はその判断を保存し、危険な実行だけ
ローカル安全ガードで止める。

HTTP:

```http
POST /api/agent/decisions/watering
Content-Type: application/json
```

リクエスト例:

```json
{
  "plantId": "basil-001",
  "requestedBy": "ai",
  "snapshot": {
    "source": "live"
  },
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
}
```

レスポンス例:

```json
{
  "decisionId": "dec_001",
  "plantId": "basil-001",
  "decisionType": "water",
  "confidence": 0.87,
  "recommendedDurationSec": 10,
  "recommendedAmountMl": null,
  "earliestExecuteAt": "2026-04-09T08:16:00Z",
  "expiresAt": "2026-04-09T09:00:00Z",
  "rationale": [
    "soil moisture is below threshold",
    "light and temperature indicate active daytime demand",
    "no watering executed in the last 11 hours"
  ],
  "requiresConfirmation": true,
  "openClawAssessment": {
    "source": "openclaw-chatgpt",
    "decisionType": "water",
    "visualAssessment": {
      "leafTurgor": "slightly_wilted",
      "soilSurface": "dry"
    }
  },
  "safety": {
    "hardBlockWater": false,
    "guardReason": null,
    "source": "local-rule-engine"
  }
}
```

実装メモ:

- `get_latest_state` の結果を入力スナップショットとして保存する
- V1 の Pi API は OpenAI API を直接呼ばず、まずルールベースの安全ガードで提案を作る
- ChatGPT サブスク / OpenClaw 側は、画像・温湿度・照度・履歴を読んだ所見を `openClawAssessment` として渡す
- `openClawAssessment.decisionType` は非ブロック状態ならローカル判断を上書きできる
- センサー欠損、センサー stale、直近水やり、連続実行失敗などの hard guard は `water` 判断を止める
- 判定は必ず `ai_decisions` に保存する
- 返却後に `grow_logs` へ `decision` を追記する

最低限の安全ガード:

- センサーデータ stale の場合は `check`
- 直近 N 分以内に給水済みなら `wait`
- 連続失敗後は `alert`
- 深夜帯は自動実行不可

### `request_human_confirmation`

目的:
LINE で承認依頼を送り、承認待ち状態を作る。

HTTP:

```http
POST /api/agent/confirmations
Content-Type: application/json
Idempotency-Key: confirm-dec_001
```

リクエスト例:

```json
{
  "decisionId": "dec_001",
  "plantId": "basil-001",
  "channel": "line",
  "recipientId": "line-user-001",
  "messageType": "confirm_watering"
}
```

レスポンス例:

```json
{
  "confirmationId": "conf_001",
  "status": "pending",
  "sentAt": "2026-04-09T08:16:10Z",
  "expiresAt": "2026-04-09T09:00:00Z"
}
```

実装メモ:

- 依頼文には判断理由、推奨秒数、承認期限を含める
- V1は「はい」「見送る」などの定型文返信を webhook で受ける
- 送信成功後、`human_confirmations` と `grow_logs` を更新する
- ローカルテスト用に `dryRun: true` を許可し、LINE送信なしで pending 行を作れる
- 返信受信時は同じ LINE 送信元の最新 pending confirmation を `approved` / `rejected` に更新する
- 元の `ai_decisions.status` も `approved` / `rejected` に更新し、OpenClaw が次アクションを判断できるようにする

### `execute_watering`

目的:
承認済み判断を元にSwitchBot Plug MiniでUSB水中ポンプを実行し、結果を保存する。

HTTP:

```http
POST /api/agent/watering/execute
Content-Type: application/json
Idempotency-Key: execute-dec_001
```

リクエスト例:

```json
{
  "decisionId": "dec_001",
  "plantId": "basil-001",
  "deviceId": "switchbot-plug-mini-001",
  "requestedBy": "ai"
}
```

レスポンス例:

```json
{
  "eventId": "water_001",
  "decisionId": "dec_001",
  "result": "success",
  "startedAt": "2026-04-09T08:17:00Z",
  "finishedAt": "2026-04-09T08:17:10Z",
  "durationSec": 10
}
```

実行前チェック:

- `ai_decisions.status == approved` または安全条件で自動実行許可
- `expires_at` 未経過
- 同一 `decision_id` の成功済み `watering_events` がない
- SwitchBot API / Hub Mini / Plug Mini が利用可能
- Plug Mini が実行前にOFFである

実装メモ:

- 実行は Plug Mini をONにして推奨秒数の経過後にOFFへ戻す
- 最大ON時間、最小間隔、1日最大回数はPi / OpenClaw側で実行前に強制する
- 成功/失敗どちらでも `watering_events` に保存する
- `ai_decisions.status` を `executed` または `failed` に更新する
- `grow_logs` に `watering` を追記する

### `send_line_report`

目的:
日次サマリー、異常通知、承認依頼以外の定期報告を LINE に送る。

HTTP:

```http
POST /api/agent/line/report
Content-Type: application/json
Idempotency-Key: report-2026-04-09-basil-001
```

リクエスト例:

```json
{
  "plantId": "basil-001",
  "recipientId": "line-user-001",
  "reportType": "daily_summary",
  "date": "2026-04-09"
}
```

レスポンス例:

```json
{
  "ok": true,
  "reportType": "daily_summary",
  "sentAt": "2026-04-09T12:00:00Z"
}
```

レポート種別:

- `daily_summary`
- `anomaly_alert`
- `watering_result`
- `camera_missing`

実装メモ:

- レポート本文はまずテンプレートで作る
- 将来 AI 生成文を混ぜても、数値ブロックは固定テンプレに残す
- 送信後は `grow_logs` に `report` を追記する

### `append_grow_log`

目的:
AI、人、システムの重要イベントを統一形式で残す。

HTTP:

```http
POST /api/agent/grow-logs
Content-Type: application/json
```

リクエスト例:

```json
{
  "plantId": "basil-001",
  "timestamp": "2026-04-09T08:15:30Z",
  "logKind": "decision",
  "actorType": "ai",
  "actorId": "openclaw",
  "decisionId": "dec_001",
  "summary": "AI recommended watering for 10 seconds",
  "detail": {
    "confidence": 0.87
  }
}
```

レスポンス例:

```json
{
  "growLogId": "grow_001",
  "ok": true
}
```

実装メモ:

- 人が書く手動メモもここに寄せる
- Airtable 同期時は `grow_logs` を人間向けログの元データにする

---

## MCP Mapping

HTTP API の上に薄い MCP Server を置く。ツール名は API と揃える。

- `get_latest_state`
- `list_recent_observations`
- `decide_watering`
- `request_human_confirmation`
- `execute_watering`
- `send_line_report`
- `append_grow_log`

MCP で追加してよい read-only resource:

- `project-nae://plants/latest-state/{plantId}`
- `project-nae://plants/observations/{plantId}`
- `project-nae://plants/pending-decisions`

---

## Suggested Service Split

### Pi Side

- SQLite 読み書き
- センサー集約
- AI判断
- SwitchBot Plug Miniによるポンプ制御
- grow log 記録

### Cloudflare Side

- LINE webhook 受信
- Pi への中継
- 外部公開 HTTPS 入口

### Optional Future MCP Side

- stdio MCP server
- HTTP API をラップするだけ

---

## Initial File Layout

実装を始めるなら、この分割が素直。

```text
pi/
  line_webhook_receiver.py
  agent_api.py
  services/
    latest_state.py
    observations.py
    decisions.py
    confirmations.py
    watering.py
    reports.py
    grow_logs.py
db/sqlite/
  schema.sql
  migrations/
    0005_ai_agent_tables.sql
```

---

## Implementation Order

### Phase 1

- `get_latest_state`
- `append_grow_log`
- `decide_watering`

この段階で AI の提案とログ蓄積が成立する。

### Phase 2

- `request_human_confirmation`
- LINE webhook で承認/拒否反映

この段階で human-in-the-loop が成立する。

### Phase 3

- `execute_watering`
- `send_line_report`

この段階で半自動運用が成立する。

### Phase 4

- MCP Server
- OpenAPI
- SDK

この段階で Claude Code / 他AI から同じ基盤を使えるようになる。

---

## Non-Goals For V1

V1 ではやらない。

- AI による完全自律給水
- AI による直接 SQL 実行
- AI による直接 GPIO 制御
- 複雑なマルチ植物最適化
- Cloudflare 側での主データ管理

---

## Open Questions

実装前に決めるべきこと。

- `recommended_amount_ml` を使うか、まずは `duration_sec` のみか
- 自動実行を許可する条件をどこまで広げるか
- LINE 承認UIをボタンにするか、定型文返信にするか
- `grow_logs` を Airtable にどの粒度で同期するか
- 植物IDを単鉢固定にするか、複数鉢対応を最初から入れるか

---

## Recommended Next Step

最初の実装済みステップ:

1. `db/sqlite/migrations/0005_ai_agent_tables.sql` を追加する
2. Pi 側に `GET /api/agent/state/latest` と `POST /api/agent/grow-logs` を作る
3. Pi 側に `POST /api/agent/decisions/watering` と `POST /api/agent/confirmations` を作る
4. Pi 側に `POST /api/agent/watering/execute` を作る
5. Pi 側に `run_watering_agent_cycle.py` と systemd timer を作る
6. Pi 側に `sync_airtable_records.py` と `airtable_sync_state` を作る
7. `daily_aggregates` を毎日生成し、Airtable `Daily Summaries` へ同期するtimerを作る

これで、AIが読む面、判断する面、人に確認する面、承認後にSwitchBot Plug Miniで実行する面、SwitchBot温湿度の毎時取得後に6時間ごとの判断へ進む面、Airtableへ人間向け履歴と日次サマリーを残す面がひとまずつながった。

次に実装するなら、Pi実機のsystemd配備手順を固めて、dry-runから本番実行へ切り替える。
