## Doc Status

- Status: `CURRENT`
- Role: プロジェクト全体の更新履歴の正本
- Last reviewed: `2026-04-13`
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

## 2026-04-21

### 実装

- USBカメラ撮影後の画像処理にOpenCVモードを追加
  - `capture_usb_camera.py` が `PROJECT_NAE_IMAGE_PROCESSOR=opencv` の場合、resized画像に crop、CLAHE、軽いシャープ化を適用する
  - 元画像は従来どおり `{timestamp}_original.jpg` として未加工で保存する
  - resized画像の `imageFilter` に `opencv:crop=...,clahe=...,sharpen=...` を出力する
- ESP32土壌水分取得にキャリブレーション範囲ガードを追加
  - `capture_sensor_reading.py` が `raw` / `dry` / `wet` を持つpayloadで、`raw` が校正範囲から `PROJECT_NAE_SOIL_RAW_TOLERANCE` 以上外れた場合、土壌水分を有効値として保存しない
  - 異常値は `soil_moisture=NULL` のセンサーログと `sensor_reading_suspect` 警告イベントとして残す
  - 2026-04-21 11:00 / 12:00 JST の `raw≈1730` / `100%` は水やりイベントがなく、センサーまたは配線由来の異常値として扱う
- LINEリッチメニュー作成スクリプトを追加
  - `setup_line_rich_menu.py` が2分割メニュー画像を生成し、LINE Messaging APIでrich menu作成、画像アップロード、default設定を行う
  - 左ボタンは固定閲覧URL、右ボタンは `画像見せて` message action にする

### 運用

- Raspberry Pi に `python3-opencv` をインストール
  - `cv2 4.6.0` の import、画像読み込み、画像書き出しを確認
- イチゴ栽培の成長段階・観察軸を調査して記録
  - `project-nae-strawberry-growth-guide.md` を追加
  - 導入・活着、葉とクラウンの充実、開花、果実肥大、ランナーを今後の照合軸にする
  - Pi本番 `grow_logs` に `care_reference_note` として `5ec7110e-ef54-426b-925c-cdee39ddd7f4` を保存
  - 水分判断は画像単独で断定せず、土壌水分センサー値・直近水やり・表土の見え方を合わせる方針にした
- Pi本番の `camera-capture.env` をOpenCV処理に切り替え
  - crop: `x=235, y=145, width=640, height=640`
  - `PROJECT_NAE_OPENCV_CLAHE_CLIP_LIMIT=1.25`
  - `PROJECT_NAE_OPENCV_SHARPEN_AMOUNT=0.15`
  - 実撮影で `2026-04-21_111823_resized.jpg` が `640x640` のOpenCV処理済み画像になることを確認
- Pi本番へ土壌水分異常値ガードを反映
  - `~/project-nae/services/capture_sensor_reading.py` を更新
  - `~/project-nae/config/sensor-capture.env` に `PROJECT_NAE_SOIL_RAW_TOLERANCE=150` を追加
  - 異常例 `raw=1728` は `soil_moisture=NULL`、通常例 `raw=3441` は `soil_moisture=0` になることを確認
  - `project-nae-sensor-capture.service` の手動起動で `2026-04-21 12:49:34 JST` に `soil_moisture=0` を保存できることを確認
- LINEリッチメニューを本番LINE Botに設定
  - rich menu id: `richmenu-3b9e3f0d211e752431886200273584e3`
  - 画像: `~/project-nae/assets/line-rich-menu-project-nae.png` (`2500x843`, 54,661 bytes)
  - default rich menu として設定済み
  - `画像見せて` が既存のカメラ撮影ショートカットに一致することをdry-runで確認

---

## 2026-04-20

### 実装

- ESP32土壌水分センサーを稼働対象に変更
  - ESP32ファームウェアが `/sensor` と `/soil.json` の両方で同じJSONを返すようにした
  - JSONに既存の `moisture` に加えて `soil_moisture` を追加
  - Pi側 `capture_sensor_reading.py` は `moisture=-1` など0〜100%外の土壌水分値を無効値として扱う
- LINEのイチゴ状態応答で土壌水分を見やすく表示
  - `土壌水分` / `土の水分` / `水分` を状態質問として分類
  - イチゴの状態応答では `土壌水分: X%（状態ラベル） HH:MM時点` を先頭に表示
  - 現在はキャリブレーション調整中の表示値として明記

