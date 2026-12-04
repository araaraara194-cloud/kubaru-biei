"""AI向けの公開予報ページ（技術設計書 7章）

- /hokkaido/                     地域の入口
- /hokkaido/biei/                美瑛の入口（日付へのリンク）
- /hokkaido/biei/YYYY-MM-DD      その日の混雑予報（HTML。JavaScriptなしで本文が読める）
- /hokkaido/biei/YYYY-MM-DD.json 同じ内容の機械可読データ
- /sitemap.xml

旅行者の個人情報は載せない。載せるのは地域・日付ごとの公開予報だけ。
"""
from __future__ import annotations

import html
from collections import Counter
from datetime import date, timedelta

from engine import Window, Wish, crowd_word, fmt, hm, now_jst

MODEL_VERSION = "v1"
SOURCE = {"source": "mock", "data_type": "predicted", "confidence": "low",
          "note": "駐車台数・ふだんの混み具合はデモ用の仮の値。公式データではありません。"}


def level(u: float) -> tuple[str, str]:
    """技術設計書 4-5 の区分"""
    if u < 0.5:
        return "low", "空いている"
    if u < 0.75:
        return "moderate", "やや混雑"
    if u < 0.9:
        return "busy", "混雑"
    if u <= 1.0:
        return "very_busy", "非常に混雑"
    return "over_capacity", "収容能力超過"


def forecast_json(win: Window, day: str) -> dict:
    c = win.congestion(day)
    rows = []
    for r in c["rows"]:
        for x in r["cells"]:
            lv, _ = level(x["util"])
            rows.append({"parking_id": r["spot"], "name": r["name"], "time": x["slot"], "capacity_verified": r.get("cap_verified", False),
                         "predicted_occupancy": x["cars"], "capacity": r["cap"], "utilization": x["util"],
                         "level": lv, "confidence": SOURCE["confidence"]})
    return {"area_id": "hokkaido/biei", "date": day, "updated_at": now_jst().isoformat(timespec="seconds"),
            "forecast_type": "predicted", "parking_forecasts": rows,
            "quiet_times": quiet_times(c), "example_plan": example_plan(win, day), "no_parking_spots": c.get("no_parking", []),
            **SOURCE, "model_version": MODEL_VERSION}


def quiet_times(c: dict) -> dict:
    out = {}
    for r in c["rows"]:
        q = [x["slot"] for x in r["cells"] if x["util"] < 0.5]
        out[r["name"]] = q
    return out


def example_plan(win: Window, day: str) -> dict | None:
    """よくある希望（青い池は必須・景色とカフェ・人混みは苦手）での回り方の例"""
    wish = Wish(day=day, start=hm("09:00"), end=hm("17:00"), must=["aoiike"], interests=["景色", "カフェ"],
                crowd="low", time_flex="mid", request="例")
    plans = win.make_plans(wish, now_min=None, k=1)
    if not plans:
        return None
    p = win.describe(plans[0], wish)
    return {"wish": "青い池は必ず行きたい・景色とカフェ・人混みは苦手・9時に美瑛駅を出発",
            "stops": [{"time": s["arrive"], "name": s["name"], "crowd": s["crowd"]} for s in p["stops"]]}


def _days(n: int = 7) -> list[str]:
    t = now_jst().date()
    return [(t + timedelta(days=k)).isoformat() for k in range(n)]


PAGE = """<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><meta name="description" content="{desc}">
<link rel="alternate" type="application/json" href="{json}">
<style>body{{font-family:"Hiragino Sans","Noto Sans JP",system-ui,sans-serif;max-width:920px;margin:0 auto;padding:16px;color:#1f2328;line-height:1.7}}
table{{border-collapse:collapse;font-size:13px;width:100%}}th,td{{border:1px solid #e3e1da;padding:3px 5px;text-align:center}}
th:first-child,td:first-child{{text-align:left;white-space:nowrap}}.note{{color:#5f6672;font-size:13px}}
.low{{background:#e8f3ec}}.moderate{{background:#f6efc9}}.busy{{background:#f6d9a8}}.very_busy{{background:#f2b8a8}}.over_capacity{{background:#d9776a}}
nav a{{margin-right:12px}}</style></head><body>{body}</body></html>"""


def area_index(base: str) -> str:
    body = f"""<h1>北海道の観光混雑予報（くばるAI）</h1>
<ul><li><a href="{base}/hokkaido/biei/">美瑛町（駐車場の混雑予報）</a></li></ul>
<p class="note">{SOURCE['note']}</p>"""
    return PAGE.format(title="北海道の観光混雑予報 | くばるAI", desc="北海道の観光地の駐車場混雑予報", json=f"{base}/hokkaido/biei/{_days()[0]}.json", body=body)


def biei_index(base: str) -> str:
    links = "".join(f'<li><a href="{base}/hokkaido/biei/{d}">{d}</a>（<a href="{base}/hokkaido/biei/{d}.json">JSON</a>）</li>' for d in _days())
    body = f"""<nav><a href="{base}/hokkaido/">北海道</a></nav>
<h1>美瑛町 観光地の駐車場混雑予報</h1>
<p>青い池・ケンとメリーの木・白ひげの滝など美瑛の主要10か所について、駐車場が混む時間を30分ごとに予測しています。レンタカーで回る人向けです。</p>
<h2>日付を選ぶ</h2><ul>{links}</ul>
<h2>混む時間を避けた回り方を作る</h2>
<ul><li>ブラウザで: <a href="{base}/trip">{base}/trip</a></li>
<li>AIで: {base}/p/（希望の文章） をAIに渡す。例 {base}/p/明日、青い池に絶対行きたい。人混みは苦手</li>
<li>AIエージェント（MCP）: {base}/mcp</li></ul>
<p class="note">{SOURCE['note']}</p>"""
    return PAGE.format(title="美瑛 駐車場混雑予報 | くばるAI", desc="美瑛町の観光地の駐車場が混む時間の予報", json=f"{base}/hokkaido/biei/{_days()[0]}.json", body=body)


