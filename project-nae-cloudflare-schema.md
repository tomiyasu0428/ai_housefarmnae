## Doc Status

- Status: `REFERENCE`
- Role: Cloudflare / データ構造の詳細設計
- Last reviewed: `2026-04-10`
- Note: V1 の高頻度データ正本は D1 ではなく Raspberry Pi SQLite

# 🌱 Project Nae — Cloudflare データスキーマ設計

## ■ 概要

Cloudflareはシステムの「クラウド側の神経系」を担う。

> V1注記:
> この文書の D1 設計は、将来クラウド側にも高頻度ログを持たせる場合の拡張案を含む。
> 現在のV1方針では、高頻度ログの正本は Raspberry Pi 上の SQLite とし、
> Cloudflare Workers は外部Webhook受信、公開HTTPS入口、R2/Airtable同期の補助に絞る。

- **D1（SQLite）**: 高頻度のセンサーデータ・行動ログ・システムイベントを蓄積
- **R2（オブジェクトストレージ）**: 画像・動画のファイル実体を保存
- **Workers**: 全サービスの接続・制御・データの変換と同期

補足として、現場側のAIエージェント実行基盤は Raspberry Pi 上の OpenClaw を想定する。Cloudflare Workers は OpenClaw、ESP32、SwitchBot、Airtable、R2 をつなぐクラウドハブとして扱う。

### 3層分離におけるCloudflareの位置づけ

V1の実運用では、次のように読み替える。

| 層 | サービス | 保存するもの | 特徴 |
|----|---------|-------------|------|
| 高頻度データ | Raspberry Pi SQLite | センサーログ、水やりイベント、画像メタデータ、システムイベント | 現場に近い、低遅延、V1の正本 |
| 判断・管理データ | Airtable | 栽培判断ログ、SNS投稿、タスク、設定 | AIの思考記録、人間が直接閲覧・編集 |
| ファイルストレージ | Cloudflare R2 | 撮影画像、動画素材、完成動画 | バイナリファイル、容量が大きい |
| 公開入口 | Cloudflare Workers | データなし（処理のみ） | 外部Webhook受信、公開HTTPS入口、Piへの中継 |

### タイムスタンプ設計ルール

| ルール | 内容 |
|-------|------|
| 保存形式 | UTC（ISO 8601、例: `2026-04-01T22:00:00Z`） |
| 表示形式 | JST（+09:00）に変換して表示 |
| 適用対象 | 全テーブルの全 timestamp / datetime カラム |

すべてのタイムスタンプはUTCで保存し、LINEやSNSへの表示時にJSTへ変換する。日次集計（00:05 JST = 前日 15:05 UTC）など時刻境界をまたぐ処理のバグを防ぐため、保存と表示のルールをシステム全体で統一する。

---

## ■ Cloudflare D1 — テーブル設計

---

### ① sensor_logs（センサーデータ）

ESP32やSwitchBotから取得した環境データの生ログ。30分〜1時間間隔で蓄積。

| カラム | 型 | 制約 | 説明 |
|-------|----|------|------|
| log_id | TEXT | PRIMARY KEY | UUID v4 |
| plant_id | TEXT | NOT NULL | 栽培対象ID（Airtable Plants.plant_id と共通） |
| device_id | TEXT | NOT NULL | デバイスID（どのESP32/SwitchBotか。機器増設時の切り分け用） |
| timestamp | TEXT | NOT NULL | ISO 8601 UTC（例: 2026-03-31T22:00:00Z） |
| soil_moisture | REAL | | 土壌水分（%） |
| temperature | REAL | | 温度（℃）— SwitchBot経由 |
| humidity | REAL | | 湿度（%）— SwitchBot経由 |
| light | REAL | | 照度（lux）— BH1750 |
| source | TEXT | DEFAULT 'esp32' | データソース（esp32 / switchbot / manual） |
| raw_json | TEXT | | ESP32またはSwitchBotからの生JSONペイロード |

#### インデックス

```sql
CREATE INDEX idx_sensor_plant_time ON sensor_logs(plant_id, timestamp);
CREATE INDEX idx_sensor_timestamp ON sensor_logs(timestamp);
CREATE INDEX idx_sensor_device ON sensor_logs(device_id, timestamp);
```

