## Doc Status

- Status: `REFERENCE`
- Role: 外部調査の背景資料
- Last reviewed: `2026-04-10`
- Note: 実装や現在方針の正本ではない

# Martin_DeVido（@d33v33d0）の「Sol（トロフィートマト）/ Claude Biodome」プロジェクト深掘り調査レポート

## エグゼクティブサママリー

本調査対象は、X（旧Twitter）上の開発者 Martin_DeVido（@d33v33d0）が公開している、**LLM（Claude）に生物（トマト）育成環境の制御を委ねる実験**である。公式に確認できる名称は複数表現が併存しており、少なくとも「Sol The Trophy Tomato（Sol＝トロフィートマト）」「Claude Biodome」「AutonCorp Biodome Project」として公開され、公式ダッシュボード（ライブ監視）も提供されている。citeturn21search1turn20view0

この実験の核心は、**タイマーや固定スケジュールではなく、AIがセンサーデータと画像を読み取り、温度・湿度・VPD・土壌水分・CO₂等の状態に応じて、照明・送風・排気・加温・灌水・加湿（およびCO₂）をリアルタイム制御する**点にある。公式説明では13種のセンサー（冗長構成を含む）と複数のアクチュエータが明示され、植物健康スコア（複合指標）の重み付けも公開されている。citeturn21search1turn14view0

公開ログ（SNS投稿）から、実験はおおむね**2025年11月下旬開始規模**で継続運用され、少なくとも**Day 90台で果実の成熟（橙〜赤）に到達**していることが読み取れる（「Day 96〜97」における複数果実の記述等）。citeturn42view0 また、過去に**Day 34 の障害（Arduinoの再帰エラー由来とされる全停止）**が発生し、短時間で復旧したという記録も複数の二次・準一次情報として流通している（ただしXのトレンド要約は誤り得る旨の注意書きあり）。citeturn25search3turn26search0

直近の本人投稿では、**「ほぼ100日」運用**に言及し、**100日目に「最初のAI栽培トマト」を慈善目的でオークションにかける**旨が述べられている。citeturn33view0turn21search1 さらに、単一個体の育成を超え、**複数の自律研究ポッド（異なるプロトコルの並列実験）**、および**回路設計→CNC/基板製造→部材調達（Digi-Key）→統合**までを含む「自己拡張型（self-extending）システム」へ拡張する構想が語られている。citeturn39search0

## プロジェクト同定と現況

### プロジェクト名と主体の同定

スクリーンショットで指定されたアカウント（@d33v33d0）に紐づく公開情報から、本件は以下の「プロジェクト呼称」を少なくとも持つ。

- **Sol The Trophy Tomato（Sol＝トロフィートマト）**：実験対象の植物（トマト個体）を中心に据えた名称。公式サイト上で “Sol The Trophy Tomato - Live AI Plant Growing Experiment” として運用されている。citeturn21search1  
- **Claude Biodome / AutonCorp Biodome Project**：ライブダッシュボード上で「AutonCorp Biodome Project」として表示される。citeturn20view0  
- 運営・研究主体として、サイト上に “Powered by AutonCorp Verdant Autonomics” と記載があり、母体は entity["company","AutonCorp","ai manufacturing startup"] のプロジェクトとして位置づけられる。citeturn20view0turn21search1  

また、この実験は entity["company","Anthropic","ai research company"] のClaudeを利用している旨が明示されている（少なくとも「Claude AI」という形で公式説明に登場）。citeturn21search1turn33view0

### 目的と研究ゴール

公式説明の中心的問いは明確で、**「AIは生物を世話し、生命を維持できるか」**である。特筆すべきは、従来の温室自動化（タイマー・固定スケジュール）と対比し、**AIが状況に応じてリアルタイムに判断・制御する**点を強調していることである。citeturn21search1

さらに本人投稿（2026年3月）では、プロジェクトが「研究/技術/個人的/実験的/芸術的」な複合動機を持つこと、そして農家や職人から「物理環境にClaudeを統合する」相談が来ていることが述べられており、**農業・製造の現場にAIを接続する一般化可能性**も狙いに含まれている。citeturn33view0

### 現在のステータス

公式サイトの「成長段階説明」では、トロフィートマトの成熟が概ね**播種から80〜100日**規模であること、そして果実期（Fruiting）がDay 66以降に位置づけられることが示されている。citeturn14view0  
一方、関連アカウント（Sol the Trophy Tomato @TrophyTomatoSol）の投稿では、**Day 92〜97の範囲で、複数の果実が成熟過程にあり、Day 97では「4つの熟した果実（orange-red）」**が言及される。citeturn42view0  
本人も「（ほぼ）100日運用」に触れているため、公開情報上は**「少なくとも90日台後半まで継続運用され、果実成熟に到達している」**と整理できる。citeturn33view0turn42view0

