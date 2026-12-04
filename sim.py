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


def plans_day(wishes: list) -> str:
    return wishes[0].day


def _metrics(world: World, real_base: dict, users: dict, plans: list, wishes: list) -> dict:
    total = {s: [real_base[s][i] + users[s][i] for i in range(world.n_slots)] for s in world.spots if world.spots[s].cap > 0 and world.is_open(s, plans_day(wishes))}
    util = {s: [total[s][i] / world.spots[s].cap for i in range(world.n_slots)] for s in total}
    over_cells = sum(1 for s in util for u in util[s] if u >= 1.0)       # 満車（100%以上）のコマ数
    over_cars = sum(max(0.0, total[s][i] - world.spots[s].cap) for s in total for i in range(world.n_slots))
    peak = max(max(v) for v in util.values())
    must_ok = sum(1 for p, w in zip(plans, wishes)
                  if all(m in [x["spot"] for x in p] for m in w.must if world.car_ok(m, w.day))) / len(wishes)
    comfy = [1 if util[x["spot"]][world.slot_of(x["arrive"])] <= 0.85 else 0 for p in plans for x in p if x["spot"] in util]
    # 満車に当たった組: 滞在中のどれかのコマで利用率100%以上（空きがない）だった組
    hit_full = sum(1 for p in plans if any(util[x["spot"]][i] >= 1.0
                                           for x in p if x["spot"] in util
                                           for i in world.slots_covering(x["arrive"], x["stay"])))
    over_by_spot = {world.spots[s].short: round(sum(max(0.0, total[s][i] - world.spots[s].cap) for i in range(world.n_slots)))
                    for s in total}
    drive = sum(sum(x["travel"] for x in p) for p in plans) / len(plans)
    visits = sum(len(p) for p in plans) / len(plans)
    return {
        "peak_util": round(peak, 3),
        "over_cells": over_cells,
        "over_hours": round(over_cells * world.slot / 60, 1),
        "over_cars": round(over_cars),               # 30分コマごとの超過台数の累計（延べ。実際の車の台数ではない）
        "hit_full_groups": hit_full,                 # 満車をこえた駐車場に着いた組の数（実際の組数）
        "over_by_spot": over_by_spot,
        "must_rate": round(must_ok, 3),
        "comfy_rate": round(sum(comfy) / max(1, len(comfy)), 3),
        "avg_drive_min": round(drive),
        "avg_spots": round(visits, 2),
        "peak_by_spot": {world.spots[s].short: round(max(util[s]), 3) for s in total},
        "util": {world.spots[s].short: [round(u, 3) for u in util[s]] for s in total},
    }


def run(n: int = 200, day: str | None = None, seed: int = 0, noise: float = 0.15, accept_scale: float = 1.0,
        accept: float | None = None, adoption: float = 1.0) -> dict:
    """1日分のシミュレーション。

    adoption（利用率）: 観光客のうち、くばるAIを使う割合。使わない人はいつもの回り方で動く
    accept（受諾率）  : くばるを使った人のうち、提案を受け入れる割合（Noneなら時間の柔軟性ごとの値）
    → 利用率と受諾率は別の変数として扱う（受諾率を変えても、使わない人の数は変わらない）

    くばるが知っているのは「提案を受け入れて確定した人」だけ。
    使わない人の分は、別の乱数のたねで作った仮想旅行者の動きから推定して予測に入れる（当日の答えは使わない）。
    提案を断った人がどこへ行ったかは知らない（上限の安全の余裕で吸収する想定）。"""
    world = World()
    day = day or date.today().isoformat()
    rnd = random.Random(seed + 1)
    rnd_use = random.Random(seed + 7)               # 利用する人の抽選（受諾の抽選とは別の乱数）
    wishes = make_travelers(n, day, seed)
    # 実際のふだんの来訪（予測から±noise ずれる）
    factor = {(s, i): 1 + rnd.uniform(-noise, noise) for s in world.spots for i in range(world.n_slots)}
    real_base = {s: [world.baseline(s, day, i) * factor[(s, i)] for i in range(world.n_slots)] for s in world.spots}

    # A: いつもの回り方（全員がくばるを使わない）
    win_a = Window(world)
    users_a = {s: [0.0] * world.n_slots for s in world.spots}
    plans_a = []
    for wsh in wishes:
        tab = {s: [real_base[s][i] + users_a[s][i] for i in range(world.n_slots)] for s in world.spots}
        p = win_a.naive_plan(wsh, tab)["stops"]
        _add(world, users_a, p)
        plans_a.append(p)

    # くばるを使わない人の分の推定値: 別の乱数のたねで作った仮想旅行者の、いつもの回り方 ×（1 − 利用率）
    hist_w = make_travelers(n, day, seed + 1000)
    hist = {s: [0.0] * world.n_slots for s in world.spots}
    win_h = Window(world)
    for wsh in hist_w:
        tab = {s: [world.baseline(s, day, i) + hist[s][i] for i in range(world.n_slots)] for s in world.spots}
        _add(world, hist, win_h.naive_plan(wsh, tab)["stops"])
    non_user_est = {s: [(1.0 - adoption) * hist[s][i] for i in range(world.n_slots)] for s in world.spots}

    # B: くばるAI導入後（使う人は問い合わせ順がばらばら）
    is_user = [rnd_use.random() < adoption for _ in range(n)]
    win_b = Window(world)
    users_b = {s: [0.0] * world.n_slots for s in world.spots}        # 実際に止まる台数（全員）
    known_b = {s: [0.0] * world.n_slots for s in world.spots}        # くばるが知っている台数（確定した人だけ）
    plans_b = [None] * n
    accepted = 0
    for k in range(n):                                  # 使わない人は最初から、いつもの回り方で動く
        if not is_user[k]:
            plans_b[k] = plans_a[k]
            _add(world, users_b, plans_a[k])
    order = [k for k in range(n) if is_user[k]]
    rnd.shuffle(order)
    for k in order:
        wsh = wishes[k]
        tab = {s: [world.baseline(s, day, i) + known_b[s][i] + non_user_est[s][i]
                   for i in range(world.n_slots)] for s in world.spots}
        plans = win_b.make_plans(wsh, tab, now_min=None, k=1, fast=True)
        prob = accept if accept is not None else min(1.0, ACCEPT[wsh.time_flex] * accept_scale)
        if plans and rnd.random() < prob:
            p = plans[0]["stops"]
            accepted += 1
            _add(world, known_b, p)
        else:
            p = plans_a[k]                              # 断った人は、いつもの回り方のまま動く
        _add(world, users_b, p)
        plans_b[k] = p

    a = _metrics(world, real_base, users_a, plans_a, wishes)
    b = _metrics(world, real_base, users_b, plans_b, wishes)
    # 二次混雑: Aでは満車をこえていなかったのに、Bで新しく満車をこえたコマ（誘導先に混雑を移していないか）
    b["new_over_cells"] = sum(1 for sp in a["util"] for i, u in enumerate(b["util"][sp]) if u >= 1.0 and a["util"][sp][i] < 1.0)
    b["new_over_spots"] = sorted({sp for sp in a["util"] for i, u in enumerate(b["util"][sp]) if u >= 1.0 and a["util"][sp][i] < 1.0})
    a["new_over_cells"], a["new_over_spots"] = 0, []
    return {
        "n": n, "day": day, "seed": seed, "noise": noise,
        "adoption": adoption, "accept": accept,
        "users": sum(is_user), "accepted": accepted,
        "accepted_rate": round(accepted / max(1, sum(is_user)), 3),     # 使った人のうち受け入れた割合
        "slots": [f"{(world.slot_start(i)) // 60:02d}:{(world.slot_start(i)) % 60:02d}" for i in range(world.n_slots)],
        "A": a, "B": b,
        "note": "仮データによる試算です。現実の混雑緩和を実証したものではありません。",
    }