#### 想定データ量

30分間隔 × 24時間 = 48レコード/日 → 約17,500レコード/年（1株あたり）

---

### ② watering_events（灌水イベント）

水やりの実行記録。AI判断・手動の両方を記録。

| カラム | 型 | 制約 | 説明 |
|-------|----|------|------|
| event_id | TEXT | PRIMARY KEY | UUID v4 |
| plant_id | TEXT | NOT NULL | 栽培対象ID |
| device_id | TEXT | NOT NULL | 実行デバイスID（SwitchBot Plug Miniなど） |
| timestamp | TEXT | NOT NULL | 灌水実行時刻（UTC） |
| duration_sec | INTEGER | NOT NULL | 水やり時間（秒） |
| trigger | TEXT | NOT NULL | AI / manual |
| decision_id | TEXT | | 対応するAI Decisions ID（Airtable側） |
| result | TEXT | NOT NULL | success / fail / timeout |
| moisture_before | REAL | | 実行前の土壌水分（%） |
| moisture_after | REAL | | 実行後の土壌水分（%）— 30分後に再計測して更新 |
| measured_after_at | TEXT | | moisture_after計測時刻 |

#### インデックス

```sql
CREATE INDEX idx_watering_plant_time ON watering_events(plant_id, timestamp);
CREATE INDEX idx_watering_date ON watering_events(timestamp);
```

#### 備考

- moisture_afterは灌水直後にはNULL。30分後のフィードバックループで UPDATE する
- V1の水やりはUSB水中ポンプ + SwitchBot Plug MiniでON/OFFする。制限（max 30秒、間隔60分、1日6回）はPi / OpenClaw側の実行前チェックとPlug MiniのON時間制御で強制し、D1のデータで事後検証も可能

---

### ③ image_metadata（画像メタデータ）

撮影画像のメタデータ。ファイル実体はR2に保存。

| カラム | 型 | 制約 | 説明 |
|-------|----|------|------|
| image_id | TEXT | PRIMARY KEY | UUID v4 |
| plant_id | TEXT | NOT NULL | 栽培対象ID |
| timestamp | TEXT | NOT NULL | 撮影時刻 |
| camera | TEXT | NOT NULL | pi_cam / atom_cam |
| angle | TEXT | NOT NULL | top / side |
| r2_key | TEXT | NOT NULL | R2オブジェクトキー（例: images/2026/04/01/top_070000.jpg） |
| r2_url | TEXT | NOT NULL | R2の公開URL |
| width | INTEGER | | 画像幅（px） |
| height | INTEGER | | 画像高（px） |
| file_size_bytes | INTEGER | | ファイルサイズ |
| is_resized | INTEGER | DEFAULT 0 | 0=オリジナル, 1=リサイズ版 |
| original_image_id | TEXT | | リサイズ元のimage_id（リサイズ版のみ） |
| analysis_version | TEXT | | 画像解析ロジックのバージョン（例: v1.0）。解析ロジック変更時の再現性担保用 |

#### インデックス

```sql
CREATE INDEX idx_image_plant_time ON image_metadata(plant_id, timestamp);
CREATE INDEX idx_image_camera ON image_metadata(camera, timestamp);
```

#### 備考

- Pi Cameraのオリジナルはラズパイのローカルにも保存（タイムラプス素材用）
- R2にアップロードするのはリサイズ版（AI解析用）
- ATOM Camの画像はRTSP経由でラズパイが取得 → R2にアップロード

---

### ④ system_events（システムイベント）

エラー、アラート、接続状況など、システムの健全性に関するログ。

| カラム | 型 | 制約 | 説明 |
|-------|----|------|------|
| event_id | TEXT | PRIMARY KEY | UUID v4 |
| timestamp | TEXT | NOT NULL | 発生時刻（UTC） |
| level | TEXT | NOT NULL | info / warn / error / critical |
| source | TEXT | NOT NULL | esp32 / pi / worker / switchbot / openai / x_api |
| device_id | TEXT | | デバイスID（該当する場合。機器障害の切り分け用） |
| plant_id | TEXT | | 栽培対象ID（該当する場合。植物 vs 機器の問題切り分け用） |
| event_type | TEXT | NOT NULL | イベント種別（下記参照） |
| message | TEXT | | 人間可読なメッセージ |
| detail_json | TEXT | | エラーの詳細やスタックトレース |

