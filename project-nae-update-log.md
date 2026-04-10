## Doc Status

- Status: `CURRENT`
- Role: プロジェクト全体の更新履歴の正本
- Last reviewed: `2026-04-10`
- Read after: [README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/README.md)

# Project Nae Update Log

このファイルは、実装や運用の変更を日付つきで残すための更新履歴。
「いつ」「何を」「どこまで反映したか」を後から追えるようにする。

## 書き方

- 日付ごとに追記する
- 変更内容は「実装」「設定」「運用」「未完了」に分ける
- 実際に反映できたものと、ローカルだけの変更を分けて書く
- 関連ファイルやサービス名を短く添える

---

## 2026-04-10

### 実装

- Cloudflare Worker に R2 画像アップロード用の `POST /api/image-upload` を追加
  - Bearer token 認証
  - `plant_id / camera / angle / captured_at / r2_key` をヘッダーで受け取る
  - R2 保存後に `r2Url` を返す
- Pi 側 `capture_usb_camera.py` を更新
  - リサイズ画像を Worker 経由で R2 にアップロード
  - SQLite `image_metadata` の `r2_key` / `r2_url` を保存
  - R2 アップロード失敗時は撮影自体は成功扱いのまま `system_events` に記録
- `send_line_report.py` を更新
  - LINE へ送る画像 URL は `r2_url` を優先
  - `r2_url` が無い場合のみ既存のローカル公開 URL フォールバックを使う
- Pi 側の最新センサー状態取得を更新
  - ESP32の土壌水分・照度行とSwitchBotの温湿度行が分かれても、直近ログから項目ごとに最新値を合成
  - 対象: `send_line_report.py`, `line_webhook_receiver.py`
- Pi 側に SwitchBot 温湿度取得スクリプトを追加
  - `capture_switchbot_reading.py`
  - SwitchBot API v1.1 の `SWITCHBOT_TOKEN` / `SWITCHBOT_SECRET` 署名に対応
  - `--list-devices` でデバイスID確認
  - 温度・湿度を SQLite `sensor_logs` に `source='switchbot'` で保存
  - systemd user service / timer を追加
- Pi 側 `line_webhook_receiver.py` に SwitchBot Plug Mini 水やり実行APIを追加
  - `POST /api/agent/watering/execute`
  - 承認済み `ai_decisions` のみ対象
  - Plug Mini の事前OFF確認、`turnOn`、推奨秒数待機、`turnOff` を実行
  - 実行結果を `watering_events` / `grow_logs` に保存
  - 成功済み `decision_id` は再実行せず idempotent replay として返す
- `project-nae-line-webhook.service` が既存の `config/switchbot-capture.env` も読むように更新
- Pi 側に水やり判断の自動ループを追加
  - `run_watering_agent_cycle.py`
  - 承認済み `water` decision を先に実行
  - 確認待ち `water` decision が無い場合だけ `decide_watering` を呼ぶ
  - `water` 判定ならLINE確認を作成
  - `project-nae-agent-cycle.timer` は6時間ごと、`00:10` / `06:10` / `12:10` / `18:10` に実行
  - `project-nae-approved-watering-executor.timer` は承認後実行用に5分間隔で実行
- Pi 側 `decide_watering` を OpenClaw / ChatGPT 画像所見取り込みに対応
  - `openClawAssessment` / `chatgptAssessment` / `advisorAssessment` を受け付ける
  - 画像所見、温湿度・照度評価、判断理由、信頼度、推奨秒数を保存
  - OpenClaw判断は非ブロック状態ならローカル判断を上書き可能
  - センサー欠損、センサー stale、直近水やり、連続失敗などの hard guard は `water` をブロック
- OpenClaw 用 workspace skill を追加
  - `skills/project-nae-watering/SKILL.md`
  - 画像判断は柔軟に任せ、API呼び出し順と出力JSONだけ固定
  - OpenClawが水やりを直接実行しない安全境界を明記
