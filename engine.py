"""くばるAI 美瑛版 — 配分エンジン

考え方
- 枠 = 駐車場 × 30分コマ。中身は「その時間に止まっている車の台数」。
- 混み具合 = ふだんの台数（予測） + くばるで登録された台数。
- 上限 = 駐車台数 ×（1 − 安全の余裕）。予測のはずれや案内に従わない人の分を残す。
- 必要度で配る: 混む時間帯は上限の一部を「優先枠」として取っておき、
  「絶対に行きたい」かつ「時間を動かせない」人だけが使える。時間を動かせる人は最初から空いている時間へ回す。
  取っておいた枠は、そのコマの90分前になったら誰でも使えるように開放する。
- LLMは数字を考えない。混み具合・移動時間・スコアはすべてこのファイルで計算する。
"""
from __future__ import annotations

import itertools
import json
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JST = timezone(timedelta(hours=9))
LOCK = threading.RLock()


# ------------------------------------------------------------------ 基本
def hm(s: str) -> int:
    """'10:30' → 630（分）"""
    h, m = s.strip().split(":")
    return int(h) * 60 + int(m)


def fmt(minutes: float) -> str:
    m = int(round(minutes))
    return f"{m // 60:02d}:{m % 60:02d}"


def now_jst() -> datetime:
    return datetime.now(JST)


def haversine_km(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(d))


@dataclass
class Spot:
    id: str
    name: str
    short: str
    lat: float
    lon: float
    cap: int
    stay: int
    tags: list
    popularity: float
    peak_util: float
    profile: str
    aliases: list
    note: str = ""
    margin: float = -1.0     # 駐車場ごとの安全の余裕（未設定なら全体の値）
    profile_weekend: str = ""                              # 土日の混み方（実データがあれば）
    closed_months: list = field(default_factory=list)      # 閉鎖される月（例 冬季閉鎖）
    parking_name: str = ""
    sources: dict = field(default_factory=dict)            # 実データの出典（ない項目は仮の値）
    parking_status: str = "unverified"                     # available / limited / no_parking / unverified
    cap_verified: bool = False                             # 駐車台数が実データで確認済みか
    access_rules: list = field(default_factory=list)       # 季節・時間の車両規制
    alt_access: str = ""                                   # 車で行けないときの行き方
    cap_trust: str = "estimated"                           # 台数の信頼度 official / secondary / relayed / conflict / estimated / operator
    bus_cap: int = 0
    parking_hours: dict = field(default_factory=dict)
    shuttle: dict = field(default_factory=dict)


