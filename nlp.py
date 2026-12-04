"""希望文の読み取り（予備）。

ふだんは旅行者のAI（Claude / Gemini）が希望を理解して、get_options に構造化した値で渡す。
ここは URL から直接使われたときや、AIが自由文だけを渡したときのための、キーワードによる読み取り。
"""
from __future__ import annotations

import re
from datetime import timedelta

from engine import World, Wish, hm, now_jst

KANSUJI = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "ひと": 1, "ふた": 2}


def resolve_spot(w: World, text: str) -> str | None:
    t = text.strip().lower()
    if t in w.spots:
        return t
    for s in w.spots.values():
        for a in [s.name, s.short] + list(s.aliases):
            if a and (a.lower() == t or a.lower() in t):
                return s.id
    return None


def resolve_place(w: World, text: str) -> str:
    t = (text or "").strip().lower()
    if not t:
        return "biei_station"
    if t in w.places or t in w.spots:
        return t
    for k, p in w.places.items():
        if any(a.lower() in t for a in p["aliases"] + [p["name"]]):
            return k
    return resolve_spot(w, t) or "biei_station"


def resolve_day(text: str) -> str:
    today = now_jst().date()
    t = (text or "").strip()
    if not t or "今日" in t or "today" in t.lower():
        return today.isoformat()
    if "明後日" in t or "あさって" in t:
        return (today + timedelta(days=2)).isoformat()
    if "明日" in t or "tomorrow" in t.lower():
        return (today + timedelta(days=1)).isoformat()
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        return f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}"
    m = re.search(r"(\d{1,2})\s*[月/]\s*(\d{1,2})", t)
    if m:
        y = today.year + (1 if int(m[1]) < today.month else 0)
        return f"{y:04d}-{int(m[1]):02d}-{int(m[2]):02d}"
    return today.isoformat()


def parse_time(text: str) -> int | None:
    if not text:
        return None
    t = text.strip()
    m = re.match(r"^(\d{1,2}):(\d{2})$", t)
    if m:
        return int(m[1]) * 60 + int(m[2])
    m = re.search(r"(\d{1,2})\s*時\s*(半|(\d{1,2})\s*分)?", t)
    if m:
        h = int(m[1]) + (12 if ("午後" in t and int(m[1]) < 12) else 0)
        return h * 60 + (30 if m[2] == "半" else int(m[3] or 0))
    return None


def read_wish(w: World, request: str) -> dict:
    """自由文から Wish の材料を読む（見つからない項目は入れない）"""
    t = request or ""
    low = t.lower()
    out: dict = {"request": t}
    # 場所: 「絶対」「必ず」「どうしても」が近くにあれば必須
    must, likes = [], []
    for s in w.spots.values():
        for a in [s.short, s.name] + list(s.aliases):
            if len(a) < 2 or a.lower() not in low:
                continue
            i = low.find(a.lower())
            near = t[max(0, i - 8): i + len(a) + 12]
            if a in ("滝", "温泉", "道の駅", "夕日", "十勝岳") and s.id not in ("shirahige", "onsen", "birke"):
                continue
            (must if re.search(r"絶対|必ず|どうしても|マスト|must", near) else likes).append(s.id)
            break
    out["must"] = list(dict.fromkeys(must))
    out["likes"] = [x for x in dict.fromkeys(likes) if x not in must]
    out["interests"] = [tag for tag, words in w.interest_words.items() if any(x.lower() in low for x in words)]
    # 日付・時間
    out["day"] = resolve_day(t)
    if re.search(r"午後から|昼から|午後", t):
        out["start"] = hm("13:00")
    elif re.search(r"朝から|朝一|早朝", t):
        out["start"] = hm("08:30")
    m = re.search(r"(\d{1,2})\s*時(半)?\s*(から|〜|~|に出)", t)
    if m:
        h = int(m[1]) + (12 if ("午後" in t[:m.start() + 3] and int(m[1]) < 12) else 0)
        out["start"] = h * 60 + (30 if m[2] else 0)
    m = re.search(r"(\d{1,2})\s*時(半)?\s*(まで|に帰|に戻)", t)
    if m:
        out["end"] = int(m[1]) * 60 + (30 if m[2] else 0)
    if re.search(r"午前(中)?だけ|午前しか", t):
        out["end"] = hm("12:30")
    # 人数
    m = re.search(r"(\d+)\s*人", t)
    if m:
        out["party"] = int(m[1])
    elif re.search(r"ふたり|二人|カップル|夫婦", t):
        out["party"] = 2
    elif re.search(r"ひとり|一人|1人旅", t):
        out["party"] = 1
    # 混雑・柔軟性
    if re.search(r"ゆっくり|のんびり|少なめ|詰め込みたくない", t):
        out["pace"] = "slow"
    elif re.search(r"たくさん回|できるだけ多く|詰め込", t):
        out["pace"] = "packed"
    if re.search(r"人混み.{0,3}(苦手|嫌|避け)|混雑.{0,3}(避け|苦手|嫌)|空いて|静か", t):
        out["crowd"] = "low"
    elif re.search(r"混んでても|混雑.{0,3}(平気|気にしない)", t):
        out["crowd"] = "high"
    if re.search(r"時間.{0,4}(しか|ない|決まって|限られ)|この時間だけ|急いで|飛行機|午前しか", t):
        out["time_flex"] = "low"
    elif re.search(r"いつでも|時間.{0,3}(自由|ある|余裕|気にしない)|一日中|のんびり", t):
        out["time_flex"] = "high"
    for k, p in w.places.items():
        if any(a in t for a in p["aliases"] if len(a) >= 2) and re.search(r"から出|出発|に泊|泊まって", t):
            out["start_place"] = k
    return out


