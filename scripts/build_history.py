"""公式ランキング＋作品メタデータから、日次の集計行・月次集計・全期間データを作る。

  python scripts/build_history.py            # 直近8日ぶんを作り直す（毎日の実行用）
  python scripts/build_history.py --since 2013-05-01   # 指定日以降をすべて作り直す
  python scripts/build_history.py --all

集計はすべて決定論的なので、何度作り直しても同じ結果になる。
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
from itertools import combinations

from common import (
    GENRE_MAP, JST, LEGACY_HISTORY, LONGTERM_PATH, MONTHLY_DIR, TOP_N, add_days,
    history_dates, history_path, load_meta, ranking_dates, read_gz_json,
    read_history_row, read_ranking, split_keywords, write_gz_json, write_json,
)

MAX_PAIR_KEYWORDS = 15
ROW_KEYWORDS = 250
ROW_PAIRS = 120
MONTH_KEYWORDS = 400
MONTH_PAIRS = 150


def _trim(d: dict, limit: int, min_count: int) -> dict:
    items = [(k, v) for k, v in d.items() if v[0] >= min_count]
    items.sort(key=lambda kv: (kv[1][1], kv[1][0]), reverse=True)
    return {k: v for k, v in items[:limit]}


def novel_keywords(rec: dict | None, cache: dict) -> tuple[list[str], bool]:
    if not rec:
        return [], False
    raw = rec.get("k", "")
    if raw not in cache:
        cache[raw] = split_keywords(raw)
    return cache[raw]


def build_row(day: str, ranking: list[list], prev_ranking: list[list] | None, meta: dict,
              kw_cache: dict) -> dict:
    raw_dp = sum(pt for _, pt, _ in ranking) or 1
    known_dp = 0
    known_n = 0
    kw = defaultdict(lambda: [0, 0])
    pairs = defaultdict(lambda: [0, 0])
    genres = defaultdict(lambda: [0, 0])
    for code, pt, _rank in ranking:
        rec = meta.get(code)
        if not rec:
            continue
        known_n += 1
        known_dp += pt
        g = genres[str(rec.get("g"))]
        g[0] += 1
        g[1] += pt
        words, _media = novel_keywords(rec, kw_cache)
        for w in words:
            kw[w][0] += 1
            kw[w][1] += pt
        for a, b in combinations(sorted(words[:MAX_PAIR_KEYWORDS]), 2):
            p = pairs[f"{a}×{b}"]
            p[0] += 1
            p[1] += pt

    turnover = new_entries = None
    if prev_ranking:
        prev_top = {c for c, _, r in prev_ranking if r <= TOP_N}
        today_top = {c for c, _, r in ranking if r <= TOP_N}
        turnover = round(len(today_top - prev_top) / max(len(today_top), 1), 3)
        prev_all = {c for c, _, _ in prev_ranking}
        new_entries = sum(1 for c, _, _ in ranking if c not in prev_all)

    top10 = sum(pt for _, pt, r in ranking if r <= 10)
    return {
        "date": day,
        "n": len(ranking),
        "raw_dp": raw_dp,
        "total_dp": known_dp or 1,          # シェアの分母（メタデータが取れた作品のみ）
        "coverage": round(known_n / max(len(ranking), 1), 3),
        "turnover": turnover,
        "new_entries": new_entries,
        "top10_share": round(top10 / raw_dp, 3),
        "genres": dict(genres),
        "keywords": _trim(kw, ROW_KEYWORDS, 2),
        "pairs": _trim(pairs, ROW_PAIRS, 3),
    }


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 4) if xs else None


def build_month(month: str, meta: dict) -> dict | None:
    days = [d for d in history_dates() if d.startswith(month)]
    if not days:
        return None
    rows = [read_history_row(d) for d in days]
    kw = defaultdict(lambda: [0, 0])
    pairs = defaultdict(lambda: [0, 0])
    genres = defaultdict(lambda: [0, 0])
    for r in rows:
        for src, dst in ((r["keywords"], kw), (r["pairs"], pairs), (r["genres"], genres)):
            for k, (c, dp) in src.items():
                dst[k][0] += c
                dst[k][1] += dp

    pts = defaultdict(int)
    seen_days = defaultdict(int)
    best = {}
    for d in days:
        for code, pt, rank in read_ranking(d) or []:
            pts[code] += pt
            seen_days[code] += 1
            best[code] = min(best.get(code, 999), rank)
    top = sorted(pts.items(), key=lambda kv: kv[1], reverse=True)[:10]
    top_novels = []
    for code, pt in top:
        rec = meta.get(code) or {}
        top_novels.append({
            "ncode": code,
            "title": rec.get("t") or "（削除・非公開）",
            "writer": rec.get("w", ""),
            "genre": rec.get("g"),
            "pt": pt,
            "days": seen_days[code],
            "best": best[code],
        })

    return {
        "month": month,
        "days": len(rows),
        "raw_dp": sum(r["raw_dp"] for r in rows),
        "total_dp": sum(r["total_dp"] for r in rows),
        "coverage": _avg([r["coverage"] for r in rows]),
        "turnover": _avg([r["turnover"] for r in rows]),
        "new_entries": _avg([r["new_entries"] for r in rows]),
        "top10_share": _avg([r["top10_share"] for r in rows]),
        "keywords": _trim(kw, MONTH_KEYWORDS, 1),
        "pairs": _trim(pairs, MONTH_PAIRS, 1),
        "genres": dict(genres),
        "top_novels": top_novels,
    }


# ---- キーワード図鑑: 年ごとの占有率と、持続性・今の勢い ----
KWBOOK_WORDS = 120      # 載せる語の数（年平均の占有率の最大が大きい順）
KWBOOK_MIN_DAYS = 20    # 集計日数がこれ未満の月は使わない（集計途中の月など）
LONG_YEARS = 6          # 「熱かった年数」がこれ以上なら「長く続いた」
HOT_RATIO = 0.5         # 最大の半分以上の年を「熱かった年」と数える
NOW_RATIO = 0.5         # 今の勢いがこれ以上なら「今も最高潮に近い」


def build_kwbook(months: list[dict]) -> dict:
    ms = [m for m in months if m["days"] >= KWBOOK_MIN_DAYS and m["total_dp"]]
    if len(ms) < 13:
        return {}
    years = sorted({m["month"][:4] for m in ms})
    by_year = {y: [m for m in ms if m["month"].startswith(y)] for y in years}
    recent = ms[-12:]

    def avg_share(group, k):
        return sum(m["keywords"].get(k, [0, 0])[1] / m["total_dp"] for m in group) / len(group)

    def avg_works(group, k):
        return sum(m["keywords"].get(k, [0, 0])[0] / m["days"] for m in group) / len(group)

    cand = set()
    for m in ms:
        cand.update(k for k, _ in sorted(m["keywords"].items(), key=lambda kv: kv[1][1], reverse=True)[:40])
    rows = []
    for k in cand:
        ys = [avg_share(by_year[y], k) for y in years]
        now = avg_share(recent, k)
        peak = max(max(ys), now)
        if peak <= 0:
            continue
        rows.append((k, ys, now, peak))
    rows.sort(key=lambda r: r[3], reverse=True)
    words = []
    for k, ys, now, peak in rows[:KWBOOK_WORDS]:
        hot = sum(1 for v in ys if v >= HOT_RATIO * peak)
        mom = now / peak
        kind = ("定番" if mom >= NOW_RATIO else "下火") if hot >= LONG_YEARS else ("新興" if mom >= NOW_RATIO else "一過性")
        words.append({
            "k": k,
            "share": [round(v * 10000) for v in ys],                      # ×10000
            "works": [round(avg_works(by_year[y], k), 1) for y in years],  # 1日平均の作品数（上位300のうち）
            "now": round(now * 10000),
            "now_works": round(avg_works(recent, k), 1),
            "peak_year": years[max(range(len(ys)), key=lambda i: ys[i])],
            "hot": hot,
            "momentum": round(mom, 3),
            "kind": kind,
        })
    return {
        "years": years,
        "year_months": [len(by_year[y]) for y in years],
        "recent": [recent[0]["month"], recent[-1]["month"]],
        "rules": {"long_years": LONG_YEARS, "hot_ratio": HOT_RATIO, "now_ratio": NOW_RATIO, "min_days": KWBOOK_MIN_DAYS},
        "words": words,
    }


def build_longterm() -> dict:
    months = [read_gz_json(p) for p in sorted(MONTHLY_DIR.glob("*.json.gz"))]
    months = [m for m in months if m]
    names = [m["month"] for m in months]

    def share(m, field, key):
        c, dp = m[field].get(key, [0, 0])
        return dp / (m["total_dp"] or 1)

    # 表示するキーワード: 全期間の平均シェア上位 + 各月の上位
    totals = defaultdict(float)
    picks = set()
    for m in months:
        ranked = sorted(m["keywords"].items(), key=lambda kv: kv[1][1], reverse=True)
        for k, (c, dp) in ranked:
            totals[k] += dp / (m["total_dp"] or 1)
        picks.update(k for k, _ in ranked[:15])
    picks.update(k for k, _ in sorted(totals.items(), key=lambda kv: kv[1], reverse=True)[:250])
    keywords = {k: [round(share(m, "keywords", k), 4) for m in months] for k in sorted(picks)}

    ptotals = defaultdict(float)
    for m in months:
        for k, (c, dp) in m["pairs"].items():
            ptotals[k] += dp / (m["total_dp"] or 1)
    pair_keys = [k for k, _ in sorted(ptotals.items(), key=lambda kv: kv[1], reverse=True)[:120]]
    pairs = {k: [round(share(m, "pairs", k), 4) for m in months] for k in pair_keys}

    gtotals = defaultdict(float)
    for m in months:
        for g, (c, dp) in m["genres"].items():
            gtotals[g] += dp / (m["total_dp"] or 1)
    genres = []
    for g, _ in sorted(gtotals.items(), key=lambda kv: kv[1], reverse=True)[:12]:
        genres.append({
            "code": g,
            "name": GENRE_MAP.get(int(g), g) if g.isdigit() else g,
            "share": [round(share(m, "genres", g), 4) for m in months],
        })

    # 月のアルバム: その月の上位作品・上位キーワード・前3か月から伸びたキーワード
    albums = {}
    for i, m in enumerate(months):
        tot = m["total_dp"] or 1
        top_kw = sorted(m["keywords"].items(), key=lambda kv: kv[1][1], reverse=True)[:15]
        prev = months[max(0, i - 3):i]
        rising = []
        if prev:
            for k, (c, dp) in m["keywords"].items():
                if c / max(m["days"], 1) < 3:   # 1日平均3作品未満は除外
                    continue
                s = dp / tot
                b = sum(share(p, "keywords", k) for p in prev) / len(prev)
                score = (s - b) / max(b, 0.003)
                if score >= 0.2:   # 2割以上の伸び、または新登場
                    rising.append((k, round(s, 4), round(b, 4), score))
            rising.sort(key=lambda x: x[3], reverse=True)
        albums[m["month"]] = {
            "days": m["days"],
            "coverage": m["coverage"],
            "top_novels": [n | {"genre_name": GENRE_MAP.get(n["genre"], "") if n["genre"] else ""}
                           for n in m["top_novels"]],
            "top_keywords": [[k, round(dp / tot, 4)] for k, (c, dp) in top_kw],
            "rising": [[k, s, b] for k, s, b, _ in rising[:10]],
        }

    return {
        "generated_at": datetime.now(JST).isoformat(timespec="seconds"),
        "months": names,
        "days": [m["days"] for m in months],
        "coverage": [m["coverage"] for m in months],
        "turnover": [m["turnover"] for m in months],
        "top10_share": [m["top10_share"] for m in months],
        "new_entries": [m["new_entries"] for m in months],
        "avg_daily_dp": [round(m["raw_dp"] / max(m["days"], 1)) for m in months],
        "genres": genres,
        "keywords": keywords,
        "pairs": pairs,
        "albums": albums,
        "kwbook": build_kwbook(months),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()

    dates = ranking_dates()
    if not dates:
        print("no rankings yet")
        return
    since = dates[0] if args.all else (args.since or add_days(dates[-1], -7))

    meta = load_meta()
    kw_cache: dict = {}
    months = set()
    prev_rank = None
    written = 0
    for i, d in enumerate(dates):
        if d < since:
            continue
        if prev_rank is None and i > 0:
            prev_rank = read_ranking(dates[i - 1])
        ranking = read_ranking(d)
        # 前日のランキングが無い（欠測）場合は入れ替わり率を出さない
        prev_ok = i > 0 and dates[i - 1] == add_days(d, -1)
        row = build_row(d, ranking, prev_rank if prev_ok else None, meta, kw_cache)
        if write_gz_json(history_path(d), row):
            written += 1
        months.add(d[:7])
        prev_rank = ranking
    print(f"history rows since {since}: {written} written")

    for m in sorted(months):
        agg = build_month(m, meta)
        if agg:
            write_gz_json(MONTHLY_DIR / f"{m}.json.gz", agg)
    print(f"monthly aggregates: {len(months)} months updated")

    lt = build_longterm()
    write_json(LONGTERM_PATH, lt, indent=None)
    print(f"longterm: {len(lt['months'])} months, {len(lt['keywords'])} keywords")

    if LEGACY_HISTORY.exists():
        LEGACY_HISTORY.unlink()
        print("removed legacy history.jsonl")


if __name__ == "__main__":
    main()