class World:
    """動かないデータ（スポット・移動時間・ふだんの混み具合）。"""

    def __init__(self, path: Path = ROOT / "biei.json"):
        d = json.loads(path.read_text(encoding="utf-8"))
        self.raw = d
        self.area = d["area"]
        self.t0, self.t1 = hm(d["day_start"]), hm(d["day_end"])
        self.slot = d["slot_minutes"]
        self.n_slots = (self.t1 - self.t0) // self.slot
        self.weekend_mult = d["weekend_multiplier"]
        self.margin = d["safety_margin"]
        self.min_spare = d.get("min_spare_cars", 0)
        self.reserve = d["reserve_share"]
        self.reserve_release = d["reserve_release_minutes"]
        self.hold_minutes = d["hold_minutes"]
        self.offer_minutes = d["offer_minutes"]
        self.spots = {s["id"]: Spot(**{k: s[k] for k in Spot.__dataclass_fields__ if k in s}) for s in d["spots"]}
        self.places = d["start_places"]
        self.profiles = {k: v for k, v in d["profiles"].items() if not k.startswith("_")}
        self.interest_words = d["interest_words"]
        self._road = d["road_factor"]
        self._speed = d["speed_kmh"]

    # 移動時間（分、5分単位で切り上げ）。仮: 直線距離 × 道路係数 ÷ 時速
    def travel(self, a: tuple, b: tuple) -> int:
        km = haversine_km(a, b) * self._road
        return max(5, int(math.ceil(km / self._speed * 60 / 5) * 5))

    def pos(self, key: str) -> tuple:
        if key in self.spots:
            s = self.spots[key]
            return (s.lat, s.lon)
        p = self.places.get(key) or self.places["biei_station"]
        return (p["lat"], p["lon"])

    def slot_of(self, minute: float) -> int:
        return int((minute - self.t0) // self.slot)

    def slot_start(self, i: int) -> int:
        return self.t0 + i * self.slot

    def slots_covering(self, arrive: float, stay: int) -> list:
        """その時間に止まっているコマの番号"""
        a, b = self.slot_of(arrive), self.slot_of(arrive + stay - 1)
        return [i for i in range(a, b + 1) if 0 <= i < self.n_slots]

    def is_weekend(self, day: str) -> bool:
        return date.fromisoformat(day).weekday() >= 5

    def baseline(self, spot_id: str, day: str, i: int) -> float:
        """ふだんの台数（予測・仮）。プロファイルを時刻で線形補間する。"""
        s = self.spots[spot_id]
        prof = self.profiles[s.profile_weekend if (s.profile_weekend and self.is_weekend(day)) else s.profile]
        t = (self.slot_start(i) + self.slot / 2) / 60
        h = int(t)
        f0, f1 = prof.get(str(h), 0.1), prof.get(str(h + 1), prof.get(str(h), 0.1))
        ratio = f0 + (f1 - f0) * (t - h)
        mult = self.weekend_mult if self.is_weekend(day) else 1.0
        return s.cap * s.peak_util * ratio * mult

    def margin_of(self, spot_id: str) -> float:
        m = self.spots[spot_id].margin
        return self.margin if m is None or m < 0 else m

    def is_open(self, spot_id: str, day: str) -> bool:
        return date.fromisoformat(day).month not in (self.spots[spot_id].closed_months or [])

    def car_ok(self, spot_id: str, day: str) -> bool:
        """車で行って止められるか。駐車場がない場所は「満車」ではなく「車の目的地にしない」"""
        return self.spots[spot_id].parking_status != "no_parking" and self.is_open(spot_id, day)

    def data_quality(self) -> dict:
        """どこまで実データで、どこから仮定かを数える。
        「駐車場があるかどうか」の確認と、「何台止められるか」の確認は別の指標にする。"""
        labels = self.raw.get("trust_levels", {})
        rows = []
        exist_ok, cap_rows = 0, []
        for s in self.spots.values():
            src = s.sources or {}
            exist_confirmed = s.parking_status in ("available", "limited", "no_parking") and bool(src.get("parking_status") or src.get("cap"))
            exist_ok += exist_confirmed
            if s.parking_status != "no_parking":
                cap_rows.append(s)
            rows.append({"spot": s.id, "name": s.short, "parking_status": s.parking_status,
                         "parking_exists_confirmed": exist_confirmed,
                         "cap": s.cap if s.parking_status != "no_parking" else None,
                         "cap_trust": s.cap_trust if s.parking_status != "no_parking" else "not_applicable",
                         "trust_label": labels.get(s.cap_trust, s.cap_trust) if s.parking_status != "no_parking" else "駐車場なし（台数は対象外）",
                         "source": src.get("cap", ""), "stay_source": src.get("stay", "仮の値"),
                         "profile_source": src.get("profile", "仮の値")})
        cap_by = {}
        for s in cap_rows:
            cap_by[s.cap_trust] = cap_by.get(s.cap_trust, 0) + 1
        return {
            "parking_exists": {"confirmed": exist_ok, "total": len(self.spots)},
            "capacity": {"official_or_operator": sum(1 for s in cap_rows if s.cap_trust in ("official", "operator")),
                         "secondary": cap_by.get("secondary", 0), "total": len(cap_rows), "by_trust": cap_by},
            "rows": rows,
            "note": "駐車台数は、駐車場があるスポットだけが対象。secondary は公式情報を引用した二次情報で、公式ページの直接照合ではない。"
                    "滞在時間と混む時間の形は、全スポットまだ仮の値。",
        }

    def restricted_at(self, spot_id: str, day: str, minute: float) -> bool:
        """その時刻に車で近づけない規制（歩行者専用など）がかかっているか"""
        for r in self.restrictions(spot_id, day):
            if r.get("kind", "pedestrian_only") in ("pedestrian_only", "no_vehicle") and hm(r["start"]) <= minute < hm(r["end"]):
                return True
        return False

    def parking_open_at(self, spot_id: str, day: str, arrive: float, stay: int) -> bool:
        """駐車場の利用時間内に、到着から出発まで収まるか（利用時間が未登録なら制限なし）"""
        hours = self.spots[spot_id].parking_hours or {}
        if not hours:
            return True
        m = date.fromisoformat(day).month
        for months, rng in hours.items():
            a, b = [int(x) for x in months.split("-")]
            if (a <= m <= b) if a <= b else (m >= a or m <= b):
                o, c = [hm(x) for x in rng.split("-")]
                return o <= arrive and arrive + stay <= c
        return True

    def can_park(self, spot_id: str, day: str, arrive: float, stay: int) -> bool:
        """車で行って止められるか（駐車場の有無・閉鎖・車両規制・駐車場の利用時間を全部見る）"""
        return (self.car_ok(spot_id, day) and not self.restricted_at(spot_id, day, arrive)
                and self.parking_open_at(spot_id, day, arrive, stay))

    def restrictions(self, spot_id: str, day: str) -> list:
        """その日に有効な車両規制"""
        md = day[5:]
        out = []
        for r in self.spots[spot_id].access_rules or []:
            a, b = r["from"], r["to"]
            active = (a <= md <= b) if a <= b else (md >= a or md <= b)   # 年をまたぐ期間
            if active:
                out.append(r)
        return out

    def limit(self, spot_id: str) -> float:
        # 小さい駐車場は割合の余裕だと数台しか残らないので、最低でも MIN_SPARE 台は空けておく
        cap = self.spots[spot_id].cap
        return min(cap * (1 - self.margin_of(spot_id)), cap - self.min_spare)


# ------------------------------------------------------------------ 旅行者の希望
@dataclass
class Wish:
    day: str
    start: int                       # 分
    end: int
    start_place: str = "biei_station"
    must: list = field(default_factory=list)       # 絶対に行きたい spot id
    likes: list = field(default_factory=list)      # 興味のある spot id（名前で言われたもの）
    interests: list = field(default_factory=list)  # 興味のタグ
    party: int = 2
    crowd: str = "mid"               # 混雑の許容度 low / mid / high
    time_flex: str = "mid"           # 時間の柔軟性 low / mid / high
    dest_flex: str = "mid"           # 目的地の柔軟性 low / mid / high
    request: str = ""
    pace: str = "normal"             # 旅のペース slow（少なくゆっくり）/ normal / packed（たくさん回る）
    avoid: list = field(default_factory=list)      # 避けたいこと（タグ）。必須の場所には使わない
    pref_source: str = "stated"      # 好みの出どころ stated（本人が言った）/ inferred（AIが普段の会話から推測し、本人が確認）

    @property
    def priority(self) -> bool:
        """優先枠を使える人: 絶対に行きたい場所があり、時間を動かせない"""
        return bool(self.must) and self.time_flex == "low"

    def label(self) -> str:
        return "優先枠（絶対に行きたい場所があり、時間を動かせない）" if self.priority else "通常枠（時間か行き先を調整できる）"


REST_TAGS = {"休憩", "カフェ", "食事", "買い物"}          # 興味がなくても待ち時間に立ち寄りやすい場所の印
FILLER_HEADROOM = 0.7                                # 待ち時間の行き先は、この人を足しても利用率70%以下の時だけ使う
PACE_STOPS = {"slow": 3, "normal": 5, "packed": 7}   # ペースごとの、1日に回る場所の上限
MAX_WAIT = {"low": 30, "mid": 90, "high": 180}       # 1か所あたりの待ち・後ろ倒しの上限（分）
MUST_WAIT = {"low": 30, "mid": 300, "high": 480}     # 絶対に行きたい場所は、時間をずらしてでも空いている時に入れる
ACCEPT = {"low": 0.5, "mid": 0.7, "high": 0.85}      # シミュレーションで提案を受け入れる確率
WEIGHTS = {                                          # N 希望との一致, D 分散, T 移動, E 体験
    "low": (0.40, 0.40, 0.12, 0.08),
    "mid": (0.45, 0.30, 0.15, 0.10),
    "high": (0.55, 0.15, 0.20, 0.10),
}


# ------------------------------------------------------------------ 窓口（状態を持つ）
class Window:
    def __init__(self, world: World | None = None, state_path: Path | None = None):
        self.w = world or World()
        self.state_path = state_path
        self.bookings: dict = {}      # id -> booking
        self.offers: dict = {}        # id -> offer
        self.events: list = []        # ライブ画面用の流れ
        self.baseline_noise: dict = {}  # シミュレーション用（予測と実際のずれ）
        self.stats: dict = {}         # "day|spot|stage" -> 回数。stage = recommended / selected / confirmed / visited
        self._load()

    # ---------------- 保存
    def _load(self):
        if self.state_path and self.state_path.exists():
            try:
                d = json.loads(self.state_path.read_text(encoding="utf-8"))
                self.bookings, self.events = d.get("bookings", {}), d.get("events", [])
                self.stats = d.get("stats", {})
            except Exception:
                pass

    def save(self):
        if not self.state_path:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps({"bookings": self.bookings, "events": self.events[-200:], "stats": self.stats},
                                                  ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def log(self, kind: str, text: str, **kw):
        self.events.append({"t": now_jst().strftime("%H:%M:%S"), "kind": kind, "text": text, **kw})
        self.events = self.events[-200:]

    def count(self, day: str, spots, stage: str):
        for sp in set(spots):
            k = f"{day}|{sp}|{stage}"
            self.stats[k] = self.stats.get(k, 0) + 1

    def funnel(self, day: str) -> list:
        """推薦・選択・確定・実訪問を分けて数える（推薦した数＝需要ではない）"""
        out = []
        for sid, s in self.w.spots.items():
            g = lambda st: self.stats.get(f"{day}|{sid}|{st}", 0)
            out.append({"spot": sid, "name": s.short, "recommended": g("recommended"), "selected": g("selected"),
                        "confirmed": g("confirmed"), "visited": g("visited")})
        return out

    def reset(self):
        self.bookings, self.offers, self.events, self.stats = {}, {}, [], {}
        self.save()

    # ---------------- 台数の集計
    def _expire(self):
        t = time.time()
        for b in self.bookings.values():
            if b["status"] == "held" and b["expires_at"] < t:
                b["status"] = "expired"
                self.log("expire", f"仮押さえ {b['id']} が期限切れで枠に戻りました")
        for k in [k for k, o in self.offers.items() if o["expires_at"] < t]:
            del self.offers[k]

    def kubaru_cars(self, day: str) -> dict:
        """spot -> [コマごとの台数]（仮押さえ中 + 確定）"""
        self._expire()
        out = {s: [0.0] * self.w.n_slots for s in self.w.spots}
        for b in self.bookings.values():
            if b["day"] != day or b["status"] not in ("held", "confirmed"):
                continue
            for st in b["stops"]:
                if st.get("done"):
                    continue
                for i in self.w.slots_covering(st["arrive"], st["stay"]):
                    out[st["spot"]][i] += 1
        return out

    def load_table(self, day: str, extra: dict | None = None) -> dict:
        """spot -> [コマごとの合計台数]（ふだん + くばる + extra）"""
        kc = self.kubaru_cars(day)
        tab = {}
        for s in self.w.spots:
            tab[s] = [self.w.baseline(s, day, i) * self.baseline_noise.get((s, i), 1.0) + kc[s][i]
                      + (extra[s][i] if extra else 0) for i in range(self.w.n_slots)]
        return tab

    def congestion(self, day: str) -> dict:
        """ライブ画面・ツール用の混み具合表"""
        tab = self.load_table(day)
        kc = self.kubaru_cars(day)
        rows = []
        for sid, s in self.w.spots.items():
            if s.cap <= 0 or not self.w.is_open(sid, day):
                continue                              # 駐車場がない場所・閉鎖中の場所は表に入れない（別に返す）
            rows.append({
                "spot": sid, "name": s.short, "cap": s.cap, "limit": round(self.w.limit(sid)),
                "cap_verified": s.cap_trust in ("official", "secondary", "operator"), "cap_trust": s.cap_trust,
                "parking_status": s.parking_status,
                "cells": [{"slot": fmt(self.w.slot_start(i)), "cars": round(tab[sid][i], 1),
                           "kubaru": int(kc[sid][i]), "util": round(tab[sid][i] / s.cap, 3)}
                          for i in range(self.w.n_slots)],
            })
        closed_today = [{"spot": sid, "name": s.short, "reason": (s.sources or {}).get("closed_months", "この時期は閉鎖")}
                        for sid, s in self.w.spots.items() if s.cap > 0 and not self.w.is_open(sid, day)]
        no_parking = [{"spot": sid, "name": s.short, "status": s.parking_status, "how_to_visit": s.alt_access,
                       "restrictions": [r["note"] + f"（{r['start']}〜{r['end']}）" for r in self.w.restrictions(sid, day)]}
                      for sid, s in self.w.spots.items() if s.cap <= 0]
        return {"day": day, "slots": [fmt(self.w.slot_start(i)) for i in range(self.w.n_slots)], "rows": rows,
                "no_parking": no_parking, "closed_today": closed_today,
                "note": "台数・上限はデモ用の仮の値。混み具合は予測で、実際の予約ではありません。"}

    # ---------------- 上限の判定
    def allowed(self, sid: str, i: int, wish: Wish, now_min: float | None) -> float:
        """この旅行者が、このコマで使ってよい台数の上限"""
        lim = self.w.limit(sid)
        if wish.priority:
            return lim
        peak = self.w.baseline(sid, wish.day, i) / self.w.spots[sid].cap >= 0.5
        released = (now_min is not None) and (self.w.slot_start(i) - now_min <= self.w.reserve_release)
        return lim * (1 - self.w.reserve) if (peak and not released) else lim

    def _now_min(self, day: str) -> float | None:
        n = now_jst()
        return n.hour * 60 + n.minute if n.date().isoformat() == day else None

    # ---------------- 1つの順番から予定を作る
    def _schedule(self, order: tuple, wish: Wish, tab: dict, now_min, allow_wait: bool = True):
        w = self.w
        t, here = wish.start, w.pos(wish.start_place)
        stops, travel_total, wait_total, peak_util, over = [], 0, 0, 0.0, False
        want = set(wish.interests)
        for sid in order:
            s = w.spots[sid]
            is_filler = sid not in wish.must and sid not in wish.likes and not (set(s.tags) & want)
            mv = w.travel(here, (s.lat, s.lon))
            arrive0 = t + mv
            best = None
            lim_wait = (MUST_WAIT if sid in wish.must else MAX_WAIT)[wish.time_flex]
            waits = range(0, lim_wait + 1, w.slot) if allow_wait else [0]
            for wt in waits:
                arr = arrive0 + wt
                if arr + s.stay > wish.end:
                    break
                if not w.can_park(sid, wish.day, arr, s.stay):
                    continue                           # 車両規制中・駐車場の時間外は、その時刻には入れない
                cells = w.slots_covering(arr, s.stay)
                if not cells:
                    break
                ok = all(tab[sid][i] + 1 <= self.allowed(sid, i, wish, now_min) for i in cells)
                util = max((tab[sid][i] + 1) / s.cap for i in cells)
                if is_filler and util > FILLER_HEADROOM:
                    ok = False                         # 待ち時間の行き先は、満杯近くまで詰めない
                comfy = util <= {"low": 0.7, "mid": 0.85, "high": 1.0}[wish.crowd]
                cand = (arr, wt, util, ok)
                if ok and comfy:
                    best = cand
                    break
                if ok and (best is None or not best[3] or util < best[2]):
                    best = cand
                elif best is None or (not best[3] and util < best[2]):
                    best = cand
            if best is None:
                if sid in wish.must:
                    return None
                continue
            arr, wt, util, ok = best
            if not ok and sid not in wish.must:
                continue                      # 上限を超える場所は、必須でなければ入れない
            over = over or not ok
            stops.append({"spot": sid, "name": s.name, "arrive": arr, "stay": s.stay, "travel": mv, "wait": wt,
                          "util": round(util, 3), "over_limit": not ok})
            travel_total += mv
            wait_total += wt
            peak_util = max(peak_util, util)
            t, here = arr + s.stay, (s.lat, s.lon)
        if any(m not in [x["spot"] for x in stops] for m in wish.must):
            return None
        return {"stops": stops, "travel": travel_total, "wait": wait_total, "peak_util": peak_util,
                "over": over, "end": t}

    def _score(self, plan: dict, wish: Wish, n_cands: int) -> dict:
        w = self.w
        visited = [x["spot"] for x in plan["stops"]]
        want = set(wish.interests)
        match = sum(1 for v in visited if (set(w.spots[v].tags) & want) or v in wish.likes or v in wish.must)
        target = max(1, min(4, n_cands))
        N = 0.5 * (1.0 if all(m in visited for m in wish.must) else 0) + 0.5 * min(1.0, match / target)
        D = max(0.0, 1.0 - plan["peak_util"])
        avail = max(60, wish.end - wish.start)
        T = max(0.0, 1.0 - (plan["travel"] + 2 * plan["wait"]) / avail)   # 何もしない待ちは移動より重く数える
        tags = set(itertools.chain.from_iterable(w.spots[v].tags for v in visited))
        E = min(1.0, len(tags) / 5)
        a, b, c, d = WEIGHTS[wish.crowd]
        total = a * N + b * D + c * T + d * E - (0.3 if plan["over"] else 0)
        plan["score"] = {"total": round(total, 3), "N": round(N, 2), "D": round(D, 2), "T": round(T, 2),
                         "E": round(E, 2)}
        return plan

    def candidates(self, wish: Wish, fast: bool = False, fillers: bool = True, tab: dict | None = None) -> list:
        """行き先の候補: 必須 + 名前を挙げた場所 + 興味ごとに1つ + 興味に合う場所（人気順）。
        必須の場所があるときは「待ち時間の行き先」を、全スポットの中から旅行者との相性と受け入れ余力で2つ選んで足す。"""
        w = self.w
        cands = [c for c in dict.fromkeys(wish.must + wish.likes) if w.car_ok(c, wish.day)]
        want = set(wish.interests)
        for tag in wish.interests:                     # 興味ごとに一番人気の場所を1つ
            best = max((s for s in w.spots.values() if tag in s.tags and w.car_ok(s.id, wish.day)
                        and not (set(s.tags) & set(wish.avoid))),
                       key=lambda s: s.popularity, default=None)
            if best and best.id not in cands and len(cands) < 6:
                cands.append(best.id)
        avoid = set(wish.avoid)
        scored = sorted((s for s in w.spots.values() if s.id not in cands and w.car_ok(s.id, wish.day)
                         and not (set(s.tags) & avoid)),
                        key=lambda s: (-len(set(s.tags) & want), -s.popularity))
        for s in scored:
            if len(cands) >= 6:
                break
            if want and not (set(s.tags) & want) and len(cands) >= 4:
                continue
            cands.append(s.id)
        if wish.must and fillers:
            cands = cands[:5] if fast else cands
            for f in self.wait_spots(wish, tab, exclude=cands, k=2):
                cands.append(f)
        return cands

    def wait_spots(self, wish: Wish, tab: dict | None, exclude: list, k: int = 2) -> list:
        """待ち時間の行き先を選ぶ。相性（興味・休憩向きか）− 旅行者の時間帯の混み具合（この人を足した後）"""
        w = self.w
        tab = tab or self.load_table(wish.day)
        lo, hi = max(0, w.slot_of(wish.start)), min(w.n_slots, w.slot_of(wish.end))
        want = set(wish.interests)
        scored = []
        for s in w.spots.values():
            if s.id in exclude or not w.car_ok(s.id, wish.day):
                continue
            if set(s.tags) & set(wish.avoid):
                continue                               # 避けたいことに当たる場所は、待ち時間の行き先にもしない
            fit = len(set(s.tags) & want) + (0.5 if set(s.tags) & REST_TAGS else 0)
            if fit == 0:
                continue                               # 興味がなく休憩にも向かない場所には送らない
            utils = [(tab[s.id][i] + 1) / s.cap for i in range(lo, hi)] or [1.0]
            room = sum(1 for u in utils if u <= FILLER_HEADROOM) / len(utils)   # 余裕のあるコマの割合
            scored.append((fit * 0.5 + room, s.id))
        return [sid for _, sid in sorted(scored, reverse=True)[:k]]

    def naive_plan(self, wish: Wish, tab: dict | None = None) -> dict:
        """いつもの回り方: 有名な順に、待たずに回る（比較用）"""
        tab = tab or self.load_table(wish.day)
        cands = self.candidates(wish, fillers=False)
        must = sorted([c for c in cands if c in wish.must], key=lambda c: -self.w.spots[c].popularity)
        rest = [c for c in cands if c not in wish.must]
        order, here = list(must), self.w.pos(wish.start_place)
        if order:
            here = self.w.pos(order[-1])
        while rest:                                    # 残りは近い順
            nxt = min(rest, key=lambda c: self.w.travel(here, self.w.pos(c)))
            order.append(nxt)
            rest.remove(nxt)
            here = self.w.pos(nxt)
        t, here, stops, peak = wish.start, self.w.pos(wish.start_place), [], 0.0
        travel = 0
        for sid in order:
            s = self.w.spots[sid]
            mv = self.w.travel(here, (s.lat, s.lon))
            arr = t + mv
            if arr + s.stay > wish.end:
                break
            if not self.w.can_park(sid, wish.day, arr, s.stay):
                continue
            cells = self.w.slots_covering(arr, s.stay)
            util = max(((tab[sid][i] + 1) / s.cap for i in cells), default=0)
            stops.append({"spot": sid, "name": s.name, "arrive": arr, "stay": s.stay, "travel": mv, "wait": 0,
                          "util": round(util, 3), "over_limit": any(tab[sid][i] + 1 > s.cap for i in cells)})
            peak = max(peak, util)
            travel += mv
            t, here = arr + s.stay, (s.lat, s.lon)
        return {"stops": stops, "travel": travel, "wait": 0, "peak_util": peak, "over": False, "end": t}

    def make_plans(self, wish: Wish, tab: dict | None = None, now_min="auto", k: int = 3, fast: bool = False) -> list:
        tab = tab or self.load_table(wish.day)
        if now_min == "auto":
            now_min = self._now_min(wish.day)
        cands = self.candidates(wish, fast=fast, tab=tab)
        must = [c for c in cands if c in wish.must]
        others = [c for c in cands if c not in wish.must]
        plans = []
        for r in range(min(4 if len(others) <= 5 else 3, len(others)), -1, -1):
            for sub in itertools.combinations(others, r):
                for order in itertools.permutations(must + list(sub)):
                    p = self._schedule(order, wish, tab, now_min)
                    if p and p["stops"]:
                        plans.append(self._score(p, wish, len(cands)))
        cap = PACE_STOPS.get(wish.pace, 5)
        plans = [p for p in plans if len(p["stops"]) <= cap] or plans
        if not plans:
            return []
        picks, seen = [], set()

        def add(p, label, why):
            key = tuple((x["spot"], x["arrive"]) for x in p["stops"])
            if key in seen:
                return
            seen.add(key)
            q = dict(p)
            q["label"], q["why"] = label, why
            picks.append(q)

        top = max(plans, key=lambda p: p["score"]["total"])
        add(top, "おすすめ", "希望・混雑・移動のバランスが一番よい案")
        plans = [p for p in plans if len(p["stops"]) >= max(1, len(top["stops"]) - 1)]   # 極端に少ない案は出さない
        add(max(plans, key=lambda p: (p["score"]["N"], p["score"]["total"])), "行きたい場所を優先",
            "興味に合う場所をできるだけ多く回る案")
        add(max(plans, key=lambda p: (p["score"]["D"], p["score"]["total"])), "混雑をしっかり避ける",
            "どの場所も空いている時間に着く案")
        add(max(plans, key=lambda p: (p["score"]["T"], p["score"]["total"])), "移動を少なく", "運転と待ち時間が一番短い案")
        return picks[:k]

    # ---------------- 表示用に整える
    def describe(self, p: dict, wish: Wish) -> dict:
        w = self.w
        stops = []
        for x in p["stops"]:
            s = w.spots[x["spot"]]
            tips = []
            if x["wait"] >= 30:
                near = min((o for o in ("birke", "onsen") if o not in [y["spot"] for y in p["stops"]]),
                           key=lambda o: w.travel((s.lat, s.lon), w.pos(o)), default=None)
                tips.append(f"{x['wait']}分あとにずらして混雑を避けます"
                            + (f"（その間は{w.spots[near].short}で休憩もおすすめ）" if near else ""))
            if x["over_limit"]:
                tips.append("この場所はどの時間も上限に近く、混雑が予想されます")
            if s.note:
                tips.append(s.note)
            if s.cap_trust not in ("official", "secondary", "operator"):
                tips.append("この駐車場の台数は未確認のため、混み具合の予測は仮の値です")
            stops.append({"spot": x["spot"], "name": s.name, "arrive": fmt(x["arrive"]),
                          "leave": fmt(x["arrive"] + x["stay"]), "drive_min": x["travel"],
                          "crowd": crowd_word(x["util"]), "util": x["util"], "tips": tips})
        return {"label": p.get("label", ""), "why": p.get("why", ""), "stops": stops,
                "drive_min": p["travel"], "shift_min": p["wait"], "finish": fmt(p["end"]),
                "busiest": crowd_word(p["peak_util"]), "score": p.get("score", {})}

    # ---------------- 窓口の操作
    def get_options(self, wish: Wish, agent: str = "ai") -> dict:
        closed = [x for x in wish.must + wish.likes if not self.w.is_open(x, wish.day)]
        no_car = [x for x in wish.must + wish.likes if x not in closed and not self.w.car_ok(x, wish.day)]
        drop = closed + no_car
        if drop:                                     # 閉鎖中・車で行けない場所は外して、そのことと行き方を伝える
            wish.must = [x for x in wish.must if x not in drop]
            wish.likes = [x for x in wish.likes if x not in drop]
        tab = self.load_table(wish.day)
        plans = self.make_plans(wish, tab)
        naive = self.naive_plan(wish, tab)
        oid = "O-" + uuid.uuid4().hex[:6]
        self.offers[oid] = {"id": oid, "wish": wish.__dict__, "plans": plans,
                            "expires_at": time.time() + self.w.offer_minutes * 60}
        self.count(wish.day, [x["spot"] for p in plans for x in p["stops"]], "recommended")
        self.log("offer", f"{agent} が候補をもらいました（{len(plans)}案・{wish.label()[:3]}）")
        out = {
            "offer_id": oid, "day": wish.day, "slot_class": wish.label(),
            "plans": [dict(self.describe(p, wish), no=n + 1) for n, p in enumerate(plans)],
            "usual_route": {
                "text": "いつもの回り方（有名な順に、待たずに回る）の場合",
                "stops": [{"name": x["name"], "arrive": fmt(x["arrive"]), "crowd": crowd_word(x["util"])}
                          for x in naive["stops"]],
                "busiest": crowd_word(naive["peak_util"]),
            },
            "preferences_used": {
                "must_visit": [self.w.spots[x].short for x in wish.must],
                "want_to_visit": [self.w.spots[x].short for x in wish.likes],
                "interests": wish.interests, "avoid": wish.avoid, "pace": wish.pace,
                "crowd_tolerance": wish.crowd, "time_flexibility": wish.time_flex,
                "source": "本人が言った" if wish.pref_source == "stated" else "AIが普段の会話から推測（本人の確認が必要）",
            },
            "next": f"旅行者が選んだら hold_plan(offer_id='{oid}', plan_no=番号) で15分仮押さえ、了承後に confirm_plan。",
            "note": "混み具合はデモ用の仮データからの予測です。施設の予約ではありません。",
        }
        if no_car:
            out["no_car_access"] = [{"name": self.w.spots[x].name,
                                     "reason": self.w.raw.get("parking_status_labels", {}).get(self.w.spots[x].parking_status, ""),
                                     "how_to_visit": self.w.spots[x].alt_access,
                                     "restrictions_today": [r["note"] + f"（{r['start']}〜{r['end']}）" for r in self.w.restrictions(x, wish.day)]}
                                    for x in no_car]
            out["no_car_message"] = (f"{'・'.join(self.w.spots[x].name for x in no_car)} は駐車場がないため、車の予定には入れていません。"
                                     "行き方は no_car_access を見てください。")
        if closed:
            out["closed"] = [self.w.spots[x].name for x in closed]
            out["closed_message"] = f"{'・'.join(out['closed'])} はこの時期は閉鎖のため、予定から外しました。"
        if not plans:
            out["message"] = "条件に合う予定が作れませんでした。時間帯を広げるか、必須の場所を減らしてください。"
        return out

    def hold(self, offer_id: str, plan_no: int, agent: str = "ai") -> dict:
        o = self.offers.get(offer_id)
        if not o:
            return {"ok": False, "error": "offer_expired", "message": "候補の期限が切れました。get_options からやり直してください。"}
        if not (1 <= plan_no <= len(o["plans"])):
            return {"ok": False, "error": "bad_plan_no", "message": f"plan_no は 1〜{len(o['plans'])} で指定してください。"}
        wish = Wish(**o["wish"])
        plan = o["plans"][plan_no - 1]
        tab = self.load_table(wish.day)
        now_min = self._now_min(wish.day)
        full = [x["name"] for x in plan["stops"] if not x["over_limit"] and any(
            tab[x["spot"]][i] + 1 > self.allowed(x["spot"], i, wish, now_min)
            for i in self.w.slots_covering(x["arrive"], x["stay"]))]
        if full:
            alts = self.make_plans(wish, tab)
            oid = "O-" + uuid.uuid4().hex[:6]
            self.offers[oid] = {"id": oid, "wish": wish.__dict__, "plans": alts,
                                "expires_at": time.time() + self.w.offer_minutes * 60}
            self.log("full", f"{'・'.join(full)} が埋まったため代わりの候補を出しました")
            return {"ok": False, "error": "slot_taken",
                    "message": f"{'・'.join(full)} の枠がほかの人で埋まりました。代わりの候補です。",
                    "alternatives": {"offer_id": oid,
                                     "plans": [dict(self.describe(p, wish), no=n + 1) for n, p in enumerate(alts)]}}
        hid = "H-" + uuid.uuid4().hex[:8]
        self.bookings[hid] = {"id": hid, "day": wish.day, "status": "held", "agent": agent, "wish": wish.__dict__,
                              "priority": wish.priority, "stops": [dict(x) for x in plan["stops"]],
                              "created": time.time(), "expires_at": time.time() + self.w.hold_minutes * 60}
        self.count(wish.day, [x["spot"] for x in plan["stops"]], "selected")
        self.log("hold", f"{agent} が仮押さえ: " + " → ".join(self.w.spots[x['spot']].short + fmt(x['arrive'])
                                                         for x in plan["stops"]), id=hid)
        self.save()
        return {"ok": True, "hold_id": hid, "status": "held", "expires_in_min": self.w.hold_minutes,
                "plan": self.describe(plan, wish),
                "next": f"旅行者が了承したら confirm_plan(hold_id='{hid}')。{self.w.hold_minutes}分で自動的に枠へ戻ります。"}

    def confirm(self, hold_id: str) -> dict:
        self._expire()
        b = self.bookings.get(hold_id)
        if not b:
            return {"ok": False, "error": "not_found", "message": "その番号の仮押さえはありません。"}
        if b["status"] == "expired":
            return {"ok": False, "error": "expired", "message": "仮押さえの期限が切れました。get_options からやり直してください。"}
        if b["status"] == "cancelled":
            return {"ok": False, "error": "cancelled", "message": "取り消し済みです。"}
        b["status"] = "confirmed"
        self.count(b["day"], [x["spot"] for x in b["stops"] if not x.get("done")], "confirmed")
        self.log("confirm", f"{hold_id} を確定しました", id=hold_id)
        self.save()
        return {"ok": True, "hold_id": hold_id, "status": "confirmed",
                "message": "予定を確定しました。当日遅れたら replan で組み直せます。"}

    def cancel(self, hold_id: str) -> dict:
        b = self.bookings.get(hold_id)
        if not b:
            return {"ok": False, "error": "not_found", "message": "その番号の予定はありません。"}
        b["status"] = "cancelled"
        self.log("cancel", f"{hold_id} を取り消し、枠を戻しました", id=hold_id)
        self.save()
        return {"ok": True, "hold_id": hold_id, "status": "cancelled"}

    def replan(self, hold_id: str, now: str = "", delay_minutes: int = 0, skip: list | None = None) -> dict:
        """当日の組み直し: 今の時刻（または遅れ）から、まだ行っていない場所を組み直して押さえ直す"""
        self._expire()
        b = self.bookings.get(hold_id)
        if not b or b["status"] not in ("held", "confirmed"):
            return {"ok": False, "error": "not_active", "message": "有効な予定が見つかりません。"}
        skip = set(skip or [])
        wish = Wish(**b["wish"])
        future = [x for x in b["stops"] if not x.get("done")]
        if now:
            t_now = hm(now)
        else:
            t_now = (future[0]["arrive"] - future[0]["travel"] if future else wish.start) + delay_minutes
        done = [x for x in b["stops"] if x.get("done") or x["arrive"] + x["stay"] <= t_now]
        for x in done:
            x["done"] = True
        remaining = [x["spot"] for x in b["stops"] if not x.get("done") and x["spot"] not in skip]
        if not remaining:
            return {"ok": True, "message": "残りの予定はありません。", "hold_id": hold_id}
        last = done[-1]["spot"] if done else wish.start_place
        old_status = b["status"]
        b["status"] = "replanning"                    # 自分の台数を外して計算する
        tab = self.load_table(wish.day)
        sub = Wish(**{**wish.__dict__, "start": t_now, "start_place": last,
                      "must": [m for m in wish.must if m in remaining],
                      "likes": [r for r in remaining if r not in wish.must]})
        best = None
        for order in itertools.permutations(remaining):
            p = self._schedule(order, sub, tab, self._now_min(wish.day))
            if p and p["stops"]:
                p = self._score(p, sub, len(remaining))
                if best is None or (len(p["stops"]), p["score"]["total"]) > (len(best["stops"]), best["score"]["total"]):
                    best = p
        if not best:
            b["status"] = old_status
            return {"ok": False, "error": "no_plan", "message": "残りの時間では組み直せませんでした。"}
        b["stops"] = done + best["stops"]
        b["status"] = old_status
        dropped = [self.w.spots[r].short for r in remaining if r not in [x["spot"] for x in best["stops"]]]
        self.log("replan", f"{hold_id} を {fmt(t_now)} から組み直しました", id=hold_id)
        self.save()
        return {"ok": True, "hold_id": hold_id, "status": old_status, "from": fmt(t_now),
                "plan": self.describe(best, sub), "dropped": dropped,
                "message": "組み直しました" + (f"（時間が足りず外した場所: {'・'.join(dropped)}）" if dropped else "")}

    def report_visit(self, hold_id: str, spot_id: str) -> dict:
        """旅行者が実際に着いたことを記録する（確定数と実訪問数を分けるため）"""
        b = self.bookings.get(hold_id)
        if not b or b["status"] not in ("held", "confirmed"):
            return {"ok": False, "error": "not_active", "message": "有効な予定が見つかりません。"}
        n = now_jst()
        hit = next((x for x in b["stops"] if x["spot"] == spot_id), None)
        if hit is None:
            return {"ok": False, "error": "not_in_plan", "message": "予定に入っていない場所です。"}
        hit["visited_at"] = n.strftime("%H:%M")
        hit["visited_late_min"] = int(n.hour * 60 + n.minute - hit["arrive"]) if b["day"] == n.date().isoformat() else None
        self.count(b["day"], [spot_id], "visited")
        self.log("visit", f"{hold_id} が{self.w.spots[spot_id].short}に着きました", id=hold_id)
        self.save()
        return {"ok": True, "spot": self.w.spots[spot_id].name, "visited_at": hit["visited_at"],
                "planned": fmt(hit["arrive"]), "late_min": hit["visited_late_min"]}

    def summary(self) -> dict:
        self._expire()
        rows = []
        for b in sorted(self.bookings.values(), key=lambda b: -b["created"])[:30]:
            rows.append({"id": b["id"], "status": b["status"], "agent": b["agent"], "priority": b["priority"],
                         "route": " → ".join(f"{self.w.spots[x['spot']].short} {fmt(x['arrive'])}" for x in b["stops"])})
        return {"bookings": rows, "events": self.events[-30:][::-1]}


def crowd_word(u: float) -> str:
    if u < 0.5:
        return f"空いている（{round(u * 100)}%）"
    if u < 0.75:
        return f"ふつう（{round(u * 100)}%）"
    if u < 0.9:
        return f"やや混雑（{round(u * 100)}%）"
    if u <= 1.0:
        return f"混雑（{round(u * 100)}%）"
    return f"満車をこえる（{round(u * 100)}%）"
