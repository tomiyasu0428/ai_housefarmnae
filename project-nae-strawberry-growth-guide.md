# Project Nae イチゴ成長ガイド

- Last reviewed: `2026-04-21`
- 対象: `strawberry-001`
- 現状: 購入苗を `2026-04-19 JST` に試験導入。窓際の鉢植え、ATOM Cam横画像と土壌水分センサーで観察中。

## 参照ソース

- University of Minnesota Extension: How strawberry plants grow
  - https://extension.umn.edu/strawberry-farming/how-strawberry-plants-grow
- Iowa State University Extension: How to Grow Strawberries in Containers
  - https://yardandgarden.extension.iastate.edu/how-to/how-grow-strawberries-containers
- Oregon State University Extension: Growing strawberries in your home garden
  - https://extension.oregonstate.edu/catalog/ec-1307-growing-strawberries-your-home-garden
- UC Davis Plant Breeding Center: How to Care for Your Strawberry Plant
  - https://plantbreeding.ucdavis.edu/sites/g/files/dgvnsk776/files/inline-files/How%20to%20Care%20for%20Your%20Strawberry%20Plant_2019_0.pdf
- Purdue Extension / CEA: Greenhouse Strawberry Production
  - https://www.purdue.edu/hla/sites/cea/wp-content/uploads/sites/15/2024/05/Greenhouse-Strawberry-Production.pdf

## 基本構造

イチゴはクラウンから葉、根、花、果実、ランナーが出る。根は浅く、鉢では乾湿の変化を受けやすい。葉は3小葉で展開し、ランナーは親株から伸びて子株を作る。

## 今後の成長フェーズ

### 1. 導入・活着

- 目安: 導入後1〜3週間程度を重点観察。
- 見るもの:
  - 葉が日中に強くしおれ続けていないか。
  - 新しい葉が中心部から出るか。
  - クラウンが土に埋まりすぎていないか。
  - 土表面が常にびしょ濡れ、または完全乾燥に振れていないか。
- Project Naeでの扱い:
  - 現在はこのフェーズ。
  - 葉色、しおれ、土壌水分センサー値、鉢の表土の見え方を毎回分けて記録する。

### 2. 葉・クラウンの充実

- 見るもの:
  - 新葉の枚数とサイズ。
  - 古い葉の黄化、褐変、斑点。
  - 株中心部の混み具合。
- 判断:
  - まず根と葉を作る時期。株が小さいうちの花は実を優先させるか、株作りを優先するか判断が必要。
  - 花を残す場合は果実まで観察できるが、株が弱ければ小さい実になりやすい。

### 3. 花芽・開花

- 見るもの:
  - 花茎が立つか。
  - 白い花、またはつぼみが出るか。
  - 花数が多すぎないか。
- 判断:
  - 花が出たら、受粉状態が果形に影響する。
  - 室内・窓際では虫による受粉が弱い可能性があるため、開花時は軽く揺らす、または筆で補助受粉する候補を検討する。
  - 株の葉が少ない場合は、初期の花を摘んで株作りを優先する選択肢がある。

### 4. 果実肥大・着色

- 見るもの:
  - 小さい緑果ができるか。
  - 果形がいびつでないか。
  - 赤く色づくか。
  - 果実が土や濡れた葉に触れていないか。
- 判断:
  - 乾燥や高温で果実が小さくなりやすい。
  - 着色には光が必要。窓際の光量と直射時間を継続して見る。
  - 果実が濡れた状態が続くと病気リスクが上がるため、葉や果実を濡らさず株元に水を入れる。

### 5. ランナー

- 見るもの:
  - 細長い茎が鉢外へ伸びるか。
  - 先端に子株がつくか。
- 判断:
  - 鉢植えで果実を優先するなら、ランナーは基本的に除去候補。
  - 増殖を試したい場合だけ、別ポットに根付かせる。
  - ランナーを放置すると親株のエネルギーを使う。

## 日常観察チェックリスト

- 葉: 色、張り、しおれ、斑点、黄化、古葉。
- 中心部: 新葉が出ているか、クラウンが埋まっていないか。
- 土: 表土の色、乾き、センサー値との整合。
- 水: 直近の水やり、センサー急変、鉢底排水の有無。
- 花: つぼみ、花、花がら、受粉補助の必要性。
- 果実: 緑果、肥大、着色、変形、腐敗。
- ランナー: 出現、除去、子株化の判断。
- 環境: 直射日光時間、窓際の高温、風通し。

## Project Naeでの運用方針

- 画像観察では「葉の見た目」と「土の見た目」を分けて記録する。
- 水分判断は、画像単独では断定せず、土壌水分センサー値・直近水やり・表土の見え方を合わせる。
- 花が出たら、`flowering_observation` として花数、花の状態、補助受粉の要否を記録する。
- 果実が見えたら、`fruiting_observation` として個数、色、変形、接地状態を記録する。
- ランナーが出たら、`runner_observation` として「除去候補」か「子株化候補」かを記録する。
- 黄色い葉、黒い斑点、白い粉、果実のカビ、クラウン周辺の過湿が見えたら異常ログとして扱う。

## 現在の照合メモ

`2026-04-21 12:38 JST` の横画像では、鉢中央に複数の緑葉が展開し、明確なしおれは見えない。花・果実・ランナーは確認できない。現時点では「導入・活着」から「葉・クラウンの充実」へ進むかを観察する段階。
