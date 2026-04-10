## Doc Status

- Status: `CURRENT`
- Role: ドキュメント索引の正本
- Last reviewed: `2026-04-10`
- Read first: all project docs

# Project Nae Docs Index

このリポジトリは、企画メモ・設計・実装メモが並行して増えていく前提で運用する。
そのため、まず「どれが現行か」を固定する。

最終更新: 2026-04-10

## 読み始める順番

1. 企画の現在地
   [project-nae-summary-ai-home-garden.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-summary-ai-home-garden.md)
2. Pi / Cloudflare の責務分担
   [project-nae-pi-cloudflare-role-split.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-pi-cloudflare-role-split.md)
3. AI / OpenClaw 側の入口設計
   [project-nae-ai-agent-interface.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-ai-agent-interface.md)
4. 実装単位の README
   [pi/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/pi/README.md)
   [cloudflare/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/cloudflare/README.md)
   [db/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/db/README.md)

## ステータス定義

- `CURRENT`
  いまの実装方針と運用前提の正本。
- `REFERENCE`
  現在も参照価値はあるが、単独では正本ではない。
- `LEGACY`
  過去案。履歴としては残すが、判断の起点にはしない。

## 現在の正本

- `CURRENT`
  [project-nae-summary-ai-home-garden.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-summary-ai-home-garden.md)
  企画概要の正本
- `CURRENT`
  [project-nae-update-log.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-update-log.md)
  更新履歴の正本
- `CURRENT`
  [project-nae-pi-cloudflare-role-split.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-pi-cloudflare-role-split.md)
  Pi-first 構成の正本
- `CURRENT`
  [project-nae-ai-agent-interface.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-ai-agent-interface.md)
  Nae / OpenClaw の実装インターフェース正本
- `CURRENT`
  [pi/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/pi/README.md)
  Pi 側サービス実装の正本
- `CURRENT`
  [cloudflare/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/cloudflare/README.md)
  Cloudflare 側実装の正本
- `CURRENT`
  [db/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/db/README.md)
  DB 構成と migration の正本

## 補助資料

- `REFERENCE`
  [project-nae-cloudflare-schema.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-cloudflare-schema.md)
  Cloudflare / データ構造の詳細設計
- `REFERENCE`
  [project-nae-airtable-schema.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-airtable-schema.md)
  Airtable 設計
- `REFERENCE`
  [openclaw-raspberry-pi-setup.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/openclaw-raspberry-pi-setup.md)
  OpenClaw 導入メモ
- `REFERENCE`
  [deep-research-report.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/deep-research-report.md)
  参考調査

## 過去案

- `LEGACY`
  [project-nae-summary.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-summary.md)
  初期の企画書。現行の企画主語は [project-nae-summary-ai-home-garden.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-summary-ai-home-garden.md) を優先する

## 更新ルール

- 実装や運用を変えたら、同じターンで [project-nae-update-log.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-update-log.md) に日付つきで追記する。
- 企画の主語が変わったら、まず [project-nae-summary-ai-home-garden.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-summary-ai-home-garden.md) を更新する。
- 実装の責務が変わったら、次に [project-nae-pi-cloudflare-role-split.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-pi-cloudflare-role-split.md) を更新する。
- API / queue / DB 契約が変わったら、次に [project-nae-ai-agent-interface.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/project-nae-ai-agent-interface.md) と [db/README.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/db/README.md) を更新する。
- 実装を変えたら、対応する `README.md` を同じターンで更新する。
- 正本を置き換えた古い文書は削除せず `LEGACY` と明記して残す。

## 運用メモ

- `cloudflare/node_modules` 以下の README は依存ライブラリの文書であり、Project Nae の設計資料には含めない。
- 新しい企画メモを増やすときは、まずこの index に `CURRENT / REFERENCE / LEGACY` のどれかで追加する。
- OpenClaw には workspace skill として [skills/project-nae-watering/SKILL.md](/Users/tomiyasuhiroki/Desktop/開発/AI栽培/skills/project-nae-watering/SKILL.md) を読ませる。
  画像判断はOpenClaw / ChatGPTに柔軟に任せ、出力JSONと実行安全制限はProject Nae API側で固定する。
- 状態ラベルの抜け漏れ確認は次でできる。

```bash
python scripts/list_project_docs.py
```
