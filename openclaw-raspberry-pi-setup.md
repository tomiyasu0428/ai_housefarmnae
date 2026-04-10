## Doc Status

- Status: `REFERENCE`
- Role: OpenClaw 導入メモ
- Last reviewed: `2026-04-10`
- Read after: [project-nae-summary-ai-home-garden.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-summary-ai-home-garden.md)

# OpenClaw を Raspberry Pi に導入する流れまとめ

## 概要

- OpenClaw は Raspberry Pi 5 上で、AI家庭菜園の司令塔候補として位置づける
- 現場では Raspberry Pi を OpenClaw の実行基盤にする
- 直接配線が必要な土壌水分・照度センサーはESP32、温湿度と水やりON/OFFはSwitchBotに任せる
- Mac から SSH で Raspberry Pi に接続し、導入・更新を行う運用を基本にする

## 役割分担

- OpenClaw: 頭脳・受付
- Raspberry Pi: 現場サーバー
- ESP32: 土壌水分・照度センサー
- SwitchBot Hub Mini / Plug Mini: 温湿度取得とUSB水中ポンプの電源ON/OFF

## 想定構成

```text
Mac
  └─ SSHで操作
      └─ Raspberry Pi 5
           └─ OpenClaw
                ├─ 通知
                ├─ 状態確認
                ├─ 外部API / Webhook呼び出し
                ├─ ESP32へセンサー取得
                │    ├─ 土壌水分センサー
                │    └─ 照度センサー
                └─ SwitchBot API
                     ├─ 温湿度センサー + Hub Mini
                     └─ Plug Mini + USB水中ポンプ
```

## Project Nae での使い方

- センサー値、画像メタデータ、過去ログをもとに判断フローを回す
- LINE や Webhook からの問い合わせ窓口になる
- Cloudflare Workers や Airtable と連携し、記録と通知をつなぐ
- ESP32 と SwitchBot API から状態を集約し、水やり時はSwitchBot Plug Miniを短時間ONにする

## 前提

- OpenClaw は Raspberry Pi 側で安定動作させ、常時起動のエージェント実行基盤として使う
- リアルタイムのGPIO制御は Pi に集中させず、既製品のSwitchBot Plug MiniでUSB水中ポンプの電源を制御する
- Pi は判断とオーケストレーション、ESP32 は直接配線センサー、SwitchBot は温湿度取得と水やりON/OFF、Cloudflare はクラウド同期という分担にする

## 公式ドキュメント確認後の整理

結論として、OpenClaw の基本導入フロー自体は一般的な Linux サーバーと大きくは変わらない。
ただし Raspberry Pi を現場サーバーにする場合は、以下を前提にしたほうがよい。

- Raspberry Pi OS は **64bit 必須**。32bit は使わない
- Raspberry Pi OS Lite を使い、デスクトップ環境は入れない
- Node.js は **24系推奨**
- メモリ 2GB 以下の個体では **swap の追加がほぼ前提**
- OpenClaw は `openclaw onboard --install-daemon` で systemd user service として常駐させる
- SSH トンネル経由で Control UI を開く前提にする
- モデル実行はクラウド API 前提。Pi 上でローカル LLM を回す想定にはしない
- 一部 skill / 外部CLI は **ARM64 版バイナリの有無確認** が必要

## Raspberry Pi 前提で変わるポイント

### 1. OS 選定

- 一般的な VPS ドキュメントでは Ubuntu / Debian 前提の説明が多い
- Raspberry Pi では **Raspberry Pi OS Lite (64-bit)** を第一候補にする
- 初期設定時に hostname、SSH、有線/無線ネットワークを先に仕込む

### 2. 常時運用

- Pi は「開発マシン」ではなく「現場サーバー」として扱う
- Mac から SSH で入り、セットアップ・更新・ログ確認を行う
- ダッシュボードは Pi 上で直接ブラウザを開かず、SSH トンネル経由でローカル Mac から触る

### 3. リソース制約

- Pi 4 / 5 でも十分動くが、余裕は VPS ほどない
- 2GB 以下では swap を足す
- 可能なら microSD より USB SSD を優先する
- 不要サービス停止、GPUメモリ削減などの軽量化を前提に考える

### 4. ARM64 互換性