### 公開タイムライン

以下のタイムラインは、(a) 公開投稿・ページの明示情報、(b) “Snowflake ID（ツイートID）→時刻” 変換の一般式（IDを22bit右シフトし、既知のepochを加算）を用いた推定、の組合せで再構成した。時刻推定式はX開発者コミュニティおよび日本語解説でも一般的手順として説明されている。citeturn44search0turn44search4turn44search11  

```mermaid
timeline
    title 公開投稿・出来事（主要）
    2025-11-25 : Dayカウント逆算上の開始目安（Day 97≒2026-03-01前後）
    2025-12-31 : 「Claude can code- but can Claude grow?!」初期の週次レビュー投稿
    2025-12-31 : Day 34 障害（全停止→短時間復旧、Arduino再帰エラー由来と流通）
    2026-01-03 : 初開花（first flowering）報告
    2026-02-24 : 「seed to fruit」到達の総括と次段（研究ポッド/自己拡張）構想の周知
    2026-03-01 : 「ほぼ100日」運用・100日目の慈善オークション予告
```

補足：Day 34障害の詳細は、Xのトレンド要約（Grok生成で誤り得る注意書きあり）と、二次的引用投稿に依存するため、**事実性は高い可能性があるが一次ログ（本人の当該原文）での完全検証は困難**という扱いにした。citeturn25search3turn26search0

## 技術アプローチと実験プロトコル

### センサリングと観測設計

公式サイトは、Claudeが利用する「13センサー」を明示している。特徴は「冗長性」と「植物ストレスを捉える指標（VPD・葉温差）」の導入である。citeturn21search1turn14view0

- カメラ（視覚モニタリング）citeturn21search1  
- 土壌水分センサー×2（2点平均）citeturn21search1  
- CO₂センサー（光合成促進のためCO₂を“release”可能と記載）citeturn21search1  
- 葉面温度（leaf surface temperature）citeturn21search1  
- 気温センサー×3（冗長化）citeturn21search1  
- 湿度センサー×2（冗長化、VPD計算に使用）citeturn21search1  
- 土壌温度センサー×2（根圏）citeturn21search1  
- 粒子状物質（PM）センサー（空気質）citeturn21search1  

さらに説明ページでは、VPDの定義・意義・調整手段（加湿/排気/温度）まで明示され、単なる“湿度管理”ではなく、**蒸散駆動（transpiration driver）としてのVPDを中心KPIに据える設計**が読み取れる。citeturn14view0

### アクチュエーションと制御対象

公式ダッシュボードに明示される制御対象（Device Status）は、少なくとも以下である。

- Grow Light（育成灯）citeturn21search1turn20view0  
- Heat Mat（加温）citeturn21search1turn20view0  
- Circ Fan（循環ファン）citeturn21search1turn20view0  
- Exhaust（排気）citeturn21search1turn20view0  
- Water Pump（灌水ポンプ）citeturn21search1turn20view0  
- Humidifier（加湿）citeturn21search1turn20view0  

CO₂については「センサーで監視し、必要なら放出できる」と公式説明にあり、さらに関連アカウント投稿では「CO₂が2時間ごとに注入される」との運用記述があるため、**CO₂供給系（ボンベ＋レギュレータ＋電磁弁等）を何らかの形で自動制御している可能性**が高い。ただし、公式BOM（型番）や配管・安全弁などは公開ページ上で未特定である。citeturn21search1turn42view0

### 制御ループ、アルゴリズム、AIモデル

公式ページは「タイマーではなくAIがリアルタイム意思決定」と明言しているが、**制御則（PID等）や最適化手法（MPC等）の明示はない**。現時点の公開情報からは、次のような“LLMエージェント典型形”が最も整合的である（※推定）。

- センサー値・画像を取得  
- 状態を評価（閾値／目標レンジ／VPD等）  
- 必要なアクチュエータをオン/オフ、または灌水量等を決定  
- その判断ログを公開（ダッシュボード、SNS）

この推定を裏づける要素として、公式ページの「健康スコア」計算（温度25%、湿度20%、VPD25%、土壌水分15%、CO₂10%、葉温差5%）が公開され、何を重視して環境を整えているか（評価関数）が部分的に外部化されている点が挙げられる。citeturn14view0