### 運用

- `project-nae-sensor-capture.timer` を毎時00分のESP32土壌水分取得timerとして有効化する方針に変更
- Pi側の既定URLは既存ファームでも動く `http://esp32-project-nae.local/soil.json` に変更
- ESP32光量センサーは未接続扱いのまま、土壌水分のみ先行稼働する
- Pi本番へLINE分類・返信生成の更新を反映し、`イチゴの土壌水分どう？` が土壌水分値つきの返信になることを確認

---

## 2026-04-19

### 実装

- LINE受信時の作物ルーティングを追加
  - `line_webhook_receiver.py` が `イチゴ` / `いちご` / `苺` / `strawberry` を含むLINE文を `strawberry-001` に振り分ける
  - `バジル` / `basil` は `basil-001` に振り分ける
  - 複数作物が同時に出た場合は現状の既定 `PROJECT_NAE_PLANT_ID` を使う
- バジル発芽予測コンテキストに過去実測の参照を追加
  - `process_line_openclaw_commands.py` と `send_line_report.py` が `grow_logs` の発芽観察ログを `context.germination.historicalOutcomes` として渡す
  - 今後のLINE応答・定期レポートで、同じ作物の過去実測として「前回は約X℃日で発芽」を補足できるようにした

### 運用

- Raspberry Pi に `sqlite3` CLI をインストール
  - `sqlite3 --version` で `3.40.1` を確認
- イチゴ苗の試験栽培開始を記録
  - `plant_id=strawberry-001`
  - 既存topカメラで撮影し、大きなイチゴ葉が画面右側、バジル鉢が画面左側に入ることを確認
  - `grow_logs` に購入苗の導入・カメラ確認ログを保存
- USBカメラ設定を改善
  - 既存設定は `1280x720` 撮影後に `1024x576` へ縮小していた
  - USBカメラが対応する `1280x960` で試し撮りし、縦方向の情報量が増えることを確認
  - Pi本番の `camera-capture.env` を `PROJECT_NAE_CAPTURE_HEIGHT=960` / `PROJECT_NAE_RESIZED_WIDTH=1280` に更新
- バジル発芽の実測を記録
  - `plant_id=basil-001`
  - `2026-04-18` に発芽確認
  - 播種から約8日後、室温ベース単純積算温度は約 `166.4℃日`
  - 次回以降の発芽予測の校正データとして `grow_logs.detail.temperatureSumAtGerminationCelsiusDays` に保存

## 2026-04-13

### 運用

- LINE webhook 未応答を調査
  - Raspberry Pi の `project-nae-line-webhook.service` / `project-nae-line-openclaw-bridge.timer` / `project-nae-cloudflared-quick-tunnel.service` は active
  - Pi 側 SQLite では `2026-04-12T10:11:06Z` 以降の `line_webhook_events` がなく、`agent_command_queue` は全件 `completed` で詰まりなし
  - quick tunnel は `2026-04-13 07:08 JST` の起動で新しいURLに変わっており、直接 `/health` と pending command API は 200 を返すことを確認
  - Cloudflare Worker の `PI_FORWARD_URL` secret を現在の quick tunnel `/api/line/webhook` に更新
  - Wrangler secret change deployment が `2026-04-13T11:31:20Z` に作成されたことを確認
- バジル発芽予測の積算温度モデルを追加
  - `process_line_openclaw_commands.py` と `send_line_report.py` に `basil-germination-temperature-sum-v1` を追加
  - SwitchBot 室温の日平均を単純合算し、仮目安レンジ `80〜120℃日`、中心 `100℃日` で「あと何日くらい」を出す
  - 有効積算温度/GDDは運用表示とOpenClaw contextから外し、単純積算温度だけに整理
  - LINE分類に `発芽` / `あと何日` / `積算温度` / `GDD` を追加
  - Pi本番DBで `observedCelsiusDays=74.3` / `estimatedDaysRemaining=2` / range `1〜3日` を確認
  - `send_line_report.py --dry-run --report-type status_snapshot` で「発芽予測: 積算温度 74.3℃日、あと約2日」が入ることを確認
  - Pi本番へ3ファイルを反映し、`project-nae-line-webhook.service` を再起動。bridge手動起動は `claimed=0` / `failed=0`

---

## 2026-04-12

### 実装

