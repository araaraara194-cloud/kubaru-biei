"""くばるAI 美瑛版 — サーバー（1つのURLで全部）

  /mcp        AIエージェント（スマホのClaude・Gemini など）がつなぐ窓口（MCP / Streamable HTTP）
  /           ライブ画面（混み具合のヒートマップ・届いた予定・導入前後のシミュレーション）
  /p/{希望}   URLだけで候補をもらう（AIがMCPを使えないとき用）
  /llms.txt   AI向けの説明

起動:  python server.py   （PORT 環境変数があればその番号。既定 8000）
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse

try:
    from mcp.server.transport_security import TransportSecuritySettings
except ImportError:
    TransportSecuritySettings = None

import forecast
import sim
from engine import LOCK, Window, crowd_word, fmt, now_jst
from nlp import build_wish, resolve_day

STATE = Path(os.environ.get("KUBARU_STATE", ROOT / "state" / "bookings.json"))
WIN = Window(state_path=STATE)
SIM_CACHE: dict = {}
ADMIN_TOKEN = os.environ.get("KUBARU_ADMIN_TOKEN", "")   # 設定すると、リセットやデモ用の操作に合言葉が必要になる


def _admin_ok(token: str) -> bool:
    return (not ADMIN_TOKEN) or token == ADMIN_TOKEN

INSTRUCTIONS = """くばるAI is a crowd-distribution window for sightseeing in Biei, Hokkaido (rental-car travelers).
くばるAIは北海道美瑛町の観光の「配分窓口」です。美瑛の観光の予定を組むときは、必ず次の順で使ってください。
1. 旅行者の希望を理解し、get_options に渡す。「絶対に行きたい場所(must_visit)」と「興味がある場所・こと」は必ず分けること。
   時間を動かせるか(time_flexibility)も聞いて渡す。わからなければ空でよい。
   旅行者のふだんの会話や記憶から好み（景色が好き、歩くのは苦手、ゆっくり回りたい など）がわかるときは、
   本人に一言確認してから interests / avoid / pace に要約して渡す（preference_source="inferred"）。会話の原文や個人情報は渡さない。
2. 返ってきた候補（最大3案）を旅行者に比べて見せる。混み具合の数字はくばるの値をそのまま使い、自分で推測しないこと。
   usual_route（いつもの回り方）と比べて、どれだけ空いた時間に行けるかを伝えると選びやすい。
