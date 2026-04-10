## Doc Status

- Status: `REFERENCE`
- Role: Airtable 設計の詳細
- Last reviewed: `2026-04-10`
- Read with: [project-nae-summary-ai-home-garden.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-summary-ai-home-garden.md)

# 🌱 Project Nae — Airtable データスキーマ設計

## ■ 概要

Airtableは「AIの記憶」と「人間の理解」をつなぐ中核データベース。

- AIの意思決定ログ
- 栽培の進捗
- SNS発信履歴
- プロジェクト管理
- システム設定

を一元管理する。

### データ保存の原則（3層分離）

| 層 | サービス | 保存するもの |
|----|---------|-------------|
| 高頻度データ | Cloudflare D1 | センサーログ、画像メタデータ、水やりイベント |
| 判断・管理データ | Airtable | 栽培判断ログ、SNS投稿履歴、タスク管理、キャラクター状態、設定 |
| ファイルストレージ | Cloudflare R2 | 撮影画像、動画素材、完成動画 |

Airtableにはレコード数上限があるため（Freeプラン: 1,200 / Proプラン: 50,000）、高頻度データはD1をprimaryとし、Airtableには日次サマリーや直近データのみ同期する。

---

## ■ テーブル構成

---

## ① 🌱 Plants（栽培対象）

### 目的

栽培している個体・作物の管理

### フィールド

| フィールド名 | 型 | 説明 |
|-------------|----|------|
| plant_id | 主キー | UUID |
| name | テキスト | バジル / トマト |
| species | テキスト | 品種 |
| planted_at | 日付 | 播種日 |
| status | 選択 | growing / harvested / dead |
| location | テキスト | プランターや圃場ID |

---

## ② 📊 Daily Summaries（日次サマリー）

### 目的

D1の高頻度センサーデータを日次で集約し、Airtableに同期。AIの判断材料としての参照用。

### フィールド

| フィールド名 | 型 | 説明 |
|-------------|----|------|
| summary_id | 主キー | |
| plant_id | リンク | Plants |
| date | 日付 | 対象日 |
| avg_soil_moisture | 数値 | 平均土壌水分 |
| min_soil_moisture | 数値 | 最低土壌水分 |
| max_soil_moisture | 数値 | 最高土壌水分 |
| avg_temperature | 数値 | 平均温度 |
| avg_humidity | 数値 | 平均湿度 |
| avg_light | 数値 | 平均照度 |
| total_watering_count | 数値 | 灌水回数 |
| total_watering_sec | 数値 | 灌水合計時間（秒） |
| note | テキスト | 特記事項 |

### 備考

生のセンサーログ・水やりイベントはCloudflare D1に保存。Airtableには日次集約値のみを同期する。

---

## ③ 🧠 AI Decisions（意思決定ログ）

### 目的

AIの判断履歴（思考の記録）

### フィールド

| フィールド名 | 型 | 説明 |
|-------------|----|------|
| decision_id | 主キー | |
| plant_id | リンク | Plants |
| timestamp | 日時 | |
| health_score | 数値 | 1〜10 |
| decision | 選択 | water / wait / alert |
| reason | 長文 | 判断理由 |
| confidence | 数値 | 0〜1 |
| sensor_snapshot | JSON | 判断時のセンサーデータ |
| image_url | URL | 関連画像（R2） |
| image_analysis | JSON | AI画像解析結果（葉面積、色変化スコア、発芽検出など） |

---

## ④ 📸 Media（画像・動画）

### 目的

観察データ（視覚）のメタデータ管理。実ファイルはCloudflare R2に保存。

### フィールド

| フィールド名 | 型 | 説明 |
|-------------|----|------|
| media_id | 主キー | |
| plant_id | リンク | Plants |
| timestamp | 日時 | |
| type | 選択 | image / video |
| url | URL | Cloudflare R2 |
| angle | 選択 | top / side |
| analysis_result | JSON | AI画像解析の構造化結果（葉面積、RGB/HSV値、異常検知フラグなど） |
| note | テキスト | 自由メモ |

---

## ⑤ 🧑‍🌾 Tasks（タスク管理）

### 目的

プロジェクト進行・作業管理

### フィールド

| フィールド名 | 型 | 説明 |
|-------------|----|------|
| task_id | 主キー | |
| title | テキスト | |
| status | 選択 | todo / doing / done |
| due_date | 日付 | |
| assigned_to | 選択 | Hiroki / Nae |
| related_plant | リンク | Plants |
| note | 長文 | |

---

## ⑥ 🐣 Nae Logs（SNS・人格ログ）

### 目的

AI人格「ナエ」の発信履歴

### フィールド

