# くばるAI 美瑛版 — Kubaru AI: crowd-distribution MCP server for Biei, Hokkaido

**Kubaru AI is an MCP server that plans sightseeing in Biei, Hokkaido (Japan) so that rental-car travelers avoid crowded parking lots.** Instead of showing a crowd map (which makes everyone rush to the same "empty" spot), it *distributes* parking slots: each lot × 30-minute slot has a cap, and peak-time capacity is reserved for travelers who must visit a spot and cannot change their time.

- MCP endpoint (Streamable HTTP): `https://<your-app>.onrender.com/mcp` — works with Claude custom connectors and Gemini Connected Apps
- Tools: `get_options`, `hold_plan`, `confirm_plan`, `cancel_plan`, `replan`, `get_congestion`, `list_spots`, `get_rules`, `reset_demo`
- No API key needed. All crowd numbers come from the engine, not from the LLM.

美瑛を回るレンタカー旅行者のための「配分窓口」です。混雑を見せるのではなく、観光客の流れを配ります。旅行者はアプリを入れず、ふだん使っているAI（スマホのClaude・Gemini）に話しかけるだけで使えます。

> 駐車台数・ふだんの混み具合・滞在時間・移動時間は、すべてデモ用の仮の値です。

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

- **ブラウザで**: `https://<your-app>.onrender.com/trip` を開くだけ（QRコードはライブ画面に表示）
- **AIに貼るだけ**: Claude・Gemini・ChatGPT に `https://<your-app>.onrender.com/p/明日の午後、青い池に絶対行きたい。人混みは苦手` を貼って「この中から選んで」と頼む。選んだ案の「押さえる」URLを開けば確定

## AIからつなぐ（コネクタ登録）

**Claude**（スマホ・ブラウザ共通）: 設定 → コネクタ → カスタムコネクタを追加 → URL に `https://<your-app>.onrender.com/mcp`

**Gemini**: gemini.google.com の設定 → Connected Apps → カスタムアプリを追加 → 同じURL（2026年12月時点では英語のみ対応・「アクティビティを保持」が必要）

**URLだけ**: `https://<your-app>.onrender.com/p/明日の午後、青い池に絶対行きたい`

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
| `dashboard.html` | ライブ画面（混み具合ヒートマップ、届いた予定、シミュレーション比較） |
| `trip.html` | 旅行者向けページ（登録なしで提案・確定・当日の組み直し） |
| `server.json` / `publish-mcp.yml` | 公式MCPレジストリへの登録用 |

## ライセンス

MIT License（`LICENSE` を参照）