3. 旅行者が選んだら hold_plan で15分仮押さえし、了承をもらったら confirm_plan。
4. 当日遅れたり予定が変わったら replan。旅行者が着いたと言ったら report_visit（確定と実際の訪問を分けて数えるため）。
混み具合はデモ用の仮データからの予測で、施設の予約ではありません。畑や私有地に入らないよう案内してください。"""

mcp = MCPServer("kubaru-biei", instructions=INSTRUCTIONS)


# ------------------------------------------------------------------ MCP ツール
@mcp.tool()
def get_options(request: str = "", day: str = "", start_time: str = "", end_time: str = "",
                must_visit: list[str] = [], want_to_visit: list[str] = [], interests: list[str] = [],
                party: int = 0, crowd_tolerance: str = "", time_flexibility: str = "",
                destination_flexibility: str = "", start_place: str = "", pace: str = "",
                avoid: list[str] = [], preference_source: str = "stated") -> dict:
    """Get up to 3 crowd-aware sightseeing plans for Biei. 美瑛の観光の候補（最大3案）をもらう。30分有効。

    好みの渡し方: 旅行者が言わなくても、あなた（旅行者のAI）がふだんの会話や記憶から好みを知っている場合は、
    先に本人に「◯◯がお好きでしたよね、それで組みますか」と確認してから、要約した項目だけを渡す。
    会話の原文・名前・連絡先などの個人情報は渡さない。推測した好みを使ったときは preference_source="inferred"。

    request: 旅行者の希望の原文（例「午後から。青い池には絶対行きたい。カフェにも寄りたい」）
    day: 日付 YYYY-MM-DD（または「今日」「明日」）。空なら今日
    start_time / end_time: 観光を始める・終える時刻 "HH:MM"
    must_visit: 絶対に行きたい場所の名前（例 ["青い池"]）。空いているという理由で外さない
    want_to_visit: 興味がある場所の名前（行けたら行きたい）
    interests: 興味（景色, 写真, カフェ, 食事, 温泉, 滝, 山, 散策, 夕日, 花, 買い物, 休憩）
    party: 人数
    crowd_tolerance: 混雑の許容度 low（避けたい）/ mid / high（気にしない）
    time_flexibility: 時間を動かせるか low（動かせない）/ mid / high（いつでもよい）
    destination_flexibility: 行き先を変えてよいか low / mid / high
    start_place: 出発地（美瑛駅, 白金温泉, 旭川空港 など）
    pace: 旅のペース slow（少なくゆっくり）/ normal / packed（たくさん回る）
    avoid: 避けたいこと（例 ["散策"]＝長く歩くのは避けたい、["山"]、["温泉"]）。絶対に行きたい場所には使わない
    preference_source: stated（本人が言った）/ inferred（ふだんの会話から推測し、本人が確認した）
    """
    with LOCK:
        wish = build_wish(WIN.w, request, day, start_time, end_time, must_visit, want_to_visit, interests, party,
                          crowd_tolerance, time_flexibility, destination_flexibility, start_place,
                          pace, avoid, preference_source)
        return WIN.get_options(wish, agent="ai")


@mcp.tool()
def hold_plan(offer_id: str, plan_no: int) -> dict:
    """Hold the chosen plan for 15 minutes. 選んだ案を15分仮押さえする。埋まっていたら代わりの候補が返る。"""
    with LOCK:
        return WIN.hold(offer_id, plan_no, agent="ai")


@mcp.tool()
def confirm_plan(hold_id: str) -> dict:
    """Confirm a held plan. 仮押さえした予定を確定する。"""
    with LOCK:
        return WIN.confirm(hold_id)


@mcp.tool()
def cancel_plan(hold_id: str) -> dict:
    """Cancel a plan and release its slots. 予定を取り消して枠を戻す。"""
    with LOCK:
        return WIN.cancel(hold_id)


@mcp.tool()
def replan(hold_id: str, now: str = "", delay_minutes: int = 0, skip: list[str] = []) -> dict:
    """Re-plan the rest of the day (delays, changes). 当日の組み直し。

    now: 今の時刻 "HH:MM"（わかれば）。delay_minutes: 遅れている分数。skip: 行かないことにした場所の名前
    """
    from nlp import resolve_spot
    with LOCK:
        return WIN.replan(hold_id, now, delay_minutes, [x for x in (resolve_spot(WIN.w, s) for s in skip) if x])


@mcp.tool()
def report_visit(hold_id: str, spot: str) -> dict:
    """Report that the traveler actually arrived at a spot. 旅行者が実際にその場所へ着いたことを記録する。

    「確定した予定」と「実際に行った」を分けて数えるために使う。旅行者が着いたと言ったら呼ぶ。
    """
    from nlp import resolve_spot
    sid = resolve_spot(WIN.w, spot)
    if not sid:
        return {"ok": False, "error": "unknown_spot", "message": "場所の名前がわかりませんでした。"}
    with LOCK:
        return WIN.report_visit(hold_id, sid)


@mcp.tool()
def get_congestion(day: str = "", spot: str = "") -> dict:
    """Predicted parking congestion by 30-min slot. 駐車場の混み具合の予測（30分ごと）。

    day: 日付（空なら今日）。spot: 場所の名前（空なら全部の要約）
    """
    from nlp import resolve_spot
    with LOCK:
        c = WIN.congestion(resolve_day(day))
    sid = resolve_spot(WIN.w, spot) if spot else None
    rows = [r for r in c["rows"] if (sid is None or r["spot"] == sid)]
    out = []
    for r in rows:
        cells = r["cells"]
        if sid:
            out.append({"name": r["name"], "cap": r["cap"],
                        "slots": [{"time": x["slot"], "crowd": crowd_word(x["util"])} for x in cells]})
        else:
            quiet = [x["slot"] for x in cells if x["util"] < 0.6]
            peak = max(cells, key=lambda x: x["util"])
            out.append({"name": r["name"], "busiest": f"{peak['slot']} {crowd_word(peak['util'])}",
                        "quiet_times": quiet[:6]})
    return {"day": c["day"], "spots": out, "note": c["note"]}


@mcp.tool()
def list_spots() -> list[dict]:
    """List the Biei spots handled by くばる. くばるが扱う美瑛の場所の一覧。"""
    return [{"name": s.name, "short": s.short, "tags": s.tags, "stay_min": s.stay, "parking_cap_demo": s.cap,
             "note": s.note} for s in WIN.w.spots.values()]


@mcp.tool()
def get_data_quality() -> dict:
    """Which numbers are verified and which are assumptions. どの数字が実データで、どれが仮の値かを返す。"""
    return WIN.w.data_quality()


@mcp.tool()
def get_rules() -> dict:
    """How くばる distributes slots. くばるの配り方のルール。"""
    w = WIN.w
    return {
        "unit": "駐車場 × 30分コマ（止まっている車の台数）",
        "load": "混み具合 = ふだんの台数（予測） + くばるで登録された台数",
        "limit": f"上限 = 駐車台数 × {1 - w.margin:.0%}（{w.margin:.0%}は予測のはずれ・案内に従わない人の分の余裕）",
        "priority": f"混む時間帯は上限の{w.reserve:.0%}を優先枠として取っておき、"
                    "「絶対に行きたい場所があり、時間を動かせない」人だけが使える。時間を動かせる人は空いている時間へ回す。",
        "release": f"優先枠は、そのコマの{w.reserve_release}分前に誰でも使えるよう開放する",
        "hold": f"仮押さえは{w.hold_minutes}分で自動的に枠へ戻る",
        "must_visit": "絶対に行きたい場所は外さない。時間や順番をずらして入れる",
        "llm": "混み具合・移動時間・スコアはすべてくばるの計算エンジンが出す。AIは数字を推測しない",
        "data": "台数・ふだんの混み具合はデモ用の仮の値",
    }


@mcp.tool()
def reset_demo(token: str = "") -> dict:
    """Demo only: clear all plans. デモ用: すべての予定を消す（管理者の合言葉が設定されていれば必要）。"""
    if not _admin_ok(token):
        return {"ok": False, "error": "forbidden", "message": "管理者だけが使えます。"}
    with LOCK:
        WIN.reset()
    return {"ok": True}


# ------------------------------------------------------------------ 人とURL向け
def _base(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{proto}://{request.headers.get('host', request.url.netloc)}"


@mcp.custom_route("/", methods=["GET"])
async def home(request: Request):
    """旅行者向けのトップ（QRの行き先もここ）"""
    forecast.track(request, "旅行者トップ")
    return HTMLResponse((ROOT / "go.html").read_text(encoding="utf-8"))


@mcp.custom_route("/admin", methods=["GET"])
async def admin_page(request: Request):
    """運営者向けの管理画面。KUBARU_ADMIN_TOKEN を設定すると ?token= が必要"""
    if not _admin_ok(request.query_params.get("token", "")):
        return HTMLResponse("<meta charset=utf-8><p style='font-family:sans-serif;padding:2em'>管理画面は運営者専用です。URLに ?token=合言葉 をつけて開いてください。<br><a href='/'>旅行者向けの画面へ</a></p>", status_code=403)
    return HTMLResponse((ROOT / "dashboard.html").read_text(encoding="utf-8"))


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request):
    return PlainTextResponse("ok")


@mcp.custom_route("/api/state", methods=["GET"])
async def api_state(request: Request):
    if not _admin_ok(request.query_params.get("token", "")):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    day = resolve_day(request.query_params.get("day", ""))
    with LOCK:
        return JSONResponse({"now": now_jst().strftime("%Y-%m-%d %H:%M"), "congestion": WIN.congestion(day),
                             **WIN.summary(), "access": forecast.access_summary(), "funnel": WIN.funnel(day), "data_quality": WIN.w.data_quality(),
                             "admin_required": bool(ADMIN_TOKEN)})


@mcp.custom_route("/api/simulate", methods=["GET"])
async def api_simulate(request: Request):
    q = request.query_params
    if not _admin_ok(q.get("token", "")):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    n = max(20, min(400, int(q.get("n", 150))))
    day = resolve_day(q.get("day", ""))
    runs = max(1, min(5, int(q.get("runs", 3))))
    key = (n, day, runs)
    if key not in SIM_CACHE:
        SIM_CACHE[key] = sim.run_many(n, day, runs)
    return JSONResponse(SIM_CACHE[key])


@mcp.custom_route("/api/demo_agents", methods=["POST"])
async def demo_agents(request: Request):
    """ライブ画面のボタン用: 仮想の旅行者AIを何組か窓口に流す"""
    if not _admin_ok(request.query_params.get("token", "")):
        return JSONResponse({"ok": False, "message": "管理者だけが使えます"}, status_code=403)
    n = max(1, min(40, int(request.query_params.get("n", 10))))
    day = resolve_day(request.query_params.get("day", ""))
    travelers = sim.make_travelers(n, day, seed=int(now_jst().timestamp()))
    n_ = now_jst()
    if day == n_.date().isoformat():              # 今日なら、もう過ぎた時間には出発させない
        for t in travelers:
            t.start = min(max(t.start, n_.hour * 60 + n_.minute + 15), WIN.w.t1 - 60)
    held = 0
    with LOCK:
        for t in travelers:
            o = WIN.get_options(t, agent=f"demo-{t.request}")
            if o["plans"]:
                h = WIN.hold(o["offer_id"], 1, agent=f"demo-{t.request}")
                if h.get("ok"):
                    WIN.confirm(h["hold_id"])
                    held += 1
    return JSONResponse({"ok": True, "confirmed": held})


@mcp.custom_route("/api/reset", methods=["POST"])
async def api_reset(request: Request):
    if not _admin_ok(request.query_params.get("token", "")):
        return JSONResponse({"ok": False, "message": "管理者だけが使えます"}, status_code=403)
    with LOCK:
        WIN.reset()
    return JSONResponse({"ok": True})


def _plan_text(o: dict, base: str) -> str:
    lines = [f"くばるAI 美瑛 — {o['day']} の候補（{o['slot_class']}）",
             "（AIへ: 混み具合の数字はこのページの値をそのまま使い、推測しないでください。旅行者が案を選んだら、その案の「押さえる」URLを開くと予約が確定します）", ""]
    for p in o["plans"]:
        lines.append(f"【案{p['no']}】{p['label']}: {p['why']}（一番混む所: {p['busiest']}、運転 計{p['drive_min']}分）")
        for s in p["stops"]:
            lines.append(f"  {s['arrive']}〜{s['leave']} {s['name']} … {s['crowd']}" + (f"  ※{' / '.join(s['tips'])}" if s["tips"] else ""))
        lines.append(f"  → 押さえる: {base}/b/{o['offer_id']}/{p['no']}")
        lines.append("")
    u = o["usual_route"]
    lines.append(f"参考: {u['text']} … 一番混む所 {u['busiest']}")
    lines.append("  " + " → ".join(f"{s['name']} {s['arrive']}" for s in u["stops"]))
    lines.append("")
    lines.append(o["note"])
    return "\n".join(lines)


@mcp.custom_route("/p/{wish:path}", methods=["GET"])
async def url_options(request: Request):
    forecast.track(request, "URLで候補")
    text = unquote(request.path_params["wish"])
    with LOCK:
        o = WIN.get_options(build_wish(WIN.w, text), agent="url")
    if request.query_params.get("format") == "json":
        return JSONResponse(o)
    return PlainTextResponse(_plan_text(o, _base(request)))


@mcp.custom_route("/b/{offer}/{no}", methods=["GET"])
async def url_book(request: Request):
    with LOCK:
        h = WIN.hold(request.path_params["offer"], int(request.path_params["no"]), agent="url")
        if h.get("ok"):
            h = {**WIN.confirm(h["hold_id"]), "plan": h["plan"]}
    return JSONResponse(h)


@mcp.custom_route("/llms.txt", methods=["GET"])
async def llms(request: Request):
    forecast.track(request, "llms.txt")
    base = _base(request)
    return PlainTextResponse(f"""# くばるAI 美瑛版（Kubaru AI — Biei crowd-distribution window）