| フィールド名 | 型 | 説明 |
|-------------|----|------|
| post_id | 主キー | |
| x_post_id | テキスト | X（Twitter）側の投稿ID。engagement取得・リプライ追跡用 |
| timestamp | 日時 | |
| type | 選択 | 朝ログ / 夕ログ / 灌水 / 師匠メンション / マイルストーン / 反省 / 学習（TIL） / リプライ |
| content | 長文 | 投稿内容 |
| language | 選択 | JP / EN |
| phase | 選択 | Phase1 / Phase2 / Phase3 / Phase4 |
| related_decision | リンク | AI Decisions |
| engagement | 数値 | 反応数（いいね + RT + リプライ） |
| reply_to | テキスト | リプライ先の投稿ID（リプライ返信時のみ） |

---

## ⑦ ⚙️ Settings（設定）

### 目的

AIの判断ルール・システム設定

### フィールド

| フィールド名 | 型 | 説明 |
|-------------|----|------|
| key | 主キー | |
| value | テキスト | 値（数値も文字列として格納） |
| description | テキスト | 設定の説明 |

### 初期値の例

| key | value | description |
|-----|-------|-------------|
| moisture_threshold | 30 | 灌水トリガーの土壌水分閾値 |
| max_watering_sec | 30 | 1回の最大灌水時間（秒） |
| min_interval_min | 60 | 灌水最小間隔（分） |
| max_daily_watering | 6 | 1日最大灌水回数 |
| phase | Phase1 | ナエの現在の成長フェーズ |
| posting_language_toggle | JP | 次の投稿言語（JP/EN交互） |

---

## ■ Cloudflare D1 テーブル（参考）

Airtableには保存しない高頻度データ。Cloudflare D1で管理。

### sensor_logs

| カラム | 型 | 説明 |
|-------|----|------|
| log_id | TEXT PRIMARY KEY | UUID |
| plant_id | TEXT | 栽培対象ID |
| timestamp | TEXT | ISO 8601 |
| soil_moisture | REAL | 土壌水分 |
| temperature | REAL | 温度 |
| humidity | REAL | 湿度 |
| light | REAL | 照度（lux） |
| raw_json | TEXT | ESP32 / SwitchBot の生データ |

### watering_events

| カラム | 型 | 説明 |
|-------|----|------|
| event_id | TEXT PRIMARY KEY | UUID |
| plant_id | TEXT | 栽培対象ID |
| timestamp | TEXT | ISO 8601 |
| duration_sec | INTEGER | 水やり時間（秒） |
| trigger | TEXT | AI / manual |
| result | TEXT | success / fail |
| moisture_before | REAL | 実行前水分 |
| moisture_after | REAL | 実行後水分 |

### image_metadata

| カラム | 型 | 説明 |
|-------|----|------|
| image_id | TEXT PRIMARY KEY | UUID |
| plant_id | TEXT | 栽培対象ID |
| timestamp | TEXT | ISO 8601 |
| r2_url | TEXT | Cloudflare R2のURL |
| angle | TEXT | top / side |
| width | INTEGER | 画像幅（px） |
| height | INTEGER | 画像高（px） |

---

## ■ データ関係図

```
Plants（栽培対象）
  │
  ├──< Daily Summaries（日次集約 ← D1から同期）
  │
  ├──< AI Decisions（意思決定ログ）
  │       │
  │       └──< Nae Logs（SNS投稿 → related_decision）
  │
  ├──< Media（画像・動画メタデータ）
  │
  └──< Tasks（タスク管理）

Settings（システム設定）── 独立テーブル

--- D1側（高頻度データ）---

Plants.plant_id で紐付け:
  ├──< sensor_logs
  ├──< watering_events
  └──< image_metadata
```

---

## ■ 設計方針まとめ

1. **3層分離の厳守**: 高頻度データはD1、判断・管理はAirtable、ファイルはR2
2. **Airtableのレコード上限対策**: センサーログ・水やりイベントはD1に保存し、Airtableには日次サマリーのみ同期
3. **AIの判断を完全再現可能**: sensor_snapshot + image_analysis で判断時の入力データを保存
4. **SNS投稿の7カテゴリ完全対応**: Nae Logsのtypeにプロジェクト定義の全7種＋リプライを網羅
5. **成長フェーズの記録**: 投稿時点のphaseを保存し、トーン変化の分析に活用
6. **X API連携**: x_post_id / reply_to でengagement取得・リプライ追跡が可能
7. **画像解析の構造化**: noteではなくanalysis_result（JSON）で解析結果を管理

---

*作成日: 2026年3月22日*
*ベース: Project Nae 企画書 v2.1 + Airtable データスキーマ設計 初版*
