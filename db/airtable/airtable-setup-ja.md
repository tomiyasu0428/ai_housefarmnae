## Doc Status

- Status: `REFERENCE`
- Role: Airtable 手動セットアップ手順
- Last reviewed: `2026-04-10`
- Read with: [project-nae-airtable-schema.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-airtable-schema.md)

# Project Nae Airtable 手動セットアップメモ

このファイルは、Airtable で `Project Nae` の base を手作業で作るための日本語メモ。

基本方針:

- 高頻度データは Airtable に入れない
- Airtable には「人が見る・管理するデータ」だけ入れる
- `plant_id` を SQLite / D1 / Airtable の共通キーにする

## 先に作るテーブル順

リンクを作りやすくするため、以下の順番がおすすめ。

1. `Plants`
2. `Settings`
3. `Daily Summaries`
4. `AI Decisions`
5. `Media`
6. `Tasks`
7. `Nae Logs`

## 1. Plants

用途:
- 育てている株や作物の基本情報

主キー:
- `plant_id`

フィールド:

| フィールド名 | Airtableの型 | 内容 |
|---|---|---|
| `plant_id` | 1行テキスト | 例: `basil-01` |
| `name` | 1行テキスト | 表示名。例: バジル |
| `species` | 1行テキスト | 品種名 |
| `planted_at` | 日付 | 播種日 |
| `status` | 単一選択 | `growing` / `harvested` / `dead` |
| `location` | 1行テキスト | 設置場所、プランター名など |

## 2. Settings

用途:
- システム設定、しきい値、運用モード

主キー:
- `key`

フィールド:

| フィールド名 | Airtableの型 | 内容 |
|---|---|---|
| `key` | 1行テキスト | 設定キー |
| `value` | 1行テキスト | 設定値 |
| `description` | 複数行テキスト | 説明 |

最初に入れる値:

| key | value | description |
|---|---|---|
| `moisture_threshold` | `30` | 水やり判定の土壌水分閾値 |
| `max_watering_sec` | `30` | 1回の最大灌水秒数 |
| `min_interval_min` | `60` | 灌水の最小間隔（分） |
| `max_daily_watering` | `6` | 1日の最大灌水回数 |
| `phase` | `Phase1` | ナエの現在フェーズ |
| `posting_language_toggle` | `JP` | 次回投稿言語 |

## 3. Daily Summaries

用途:
- 1日単位の集計結果
- SQLite / D1 から同期される想定

主キー:
- `summary_id`

フィールド:

| フィールド名 | Airtableの型 | 内容 |
|---|---|---|
| `summary_id` | 1行テキスト | 例: `basil-01-2026-04-09` |
| `plant_id` | 1行テキスト | Plants と共通のID |
| `plant_link` | 他レコードへのリンク | `Plants` にリンク |
| `date` | 日付 | 対象日 |
| `avg_soil_moisture` | 数値 | 平均土壌水分 |
| `min_soil_moisture` | 数値 | 最低土壌水分 |
| `max_soil_moisture` | 数値 | 最高土壌水分 |
| `avg_temperature` | 数値 | 平均温度 |
| `avg_humidity` | 数値 | 平均湿度 |
| `avg_light` | 数値 | 平均照度 |
| `total_watering_count` | 数値 | その日の灌水回数 |
| `total_watering_sec` | 数値 | その日の灌水合計秒数 |
| `note` | 複数行テキスト | メモ |

補足:
- `plant_id` は同期や照合用
- `plant_link` は Airtable 上で見やすくするため

## 4. AI Decisions

用途:
- AI の判断ログ
- 「なぜ water / wait / alert になったか」を残す

主キー:
- `decision_id`

フィールド:

| フィールド名 | Airtableの型 | 内容 |
|---|---|---|
| `decision_id` | 1行テキスト | 判断ID |
| `plant_id` | 1行テキスト | Plants と共通のID |
| `plant_link` | 他レコードへのリンク | `Plants` にリンク |
| `timestamp` | 日付と時刻 | 判断時刻。UTCで保存 |
| `health_score` | 数値 | 1〜10想定 |
| `decision` | 単一選択 | `water` / `wait` / `alert` |
| `reason` | 複数行テキスト | 判断理由 |
| `confidence` | 数値 | 0〜1 |
| `sensor_snapshot` | 複数行テキスト | JSON文字列で可 |
| `image_url` | URL | 関連画像URL |
| `image_analysis` | 複数行テキスト | JSON文字列で可 |