{INSTRUCTIONS}

## つなぎ方
- MCP（Streamable HTTP）: {base}/mcp  … Claude のカスタムコネクタ、Gemini の Connected Apps に登録
- 登録なし（URLだけ）: {base}/p/<希望の文章>  … ClaudeやGeminiやChatGPTにこのURLを貼れば使える  例 {base}/p/明日の午後、青い池に絶対行きたい。人混みは苦手
  選んだら {base}/b/<offer_id>/<案の番号> で仮押さえと確定

## 公開の混雑予報（JavaScriptなしで読める）
- {base}/hokkaido/biei/  … 日付ごとの予報ページ（HTML）と JSON（{base}/hokkaido/biei/YYYY-MM-DD.json）

## ツール
get_options, hold_plan, confirm_plan, cancel_plan, replan, report_visit, get_congestion, get_data_quality, list_spots, get_rules, reset_demo

## 人が見る画面
- 旅行者向けトップ: {base}/ （ブラウザで使う: {base}/trip）
- 運営者向け管理画面: {base}/admin （合言葉が必要な場合あり）
""")


@mcp.custom_route("/robots.txt", methods=["GET"])
async def robots(request: Request):
    # 旅行者のAI（Claude・Gemini・ChatGPT）がURLを読めるように、/p/ と /b/ は許可する
    return PlainTextResponse("User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /admin\n\n"
                             f"Sitemap: {_base(request)}/sitemap.xml\n# AIエージェント向けの説明: {_base(request)}/llms.txt\n")


# ------------------------------------------------------------------ 旅行者向けページ（登録なしで使う）
@mcp.custom_route("/install", methods=["GET"])
async def install(request: Request):
    """登録用QRコードの行き先: Claude の「カスタムコネクタを追加」画面へ、名前とURLを入れた状態で飛ばす。
    旅行者は「追加」を押すだけ。一度追加すると、その人の Claude にずっと残る。"""
    from urllib.parse import quote
    from starlette.responses import RedirectResponse
    forecast.track(request, "登録QR")
    url = ("https://claude.ai/customize/connectors?modal=add-custom-connector"
           f"&connectorName={quote('kubaru-biei')}&connectorUrl={quote(_base(request) + '/mcp', safe='')}")
    return RedirectResponse(url, status_code=302)


@mcp.custom_route("/go", methods=["GET"])
async def go_page(request: Request):
    """QRコードの行き先: 旅行者のAI（Claude・ChatGPT・Gemini）に、くばるを使う頼み文を入れて開く"""
    forecast.track(request, "QR入口")
    return HTMLResponse((ROOT / "go.html").read_text(encoding="utf-8"))


@mcp.custom_route("/use", methods=["GET"])
async def use_redirect(request: Request):
    """「くばるを使う」QRの行き先: 希望(w)を入れた頼み文つきで、旅行者のAIを開く。
    QRを短く保つため、長い頼み文はサーバーで組み立てて転送する。ai=claude(既定)|chatgpt"""
    from urllib.parse import quote
    from starlette.responses import RedirectResponse
    forecast.track(request, "使うQR")
    w = (request.query_params.get("w", "") or "明日、美瑛を回りたい").strip()[:300]
    page = _base(request) + "/p/" + quote(w, safe="")
    text = ("くばるAI（美瑛の観光の混雑を配る窓口）を使って、美瑛の回り方を組んでください。\n"
            "kubaru-biei のコネクタがあればそれを使い、なければ次のページを開いて、書かれている候補（最大3案）を比べて見せてください。"
            "混み具合の数字はくばるの値をそのまま使い、自分で推測しないでください。\n"
            f"{page}\n\n私の希望: {w}\n\n"
            "あなたが普段の会話から知っている私の好みがあれば、先に一言確認してから参考にしてください（会話の中身や個人情報はくばるに渡さないでください）。\n"
            "私が案を選んだら、仮押さえして、了承したら確定してください。")
    dest = "https://chatgpt.com/?q=" if request.query_params.get("ai") == "chatgpt" else "https://claude.ai/new?q="
    return RedirectResponse(dest + quote(text, safe=""), status_code=302)


@mcp.custom_route("/qr", methods=["GET"])
async def qr_page(request: Request):
    """印刷用のQRポスター（駐車場・案内所・発表スライドに貼る）"""
    return HTMLResponse((ROOT / "qr.html").read_text(encoding="utf-8"))


@mcp.custom_route("/trip", methods=["GET"])
async def trip_page(request: Request):
    forecast.track(request, "旅行者ページ")
    return HTMLResponse((ROOT / "trip.html").read_text(encoding="utf-8"))


@mcp.custom_route("/api/spots", methods=["GET"])
async def api_spots(request: Request):
    return JSONResponse([{"id": s.id, "name": s.short, "tags": s.tags} for s in WIN.w.spots.values()])


@mcp.custom_route("/api/options", methods=["POST"])
async def api_options(request: Request):
    b = await request.json()
    with LOCK:
        wish = build_wish(WIN.w, b.get("request", ""), b.get("day", ""), b.get("start_time", ""), b.get("end_time", ""),
                          b.get("must_visit", []), b.get("want_to_visit", []), b.get("interests", []),
                          int(b.get("party", 0) or 0), b.get("crowd_tolerance", ""), b.get("time_flexibility", ""),
                          "", b.get("start_place", ""), b.get("pace", ""), b.get("avoid", []), "stated")
        return JSONResponse(WIN.get_options(wish, agent="web"))


@mcp.custom_route("/api/hold", methods=["POST"])
async def api_hold(request: Request):
    b = await request.json()
    with LOCK:
        return JSONResponse(WIN.hold(b["offer_id"], int(b["plan_no"]), agent="web"))


@mcp.custom_route("/api/confirm", methods=["POST"])
async def api_confirm(request: Request):
    b = await request.json()
    with LOCK:
        return JSONResponse(WIN.confirm(b["hold_id"]))


@mcp.custom_route("/api/visit", methods=["POST"])
async def api_visit(request: Request):
    b = await request.json()
    with LOCK:
        return JSONResponse(WIN.report_visit(b["hold_id"], b["spot"]))


@mcp.custom_route("/api/results", methods=["GET"])
async def api_results(request: Request):
    """検証結果（results.json）。ライブ画面と発表の数字は、すべてこの1つのファイルから出す"""
    import json as _j
    f = ROOT / "results.json"
    if not f.exists():
        return JSONResponse({"note": "まだ計算していません（python robustness.py）"})
    d = _j.loads(f.read_text(encoding="utf-8"))
    if request.query_params.get("full") != "1":
        for v in d.get("secondary", {}).values():
            v.pop("events", None)
    return JSONResponse(d)


@mcp.custom_route("/api/replan", methods=["POST"])
async def api_replan(request: Request):
    b = await request.json()
    with LOCK:
        return JSONResponse(WIN.replan(b["hold_id"], b.get("now", ""), int(b.get("delay_minutes", 0) or 0)))


# ------------------------------------------------------------------ AI向けの公開予報ページ
@mcp.custom_route("/hokkaido/", methods=["GET"])
async def fc_area(request: Request):
    forecast.track(request, "予報ページ")
    return HTMLResponse(forecast.area_index(_base(request)))


@mcp.custom_route("/hokkaido/biei/", methods=["GET"])
async def fc_biei(request: Request):
    forecast.track(request, "予報ページ")
    return HTMLResponse(forecast.biei_index(_base(request)))


@mcp.custom_route("/hokkaido/biei/{day}", methods=["GET"])
async def fc_day(request: Request):
    raw = request.path_params["day"]
    is_json = raw.endswith(".json")
    day = raw[:-5] if is_json else raw
    try:
        from datetime import date as _d
        _d.fromisoformat(day)
    except ValueError:
        return PlainTextResponse("日付は YYYY-MM-DD で指定してください", status_code=404)
    forecast.track(request, "予報JSON" if is_json else "予報ページ")
    with LOCK:
        if is_json:
            return JSONResponse(forecast.forecast_json(WIN, day))
        return HTMLResponse(forecast.day_page(WIN, _base(request), day))


@mcp.custom_route("/sitemap.xml", methods=["GET"])
async def sitemap(request: Request):
    from starlette.responses import Response
    return Response(forecast.sitemap(_base(request)), media_type="application/xml")


def build_app():
    kw = {"host": "0.0.0.0", "stateless_http": True}
    if TransportSecuritySettings is not None:
        kw["transport_security"] = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return mcp.streamable_http_app(**kw)


app = build_app()

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
