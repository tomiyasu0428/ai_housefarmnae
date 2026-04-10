## Doc Status

- Status: `CURRENT`
- Role: Pi-first 構成と責務分担の正本
- Last reviewed: `2026-04-10`
- Read after: [project-nae-summary-ai-home-garden.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-summary-ai-home-garden.md)

# Project Nae — Raspberry Pi と Cloudflare の役割分担整理

## 目的

Cloudflare でやる予定だった機能のうち、どこまでを Raspberry Pi に移せるかを整理する。

結論として、Project Nae では以下の分担が最も現実的。

- Raspberry Pi:
  現場処理、センサー集約、カメラ処理、AI判断、ESP32 / SwitchBot制御
- Cloudflare:
  公開API、外部Webhook受信、画像の保全、クラウド同期、外部公開の入口

V1では、Cloudflareは「主データ保存先」ではなく、「公開HTTPS入口と保全の補助」に留める。
高頻度ログの正本は Raspberry Pi 上の SQLite とする。

完全に Raspberry Pi のみに寄せる構成も可能だが、家庭内ネットワークでの外部公開、HTTPS、監視、バックアップ、障害復旧まで自前になるため、V1では推奨しない。

## 判定ルール

この整理では、各機能を次の3区分で扱う。

- Piへ移す:
  Raspberry Pi 上で完結させるほうが自然で、Cloudflare必須ではない
- Cloudflareに残す:
  家庭内Piで持つより、クラウドに置いたほうが運用リスクが小さい
- どちらでも可:
  技術的にはどちらでも成立する。V1では運用負荷が低い側を推奨する

## 機能ごとの切り分け

| 機能 | 元の想定 | 判定 | 推奨配置 | 理由 |
|------|----------|------|----------|------|
| センサーデータ受信 | Workers `POST /api/sensor` | Piへ移す | Raspberry Pi | ESP32の土壌水分・照度とSwitchBotの温湿度をPi側で集約する。ローカルで受けてから必要なら同期すればよい |
| 画像アップロード受付 | Workers `POST /api/image` | Piへ移す | Raspberry Pi | Pi Camera / ATOM Cam の取得元がPiなので、その場で保存・前処理するのが自然 |
| 灌水実行指示 | Workers `POST /api/watering/execute` | Piへ移す | Raspberry Pi | SwitchBot Plug MiniのON/OFFはPi/OpenClawからAPI実行し、制限チェックと結果記録も近い場所で扱う |
| 灌水後フィードバック受信 | Workers `POST /api/watering/feedback` | Piへ移す | Raspberry Pi | 実行元と近い場所で完結させたほうが整合性を保ちやすい |
| 最新センサーデータ取得 | Workers `GET /api/sensor/latest` | どちらでも可 | Raspberry Pi primary + Cloudflare optional | ローカル運用だけならPiで十分。外部参照が増えるならCloudflareのキャッシュAPIが便利 |
| センサー履歴取得 | Workers `GET /api/sensor/history` | どちらでも可 | Raspberry Pi primary | SQLiteで十分扱える。将来、外部ダッシュボードを作るならCloudflare経由もあり |
| 当日灌水履歴取得 | Workers `GET /api/watering/today` | どちらでも可 | Raspberry Pi primary | ローカルSQLiteで足りる。外部公開要件が出るまではPiでよい |
| AI判断実行 | Workers `POST /api/ai/decide` | Piへ移す | Raspberry Pi / OpenClaw | OpenClawの主責務。センサー値と画像に一番近い場所で判断する |
| 日次集計 | Workers cron | どちらでも可 | Raspberry Pi | `cron` または `systemd timer` で代替可能。V1ではPiで十分 |
| LINE/Telegram通知 | Workers or OpenClaw | どちらでも可 | Raspberry Pi / OpenClaw | Piから外部APIを呼べるので実装可能。公開Webhook受信だけ別途考える |
| SNS投稿生成・投稿 | Workers `POST /api/nae/post` | どちらでも可 | Raspberry Pi / OpenClaw | 投稿ジョブ自体はPiで実行できる。可用性重視ならクラウドも選択肢 |
| リプライ検知ポーリング | Workers cron | どちらでも可 | Raspberry Pi | 時間起動のバッチなのでPiで問題ない |
| D1の高頻度ログ保存 | Cloudflare D1 | Piへ移す | SQLite on Raspberry Pi | D1の元がSQLiteなので移植しやすい。V1はPiローカルDBで十分 |
| Airtable同期 | Workers | Cloudflareに残すか、Piでも可 | V1はPiから直接でも可 | 直接API連携は可能。ただし将来複数経路同期になるとクラウドハブがあるほうが整理しやすい |
| 画像ファイル保管 | Cloudflare R2 | Cloudflareに残す | R2 + Piローカル保存 | Piローカルだけでも動くが、保全・共有・容量管理を考えるとR2を残したほうが安全 |
| タイムラプス素材の一次保存 | Piローカル | Piへ移す | Raspberry Pi / USB SSD | 撮影直後の保存先はPiが自然。素材生成の基盤になる |
| 公開HTTPS API入口 | Workers | Cloudflareに残す | Cloudflare Workers | 自宅Pi直公開はNAT、証明書、固定IP、セキュリティ運用の負荷が高い |
| LINEなどのWebhook受信 | Workers | Cloudflareに残す | Cloudflare Workers | 外部サービスから安定して受ける入口はクラウド向き |
| 外部監視・ヘルスチェック公開 | Workers `GET /api/health` | Cloudflareに残す | Cloudflare Workers + Pi内部監視 | 外から見える正常性確認はクラウドのほうが取り回しが良い |
| バックアップ保全 | Cloudflare | Cloudflareに残す | R2 / 外部ストレージ | SDカード故障やPi破損に備えるため、ローカル単独は避けたい |