- Pi 側に LINE 受信質問を OpenClaw へ渡す橋渡しを追加
  - `process_line_openclaw_commands.py`
  - `agent_command_queue` の pending command を取得
  - `get_latest_state` / 直近 `ai_decisions` / 直近 `grow_logs` から栽培文脈を作成
  - `openclaw agent --agent main` にLINE返信生成を依頼
  - LINE pushで返答し、commandを completed / failed に更新
  - webhook receiverとは分離し、LINE webhook応答遅延や重複配送を避ける
- LINE受信時の既定 `plant_id` を `PROJECT_NAE_PLANT_ID` から読むように変更
  - Pi本番では `PROJECT_NAE_PLANT_ID=basil-001` を設定
  - LINE質問が `default` ではなく、バジルの画像・grow log文脈を読むように修正
- `scripts/list_project_docs.py` は `skills/` を設計文書索引の対象外に変更
- Pi 側にAirtable同期を追加
  - `sync_airtable_records.py`
  - `PROJECT_NAE_AIRTABLE_BASE_ID` が無い場合もProject Nae base `app1OqPwoI2wMh6eb` をデフォルトにし、汎用 `AIRTABLE_BASE_ID` は明示許可なしでは使わない
  - `daily_aggregates` を Airtable `Daily Summaries` に同期
  - `ai_decisions` を Airtable `AI Decisions` に同期
  - `grow_logs` を Airtable `Nae Logs` に同期
  - `watering_events` を Airtable `Nae Logs` の `type=watering` として同期
  - `airtable_sync_state` で重複作成を防止
  - `project-nae-airtable-sync.timer` は毎時20分に実行
- Pi 側に日次集計生成timerを追加
  - `project-nae-daily-summary-sync.timer` は毎日00:20に前日分の `daily_aggregates` を生成してAirtable `Daily Summaries` に同期
- Project Nae 用のローカル SwitchBot 実設定を追加
  - `config/switchbot-capture.env`
  - 既存の `Airtable_ダチョウ/.env` から `SWITCHBOT_TOKEN` / `SWITCHBOT_SECRET` をコピー
  - `ハブ２ 家用` のHub 2デバイスIDとPlug Mini IDを設定
- 現行運用間隔を整理
  - ESP32は未設置のため、`project-nae-sensor-capture.timer` は有効化しない
  - SwitchBot温湿度取得は1時間に1回
  - Airtable同期は1時間に1回
  - 水やり判断は6時間に1回
  - ポンプ実行ガードを `PROJECT_NAE_MIN_WATERING_INTERVAL_MIN=360`、`PROJECT_NAE_MAX_DAILY_WATERING=4` に変更
  - Airtable `Settings` の `min_interval_min=360` / `max_daily_watering=4` を本番baseで更新

### 設定

- Raspberry Pi 実機で OpenClaw / ChatGPT Codex OAuth を再認証
  - 対象: `tomiyasu16@raspberrypi.local`
  - OpenClaw version: `2026.4.8`
  - 既定モデルを `openai-codex/gpt-5.4` に更新
  - `gateway.mode=local` を設定
  - `openclaw-gateway.service` を systemd user service として `enabled` / `active` に変更
  - `loginctl` の `Linger=yes` を確認
- Raspberry Pi 実機に system Node.js 22 を導入
  - NodeSource `node_22.x` repository を追加
  - `nodejs 22.22.2-1nodesource1` をインストール
  - system `node` / `npm` は `/usr/bin/node` / `/usr/bin/npm`
  - OpenClaw `2026.4.8` を system Node 側にも `npm install -g` で導入
  - `openclaw doctor --repair` で `openclaw-gateway.service` を再生成し、NVM配下ではなく `/usr/bin/node /usr/lib/node_modules/openclaw/dist/index.js` を使う構成へ変更
- `cloudflare/wrangler.jsonc`
  - `MEDIA_BUCKET` binding を追加
  - `IMAGE_PUBLIC_BASE_URL` を追加