#### event_type の例

| event_type | level | 説明 |
|-----------|-------|------|
| sensor_reading | info | センサー読み取り成功 |
| sensor_timeout | warn | ESP32またはSwitchBotからの応答なし |
| watering_executed | info | 灌水実行 |
| watering_failed | error | ポンプ動作失敗 |
| api_error_openai | error | OpenAI API呼び出しエラー |
| api_error_airtable | error | Airtable API呼び出しエラー |
| api_error_x | error | X API呼び出しエラー |
| hard_limit_triggered | warn | 水やり実行前の安全制限が発動 |
| daily_summary_synced | info | 日次サマリーのAirtable同期完了 |
| no_ai_response_24h | critical | 24時間AIからの応答なし |
| system_startup | info | システム起動 |
| system_offline | critical | システムオフライン検知 |

#### インデックス

```sql
CREATE INDEX idx_event_time ON system_events(timestamp);
CREATE INDEX idx_event_level ON system_events(level, timestamp);
CREATE INDEX idx_event_source ON system_events(source, timestamp);
CREATE INDEX idx_event_device ON system_events(device_id, timestamp);
```

---

### ⑤ daily_aggregates（日次集計キャッシュ）

Airtable Daily Summariesへの同期元。Workerのcronジョブで毎日生成。

| カラム | 型 | 制約 | 説明 |
|-------|----|------|------|
| aggregate_id | TEXT | PRIMARY KEY | UUID v4 |
| plant_id | TEXT | NOT NULL | |
| date | TEXT | NOT NULL | YYYY-MM-DD |
| avg_soil_moisture | REAL | | |
| min_soil_moisture | REAL | | |
| max_soil_moisture | REAL | | |
| avg_temperature | REAL | | |
| min_temperature | REAL | | |
| max_temperature | REAL | | |
| avg_humidity | REAL | | |
| avg_light | REAL | | |
| total_watering_count | INTEGER | | |
| total_watering_sec | INTEGER | | |
| image_count | INTEGER | | その日の撮影枚数 |
| sensor_reading_count | INTEGER | | その日のセンサー読み取り回数（欠損検知用） |
| synced_to_airtable | INTEGER | DEFAULT 0 | 0=未同期, 1=同期済み |
| synced_at | TEXT | | Airtable同期時刻 |

#### インデックス / ユニーク制約

```sql
CREATE UNIQUE INDEX idx_aggregate_plant_date ON daily_aggregates(plant_id, date);
CREATE INDEX idx_aggregate_unsync ON daily_aggregates(synced_to_airtable);
```

#### 備考

- Workerのcronで毎日 00:05 JST に前日分を集計して INSERT
- 同期成功後に synced_to_airtable = 1 に UPDATE
- sensor_reading_countが期待値（48）を大きく下回る場合、欠損アラートをsystem_eventsに記録

---

## ■ Cloudflare R2 — オブジェクト設計

### バケット構成

単一バケット `project-nae` を使用。プレフィックス（フォルダ）で用途を分離。

### ディレクトリ構造

```
project-nae/
├── images/
│   ├── {plant_id}/
│   │   ├── top/          ← Pi Camera（トップダウン）
│   │   │   ├── 2026-04-01_070000_original.jpg
│   │   │   ├── 2026-04-01_070000_resized.jpg
│   │   │   └── ...
│   │   └── side/         ← ATOM Cam（サイドビュー）
│   │       ├── 2026-04-01_070000.jpg
│   │       └── ...
│   └── ...
├── videos/
│   ├── timelapse/        ← タイムラプス動画素材
│   │   ├── {plant_id}/
│   │   │   ├── week01_top.mp4
│   │   │   └── ...
│   │   └── ...
│   ├── remotion/         ← Remotion生成動画
│   │   ├── weekly_2026-w14.mp4
│   │   ├── milestone_day30.mp4
│   │   └── ...
│   └── raw/              ← ATOM Cam元データ（microSDからのバックアップ）
│       └── ...
└── exports/              ← レポート・ドキュメント生成物
    ├── weekly_report_2026-w14.pdf
    └── ...
```