- OpenClaw 本体は Linux と同様の考え方で入れられる
- ただし skill が依存する外部コマンドや補助バイナリは、x86前提のものが混じる可能性がある
- `exec format error` が出たら ARM64 ビルド有無を確認する

### 5. Project Nae 向けの役割分担

- Pi は OpenClaw、カメラ処理、Cloudflare / Airtable / OpenAI 連携のハブ
- GPIO を直接細かく握り続けるより、水やりはSwitchBot Plug MiniのON/OFFに寄せる
- Pi / OpenClaw 側で最大ON時間、最小間隔、1日最大回数をチェックし、API失敗時はPlug MiniをOFFに戻すフェイルセーフを優先する

## Raspberry Pi 5 向けの最小導入手順

### 1. Raspberry Pi OS Lite (64-bit) を入れる

- Raspberry Pi Imager で Raspberry Pi OS Lite (64-bit) を書き込む
- 初回書き込み時に hostname、SSH、ユーザー、Wi-Fi を設定する

### 2. Mac から SSH 接続する

```bash
ssh <user>@<hostname>
```

### 3. OS を更新する

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y git curl build-essential
sudo timedatectl set-timezone Asia/Tokyo
```

### 4. Node.js 24 を入れる

```bash
curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash -
sudo apt install -y nodejs
node --version
```

### 5. 必要なら swap を追加する

2GB 以下の個体ではほぼ必須。4GB 以上でも余裕を見て検討してよい。

```bash
sudo fallocate -l 2G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
echo 'vm.swappiness=10' | sudo tee -a /etc/sysctl.conf
sudo sysctl -p
```

### 6. OpenClaw を入れる

```bash
curl -fsSL https://openclaw.ai/install.sh | bash
```

### 7. 初期設定しつつ常駐化する

```bash
openclaw onboard --install-daemon
```

- API キー方式を基本にする
- ヘッドレス運用では OAuth より API key のほうが扱いやすい
- 最初の通知チャネルは Telegram が軽い

### 8. 状態確認

```bash
openclaw status
systemctl --user status openclaw-gateway.service
journalctl --user -u openclaw-gateway.service -f
```

### 9. Control UI へ接続する

Pi 側:

```bash
openclaw dashboard --no-open
```

Mac 側:

```bash
ssh -N -L 18789:127.0.0.1:18789 <user>@<hostname>
```

- その後、Mac のブラウザで `http://127.0.0.1:18789/` を開く

## 運用時の注意

- `uname -m` が `aarch64` であることを確認する
- headless Pi では `sudo loginctl enable-linger "$(whoami)"` の確認が必要になる場合がある
- 低メモリで不安定なら `free -h` で swap 利用状況を確認する
- SDカード運用は消耗が早いので、長期運用は USB SSD を優先する
- ローカル LLM は狙わず、OpenAI などの API モデル利用を前提にする

## Project Nae 用の実装メモ

Project Nae で最初に必要なのは、OpenClaw を Pi に入れること自体よりも、Pi を「常時稼働のオーケストレータ」として固定すること。

- Pi:
  OpenClaw、撮影ジョブ、画像前処理、Cloudflare Worker 呼び出し
- ESP32:
  土壌水分・照度センサー取得
- SwitchBot:
  温湿度取得、Plug MiniによるUSB水中ポンプ制御
- Cloudflare:
  D1 / R2 / Airtable 同期、外部公開API、日次集計

この整理にしておくと、OpenClaw の公式ドキュメントから外れずに Project Nae の構成へ落とし込める。

## Project Nae Watering Skill

OpenClaw には workspace skill として次を読ませる。

```text
skills/project-nae-watering/SKILL.md
```

この skill は、OpenClaw / ChatGPT が画像・温度・湿度・照度・水やり履歴を読んで
`openClawAssessment` を作り、Pi 側 `POST /api/agent/decisions/watering` に渡すための運用手順を定義する。

方針:

- 画像判断そのものは細かく縛りすぎない
- OpenClaw は `water / wait / check / alert` と理由、信頼度、推奨秒数を返す
- OpenClaw は水やりを直接実行しない
- Pi 側 API が承認、SwitchBot Plug Mini 実行、安全制限、ログ保存を担当する
- センサー欠損、センサー stale、直近水やり、連続失敗などの hard guard はPi側で必ず止める