- `pi/camera-capture.env.example`
  - `PROJECT_NAE_IMAGE_UPLOAD_URL`
  - `PROJECT_NAE_IMAGE_UPLOAD_TOKEN`
  - `PROJECT_NAE_IMAGE_UPLOAD_TIMEOUT_SEC`
- `pi/line-report.env.example`
  - `PROJECT_NAE_PUBLIC_BASE_URL`
- `pi/line-webhook.env.example`
  - `PROJECT_NAE_MAX_WATERING_SEC`
  - `PROJECT_NAE_MAX_DAILY_WATERING`
  - `SWITCHBOT_TOKEN`
  - `SWITCHBOT_SECRET`
  - `PROJECT_NAE_SWITCHBOT_PLUG_DEVICE_ID`
  - `PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC`
  - `PROJECT_NAE_OPENCLAW_BIN`
  - `PROJECT_NAE_OPENCLAW_AGENT`
  - `PROJECT_NAE_OPENCLAW_TIMEOUT_SEC`
  - `PROJECT_NAE_LINE_COMMAND_MAX_PER_RUN`
  - `PROJECT_NAE_LINE_COMMAND_MAX_REPLY_CHARS`
  - `PROJECT_NAE_LINE_COMMAND_DRY_RUN`
- Pi 実機の `project-nae-line-openclaw-bridge.service` / `.timer` を追加
  - service は `line-webhook.env` と `line-report.env` の両方を読む
  - 実LINE送信用の `LINE_CHANNEL_ACCESS_TOKEN` / `PROJECT_NAE_LINE_RECIPIENT_ID` は既存の `line-report.env` を利用
  - timer は30秒間隔で pending command を処理
- Pi 実機の `line-webhook.env` に `PROJECT_NAE_PLANT_ID=basil-001` を設定
- `pi/agent-cycle.env.example`
  - `PROJECT_NAE_AGENT_BASE_URL`
  - `PROJECT_NAE_AGENT_TIMEOUT_SEC`
  - `PROJECT_NAE_AGENT_MAX_EXECUTE_PER_RUN`
  - `PROJECT_NAE_AGENT_CONFIRM_DRY_RUN`
  - `PROJECT_NAE_AGENT_EXECUTE_DRY_RUN`
- `pi/airtable-sync.env.example`
  - `PROJECT_NAE_AIRTABLE_BASE_ID`
  - `AIRTABLE_TOKEN`
  - `PROJECT_NAE_AIRTABLE_SYNC_BATCH_SIZE`
  - `PROJECT_NAE_AIRTABLE_LANGUAGE`
  - `PROJECT_NAE_AIRTABLE_PHASE`
  - `PROJECT_NAE_AIRTABLE_DRY_RUN`
- `pi/switchbot-capture.env.example`
  - `SWITCHBOT_TOKEN`
  - `SWITCHBOT_SECRET`
  - `PROJECT_NAE_SWITCHBOT_METER_DEVICE_ID`
  - `PROJECT_NAE_SWITCHBOT_PLUG_DEVICE_ID`
  - `PROJECT_NAE_SWITCHBOT_TIMEOUT_SEC`
- `.gitignore`
  - `config/*.env`
  - `pi/*capture.env`
  - `*.sqlite`

### ドキュメント

- [cloudflare/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/cloudflare/README.md) を R2 upload endpoint 前提に更新
- [pi/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/pi/README.md) を R2 upload / `r2_url` 優先送信に合わせて更新
- [pi/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/pi/README.md) と [project-nae-ai-agent-interface.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-ai-agent-interface.md) に OpenClaw / ChatGPT 画像所見つき水やり判断 payload を追記
- [README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/README.md) と [openclaw-raspberry-pi-setup.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/openclaw-raspberry-pi-setup.md) に OpenClaw watering skill の使い方を追記
- 水やり構成を ESP32 + リレーから USB水中ポンプ + SwitchBot Plug Mini に変更
  - [project-nae-summary-ai-home-garden.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-summary-ai-home-garden.md)
  - [project-nae-pi-cloudflare-role-split.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-pi-cloudflare-role-split.md)
  - [project-nae-ai-agent-interface.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-ai-agent-interface.md)
  - [openclaw-raspberry-pi-setup.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/openclaw-raspberry-pi-setup.md)
  - [project_nae_physical_wiring.html](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project_nae_physical_wiring.html)
