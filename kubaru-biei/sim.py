"""導入前後のシミュレーション

A. いつもの回り方: 旅行者は有名な順に、混雑を気にせず回る。
B. くばるAI導入後: 旅行者は問い合わせ順にくばるへ聞き、提案を受け入れる確率で従う（従わない人はAと同じ動き）。
   必要度で配るので、「絶対に行きたい・時間を動かせない」人が優先枠を使える。

どちらも、ふだんの来訪（くばるを使わない人）の上に仮想旅行者を足す。
ふだんの来訪は「予測」と「実際」がずれる（±15%）。くばるは予測しか知らない。
結果は仮データによる試算で、現実の混雑緩和を実証したものではない。
"""
from __future__ import annotations

import random
from datetime import date

from engine import ACCEPT, Window, Wish, World, hm

PERSONAS = [
    # name, 割合, 必須, 興味, 混雑許容, 時間の柔軟性
    ("景色を楽しむ", 0.30, ["aoiike"], ["景色", "写真"], "low", "high"),
    ("食事・カフェ", 0.15, [], ["カフェ", "食事", "休憩"], "mid", "mid"),
    ("有名スポット巡り", 0.25, ["aoiike", "kenmary"], ["写真", "景色"], "high", "low"),
    ("写真好き", 0.15, ["kenmary"], ["写真", "景色"], "mid", "mid"),
    ("温泉と滝", 0.15, ["aoiike"], ["温泉", "滝"], "mid", "high"),
]


def make_travelers(n: int, day: str, seed: int = 0) -> list[Wish]:
    rnd = random.Random(seed)
    out = []
    for _ in range(n):
        p = rnd.choices(PERSONAS, weights=[x[1] for x in PERSONAS])[0]
        start = rnd.choice([hm("08:30"), hm("09:00"), hm("09:30"), hm("09:30"), hm("10:00"), hm("10:00"),
                            hm("10:30"), hm("11:00"), hm("12:00"), hm("13:00")])
        dur = rnd.choice([240, 300, 360, 420])
        out.append(Wish(day=day, start=start, end=min(hm("18:00"), start + dur),
                        start_place=rnd.choice(["biei_station", "biei_station", "shirogane", "asahikawa_airport"]),
                        must=list(p[2]), interests=list(p[3]), crowd=p[4], time_flex=p[5], request=p[0]))
    return out


def _add(world: World, table: dict, stops: list):
    for st in stops:
        for i in world.slots_covering(st["arrive"], st["stay"]):
            table[st["spot"]][i] += 1


def _metrics(world: World, real_base: dict, users: dict, plans: list, wishes: list) -> dict:
    total = {s: [real_base[s][i] + users[s][i] for i in range(world.n_slots)] for s in world.spots}
    util = {s: [total[s][i] / world.spots[s].cap for i in range(world.n_slots)] for s in world.spots}
    over_cells = sum(1 for s in util for u in util[s] if u > 1.0)
    over_cars = sum(max(0.0, total[s][i] - world.spots[s].cap) for s in total for i in range(world.n_slots))
    peak = max(max(v) for v in util.values())
    must_ok = sum(1 for p, w in zip(plans, wishes) if all(m in [x["spot"] for x in p] for m in w.must)) / len(wishes)
    comfy = [1 if util[x["spot"]][world.slot_of(x["arrive"])] <= 0.85 else 0 for p in plans for x in p]
    drive = sum(sum(x["travel"] for x in p) for p in plans) / len(plans)
    visits = sum(len(p) for p in plans) / len(plans)
    return {
        "peak_util": round(peak, 3),
        "over_cells": over_cells,
        "over_hours": round(over_cells * world.slot / 60, 1),
        "over_cars": round(over_cars),
        "must_rate": round(must_ok, 3),
        "comfy_rate": round(sum(comfy) / max(1, len(comfy)), 3),
        "avg_drive_min": round(drive),
        "avg_spots": round(visits, 2),
        "peak_by_spot": {world.spots[s].short: round(max(util[s]), 3) for s in world.spots},
        "util": {world.spots[s].short: [round(u, 3) for u in util[s]] for s in world.spots},
    }


def run(n: int = 200, day: str | None = None, seed: int = 0, noise: float = 0.15, accept_scale: float = 1.0) -> dict:
    world = World()
    day = day or date.today().isoformat()
    rnd = random.Random(seed + 1)
    wishes = make_travelers(n, day, seed)
    # 実際のふだんの来訪（予測から±noise ずれる）
    factor = {(s, i): 1 + rnd.uniform(-noise, noise) for s in world.spots for i in range(world.n_slots)}
    real_base = {s: [world.baseline(s, day, i) * factor[(s, i)] for i in range(world.n_slots)] for s in world.spots}

    # A: いつもの回り方
    win_a = Window(world)
    users_a = {s: [0.0] * world.n_slots for s in world.spots}
    plans_a = []
    for wsh in wishes:
        tab = {s: [real_base[s][i] + users_a[s][i] for i in range(world.n_slots)] for s in world.spots}
        p = win_a.naive_plan(wsh, tab)["stops"]
        _add(world, users_a, p)
        plans_a.append(p)

    # B: くばるAI導入後（問い合わせ順はばらばら）
    win_b = Window(world)
    users_b = {s: [0.0] * world.n_slots for s in world.spots}
    plans_b = [None] * n
    accepted = 0
    order = list(range(n))
    rnd.shuffle(order)
    for k in order:
        wsh = wishes[k]
        # くばるが見るのは「予測のふだん + くばる経由で配った人 + 従わなかった人」
        tab = {s: [world.baseline(s, day, i) + users_b[s][i] for i in range(world.n_slots)] for s in world.spots}
        plans = win_b.make_plans(wsh, tab, now_min=None, k=1)
        if plans and rnd.random() < min(1.0, ACCEPT[wsh.time_flex] * accept_scale):
            p = plans[0]["stops"]
            accepted += 1
        else:
            p = win_b.naive_plan(wsh, tab)["stops"]
        _add(world, users_b, p)
        plans_b[k] = p

    a = _metrics(world, real_base, users_a, plans_a, wishes)
    b = _metrics(world, real_base, users_b, plans_b, wishes)
    return {
        "n": n, "day": day, "seed": seed, "noise": noise,
        "accepted_rate": round(accepted / n, 3),
        "slots": [f"{(world.slot_start(i)) // 60:02d}:{(world.slot_start(i)) % 60:02d}" for i in range(world.n_slots)],
        "A": a, "B": b,
        "note": "仮データによる試算です。現実の混雑緩和を実証したものではありません。",
    }


if __name__ == "__main__":
    import json
    r = run(200, "2026-12-05")
    for k in ("A", "B"):
        m = r[k]
        print(k, {x: m[x] for x in ("peak_util", "over_cells", "over_hours", "over_cars", "must_rate", "comfy_rate",
                                   "avg_drive_min", "avg_spots")})
        print("  ", m["peak_by_spot"])
    print("accepted", r["accepted_rate"])