### 命名規則

| 種別 | キー形式 | 例 |
|------|---------|-----|
| Pi Camera（オリジナル） | images/{plant_id}/top/{date}_{time}_original.jpg | images/basil-01/top/2026-04-01_070000_original.jpg |
| Pi Camera（リサイズ） | images/{plant_id}/top/{date}_{time}_resized.jpg | images/basil-01/top/2026-04-01_070000_resized.jpg |
| ATOM Cam | images/{plant_id}/side/{date}_{time}.jpg | images/basil-01/side/2026-04-01_070000.jpg |
| タイムラプス | videos/timelapse/{plant_id}/{period}_{angle}.mp4 | videos/timelapse/basil-01/week01_top.mp4 |
| Remotion動画 | videos/remotion/{type}_{identifier}.mp4 | videos/remotion/weekly_2026-w14.mp4 |

### メタデータ（R2 Custom Metadata）

R2のオブジェクトにカスタムメタデータを付与。D1のimage_metadataと補完的に使用。

| キー | 例 | 説明 |
|-----|-----|------|
| plant-id | basil-01 | 栽培対象ID |
| camera | pi_cam | 撮影カメラ |
| angle | top | 撮影角度 |
| captured-at | 2026-04-01T07:00:00+09:00 | 撮影時刻 |

### ライフサイクル / 保持ポリシー（将来検討）

| 種別 | 保持期間案 | 理由 |
|------|----------|------|
| リサイズ画像 | 無期限 | AI判断の再現に必要 |
| オリジナル画像 | 90日 → 自動削除 | タイムラプス生成後は不要 |
| タイムラプス動画 | 無期限 | コンテンツ資産 |
| Remotion生成動画 | 無期限 | 公開コンテンツ |
| ATOM Cam rawバックアップ | 30日 | microSDにも残っている |

※ R2ライフサイクルルールで自動削除を設定可能。Phase 1では全データ保持し、ストレージ量を見ながら調整。

---

## ■ Cloudflare Workers — エンドポイント設計

Workersは「統合ハブ」として全コンポーネントを接続する。

### OpenClaw との関係

- OpenClaw は Raspberry Pi 上で動く現場エージェント
- Workers は OpenClaw から呼ばれるクラウドAPI層
- 現場判断を OpenClaw、クラウド同期と集計を Workers に寄せる構成を基本とする
- センサー取得は ESP32 と SwitchBot をPi側で集約する。水やりの最終実行は SwitchBot Plug Mini のON/OFFに寄せ、制限はPi / OpenClaw側で強制する

### API エンドポイント一覧

| メソッド | パス | 説明 | 呼び出し元 |
|---------|------|------|-----------|
| POST | /api/sensor | センサーデータ受信 → D1保存 | ESP32 / SwitchBot / OpenClaw |
| POST | /api/image | 画像アップロード → R2保存 + D1メタデータ | Raspberry Pi / OpenClaw |
| POST | /api/watering/execute | 灌水指示 → SwitchBot Plug MiniをON/OFF | OpenClaw / Workers内部 |
| POST | /api/watering/feedback | 灌水後の再計測データ受信 | ESP32 / SwitchBot |
| GET | /api/sensor/latest | 最新センサーデータ取得 | OpenClaw / LINE Bot / Workers内部 |
| GET | /api/sensor/history | 期間指定でセンサー履歴取得 | OpenClaw / Workers内部 |
| GET | /api/watering/today | 当日の灌水履歴 | OpenClaw / Workers内部 |
| POST | /api/ai/decide | AI栽培判断の実行記録 | OpenClaw / cron |
| POST | /api/nae/post | ナエのSNS投稿生成・投稿 | OpenClaw / cron / イベント |
| POST | /api/nae/reply-check | リプライ検知・返信生成 | OpenClaw / cron（60分おき） |
| POST | /api/sync/daily-summary | 日次集計 → Airtable同期 | cron（毎日 00:05 JST） |
| GET | /api/health | システムヘルスチェック | 外部監視 / LINE Bot / OpenClaw |

### cron スケジュール