- 温湿度取得を SwitchBot 温湿度センサー + Hub Mini 前提に整理

### 検証

- Raspberry Pi 実機で OpenClaw / ChatGPT Codex OAuth 疎通を確認
  - `openclaw agent --agent main --message "Reply with exactly: project-nae-ok"` が `project-nae-ok` を返すことを確認
  - `openclaw gateway status` の `RPC probe: ok` を確認
  - gateway 経由で `project-nae-gateway-ok` が返ることを確認
  - `openclaw health` で `Agents: main (default)` を確認
  - Project Nae API `http://127.0.0.1:8788/health` が正常応答することを確認
- Raspberry Pi 実機で system Node 切り替え後の OpenClaw を確認
  - `node -v` は `v22.22.2`
  - `npm -v` は `10.9.7`
  - `openclaw --version` は `OpenClaw 2026.4.8`
  - `openclaw status` でOS欄が `node 22.22.2` になり、Gateway が `reachable`、service が `systemd installed / enabled / running` であることを確認
  - gateway 経由で `project-nae-system-node-ok` が返ることを確認
- Raspberry Pi 実機で LINE to OpenClaw bridge を確認
  - 最新 `line_webhook_receiver.py` と `process_line_openclaw_commands.py` をPiへ反映
  - Pi本番SQLiteに `ai_decisions` / `grow_logs` / `human_confirmations` / `sensor_logs` / `watering_events` が存在することを確認
  - 古い failed command 2件を pending に戻し、dry-runでOpenClaw返信生成まで成功
  - dry-run結果は `claimed=2` / `completed=2` / `failed=0`
  - pending command が0件であることを確認
  - `project-nae-line-openclaw-bridge.timer` を `enabled` / `active` に変更
  - 手動実行で `claimed=0` を確認
- Raspberry Pi 実機でバジル開始前文脈を記録
  - `grow_logs` に「栽培開始前。これからバジルの種まきを行う予定」を `plant_id=basil-001` で追加
  - `get_latest_state("basil-001")` で画像あり、センサーなし、pending decisionなしを確認
  - 通常SSH `ssh tomiyasu16@raspberrypi.local` が通るように host key を登録し直した
- `python3 -m py_compile pi/capture_usb_camera.py pi/send_line_report.py pi/line_webhook_receiver.py`
- `python -m py_compile pi/process_line_openclaw_commands.py pi/line_webhook_receiver.py`
- `python3 -m py_compile pi/capture_sensor_reading.py pi/send_line_report.py pi/line_webhook_receiver.py`
- `python3 -m py_compile pi/capture_switchbot_reading.py pi/capture_sensor_reading.py pi/send_line_report.py pi/line_webhook_receiver.py`
- `python3 -m py_compile pi/line_webhook_receiver.py`
- `python -m py_compile pi/line_webhook_receiver.py pi/capture_switchbot_reading.py`
- 一時SQLiteで OpenClaw / ChatGPT assessment 取り込みを確認
  - 非ブロック状態では `openClawAssessment.decisionType = water` が反映される
  - 直近水やり guard 中は OpenClaw / ChatGPT の `water` 判断を `wait` のままブロックする
- `send_line_report.py` の最新センサー合成をインメモリSQLiteで確認
- `python3 pi/capture_switchbot_reading.py --list-devices`
  - credentials 未設定時に `SWITCHBOT_TOKEN is required` で失敗することを確認
