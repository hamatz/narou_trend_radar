"""スナップショットと履歴から時系列指標を計算する（決定論的・LLM不使用）。

出力:
  data/history.jsonl      1行1日の集計サマリー（時系列の本体）
  data/latest_report.json ダッシュボード用レポート
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from datetime import datetime
from itertools import combinations

from common import (
    BASELINE_DAYS, GENRE_MAP, HISTORY_PATH, JST, REPORT_PATH, SERIES_DAYS, TOP_N,
    UNIVERSE_SIZE, read_history, read_snapshot, split_keywords, today_jst,
    write_history, write_json,
)

MIN_COUNT = 3          # トレンド判定に必要な最低作品数
MAX_PAIR_KEYWORDS = 15  # 共起計算に使う1作品あたりのキーワード数
TRACE_DAYS = 14
RECENT_DAYS = 3         # 「直近」とみなす日数（今日を含む）


def days_between(a: str, b: str) -> int:
    fa = datetime.strptime(a[:10], "%Y-%m-%d")
    fb = datetime.strptime(b[:10], "%Y-%m-%d")
    return (fb - fa).days


def aggregate(universe: list[dict]):
    total_dp = sum(n["daily_point"] for n in universe) or 1
    kw = defaultdict(lambda: [0, 0])
    pairs = defaultdict(lambda: [0, 0])
    genres = defaultdict(lambda: [0, 0])
    for n in universe:
        dp = n["daily_point"]
        g = genres[str(n["genre"])]
        g[0] += 1
        g[1] += dp
        for w in n["_kws"]:
            kw[w][0] += 1
            kw[w][1] += dp
        for a, b in combinations(sorted(n["_kws"][:MAX_PAIR_KEYWORDS]), 2):
            p = pairs[f"{a}×{b}"]
            p[0] += 1
            p[1] += dp
    return total_dp, kw, pairs, genres


def trim_stats(d: dict, limit: int, min_count: int = 2) -> dict:
    items = [(k, v) for k, v in d.items() if v[0] >= min_count]
    items.sort(key=lambda kv: (kv[1][1], kv[1][0]), reverse=True)
    return {k: v for k, v in items[:limit]}


def window_stats(rows, field, key):
    """rows 期間の平均 share・平均作品数・平均の1作あたりpt。"""
    if not rows:
        return None
    shares, counts, dpws = [], [], []
    for r in rows:
        c, d = r[field].get(key, [0, 0])
        shares.append(d / (r["total_dp"] or 1))
        counts.append(c)
        if c:
            dpws.append(d / c)
    return (
        sum(shares) / len(shares),
        sum(counts) / len(counts),
        sum(dpws) / len(dpws) if dpws else 0.0,
    )


def split_windows(all_rows):
    """直近 RECENT_DAYS 日（今日含む）と、その前の BASELINE_DAYS 日に分ける。
    履歴が浅いうちは「今日 vs それ以前」で比較する。"""
    if len(all_rows) >= RECENT_DAYS + 1:
        return all_rows[-RECENT_DAYS:], all_rows[-(RECENT_DAYS + BASELINE_DAYS):-RECENT_DAYS]
    return all_rows[-1:], all_rows[:-1][-BASELINE_DAYS:]


def label(recent, base):
    if base is None or recent is None:
        return "unknown"
    share, count, dpw = recent
    b_share, b_count, b_dpw = base
    if b_share == 0:
        return "new"
    if share >= b_share * 1.25:
        return "rising"
    if share <= b_share * 0.8:
        return "cooling"
    if count >= b_count * 0.95 and b_dpw and dpw <= b_dpw * 0.85:
        return "saturating"
    return "stable"


def trend_table(today_stats, total_dp, all_rows, series_rows, field, limit, min_count=MIN_COUNT):
    recent_rows, base_rows = split_windows(all_rows)
    out = []
    for key, (count, dp) in today_stats.items():
        if count < min_count:
            continue
        recent = window_stats(recent_rows, field, key)
        base = window_stats(base_rows, field, key)
        change = None
        if base is not None:
            change = (recent[0] - base[0]) / max(base[0], 0.002)
        spark = []
        for r in series_rows:
            c, d = r[field].get(key, [0, 0])
            spark.append(round(d / (r["total_dp"] or 1), 5))
        out.append({
            "key": key,
            "count": count,
            "dp": dp,
            "share": round(dp / total_dp, 5),
            "dp_per_work": round(dp / count, 1),
            "recent_share": round(recent[0], 5),
            "base_share": None if base is None else round(base[0], 5),
            "change": None if change is None else round(change, 3),
            "signal": label(recent, base),
            "spark": spark,
        })
    out.sort(key=lambda x: x["dp"], reverse=True)
    return out[:limit]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=today_jst())
    args = ap.parse_args()
    date = args.date

    snap = read_snapshot(date)
    if snap is None:
        print(f"snapshot for {date} not found", file=sys.stderr)
        sys.exit(1)

    history = [r for r in read_history() if r["date"] != date]
    prev_rows = [r for r in history if r["date"] < date]
    prev = prev_rows[-1] if prev_rows else None

    universe = [n for n in snap if n.get("rank_dailypoint") and n["rank_dailypoint"] <= UNIVERSE_SIZE]
    universe.sort(key=lambda n: n["rank_dailypoint"])
    for n in universe:
        n["_kws"], n["_media"] = split_keywords(n.get("keyword", ""))

    total_dp, kw, pairs, genres = aggregate(universe)

    # --- 市場全体の指標 ---
    top_today = {n["ncode"] for n in universe[:TOP_N]}
    turnover = None
    new_entries = None
    if prev:
        top_prev = {k for k, r in prev["ranks"].items() if r <= TOP_N}
        turnover = round(len(top_today - top_prev) / max(len(top_today), 1), 3)
        new_entries = sum(1 for n in universe if n["ncode"] not in prev["ranks"])
    top10_share = round(sum(n["daily_point"] for n in universe[:10]) / total_dp, 3)

    row = {
        "date": date,
        "n": len(universe),
        "total_dp": total_dp,
        "turnover": turnover,
        "new_entries": new_entries,
        "top10_share": top10_share,
        "genres": dict(genres),
        "keywords": trim_stats(kw, 300),
        "pairs": trim_stats(pairs, 200),
        "ranks": {n["ncode"]: n["rank_dailypoint"] for n in universe},
        "dp": {n["ncode"]: n["daily_point"] for n in universe},
        "fav": {n["ncode"]: n["fav"] for n in universe},
    }
    all_rows = prev_rows + [row]
    write_history(history + [row])
    series_rows = all_rows[-SERIES_DAYS:]

    # --- 作品ごとの指標 ---
    first_seen = {}
    for r in all_rows:
        for k in r["ranks"]:
            first_seen.setdefault(k, r["date"])

    novels = []
    for n in universe:
        code = n["ncode"]
        streak = 1
        for r in reversed(prev_rows):
            if code in r["ranks"]:
                streak += 1
            else:
                break
        prev_rank = prev["ranks"].get(code) if prev else None
        prev_dp = prev["dp"].get(code) if prev else None
        prev_fav = prev["fav"].get(code) if prev else None
        accel = n["daily_point"] - prev_dp if prev_dp is not None else None
        age = days_between(n["first_up"], date) if n.get("first_up") else None
        tags = []
        if prev and prev_rank is None:
            tags.append("NEW")
        if accel is not None and prev_dp and accel >= max(50, prev_dp * 0.5):
            tags.append("急加速")
        if streak >= 14:
            tags.append("ロングラン")
        if age is not None and age <= 30:
            tags.append("新作")
        if n["_media"]:
            tags.append("書籍化等")
        novels.append({
            "ncode": code,
            "title": n["title"],
            "writer": n["writer"],
            "genre": n["genre"],
            "genre_name": GENRE_MAP.get(n["genre"], str(n["genre"])),
            "rank": n["rank_dailypoint"],
            "prev_rank": prev_rank,
            "daily_point": n["daily_point"],
            "weekly_point": n.get("weekly_point", 0),
            "global_point": n["global_point"],
            "accel": accel,
            "fav": n["fav"],
            "fav_delta": n["fav"] - prev_fav if prev_fav is not None else None,
            "length": n["length"],
            "episodes": n.get("episodes", 0),
            "age_days": age,
            "streak": streak,
            "first_seen": first_seen.get(code, date),
            "keywords": n["_kws"][:10],
            "tags": tags,
            "trace": [r["ranks"].get(code) for r in all_rows[-TRACE_DAYS:]],
        })

    risers = [x for x in novels if x["accel"] is not None and x["accel"] > 0]
    risers.sort(key=lambda x: x["accel"] / max(x["daily_point"] - x["accel"], 30), reverse=True)
    newcomers = [x for x in novels if "NEW" in x["tags"]]
    long_runners = sorted(novels, key=lambda x: (-x["streak"], x["rank"]))

    # --- ジャンル ---
    genre_list = []
    for code, (count, dp) in sorted(genres.items(), key=lambda kv: kv[1][1], reverse=True):
        genre_list.append({
            "code": code,
            "name": GENRE_MAP.get(int(code), code) if code.isdigit() else code,
            "count": count,
            "dp": dp,
            "share": round(dp / total_dp, 4),
            "spark": [round(r["genres"].get(code, [0, 0])[1] / (r["total_dp"] or 1), 4) for r in series_rows],
        })

    keyword_table = trend_table(kw, total_dp, all_rows, series_rows, "keywords", 60)
    pair_table = trend_table(pairs, total_dp, all_rows, series_rows, "pairs", 60, min_count=5)

    def movers(table, n=12):
        rows = [x for x in table if x["signal"] in ("rising", "new")]
        rows.sort(key=lambda x: (x["change"] or 0) * min(x["count"], 10), reverse=True)
        return rows[:n]

    report = {
        "generated_at": datetime.now(JST).isoformat(timespec="seconds"),
        "date": date,
        "compared_with": prev["date"] if prev else None,
        "days_of_history": len(all_rows),
        "summary": {
            "n": len(universe),
            "total_dp": total_dp,
            "turnover": turnover,
            "new_entries": new_entries,
            "top10_share": top10_share,
        },
        "series": {
            "dates": [r["date"] for r in series_rows],
            "turnover": [r.get("turnover") for r in series_rows],
            "top10_share": [r.get("top10_share") for r in series_rows],
            "total_dp": [r.get("total_dp") for r in series_rows],
            "new_entries": [r.get("new_entries") for r in series_rows],
        },
        "genres": genre_list,
        "keywords": keyword_table,
        "rising_keywords": movers(keyword_table),
        "saturating_keywords": [x for x in keyword_table if x["signal"] == "saturating"][:10],
        "cooling_keywords": sorted(
            [x for x in keyword_table if x["signal"] == "cooling"], key=lambda x: x["change"] or 0
        )[:10],
        "rising_pairs": movers(pair_table),
        "top_pairs": pair_table[:20],
        "novels": novels[:TOP_N],
        "risers": risers[:15],
        "newcomers": newcomers[:15],
        "long_runners": long_runners[:10],
    }
    write_json(REPORT_PATH, report)
    print(
        f"analyzed {date}: {len(universe)} novels, history={len(all_rows)} days, "
        f"compared_with={report['compared_with']}, turnover={turnover}"
    )
    print(f"wrote {HISTORY_PATH.name}, {REPORT_PATH.name}")


if __name__ == "__main__":
    main()