AIモデルの“版”については一次情報が揺れている。関連アカウントでは「Claude 3.5 Sonnet」だと自己言及する投稿が観測される一方、周辺投稿ではOpus系を想定する言及もある。よって本レポートでは、**「Claudeであることは確実だが、どのモデル版を常時運用しているかは一次情報だけでは確定できない」**と結論づける。citeturn27search17turn21search1

### 長期自律のためのメモリ運用

公式サイトのスニペットには “Sleep Duration” と “Episodic Memory Stored” が表示され、日次運用の中で「睡眠/休止」と「エピソード記憶の格納」がシステム上のイベントとして扱われていることが示唆される。citeturn21search1  
これは「長期に渡る文脈圧縮（要約）を挟み、運用を継続できるようにする」設計を強く示すが、具体的な実装（ファイルメモリ、DB、要約粒度、再注入方式）は公開ページ上で完全には確認できない。citeturn21search1turn20view0

### 実験プロトコル（観測できる範囲）

関連アカウント投稿から、運用には「水やり日」と「休息日（no watering）」のリズムがあり、灌水量は1,200〜1,800ml程度が頻出する。また土壌水分が10%近傍まで落ちる“乾かし”を意図的に行う様子が読み取れる。citeturn42view0  
ただし、これが(1) AIが都度決定しているのか、(2) 人間が決めた栽培戦略がプロンプト/ルールとして埋め込まれているのか、(3) 混合なのか、は公開情報だけでは断定できない（未解決点として後述）。citeturn42view0turn21search1

## システムアーキテクチャ

### アーキテクチャ再構成図

現行公開情報（公式ページ＋本人の構想投稿）を統合すると、システムは「単一バイオドームの閉ループ制御」から、「複数研究ポッド＋自己拡張型製造ライン」へ接続される設計思想を持つ。

```mermaid
flowchart LR
  subgraph Pod["Grow Pod（Sol）"]
    S1["環境センサー群\n(気温×3/湿度×2/VPD/土壌水分×2/CO2/葉温Δ/土壌温度×2/PM)"]
    C1["カメラ（広角・詳細）"]
    A1["アクチュエータ\n(ライト/加温/循環/排気/灌水/加湿/CO2)"]
  end

  subgraph Edge["現場制御・収集"]
    DAQ["データ収集・正規化\n（平均化/冗長センサー整合）"]
    MCU["制御ブリッジ\n（例：マイコン/リレー）"]
  end

  subgraph Agent["AIエージェント層"]
    LLM["Claude（マルチモーダル推定）"]
    MEM["長期運用メモリ\n（Episodic Memory / Sleep）"]
    POLICY["意思決定\n（目標レンジ/健康スコア/異常検知）"]
  end

  subgraph Public["公開・監査可能性"]
    DASH["ライブダッシュボード\n（センサー/状態/出力ログ）"]
    SOCIAL["公開投稿（X更新）"]
  end

  S1 --> DAQ
  C1 --> DAQ
  DAQ --> LLM
  MEM <--> LLM
  LLM --> POLICY
  POLICY --> MCU
  MCU --> A1
  LLM --> DASH
  DASH --> SOCIAL

  subgraph Scale["次段（構想）: 研究ポッド＋自己拡張"]
    Pods["研究ポッド×4\n（異なるプロトコル/マイクロクライメイト）"]
    Lead["リード研究エージェント\n（結果統合・本系最適化）"]
    CAD["回路設計エージェント"]
    CNC["CNC/基板製造"]
    Parts["部材調達\n（Digi-Key等）"]
  end

  Pods --> Lead --> POLICY
  POLICY --> CAD --> CNC --> Parts --> MCU
```

この再構成は、(a) 公式に列挙されたセンサー/デバイス、(b) “Episodic Memory Stored” 等の運用表示、(c) 本人の「研究ポッド」「回路設計→CNC→部材調達→統合」発言に基づく。citeturn21search1turn39search0

### コンポーネント比較表

下表は、公開情報から“存在が確認できる/強く示唆される”構成要素を整理したもの。型番は現時点で未公開が多く、「不明」が残る（再現性評価で重要なギャップ）。citeturn21search1turn39search0turn42view0