## V1 推奨構成

V1では、Cloudflareを完全に捨てずに、役割を絞るのがよい。

### Raspberry Pi に置くもの

- OpenClaw
- ESP32 / SwitchBot のセンサーデータ集約
- 画像取得、前処理、ローカル保存
- SQLite
- AI判断ジョブ
- SwitchBot Plug Mini への灌水指示
- 日次集計ジョブ
- LINE / Telegram への送信

### Cloudflare に残すもの

- R2 への画像保管
- 外部公開用のHTTPS入口
- Webhook受信
- 将来の外部ダッシュボードや共有API
- バックアップ先

補足:
V1の Cloudflare Worker は、Webhook を受けて Raspberry Pi / OpenClaw に中継する最小構成を基本とする。
D1 や queue を使ったクラウド側バッファは、再送制御やクラウド処理が本当に必要になった段階で追加する。

## V1で無理にPiへ寄せないほうがいいもの

- 公開APIを自宅回線のPiで直接受ける構成
- R2の代わりにPi単独で画像を長期保管する構成
- 監視や通知の入口まで全部Piに寄せる構成

これらは技術的には可能だが、故障時の復旧と運用負荷が一気に上がる。

## 実装順の推奨

1. Raspberry Pi に OpenClaw と SQLite を置く
2. ESP32の土壌水分・照度とSwitchBotの温湿度をPi側で取得・集約する
3. Pi Camera / ATOM Cam → Pi 保存を通す
4. Pi から OpenAI を呼んで `water / wait / alert` を返す
5. 画像と日次サマリーだけ Cloudflare R2 / Airtable に同期する
6. Webhook受信や外部公開が必要になった段階で Cloudflare Workers を最小追加する

## 当面の判断

Project Nae の最初の1台構成では、次の方針で進めるのが妥当。

- 現場で閉じる処理:
  できるだけ Raspberry Pi
- 外に開く処理:
  Cloudflare
- 実機制御:
  水やりは SwitchBot Plug Mini、直接配線センサーは ESP32

この分担なら、ラズパイを主役にしつつ、Cloudflare は「外部公開と保全の補助」に落とせる。
