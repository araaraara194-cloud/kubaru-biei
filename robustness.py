"""検証をまとめて1回で実行し、ライブ画面と発表で使う数字をすべて results.json に出す。

1つの実行の中で、次をすべて同じ乱数のたね（10通り）で計算する。
  main         基本条件（利用率50%・受諾率は時間の柔軟性ごと・予測のはずれ±15%）
  noise        基本条件で、予測のはずれだけを 0 / 15 / 30% に変える
  grid         受諾率 30/50/70% × 利用率 10/30/50/70%（予測のはずれ±15%）
  sensitivity  利用率50%で、受諾率だけを 10/30/50/70/90% に変える
  secondary    二次混雑（Aでは満車でなかったのにBで満車になったコマ）の場所・時刻・条件をすべて

「満車」= 利用率100%以上（空きがない）。「満車に当たった組」= 滞在中のどれかのコマが満車だった組。

使い方: python robustness.py [並列数]   → results.json
"""
from __future__ import annotations

import json
import statistics as st
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

import sim

DAYS = {"平日": "2026-12-07", "土日": "2026-12-05"}
N = 150
SEEDS = list(range(10))
MAIN = {"adoption": 0.5, "accept": None, "noise": 0.15}
NOISES = (0.0, 0.15, 0.3)
GRID_ACCEPT = (0.3, 0.5, 0.7)
GRID_ADOPTION = (0.1, 0.3, 0.5, 0.7)
SENS_ACCEPT = (0.1, 0.3, 0.5, 0.7, 0.9)
METRICS = ("hit_full_groups", "over_cars", "over_hours", "peak_util", "comfy_rate", "must_rate", "avg_drive_min",
           "avg_spots", "new_over_cells")


def _one(args):
    label, day, seed, adoption, accept, noise = args
    r = sim.run(N, day, seed, noise=noise, accept=accept, adoption=adoption)
    events = []
    for sp in r["A"]["util"]:
        for i, u in enumerate(r["B"]["util"][sp]):
            if u >= 1.0 and r["A"]["util"][sp][i] < 1.0:
                events.append({"spot": sp, "time": r["slots"][i], "B_util": u, "A_util": r["A"]["util"][sp][i]})
    return {"key": (label, adoption, accept, noise), "seed": seed,
            "A": {m: r["A"][m] for m in METRICS}, "B": {m: r["B"][m] for m in METRICS},
            "users": r["users"], "accepted": r["accepted"], "secondary": events,
            "heat": {"A": r["A"]["util"], "B": r["B"]["util"], "slots": r["slots"]} if seed == 0 else None}


def _summ(rows, side, m):
    v = [x[side][m] for x in rows]
    return {"mean": round(st.mean(v), 3), "sd": round(st.pstdev(v), 3), "min": min(v), "max": max(v)}


def _block(rows):
    return {"runs": len(rows),
            "A": {m: _summ(rows, "A", m) for m in METRICS},
            "B": {m: _summ(rows, "B", m) for m in METRICS},
            "users_mean": round(st.mean(r["users"] for r in rows), 1),
            "accepted_mean": round(st.mean(r["accepted"] for r in rows), 1),
            "secondary_runs": sum(1 for r in rows if r["secondary"])}


def conditions():
    keys = set()
    for label in DAYS:
        for nz in NOISES:
            keys.add((label, MAIN["adoption"], MAIN["accept"], nz))
        for a in GRID_ACCEPT:
            for ad in GRID_ADOPTION:
                keys.add((label, ad, a, 0.15))
        for a in SENS_ACCEPT:
            keys.add((label, MAIN["adoption"], a, 0.15))
    return sorted(keys, key=str)