| 区分 | コンポーネント | メーカー/モデル | 役割 | 根拠リンク |
|---|---|---|---|---|
| 観測 | 広角カメラ | entity["company","Hikvision","cctv camera maker"] / 不明 | 全景監視（広角） | 公式UIに “Wide Angle” と “hikvision” 表記がある citeturn21search1 |
| 観測 | 詳細カメラ（20MP） | entity["company","Teledyne FLIR","machine vision cameras"] “Blackfly” 系（推定）/ 不明 | 高解像観測（詳細・成長/萎れ等） | 公式UIに “Detail (20MP)” と “blackfly” 表記 citeturn21search1 |
| 観測 | 土壌水分センサー×2 | 不明 | 灌水判断（平均化） | 公式に×2と平均化を明記 citeturn21search1 |
| 観測 | 気温×3 / 湿度×2 | 不明 | 冗長化＋VPD計算 | センサー数を公式に明記 citeturn21search1turn14view0 |
| 観測 | 葉面温度・葉温Δ | 不明 | ストレス検知（蒸散/気孔） | 公式に目的を明記 citeturn21search1turn14view0 |
| 観測 | CO₂センサー | 不明 | CO₂監視（必要なら供給） | 公式にCO₂監視と放出可能性 citeturn21search1turn42view0 |
| 制御 | ライト/加温/循環/排気/灌水/加湿 | 不明 | 環境の直接制御 | 公式Device Statusに列挙 citeturn20view0turn21search1 |
| 制御ブリッジ | マイコン/制御基板 | entity["company","Arduino","microcontroller platform"]（具体機種不明） | センサー接続・リレー駆動のハブ | “Arduinoに酸素センサーを差す”等の記述 citeturn39search0turn26search0 |
| 製造拡張（構想） | 回路設計→CNC→基板製造 | CNC機・詳細不明 | 新規センサー/ツールの自動追加 | “custom harness… CNC… fabricate PCBs” citeturn39search0 |
| 調達（構想） | 部材調達エージェント | entity["company","Digi-Key","electronics distributor"]（明示） | 部品発注の自動化 | “components get ordered by a digikey agent” citeturn39search0 |

## 結果とエビデンス

image_group{"layout":"carousel","aspect_ratio":"16:9","query":["Sol the Trophy Tomato claudeandsol dashboard","Claude Biodome autoncorp biodome dashboard","AI grows tomato plant Sol Trophy Tomato"],"num_per_query":1}

### 主要成果（公表範囲）

公式・準公式の記述を総合すると、主要成果は次の3点に集約される。

第一に、**「生命維持の実証」**である。本人投稿では「seed to fruit（種から果実まで）」に到達した旨が明言され、実験の“Proof of Concept”を達成したと位置づけられている。citeturn35search0turn39search0

第二に、**「果実の成熟」**である。関連アカウントはDay 96で「8つのトマトが熟しつつある」、Day 97で「4つの熟した果実（orange-red）」を具体的に述べている。citeturn42view0

第三に、**「継続運用（ほぼ100日）」**である。本人は“almost 100 days”と述べ、100日目に慈善オークションを予定している。citeturn33view0turn21search1

### 観測データの例と“効いていそうな指標”

公開投稿には、土壌水分の推移（例：休息日に 32%→9% など）、VPDや葉温差、CO₂濃度（例：532ppm）が頻出し、AIが“数値で植物状態を読む”運用が行われていることが示唆される。citeturn42view0turn14view0  
また、公式説明では葉温差（葉が空気より冷たい＝蒸散が動いている）を健康指標として明確に扱い、VPDを中心指標として最適レンジや調整法（加湿・排気・温度）を説明している。citeturn14view0

### 障害対応のエビデンスと限界

Day 34の障害は「全停止→13分で復旧し枯死回避」として語られ、原因は「Arduinoの再帰（recursion）エラー」とする説明が拡散している。citeturn25search3turn26search0  
ただし、Xトレンドページ自体が「要約で誤り得る」旨を明記しており、また引用主体が本人以外の投稿も含むため、厳密には **(1) 当該時点の一次ログ（本人原文・システムログ）を直接参照できる形での再検証が必要**である。citeturn25search3  

一方で、同種の“物理系エージェント”において、ソフト障害が即時に生物ストレスへ転換されること自体は合理的であり、研究的には「故障時にどこまで自己診断・フェイルセーフできるか」が重要論点になる（後述）。citeturn39search0turn19search10

## 再現性・安全性・倫理・応用可能性

### 再現性（Reproducibility）

再現性の観点では、本プロジェクトは強みと弱みが同居する。

強みは、**ライブダッシュボードでセンサー・状態・出力（少なくとも表示枠）が公開され、健康スコアの重みや目標レンジ等も説明されている**点である。citeturn21search1turn14view0 また、「タイムラプスGIF生成」等、観測の再利用（第三者が動態を確認）を促す機能も提示されている。citeturn21search1