| スケジュール | 処理 | 備考 |
|------------|------|------|
| */30 * * * * | センサーデータ要求（ESP32 / SwitchBotポーリング） | Pi側で集約して送る設計も可 |
| 0 7 * * * | 朝の定期ログ投稿 | ナエの朝ログ |
| 0 18 * * * | 夕方の定期ログ投稿 | ナエの夕ログ |
| 0 * * * * | リプライ検知ポーリング | 60分おき |
| 5 0 * * * | 日次集計 + Airtable同期 | 前日分の集計 |
| 0 3 * * 1 | 週次タイムラプス生成トリガー | Remotion連携 |

---

## ■ D1 データ関係図

```
sensor_logs
  ├── plant_id ──→ (Airtable) Plants.plant_id
  └── device_id ──→ 物理デバイス識別子

watering_events
  ├── plant_id ──→ (Airtable) Plants.plant_id
  ├── device_id ──→ 物理デバイス識別子
  └── decision_id ──→ (Airtable) AI Decisions.decision_id

image_metadata
  └── plant_id ──→ (Airtable) Plants.plant_id
      r2_key ──→ (R2) project-nae/{r2_key}

daily_aggregates
  ├── plant_id ──→ (Airtable) Plants.plant_id
  └── synced → (Airtable) Daily Summaries

system_events
  ├── device_id ──→ 物理デバイス識別子（optional）
  └── plant_id ──→ (Airtable) Plants.plant_id（optional）
```

---

## ■ D1 ↔ Airtable データフロー

```
[ESP32 / SwitchBot / Pi Camera]
        │
        ▼
   OpenClaw on Raspberry Pi
        │
        ├── センサー・画像データ取得
        ├── AI判断実行
        └── Workers API 呼び出し
                       │
                       ▼
   Cloudflare Workers ──→ D1: sensor_logs（生データ蓄積）
                          D1: image_metadata
                          R2: 画像ファイル
        │
        ├──→ Airtable: AI Decisions（判断ログ）
        ├──→ D1: watering_events（灌水実行）
        ├──→ Airtable: Nae Logs（SNS投稿）
        └──→ D1: system_events（イベント記録）

   Workers: cron 毎日 00:05
        │
        ├── D1: sensor_logs + watering_events を集計
        ├──→ D1: daily_aggregates に INSERT
        └──→ Airtable: Daily Summaries に同期
```

---

## ■ D1 SQLマイグレーション

```sql
-- Migration 001: Initial schema

CREATE TABLE IF NOT EXISTS sensor_logs (
    log_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    soil_moisture REAL,
    temperature REAL,
    humidity REAL,
    light REAL,
    source TEXT DEFAULT 'esp32',
    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS watering_events (
    event_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    duration_sec INTEGER NOT NULL,
    trigger TEXT NOT NULL,
    decision_id TEXT,
    result TEXT NOT NULL,
    moisture_before REAL,
    moisture_after REAL,
    measured_after_at TEXT
);

CREATE TABLE IF NOT EXISTS image_metadata (
    image_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    camera TEXT NOT NULL,
    angle TEXT NOT NULL,
    r2_key TEXT NOT NULL,
    r2_url TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    file_size_bytes INTEGER,
    is_resized INTEGER DEFAULT 0,
    original_image_id TEXT,
    analysis_version TEXT
);

CREATE TABLE IF NOT EXISTS system_events (
    event_id TEXT PRIMARY KEY,
    timestamp TEXT NOT NULL,
    level TEXT NOT NULL,
    source TEXT NOT NULL,
    device_id TEXT,
    plant_id TEXT,
    event_type TEXT NOT NULL,
    message TEXT,
    detail_json TEXT
);

CREATE TABLE IF NOT EXISTS daily_aggregates (
    aggregate_id TEXT PRIMARY KEY,
    plant_id TEXT NOT NULL,
    date TEXT NOT NULL,
    avg_soil_moisture REAL,
    min_soil_moisture REAL,
    max_soil_moisture REAL,
    avg_temperature REAL,
    min_temperature REAL,
    max_temperature REAL,
    avg_humidity REAL,
    avg_light REAL,
    total_watering_count INTEGER,
    total_watering_sec INTEGER,
    image_count INTEGER,
    sensor_reading_count INTEGER,
    synced_to_airtable INTEGER DEFAULT 0,
    synced_at TEXT
);

-- Indexes

CREATE INDEX idx_sensor_plant_time ON sensor_logs(plant_id, timestamp);
CREATE INDEX idx_sensor_timestamp ON sensor_logs(timestamp);
CREATE INDEX idx_sensor_device ON sensor_logs(device_id, timestamp);

CREATE INDEX idx_watering_plant_time ON watering_events(plant_id, timestamp);
CREATE INDEX idx_watering_date ON watering_events(timestamp);

CREATE INDEX idx_image_plant_time ON image_metadata(plant_id, timestamp);
CREATE INDEX idx_image_camera ON image_metadata(camera, timestamp);

CREATE INDEX idx_event_time ON system_events(timestamp);
CREATE INDEX idx_event_level ON system_events(level, timestamp);
CREATE INDEX idx_event_source ON system_events(source, timestamp);
CREATE INDEX idx_event_device ON system_events(device_id, timestamp);

CREATE UNIQUE INDEX idx_aggregate_plant_date ON daily_aggregates(plant_id, date);
CREATE INDEX idx_aggregate_unsync ON daily_aggregates(synced_to_airtable);
```