KEYS = ("peak_util", "over_hours", "over_cars", "hit_full_groups", "must_rate", "comfy_rate", "avg_drive_min", "avg_spots",
        "new_over_cells")


def sensitivity(n: int = 150, day: str = "2026-12-07", runs: int = 2) -> dict:
    """受諾率と予測誤差を変えて、効果がどこまで仮定に依存するかを見る（感度分析）"""
    rows = []
    for acc in (0.1, 0.3, 0.5, 0.7, 0.9):
        rows.append(_sens_row(n, day, runs, acc, 0.15))
    for nz in (0.0, 0.3):
        rows.append(_sens_row(n, day, runs, 0.7, nz))
    return {"n": n, "day": day, "runs": runs, "rows": rows,
            "note": "同じ旅行者集団・同じ初期条件で、受諾率（全員共通）と予測誤差だけを変えた結果。仮データによる試算。"}


def _sens_row(n, day, runs, acc, nz):
    rs = [run(n, day, seed, noise=nz, accept=acc) for seed in range(runs)]
    avg = lambda k, m: round(sum(r[k][m] for r in rs) / len(rs), 3)
    return {"accept": acc, "noise": nz,
            "A_over_cars": avg("A", "over_cars"), "B_over_cars": avg("B", "over_cars"),
            "A_peak": avg("A", "peak_util"), "B_peak": avg("B", "peak_util"),
            "A_comfy": avg("A", "comfy_rate"), "B_comfy": avg("B", "comfy_rate"),
            "A_drive": avg("A", "avg_drive_min"), "B_drive": avg("B", "avg_drive_min"),
            "B_new_over_cells": avg("B", "new_over_cells"),
            "A_hit": avg("A", "hit_full_groups"), "B_hit": avg("B", "hit_full_groups")}


def run_many(n: int = 150, day: str | None = None, runs: int = 3, adoption: float = 0.5) -> dict:
    """乱数のたねを変えて複数回まわし、平均と範囲を出す（技術設計書 8-6）。ヒートマップは1回目のもの"""
    results = [run(n, day, seed, adoption=adoption) for seed in range(runs)]
    out = dict(results[0])
    out["runs"] = runs
    for k in ("A", "B"):
        out[k] = dict(results[0][k])
        out[k]["range"] = {}
        for m in KEYS:
            vals = [r[k][m] for r in results]
            out[k][m] = round(sum(vals) / len(vals), 3)
            out[k]["range"][m] = [min(vals), max(vals)]
    out["accepted_rate"] = round(sum(r["accepted_rate"] for r in results) / runs, 3)
    return out


if __name__ == "__main__":
    import json, sys
    if len(sys.argv) > 1 and sys.argv[1] == "sensitivity":
        days = {"weekday": "2026-12-07", "weekend": "2026-12-05"}
        which = sys.argv[2] if len(sys.argv) > 2 else "weekday"
        res = sensitivity(day=days[which])
        res["label"] = "平日" if which == "weekday" else "土日"
        open(f"sensitivity_{which}.json", "w", encoding="utf-8").write(json.dumps(res, ensure_ascii=False, indent=1))
        for r in res["rows"]:
            print(r)
        sys.exit()
    r = run(200, "2026-12-05")
    for k in ("A", "B"):
        m = r[k]
        print(k, {x: m[x] for x in ("peak_util", "over_cells", "over_hours", "over_cars", "must_rate", "comfy_rate",
                                   "avg_drive_min", "avg_spots")})
        print("  ", m["peak_by_spot"])
    print("accepted", r["accepted_rate"])