- Pi 側 `run_watering_agent_cycle.py` の定期水やり判断に OpenClaw / ChatGPT 画像所見生成を接続
  - `GET /api/agent/state/latest` で最新センサー・画像・水やり状態を取得
  - 最新 top / side / latest 画像参照を OpenClaw prompt に渡す
  - OpenClaw の返す `openClawAssessment` を `POST /api/agent/decisions/watering` に添付
  - 画像が無い、または OpenClaw が失敗した場合は従来のローカル安全ルールにフォールバック
  - `--no-openclaw-assessment` と `PROJECT_NAE_AGENT_OPENCLAW_ASSESSMENT=0` を追加
- LINE の `status_query` 応答を調整
  - `今どう` / `どうなってる` / `様子` などは機械的な定期レポートではなく、ざっくり状況・いま気にしていること・気分/姿勢を短く返すようにした
  - 返信は2〜4文、180文字程度に抑え、自然な会話文にする
  - 定期レポート `send_line_report.py` は従来どおりレポート用途として維持
  - 隠れた内部思考ではなく、ユーザーに共有できる判断メモやムードとして表現するよう制約を追加
- LINE の画像リクエスト応答を OpenClaw コメント付きに変更
  - `画像見せて` / `写真送って` / `カメラ撮って` などでは、撮影直後の画像をOpenClawに見せて短いコメントを作る
  - 画像コメント生成に失敗した場合は従来の固定文 + 画像送信へフォールバック
  - コメントは2〜3文、160文字程度に制限

### 検証

- `python -m py_compile pi/run_watering_agent_cycle.py`
- `build_decision_payload` をモック OpenClaw 評価で確認
  - 画像参照ありの場合は `openClawAssessment` が payload に入る
  - 画像参照なしの場合はローカルルールのみへフォールバック
  - `PROJECT_NAE_AGENT_OPENCLAW_ASSESSMENT=0` 相当では評価を無効化
- Raspberry Pi 実機で `run_watering_agent_cycle.py --plant-id basil-001 --confirm-dry-run --execute-dry-run` を確認
  - OpenClaw assessment は `status=completed` / `imageRefCount=1`
  - 最新 top 画像を読み、容器上部がフタで覆われていて土表面・発芽状況を確認できないという所見を返した
  - 土壌水分未取得と画像遮蔽により `decisionType=check`
  - `water` ではないため LINE 確認作成とポンプ実行はなし
- Raspberry Pi 実機の一時SQLiteで `今どうなってる？` の LINE bridge dry-run を確認
  - 返信は播種後2日目、気温、最新画像、土壌水分未取得、フタ越しで土や芽が確認できないことを短く含んだ
  - 「今気にしているのは判断材料が足りないこと」「今はちょっと慎重に見ている」という姿勢を返した
  - `savedGrowLogs=0` / `actionResults=[]` で、状態質問として処理された
- Raspberry Pi 実機の一時SQLiteで `現在の写真を取得してコメント付きで送って` の LINE bridge dry-run を確認
  - 実カメラ撮影後、OpenClawが撮影画像に対して「土の表面は見えていて、芽はまだ確認できない」とコメント
  - dry-run のためLINE送信はせず、生成された text + image message payload を確認
  - 撮影画像URLは quick tunnel `/media/.../2026-04-12_190831_resized.jpg`

### 運用

- Raspberry Pi 実機に Airtable 同期を反映
  - `sync_airtable_records.py` を `~/project-nae/services/` に配置
  - `project-nae-airtable-sync.timer` を有効化し、毎時20分に同期
  - `project-nae-daily-summary-sync.timer` を有効化し、毎日00:20に前日サマリーを生成・同期
  - 初回同期で `grow_logs` 19件を Airtable `Nae Logs` に作成
  - `2026-04-11` の `daily_aggregates` 1件を Airtable `Daily Summaries` に作成
  - 再実行時に同期対象が空になることを確認し、`airtable_sync_state` による重複防止を確認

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
- LINEを栽培日誌入力として使うため、OpenClaw返信を構造化JSONに変更
  - `reply` をLINE返信として使用
  - `growLogs` を検証して `grow_logs` に保存
  - 種まき、発芽、葉の状態、異常、作業メモ、手動水やり、土の湿り具合、置き場所変更を保存対象にする
  - 保存した件数をLINE返信に追記
  - 構造化に失敗した場合は返信のみ行い、DB保存はしないフォールバックを追加