def build_wish(w: World, request: str = "", day: str = "", start_time: str = "", end_time: str = "",
               must_visit=None, want_to_visit=None, interests=None, party: int = 0, crowd_tolerance: str = "",
               time_flexibility: str = "", destination_flexibility: str = "", start_place: str = "",
               pace: str = "", avoid=None, preference_source: str = "") -> Wish:
    """構造化された値を優先し、足りないところだけ自由文から補う"""
    r = read_wish(w, request) if request else {}
    must = [x for x in (resolve_spot(w, m) for m in (must_visit or [])) if x] or r.get("must", [])
    likes = [x for x in (resolve_spot(w, m) for m in (want_to_visit or [])) if x and x not in must] or \
        [x for x in r.get("likes", []) if x not in must]
    tags = []
    for it in (interests or []):
        for tag, words in w.interest_words.items():
            if it == tag or any(x.lower() in it.lower() for x in words):
                tags.append(tag)
    tags = list(dict.fromkeys(tags)) or r.get("interests", [])
    avoid_tags = []
    for it in (avoid or []):
        for tag, words in w.interest_words.items():
            if it == tag or any(x.lower() in it.lower() for x in words):
                avoid_tags.append(tag)
    avoid_tags = [t for t in dict.fromkeys(avoid_tags) if t not in tags]
    d = resolve_day(day) if day else r.get("day", resolve_day(""))
    st = parse_time(start_time) if start_time else r.get("start")
    en = parse_time(end_time) if end_time else r.get("end")
    if st is None:
        n = now_jst()
        st = max(w.t0, n.hour * 60 + n.minute + 15) if d == n.date().isoformat() else hm("09:00")
        st = min(st, w.t1 - 60)
    en = min(w.t1, en if en else w.t1)
    pick = lambda v, key, dflt: (v if v in ("low", "mid", "high") else r.get(key, dflt))
    return Wish(day=d, start=st, end=en, start_place=resolve_place(w, start_place) if start_place else r.get("start_place", "biei_station"),
                must=must, likes=likes, interests=tags, party=party or r.get("party", 2),
                crowd=pick(crowd_tolerance, "crowd", "mid"), time_flex=pick(time_flexibility, "time_flex", "mid"),
                dest_flex=pick(destination_flexibility, "dest_flex", "mid"), request=request,
                pace=pace if pace in ("slow", "normal", "packed") else r.get("pace", "normal"),
                avoid=avoid_tags, pref_source="inferred" if preference_source == "inferred" else "stated")
