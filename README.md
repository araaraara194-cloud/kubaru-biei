# くばるAI 美瑛版 — Kubaru AI: crowd-distribution MCP server for Biei, Hokkaido

**Kubaru AI is an MCP server that plans sightseeing in Biei, Hokkaido (Japan) so that rental-car travelers avoid crowded parking lots.** Instead of showing a crowd map (which makes everyone rush to the same "empty" spot), it *distributes* parking slots: each lot × 30-minute slot has a cap, and peak-time capacity is reserved for travelers who must visit a spot and cannot change their time.

- MCP endpoint (Streamable HTTP): `https://<your-app>.onrender.com/mcp` — works with Claude custom connectors and Gemini Connected Apps
- Tools: `get_options`, `hold_plan`, `confirm_plan`, `cancel_plan`, `replan`, `report_visit`, `get_congestion`, `list_spots`, `get_rules`, `reset_demo`
- No API key needed. All crowd numbers come from the engine, not from the LLM.

美瑛を回るレンタカー旅行者のための「配分窓口」です。混雑を見せるのではなく、観光客の流れを配ります。旅行者はアプリを入れず、ふだん使っているAI（スマホのClaude・Gemini）に話しかけるだけで使えます。

> 駐車台数・ふだんの混み具合・滞在時間・移動時間は、すべてデモ用の仮の値です。

## 画面の分け方

| URL | だれ向け | 中身 |
|---|---|---|
| `/` | 旅行者 | トップ（QRの行き先）。自分のAI（Claude・ChatGPT・Gemini）で使う／Claudeに登録／ブラウザで使う／混雑予報 |
| `/use?w=希望` | 旅行者 | 「くばるを使う」QRの行き先。希望入りの頼み文をつけて Claude を開く（`&ai=chatgpt` で ChatGPT） |
| `/qr` | 旅行者 | 印刷用のQRポスター（自分のAIで使う／Claudeに登録の2つ） |
| `/trip` | 旅行者 | AIを使わずにブラウザで予定を組む |
| `/hokkaido/biei/` | 旅行者・AI | 日付ごとの混雑予報（JSなし） |
| `/admin` | 運営者 | 混み具合ヒートマップ、届いた予定、計測、検証結果、デモ操作 |

Render の環境変数 `KUBARU_ADMIN_TOKEN` を設定すると、`/admin` と運営者用API（`/api/state`・`/api/simulate`・デモ・リセット）は `?token=合言葉` が必要になります（例: `/admin?token=xxxx`）。旅行者用API（`/api/options` など）と MCP は合言葉なしで使えます。`/go` は以前のQR用に残してあり、`/` と同じページです。

## 何をするか

1. 旅行者がAIに希望を話す（例「明日10時から。青い池は絶対。景色とカフェ。人混みは苦手」）
2. AIが `get_options` を呼ぶと、くばるが最大3案と「いつもの回り方」の混み具合を返す
3. 旅行者が選ぶ → `hold_plan`（15分の仮押さえ）→ `confirm_plan`（確定）
4. 当日遅れたら `replan` で残りを組み直す。確定した台数は次の人の計算にすぐ反映される

## 配り方（上限 × 必要度）

| 項目 | 内容 |
|---|---|
| 枠 | 駐車場 × 30分コマ（止まっている車の台数） |
| 混み具合 | ふだんの台数（予測） + くばるで登録された台数 |
| 上限 | 駐車台数の80%（20%は予測のはずれ・案内に従わない人の分の余裕） |
| 優先枠 | 混む時間帯は上限の30%を、「絶対に行きたい場所があり、時間を動かせない」人のために取っておく |
| 開放 | 優先枠は、そのコマの90分前に誰でも使えるようにする |
| 絶対に行きたい場所 | 外さない。時間や順番をずらして入れる |

## 登録なしで使う（旅行者向け）