def day_page(win: Window, base: str, day: str) -> str:
    c = win.congestion(day)
    d = date.fromisoformat(day)
    hours = [s for s in c["slots"] if s.endswith(":00")]
    head = "".join(f"<th>{h[:2]}時</th>" for h in hours)
    trs = []
    for r in c["rows"]:
        tds = []
        for h in hours:
            i = c["slots"].index(h)
            u = max(r["cells"][i]["util"], r["cells"][min(i + 1, len(r["cells"]) - 1)]["util"])
            lv, word = level(u)
            tds.append(f'<td class="{lv}" title="{word}">{round(u * 100)}%</td>')
        capword = f"{r['cap']}台" if r.get("cap_verified") else f"仮{r['cap']}台・未確認"
        trs.append(f"<tr><td>{html.escape(r['name'])}（{capword}）</td>{''.join(tds)}</tr>")
    nop = "".join(f"<li><b>{html.escape(x['name'])}</b>: 駐車場なし。{html.escape(x['how_to_visit'])}"
                  + "".join(f"<br>この日の規制: {html.escape(r)}" for r in x["restrictions"]) + "</li>" for x in c.get("no_parking", []))
    qt = quiet_times(c)
    quiet = "".join(f"<li>{html.escape(k)}: {'、'.join(v[:6]) if v else 'この日は50%を下回る時間がありません'}</li>" for k, v in qt.items())
    ex = example_plan(win, day)
    ex_html = ("<ol>" + "".join(f"<li>{s['time']} {html.escape(s['name'])}（{s['crowd']}）</li>" for s in ex["stops"]) + "</ol>"
               f"<p class='note'>条件: {ex['wish']}</p>") if ex else "<p>この日は例を作れませんでした。</p>"
    prev_d, next_d = (d - timedelta(days=1)).isoformat(), (d + timedelta(days=1)).isoformat()
    wk = "土日" if d.weekday() >= 5 else "平日"
    body = f"""<nav><a href="{base}/hokkaido/biei/">美瑛の入口</a><a href="{base}/hokkaido/biei/{prev_d}">← {prev_d}</a><a href="{base}/hokkaido/biei/{next_d}">{next_d} →</a></nav>
<h1>美瑛 駐車場の混雑予報 {day}（{wk}）</h1>
<p class="note">最終更新 {now_jst().strftime('%Y-%m-%d %H:%M')}（日本時間）／ 予測（forecast_type: predicted）／ 信頼度: {SOURCE['confidence']} ／ 出典: {SOURCE['source']}（{SOURCE['note']}）</p>
<h2>時間帯ごとの駐車場の混み具合（予測）</h2>
<p class="note">駐車台数に対する予測利用率。50%未満=空いている、75%未満=やや混雑、90%未満=混雑、100%以下=非常に混雑、100%超=収容能力超過。くばるAIで確定した予定の台数を含みます。</p>
<table><tr><th>場所（駐車台数・仮）</th>{head}</tr>{''.join(trs)}</table>
{('<h2>車で行けない場所</h2><ul>' + nop + '</ul>') if nop else ''}
<h2>比較的空いている時間帯（利用率50%未満）</h2><ul>{quiet}</ul>
<h2>混雑を避けた回り方の例</h2>{ex_html}
<h2>自分の希望で回り方を作る</h2>
<ul><li>ブラウザ: <a href="{base}/trip">{base}/trip</a></li>
<li>AIに渡すURL: {base}/p/（希望の文章）</li></ul>
<p class="note">機械可読データ: <a href="{base}/hokkaido/biei/{day}.json">{base}/hokkaido/biei/{day}.json</a>。この予報は施設や駐車場の予約ではありません。畑や私有地に入らないでください。</p>"""
    return PAGE.format(title=f"美瑛 駐車場混雑予報 {day} | くばるAI",
                       desc=f"{day}の美瑛町（青い池・ケンとメリーの木など）の駐車場が混む時間の予報と、空いている時間",
                       json=f"{base}/hokkaido/biei/{day}.json", body=body)


def sitemap(base: str) -> str:
    urls = [f"{base}/", f"{base}/go", f"{base}/trip", f"{base}/hokkaido/", f"{base}/hokkaido/biei/"] + \
           [f"{base}/hokkaido/biei/{d}" for d in _days()]
    items = "".join(f"<url><loc>{u}</loc><changefreq>hourly</changefreq></url>" for u in urls)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</urlset>'


# ------------------------------------------------------------------ AIアクセスの記録（技術設計書 7-5）
ACCESS = Counter()
UA_RULES = [("ChatGPT関連", ("chatgpt", "gptbot", "oai-searchbot", "openai")),
            ("Claude関連", ("claude", "anthropic")),
            ("Gemini・Google関連", ("google-extended", "gemini", "googlebot", "google")),
            ("Perplexity関連", ("perplexity",)),
            ("検索エンジン", ("bingbot", "yandex", "baiduspider", "duckduck", "applebot")),
            ("一般ブラウザ", ("mozilla",))]


def classify(ua: str) -> str:
    u = (ua or "").lower()
    for name, keys in UA_RULES:
        if any(k in u for k in keys):
            return name
    return "その他"


def track(request, kind: str):
    """取得されたことを数えるだけ（旅行者が見た・訪れたことは意味しない）"""
    ACCESS[(classify(request.headers.get("user-agent", "")), kind)] += 1


def access_summary() -> list[dict]:
    return [{"who": w, "kind": k, "count": n} for (w, k), n in ACCESS.most_common(20)]