## 5. Media

用途:
- 画像や動画のメタデータ
- 実ファイル本体は R2 やローカル保存

主キー:
- `media_id`

フィールド:

| フィールド名 | Airtableの型 | 内容 |
|---|---|---|
| `media_id` | 1行テキスト | メディアID |
| `plant_id` | 1行テキスト | Plants と共通のID |
| `plant_link` | 他レコードへのリンク | `Plants` にリンク |
| `timestamp` | 日付と時刻 | 撮影時刻。UTCで保存 |
| `type` | 単一選択 | `image` / `video` |
| `url` | URL | 画像や動画のURL |
| `angle` | 単一選択 | `top` / `side` |
| `analysis_result` | 複数行テキスト | 解析結果のJSON文字列など |
| `note` | 複数行テキスト | メモ |

## 6. Tasks

用途:
- 人がやる作業、AIが提案した作業の管理

主キー:
- `task_id`

フィールド:

| フィールド名 | Airtableの型 | 内容 |
|---|---|---|
| `task_id` | 1行テキスト | タスクID |
| `title` | 1行テキスト | タスク名 |
| `status` | 単一選択 | `todo` / `doing` / `done` |
| `due_date` | 日付 | 期限 |
| `assigned_to` | 単一選択 | `Hiroki` / `Nae` |
| `related_plant_id` | 1行テキスト | 関連する `plant_id` |
| `related_plant` | 他レコードへのリンク | `Plants` にリンク |
| `note` | 複数行テキスト | メモ |

## 7. Nae Logs

用途:
- ナエの投稿ログや発話ログの管理

主キー:
- `post_id`

フィールド:

| フィールド名 | Airtableの型 | 内容 |
|---|---|---|
| `post_id` | 1行テキスト | 投稿ID |
| `x_post_id` | 1行テキスト | X側の投稿ID |
| `timestamp` | 日付と時刻 | 投稿時刻。UTCで保存 |
| `type` | 単一選択 | `morning_log` / `evening_log` / `watering` / `mentor_mention` / `milestone` / `reflection` / `learning` / `reply` |
| `content` | 複数行テキスト | 投稿本文 |
| `language` | 単一選択 | `JP` / `EN` |
| `phase` | 単一選択 | `Phase1` / `Phase2` / `Phase3` / `Phase4` |
| `related_decision_id` | 1行テキスト | 関連する判断ID |
| `engagement` | 数値 | 反応数 |
| `reply_to` | 1行テキスト | リプライ先投稿ID |

## リンク設定

リンク系でまず必要なのは `Plants` だけ。

- `Daily Summaries.plant_link` → `Plants`
- `AI Decisions.plant_link` → `Plants`
- `Media.plant_link` → `Plants`
- `Tasks.related_plant` → `Plants`

最初はリンクを後回しにして、全部テキストで作ってからリンクを追加してもよい。

## Airtable で迷いやすい点

### 1. `plant_id` と `plant_link` は両方持つ

- `plant_id`:
  システム連携用のキー
- `plant_link`:
  Airtable 画面で見やすくするためのリンク

### 2. JSON は専用型にしない

以下は Airtable では `複数行テキスト` で持つ。

- `sensor_snapshot`
- `image_analysis`
- `analysis_result`

### 3. 日付と時刻は UTC で入れる

保存例:
- `2026-04-09T07:00:00Z`

## 最初の入力例

### Plants の1件目

| フィールド名 | 値 |
|---|---|
| `plant_id` | `basil-01` |
| `name` | `スイートバジル` |
| `species` | `Sweet Basil` |
| `planted_at` | `2026-04-09` |
| `status` | `growing` |
| `location` | `home-planter-01` |

### Settings

`db/airtable/templates/settings.csv` をそのまま使ってよい。

## 参照元

- [project-nae-base.json](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/db/airtable/project-nae-base.json)
- [db/airtable/templates/settings.csv](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/db/airtable/templates/settings.csv)