- **QRコードから Claude に登録**: `/install` は、Claude の「カスタムコネクタを追加」画面へ転送する（ライブ画面の右のQRコード）。`/go` の「Claude にくばるを追加する」も同じ。追加画面は、名前とURLを入れた状態で Claude の「カスタムコネクタを追加」画面を開く（`https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=…&connectorUrl=…`）。旅行者は「追加」を押すだけ。無料プランは1つまで、Team・Enterprise は管理者のみ
- **QRコードから自分のAIで**: `https://<your-app>.onrender.com/` を開き、希望を書いて「Claude で開く」「ChatGPT で開く」を押すと、くばるのURLが入った頼み文がAIに入った状態で開く（Gemini は頼み文をコピーして貼る）。ライブ画面のQRコードはこのページを指す
- **ブラウザで**: `https://<your-app>.onrender.com/trip` を開くだけ（QRコードはライブ画面に表示）
- **AIに貼るだけ**: Claude・Gemini・ChatGPT に `https://<your-app>.onrender.com/p/明日の午後、青い池に絶対行きたい。人混みは苦手` を貼って「この中から選んで」と頼む。選んだ案の「押さえる」URLを開けば確定

## 公開の混雑予報（AIに見つけてもらう）

JavaScriptなしで読める日付別の予報ページとJSONを出しています。検索やAIのクローラーが読めるよう、`sitemap.xml` と `robots.txt` も用意しています。

- `/hokkaido/biei/` … 美瑛の入口（日付へのリンク）
- `/hokkaido/biei/YYYY-MM-DD` … その日の駐車場の混雑予報、空いている時間帯、回り方の例
- `/hokkaido/biei/YYYY-MM-DD.json` … 同じ内容の機械可読データ（source・data_type・confidence・model_version つき）

アクセスしてきたAIの種類（ChatGPT・Claude・Gemini など）はライブ画面に回数で出ます。取得されたことは、旅行者が見た・訪れたことを意味しません。

## AIからつなぐ（コネクタ登録）

**Claude**（スマホ・ブラウザ共通）: 設定 → コネクタ → カスタムコネクタを追加 → URL に `https://<your-app>.onrender.com/mcp`

**Gemini**: gemini.google.com の設定 → Connected Apps → カスタムアプリを追加 → 同じURL（2026年12月時点では英語のみ対応・「アクティビティを保持」が必要）

**URLだけ**: `https://<your-app>.onrender.com/p/明日の午後、青い池に絶対行きたい`

## 検証のしかた（批判への対応）

- **滞在中の占有**: 車は到着から出発まで、滞在中の30分コマすべてに1台として数える（`slots_covering`）
- **推薦・選択・確定・実訪問を分ける**: 推薦した数は需要に入れない。需要に入れるのは仮押さえ・確定だけ。旅行者が着いたら `report_visit` で実訪問を記録
- **従わなかった人**: シミュレーションでは、提案を受け入れなかった人はいつもの回り方のまま動き、くばるはその人の行き先を知らない前提で計算する。くばるの予測には、別の日（別の旅行者集団）の観測から作った「くばるを使わない人の分」を入れる（当日の答えは使わない）
- **データの信頼度**: 各スポットの台数に `cap_trust`（official / secondary / relayed / conflict / estimated / operator）を持たせ、ライブ画面に「データ整備率」を出す。AI向けには `get_data_quality` ツール
- **駐車場なし・閉鎖・車両規制**: 駐車場がない場所（クリスマスツリーの木）は車の目的地にしない。冬季閉鎖（新栄の丘の駐車場）は表と候補から外す。季節・時間の車両規制は日付で判定する
- **二次混雑**: 「誘導先で新しく満車をこえたコマ」を指標として出す
- **検証は1回の実行で全部**: `python robustness.py` で、基本条件・予測のはずれ・利用率×受諾率・受諾率だけ・二次混雑を、同じ乱数のたね（10通り）で計算して `results.json` に出す。ライブ画面と発表の数字はすべてこのファイルから出す
- **利用率と受諾率は別の変数**: 利用率＝くばるを使う人の割合（使わない人はいつもの回り方）、受諾率＝使った人のうち提案を受け入れる割合
- **満車に当たった組**: 滞在中のどれかの30分コマが利用率100%以上だった組（到着時だけでは判定しない）
- **車両規制・駐車場の利用時間**: その時刻に規制中・駐車場の時間外なら、その時刻には予定に入れない
- **小さい駐車場**: 割合の余裕（20%）に加えて、最低6台は空けておく（`biei.json` の `min_spare_cars`）
- **駐車場ごとの余裕**: `biei.json` の各スポットに `"margin": 0.1` のように書くと、その駐車場だけ安全の余裕を変えられる