- 播種日と播種後日数を栽培文脈に追加
  - `detail.eventType='sowing'` または `detail.phase='sown'` のログに `sownAt` と `daysSinceSowing=0` を自動補完
  - 既存の播種ログから `context.sowing` を作成し、OpenClawへ渡す
  - 播種後の観察ログには `sownAt` と `daysSinceSowing` を補完
- LINEからのUSBカメラ即時撮影リクエストに対応
  - `画像見せて` / `写真送って` / `カメラ撮って` などをbridge側で検出
  - OpenClawを待たずに `capture_usb_camera.py` を実行
  - 撮影画像を `image_metadata` に保存
  - R2 URLがあれば優先し、無い場合は現在のquick tunnel `/media/...` URLを生成
  - LINEへテキスト + image message を送る
  - bridge service が `camera-capture.env` も読むように更新
- SwitchBot温湿度をAI会話文脈に接続
  - Pi本番に `capture_switchbot_reading.py` と `project-nae-switchbot-capture.service` / `.timer` を反映
  - `switchbot-capture.env` をPi本番に作成し、Hub 2を温湿度取得対象に設定
  - `project-nae-switchbot-capture.timer` を毎時05分で有効化
  - 手動取得で `temperature=22.5` / `humidity=57.0` を `sensor_logs` に保存
  - `get_latest_state("basil-001")` の `latestState.sensor` にSwitchBot温湿度が入ることを確認
  - `温度` / `湿度` / `温湿度` / `センサー` / `室温` をLINEの `status_query` に分類
  - OpenClaw promptにセンサー質問時は `latestState.sensor` を優先して具体値を答える制約を追加
- LINE to OpenClaw bridge を action JSON 方式へ拡張
  - OpenClaw出力を `reply` / `actions` / `growLogs` に変更
  - Pi側許可actionは `append_grow_log` / `capture_image` / `read_sensor` / `send_status_summary` / `request_watering_confirmation`
  - `execute_watering` / SwitchBot Plug直接ON/OFF / 設定変更 / 削除系actionは拒否
  - `read_sensor` actionでSwitchBot温湿度を即時取得し、SQLite保存後にLINE返答へ反映
  - bridge service が `switchbot-capture.env` も読むように更新
- LINE定期状態レポートをOpenClaw所見つきに拡張
  - `send_line_report.py` の `status_snapshot` で、センサー・画像・水やり・播種コンテキスト・直近 `grow_logs` をOpenClawへ渡す
  - OpenClawが「播種後日数、最新作業ログ、AIの短い所見」を含むLINE本文を生成
  - OpenClaw失敗時は従来の数値テンプレートへフォールバック
  - `PROJECT_NAE_REPORT_OPENCLAW=0` でAI所見を無効化可能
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
  - 当時はESP32未設置のため、`project-nae-sensor-capture.timer` は有効化しない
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
- 一時SQLiteで LINE journal extraction を確認
  - OpenClaw応答をモックし、`growLogs` 1件を `grow_logs` に保存
  - LINE返信ログも `log_kind=report` で保存
  - command が completed になり、結果に `savedGrowLogs=1` が出ることを確認
- 一時SQLiteで播種後日数の補完を確認
  - 播種ログに `sownAt=2026-04-10T12:00:00Z` と `daysSinceSowing=0` が入ることを確認
  - 2日後の未発芽ログに `daysSinceSowing=2` が入ることを確認
- Raspberry Pi 実機でUSBカメラ即時撮影を確認
  - `capture_usb_camera.py --plant-id basil-001` で撮影成功
  - resized画像が `/media/...jpg` 経由でJPEGとして読めることを確認
  - 一時SQLite + dry-runで `画像見せて` commandを処理
  - 実撮影、公開URL生成、LINE text + image messages生成、command completed を確認
- USBカメラのぼやけ原因を確認
  - `/dev/video0` は `UVC Camera (046d:0825)`
  - カメラは 1280x720 / 1280x960 に対応
  - 既定実行では `YUYV 640x480` に落ちていた
  - Pi本番 `config/camera-capture.env` を作成し、`mjpeg` / `1280x720` / resized `1024` を固定
  - 1280x720撮影は成功したが、ピントの甘さは残るため、固定焦点または最短撮影距離の影響が濃厚