---

## ■ データ保持とメンテナンス

### D1 データ保持ポリシー

| テーブル | 保持期間 | 理由 |
|---------|---------|------|
| sensor_logs | 180日 | daily_aggregatesに集約済みなら生データは不要 |
| watering_events | 365日 | AI判断の検証に使うため長めに保持 |
| image_metadata | 無期限 | メタデータは軽量。R2ファイルの削除とは独立 |
| system_events | 90日 | トラブルシューティング用 |
| daily_aggregates | 無期限 | 長期傾向分析に必要 |

### クリーンアップジョブ（Workerのcron、週1回）

```sql
-- 180日以上前のセンサーログを削除
DELETE FROM sensor_logs
WHERE timestamp < datetime('now', '-180 days');

-- 90日以上前のsystem_events（info/warn）を削除
DELETE FROM system_events
WHERE timestamp < datetime('now', '-90 days')
  AND level IN ('info', 'warn');
```

※ error / critical のイベントは手動削除まで保持。

---

## ■ 設計方針まとめ

1. **D1は高頻度・高ボリュームの受け皿**: センサーデータ・灌水イベント・画像メタデータ・システムイベントを蓄積
2. **Airtableへは集約データのみ同期**: daily_aggregatesテーブルが同期のバッファ兼キャッシュ
3. **watering_eventsにdecision_idを追加**: D1 → Airtable間の紐付けが可能（どの判断がどの灌水を引き起こしたか）
4. **system_eventsで運用監視**: ESP32 / SwitchBotの通信断、API障害、安全制限発動などを一元記録
5. **R2は用途別のプレフィックスで整理**: plant_id / angle / 日付で一意にアクセス可能
6. **マイグレーションSQLを同梱**: D1のセットアップが1コマンドで完了
7. **データ保持ポリシーを明示**: ストレージコストの管理と、必要なデータの長期保持を両立
8. **タイムスタンプはUTC統一**: 保存はUTC、表示はJST。日次集計やcronの時刻境界バグを防止
9. **device_idで機器レベルの追跡**: sensor_logs / watering_events / system_eventsに追加。将来の機器増設時に「植物の問題か機器の問題か」を切り分け可能
10. **analysis_versionで解析の再現性を担保**: 画像解析ロジックの変更履歴を記録し、過去の判断を正確に再検証可能

---

## ■ 変更履歴

| 日付 | 版 | 変更内容 |
|------|---|---------|
| 2026-03-23 | v1.0 | 初版作成 |
| 2026-03-23 | v1.1 | device_id追加（sensor_logs, watering_events, system_events）、system_eventsにoptional plant_id追加、タイムスタンプUTC統一ルール明記、image_metadataにanalysis_version追加 |
| 2026-04-10 | v1.2 | 水やり実行をESP32リレーからSwitchBot Plug Miniへ変更、温湿度取得をSwitchBot Hub Mini経由に整理 |

---

*作成日: 2026年3月23日（v1.2）*
*ベース: Project Nae 企画書 v2.1 + Airtable データスキーマ設計*