## 実データに差し替える

1. `spots_data.csv` に、調べた駐車場の有無・駐車台数・混む時間（例 `10-13`）・滞在時間・冬季閉鎖・駐車場の利用時間（例 `5-10月 7:00-19:00 / 11-4月 8:00-21:30`）・車両規制（例 `2026/11/28〜2027/3/14 9:00〜16:00 …が歩行者専用`）・車以外の行き方と、それぞれの出典を書く（空欄は仮の値のまま。台数は出典があるときだけ確認済み扱い）
2. `python import_spots.py spots_data.csv` を実行すると `biei.json` が更新される（元は `biei.backup.json` に保存）。出典は各スポットの `sources` に残るので、どれが実データかわかる
3. `python robustness.py` で結果を出し直す（15分ほど。`results.json` が更新される）

## 管理者の操作を守る

Render の Environment に `KUBARU_ADMIN_TOKEN`（好きな合言葉）を入れると、「予定をすべて消す」「仮想の旅行者を流す」は `https://<your-app>.onrender.com/?token=合言葉` で開いたときだけ使えるようになる。

## 動かす

```bash
pip install -r requirements.txt
python server.py      # http://localhost:8000/ がライブ画面、/mcp がAI用の窓口
python sim.py         # 導入前後のシミュレーションだけ動かす
```

## 公開する（Render、無料）

1. このフォルダの中身を GitHub の新しいリポジトリ（例 `kubaru-biei`）にアップロード。フォルダ分けは不要で、全部一番上でOK
2. Render で New → Blueprint → そのリポジトリを選ぶ（`render.yaml` が読まれる）
3. 出てきたURLの末尾に `/mcp` を付けて、Claude や Gemini に登録

無料プランは15分使わないと止まるので、発表の数分前にライブ画面を開いて起こしておく。

## 公式MCPレジストリに載せる（AIエージェントに見つけてもらう）

1. `server.json` の URL を、Render で出た自分のURLに書き換える
2. GitHub で「Add file → Create new file」を押し、名前に `.github/workflows/publish-mcp.yml` と打って、同梱の `publish-mcp.yml` の中身を貼り付けて保存
3. GitHub の Actions タブ → Publish to MCP Registry → Run workflow

## ファイル

| ファイル | 役割 |
|---|---|
| `biei.json` | 美瑛の10スポット・駐車台数など（すべて仮の値） |
| `engine.py` | 配分エンジン（上限×必要度、案の生成とスコア、仮押さえ・確定・取消・組み直し） |
| `nlp.py` | 自由文の読み取り（予備。ふだんはAIが構造化して渡す） |
| `sim.py` | 導入前後のシミュレーション |
| `server.py` | MCPサーバー、URL版の入口、ライブ画面用API |
| `dashboard.html` | 管理画面 `/admin`（混み具合ヒートマップ、届いた予定、シミュレーション比較） |
| `forecast.py` | 公開の混雑予報ページ・JSON・sitemap、AIアクセスの記録 |
| `go.html` | QRコードの行き先（自分のAIでくばるを使う入口） |
| `trip.html` | 旅行者向けページ（登録なしで提案・確定・当日の組み直し） |
| `server.json` / `publish-mcp.yml` | 公式MCPレジストリへの登録用 |

## ライセンス

MIT License（`LICENSE` を参照）
