"""調べた実データ（spots_data.csv）を biei.json に入れる。

- 空欄の項目は今の仮の値のまま残す（仮データと実データを混ぜない: どれが実データかを source に記録する）
- 混む時間は「10-13」のように時刻の範囲で書く。その時間帯が一番混むように混み方の形（profile）を作り直す
- 冬季閉鎖に「はい」と書いた場所は、冬（12〜3月）は候補から外す印を付ける

使い方: python import_spots.py spots_data.csv   → biei.json を更新（元のファイルは biei.backup.json に保存）
"""
import csv
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def peak_profile(rng: str) -> dict:
    """'10-13' → その範囲がピーク(1.0)で、前後に下がる形"""
    a, b = [int(x) for x in rng.replace("〜", "-").replace("~", "-").split("-")]
    prof = {}
    for h in range(8, 18):
        d = 0 if a <= h <= b else min(abs(h - a), abs(h - b))
        prof[str(h)] = round(max(0.15, 1.0 - 0.25 * d), 2)
    return prof


def parse_rule(text: str, source: str) -> dict | None:
    """'2026/11/28〜2027/3/14 9:00〜16:00 町道…が歩行者専用' → 車両規制のデータ"""
    d = re.search(r"(?:\d{4}/)?(\d{1,2})/(\d{1,2})\s*[〜~\-]\s*(?:\d{4}/)?(\d{1,2})/(\d{1,2})", text)
    t = re.search(r"(\d{1,2}):(\d{2})\s*[〜~\-]\s*(\d{1,2}):(\d{2})", text)
    if not d:
        return None
    rule = {"from": f"{int(d[1]):02d}-{int(d[2]):02d}", "to": f"{int(d[3]):02d}-{int(d[4]):02d}",
            "start": f"{int(t[1]):02d}:{t[2]}" if t else "00:00", "end": f"{int(t[3]):02d}:{t[4]}" if t else "23:59",
            "kind": "pedestrian_only" if re.search(r"歩行者|通行止|車両.*不可|進入禁止", text) else "other",
            "note": text, "source": source or "出典未記入"}
    return rule


def parse_hours(text: str) -> dict:
    """'5-10月 7:00-19:00 / 11-4月 8:00-21:30' → {'5-10': '07:00-19:00', '11-4': '08:00-21:30'}"""
    out = {}
    for m in re.finditer(r"(\d{1,2})\s*[-〜~]\s*(\d{1,2})\s*月\s*(\d{1,2}):(\d{2})\s*[-〜~]\s*(\d{1,2}):(\d{2})", text):
        out[f"{int(m[1])}-{int(m[2])}"] = f"{int(m[3]):02d}:{m[4]}-{int(m[5]):02d}:{m[6]}"
    return out


def main(path: str):
    data = json.loads((ROOT / "biei.json").read_text(encoding="utf-8"))
    shutil.copy(ROOT / "biei.json", ROOT / "biei.backup.json")
    spots = {s["id"]: s for s in data["spots"]}
    changed = []
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            s = spots.get((row.get("spot_id") or "").strip())
            if not s:
                continue
            src = s.setdefault("sources", {})
            st = (row.get("駐車場の有無") or "").strip()
            status = {"あり": "available", "少ない": "limited", "なし": "no_parking", "未確認": "unverified"}.get(st)
            if status and status != s.get("parking_status"):
                s["parking_status"] = status
                changed.append(f"{s['short']} 駐車場={st}")
            if status == "no_parking":
                s["cap"], s["cap_verified"] = 0, True
            if (row.get("台数") or "").strip() and status != "no_parking":
                s["cap"] = int(float(row["台数"]))
                src_cap = row.get("台数の出典", "").strip()
                src["cap"] = src_cap or "出典未記入"
                s["cap_verified"] = bool(src_cap)          # 出典があるときだけ「確認済み」にする
                changed.append(f"{s['short']} 台数={s['cap']}" + ("" if src_cap else "（出典がないので未確認扱い）"))
            if (row.get("滞在時間_分") or "").strip():
                s["stay"] = int(float(row["滞在時間_分"]))
                src["stay"] = row.get("滞在時間の出典", "").strip() or "出典未記入"
                changed.append(f"{s['short']} 滞在={s['stay']}分")
            for col, key in (("平日の混む時間", "weekday"), ("週末の混む時間", "weekend")):
                v = (row.get(col) or "").strip()
                if v:
                    name = f"{s['id']}_{key}"
                    data["profiles"][name] = peak_profile(v)
                    if key == "weekday":
                        s["profile"] = name
                    else:
                        s["profile_weekend"] = name
                    src["profile"] = row.get("混む時間の出典", "").strip() or "出典未記入"
                    changed.append(f"{s['short']} {col}={v}")
            if (row.get("冬季閉鎖") or "").strip() in ("はい", "yes", "閉鎖"):
                s["closed_months"] = [12, 1, 2, 3]
                changed.append(f"{s['short']} 冬季閉鎖")
            reg = (row.get("季節・時間の車両規制") or "").strip()
            if reg:
                rule = parse_rule(reg, (row.get("規制の出典") or "").strip())
                if rule:
                    s["access_rules"] = [rule]
                    changed.append(f"{s['short']} 車両規制={rule['from']}〜{rule['to']} {rule['start']}〜{rule['end']}")
                else:
                    changed.append(f"{s['short']} 車両規制の書き方が読み取れませんでした（例 2026/11/28〜2027/3/14 9:00〜16:00）")
            hrs = (row.get("駐車場の利用時間") or "").strip()
            if hrs:
                ph = parse_hours(hrs)
                if ph:
                    s["parking_hours"] = ph
                    changed.append(f"{s['short']} 駐車場の利用時間={ph}")
            alt = (row.get("車以外の行き方") or "").strip()
            if alt:
                s["alt_access"] = alt
            if (row.get("駐車場名") or "").strip():
                s["parking_name"] = row["駐車場名"].strip()
    data["_note"] = "出典がある値は各スポットの sources に記録。sources がない値はデモ用の仮の値。"
    (ROOT / "biei.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print("更新しました:" if changed else "変更はありません（CSVが空欄です）")
    for c in changed:
        print(" ", c)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "spots_data.csv"))