- Raspberry Pi 実機でSwitchBot温湿度文脈を確認
  - `sensor_logs` はHub 2の温湿度行だけに整理
  - `project-nae-switchbot-capture.timer` / `project-nae-line-openclaw-bridge.timer` / `project-nae-line-webhook.service` はactive
  - `温度は？` / `湿度どう？` / `センサー値教えて` が `status_query` になることをローカルとPiで確認
- Raspberry Pi 実機で LINE action JSON bridge を確認
  - 最新 `process_line_openclaw_commands.py` と `project-nae-line-openclaw-bridge.service` をPiへ反映
  - `python3 -m py_compile` でPi上の構文チェック成功
  - 一時SQLite + dry-run + 実SwitchBot credentialsで `read_sensor` action を実行
  - `temperature=22.7` / `humidity=57.0` を取得し、LINE返信文に反映されることを確認
  - 実OpenClawでも `温度を最新取得して` から `read_sensor` action が返り、実SwitchBot取得まで成功
  - 本番DBは汚さず `/tmp/project-nae-line-action-test-5.sqlite` と `/tmp/project-nae-line-action-openclaw.sqlite` で検証
  - 本番 bridge service の手動起動は `claimed=0` / `failed=0` で正常終了
- Raspberry Pi 実機で OpenClaw 定期状態レポートを確認
  - 最新 `send_line_report.py` と `project-nae-line-report.service` をPiへ反映
  - `python3 -m py_compile` でPi上の構文チェック成功
  - `send_line_report.py --dry-run --report-type status_snapshot` で実OpenClawレポート生成成功
  - 生成内容に播種後0日目、直近作業ログ、温湿度、画像時刻、水やり状況、短い所見が含まれることを確認
  - LINE画像メッセージ添付も維持
- JST基準の日付解釈に修正
  - `process_line_openclaw_commands.py` と `send_line_report.py` の播種後日数計算をUTC日付ではなくローカル暦日基準に変更
  - OpenClaw prompt/context に `localCreatedAt` / `localCreatedDate` / `localDate` を追加
  - `今日/昨日/明日` はJST基準で解釈するように明記
  - Pi一時DB + 実OpenClawで `今どんな感じ？` が「昨日播種」「播種後1日目」と返ることを確認
  - 定期状態レポートdry-runでも「昨日播種」「播種後1日目」と出ることを確認
- Raspberry Pi 実機でカメラ3時間ごとtimerを有効化
  - `project-nae-camera-capture.service` / `.timer` をPiへ配置
  - 手動起動で `2026-04-11 06:40:12 JST` の画像保存に成功
  - `project-nae-camera-capture.timer` を `enabled` / `active` に変更
  - 次回撮影は `2026-04-11 09:00:00 JST`
- Raspberry Pi 実機の一時SQLiteで実OpenClaw journal extractionを確認
  - 入力: `バジルの種まき完了。土を軽く湿らせた。まだ発芽なし。`
  - OpenClawが構造化JSONを返し、`growLogs` 3件として保存
  - 保存内訳: 播種完了、手動水やり、未発芽
  - dry-run LINE返信に `記録しました: 3件` が付くことを確認
  - 本番SQLiteは汚さず `/tmp/project-nae-line-journal-openclaw.sqlite` で検証
- Raspberry Pi 実機でバジル開始前文脈を記録
  - `grow_logs` に「栽培開始前。これからバジルの種まきを行う予定」を `plant_id=basil-001` で追加
  - `get_latest_state("basil-001")` で画像あり、センサーなし、pending decisionなしを確認
  - 通常SSH `ssh tomiyasu16@raspberrypi.local` が通るように host key を登録し直した
- LINE webhook 受信経路を再確認
  - ユーザーの `こんばんは` はPi本番SQLiteに未到達だった
  - LINE側Webhook endpointは登録済みかつactive
  - LINE webhook testは当初WorkerからPi転送で `502`
  - quick tunnel再発行によりWorker secret `PI_FORWARD_URL` が古くなっていたため、現在のPi quick tunnel `/api/line/webhook` に更新
  - 更新後のLINE webhook testは `success=true` / `statusCode=200`
  - `project-nae-line-webhook.service` / `project-nae-line-openclaw-bridge.timer` / `project-nae-cloudflared-quick-tunnel.service` はactive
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