- `capture_switchbot_reading.py` のSwitchBot署名ヘッダー生成をダミー値で確認
- 実SwitchBot credentialsで `--list-devices` を実行し、`ハブ２ 家用` とPlug Miniを確認
- 実SwitchBot credentialsでPlug Mini statusを取得し、設定済みPlug Miniが `power='off'` で読めることを確認
- `execute_watering` をdry-runとモックSwitchBotで確認
  - `turnOn` -> `turnOff` の順で呼ばれる
  - `watering_events` / `grow_logs` に保存される
  - 成功済み `decision_id` は idempotent replay になる
- `run_watering_agent_cycle.py` をモックHTTPで確認
  - 承認済みdecisionが `POST /api/agent/watering/execute` に送られる
  - 新規 `water` decision が `POST /api/agent/confirmations` に送られる
- 実Airtable schemaを確認
  - Project Nae base `app1OqPwoI2wMh6eb`
  - `AI Decisions.decision` は `water` / `wait` / `alert`
  - `Nae Logs.type` は `watering` / `reflection` / `learning` など
- `sync_airtable_records.py` をdry-runで確認
  - `ai_decisions` / `grow_logs` / `watering_events` / `daily_aggregates` からAirtable payloadを生成
  - dry-run時に `daily_aggregates` の一時生成が永続化されないことを確認
- `sync_airtable_records.py` のAirtable書き込み処理をモックで確認
  - `daily_aggregates.synced_to_airtable = 1`
  - `airtable_sync_state` にAirtable record idを保存
- `AIRTABLE_BASE_ID` が別baseを指していても、明示許可なしではProject Nae base IDが選ばれることを確認
- 実Airtable APIで本番疎通を確認
  - 一時SQLiteから `AI Decisions` / `Nae Logs` / `Daily Summaries` に計4件を作成
  - 作成されたAirtable record idを取得
  - `daily_aggregates.synced_to_airtable = 1` と `airtable_sync_state` 保存を確認
  - テストで作成したAirtable 4件を削除し、削除エラーなし
- `/tmp/project-nae-switchbot-test.sqlite` に実SwitchBot温湿度が `source='switchbot'` で保存されることを確認
- `ハブ２ 家用` を温湿度取得対象にして、実SwitchBot温湿度が取得できることを確認
- 新規ファイルに実SwitchBot token / secret / device id が混入していないことを `rg` で確認
- `python3 scripts/list_project_docs.py`
- `cd cloudflare && npx tsc --noEmit`
- `cd cloudflare && npx wrangler types`

### 未完了

- Cloudflare アカウント側で R2 が未有効
  - `wrangler r2 bucket list` が API code `10042` で失敗
- そのため Worker deploy と Pi 本番切り替えは未実施

---

## 2026-04-09

### 実装

- Pi 側の撮影基盤を追加
  - `capture_usb_camera.py`
  - USB カメラで撮影
  - オリジナルとリサイズ画像をローカル保存
  - SQLite `image_metadata` / `system_events` 記録
- Pi 側の LINE 定期送信基盤を追加
  - `send_line_report.py`
  - `status_snapshot` / `daily_summary` / `camera_missing`
  - `line_report_history` 記録
- Pi 側 webhook 受信サービスに `/media/...` 配信を追加
  - `line_webhook_receiver.py`
- systemd user service / timer を追加
  - camera capture
  - LINE report

### 設定

- `db/sqlite/schema.sql` に `line_report_history` を追加
- `db/sqlite/migrations/0004_line_report_history.sql` を追加
- LINE report timer を `07:00 / 12:00 / 18:00 JST` に変更

### 運用

- Raspberry Pi 実機で USB カメラ撮影を確認
- quick tunnel 公開 URL 経由で画像配信を確認
- LINE にテキスト送信を確認
- LINE に画像メッセージ送信を確認
- 朝・昼・夕方の 3 回レポート送信 timer を有効化

### 備考

- この時点の画像送信は quick tunnel URL を使用
- 恒久運用は R2 へ切り替える方針を確定