def main(workers: int = 2):
    jobs = [(k[0], DAYS[k[0]], s, k[1], k[2], k[3]) for k in conditions() for s in SEEDS]
    with ProcessPoolExecutor(workers) as ex:
        res = list(ex.map(_one, jobs, chunksize=4))
    by = {}
    for r in res:
        by.setdefault(r["key"], []).append(r)
    out = {"generated_at": datetime.now().isoformat(timespec="seconds"), "n": N, "seeds": len(SEEDS),
           "main_condition": MAIN, "definitions": {
               "満車": "利用率100%以上（空きがない）",
               "満車に当たった組": "滞在中のどれかの30分コマが満車だった組の数（実数）",
               "超過の延べ台数": "30分コマごとに、駐車台数をこえた台数を足した累計（実際の車の台数ではない）",
               "利用率": "観光客のうち、くばるAIを使う割合。使わない人はいつもの回り方",
               "受諾率": "くばるを使った人のうち、提案を受け入れる割合（None=時間の柔軟性ごと 高85%・中70%・低50%）",
               "使わない人の分の予測": "別の乱数のたねで作った仮想旅行者のいつもの回り方 ×（1−利用率）。実際の別の日の観測ではない"},
           "main": {}, "noise": {}, "grid": {}, "sensitivity": {}, "secondary": {}, "heat": {}}
    for label in DAYS:
        mk = (label, MAIN["adoption"], MAIN["accept"], MAIN["noise"])
        out["main"][label] = _block(by[mk])
        out["heat"][label] = next(r["heat"] for r in by[mk] if r["heat"])
        out["noise"][label] = [{"noise": nz, **_block(by[(label, MAIN["adoption"], MAIN["accept"], nz)])} for nz in NOISES]
        out["grid"][label] = [{"accept": a, "adoption": ad, **_block(by[(label, ad, a, 0.15)])}
                              for a in GRID_ACCEPT for ad in GRID_ADOPTION]
        out["sensitivity"][label] = [{"accept": a, **_block(by[(label, MAIN["adoption"], a, 0.15)])} for a in SENS_ACCEPT]
        ev = [dict(e, seed=r["seed"], adoption=r["key"][1], accept=r["key"][2], noise=r["key"][3])
              for k, rows in by.items() if k[0] == label for r in rows for e in r["secondary"]]
        spots = {}
        for e in ev:
            spots[e["spot"]] = spots.get(e["spot"], 0) + 1
        total = sum(len(rows) for k, rows in by.items() if k[0] == label)
        with_sec = sum(1 for k, rows in by.items() if k[0] == label for r in rows if r["secondary"])
        out["secondary"][label] = {"runs_with_secondary": with_sec, "runs_total": total, "cells_by_spot": spots, "events": ev}
    out["note"] = "仮データによる試算。現実の混雑緩和を実証したものではない。"
    return out


if __name__ == "__main__":
    o = main(int(sys.argv[1]) if len(sys.argv) > 1 else 2)
    open("results.json", "w", encoding="utf-8").write(json.dumps(o, ensure_ascii=False, indent=1))
    for label in DAYS:
        m = o["main"][label]
        print(label, "基本条件", m["runs"], "回 / 使った人", m["users_mean"], "受け入れた人", m["accepted_mean"])
        for k in ("hit_full_groups", "over_cars", "comfy_rate", "avg_drive_min", "must_rate", "new_over_cells"):
            print(f"  {k}: A {m['A'][k]}  B {m['B'][k]}")
        s = o["secondary"][label]
        print("  二次混雑:", s["runs_with_secondary"], "/", s["runs_total"], "回", s["cells_by_spot"])
        print("  利用率×受諾率（満車に当たった組 B平均）:",
              [(g["adoption"], g["accept"], g["B"]["hit_full_groups"]["mean"]) for g in o["grid"][label]])
        print("  予測のはずれ:", [(x["noise"], x["B"]["hit_full_groups"]["mean"], x["B"]["over_cars"]["mean"]) for x in o["noise"][label]])
        print("  受諾率:", [(x["accept"], x["B"]["hit_full_groups"]["mean"]) for x in o["sensitivity"][label]])