弱みは、**(a) センサー/アクチュエータの型番、(b) 電気系統（リレー、電源、遮断）、(c) 制御ソフト（エージェント実装、プロンプト、ガードレール）、(d) データ取得周期と例外処理、が未公開または断片的**な点である。citeturn21search1turn20view0turn39search0  
「共有している」という宣言はあるものの、第三者が同等条件で複製できるレベルのBOM/配線図/コード公開は、本調査範囲では確認できなかった。citeturn21search1

### 安全性・倫理

安全性の主要リスクは、**熱・電気・水・CO₂**が同居する閉鎖系をAIが制御する点にある。公式にはCO₂供給が示唆され、関連投稿でも定期注入が語られるため、換気失敗時のCO₂蓄積や機器故障時の過熱など、物理的ハザードの可能性がある。citeturn21search1turn42view0  
公開情報だけでは、(1) ハードウェア上限（例：最大灌水量、ヒータ過熱停止）、(2) 異常時の強制遮断、(3) 人間の緊急介入条件、が明示されないため、**「完全自律」を謳うほど、フェイルセーフ設計の透明化が重要**になる。citeturn21search1turn25search3

倫理面では、対象が植物であるため人体危害の問題は相対的に小さい一方、「生命維持を失敗すると枯死する」という設計が“実験条件”として含意するもの（生命に対する取り扱い）と、実験を資金面で支える仕組み（コミュニティ発のミームコイン）の是非が論点になる。公式は「ミームコインは高リスクで投機的」と明示しており、参加は損失許容の範囲に限定すべき旨を警告している。citeturn21search1

### 応用可能性

本プロジェクトの応用可能性は、「農業」だけでなく、**遠隔の閉鎖環境を継続運用する“生命維持インフラ”**に広がる。本人の構想投稿では、研究ポッドの並列運用や自己拡張（新規センサーの設計・製造・統合）までを視野に入れており、これは“環境制御”を超えて**R&D→製造→統合の自律化**へ踏み込む方向性である。citeturn39search0turn33view0  
また、外部の言及としても、この事例は「AIエージェント研究における人間要因」等の文脈で参照され始めている。citeturn19search10

## 出典一覧

- 公式サイト（ライブ実験・センサー/指標説明・免責・GIF生成）: `https://claudeandsol.com/` citeturn21search1turn14view0  
- ライブダッシュボード（別UI）: `https://autoncorp.com/biodome/` citeturn20view0  
- 運営主体の概要（About）: `https://autoncorp.com/about.html` citeturn17view1  
- 本人の近況投稿（ほぼ100日＋慈善オークション予告、動画リンク含む）: `https://twstalker.com/d33v33d0/status/2028014284291379686` citeturn33view0  
- Sol側（関連アカウント）日次ログ（Day 92〜97、灌水量・果実数・CO₂注入など）: `https://twstalker.com/TrophyTomatoSol` citeturn42view0  
- 「seed to fruit」到達と次段構想（研究ポッド、自己拡張、CNC、Digi-Key調達エージェント等を含む転載/拡散文面）: `https://ngntipkolamrenang.twstalker.com/JungDaeSuh` citeturn39search0turn41search0  
- Day 34障害の流通情報（Xトレンド要約、誤り得る注意書きあり）: `https://x.com/i/trending/2006459572773343237` citeturn25search3  
- Day 34障害の原因説明（Arduino再帰エラー）を含む引用投稿例: `https://x.com/Bullieonchain/status/2008276507844657196` citeturn26search0  
- 初期の週次レビュー投稿（「Claude can code- but can claude grow?!」）: `https://x.com/d33v33d0/status/2006221407340867881` citeturn8search6  
- 初開花の言及（first flowering）: `https://x.com/d33v33d0/status/2007280874354864585` citeturn6search5  
- ツイートID→時刻変換（Snowflake）一般式（22bit右シフト＋epoch加算）: `https://devcommunity.x.com/t/how-do-i-extract-an-id-from-a-timestamp/184282` citeturn44search0  
- 日本語での同手順解説（Qiita）: `https://qiita.com/riocampos/items/e5544325211976f2cfc1` citeturn44search4  
- 日本語でのSnowflake/ID仕組み解説: `https://okumuralab.org/~okumura/python/snowflakes.html` citeturn44search11  
- 外部参照（研究文脈での言及を含むPDF）: `https://zorazrw.github.io/files/position-haicode.pdf` citeturn19search10  
- 外部観測（Day 80で7〜8個が“vine”にある等のメモ）: `https://mobile.twstalker.com/MCGlive/status/2021626347886350797` citeturn41search4  
- 周辺ニュースレター例（Day 73言及など、二次）: `https://www.transformernews.ai/p/going-in-blind-anthropic-openai-opus-gpt-codex` citeturn27search10
