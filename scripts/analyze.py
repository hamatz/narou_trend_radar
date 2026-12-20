"""日次の集計行と公式ランキングから、今日のダッシュボード用レポートを作る（LLM不使用）。

  python scripts/analyze.py              # 最新の日
  python scripts/analyze.py --date 2020-05-01
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime

from build_history import novel_keywords
from common import (
    BASELINE_DAYS, GENRE_MAP, JST, RECENT_DAYS, REPORT_PATH, SERIES_DAYS, TOP_N,
    add_days, history_dates, load_meta, parse_date, ranking_dates, read_history,
    read_ranking, read_snapshot, write_json,
)

MIN_COUNT = 3
TRACE_DAYS = 14
MAX_STREAK = 400


# ---------- キーワードの勢い ----------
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


def trend_table(all_rows, series_rows, field, limit, min_count=MIN_COUNT):
    today = all_rows[-1]
    recent_rows, base_rows = split_windows(all_rows)
    out = []
    for key, (count, dp) in today[field].items():
        if count < min_count:
            continue
        recent = window_stats(recent_rows, field, key)
        base = window_stats(base_rows, field, key)
        change = None if base is None else (recent[0] - base[0]) / max(base[0], 0.002)
        out.append({
            "key": key,
            "count": count,
            "dp": dp,
            "share": round(dp / today["total_dp"], 5),
            "dp_per_work": round(dp / count, 1),
            "recent_share": round(recent[0], 5),
            "base_share": None if base is None else round(base[0], 5),
            "change": None if change is None else round(change, 3),
            "signal": label(recent, base),
            "spark": [round(r[field].get(key, [0, 0])[1] / (r["total_dp"] or 1), 5) for r in series_rows],
        })
    out.sort(key=lambda x: x["dp"], reverse=True)
    return out[:limit]


MOVER_MIN_COUNT = 5  # 動いたキーワードとして出す最低作品数（少数だと変化率が暴れるため）


def movers(table, n=12):
    rows = [x for x in table if x["signal"] in ("rising", "new") and x["count"] >= MOVER_MIN_COUNT]
    rows.sort(key=lambda x: (x["change"] or 0) * min(x["count"], 10), reverse=True)
    return rows[:n]


# ---------- 作品 ----------
def anime_status(day: str) -> dict[str, str]:
    """ncode → 「アニメ放送中」/「アニメ化済」（なろう原作アニメの一覧から）。"""
    from media import MEDIA_PATH, airing
    from common import read_gz_json
    data = read_gz_json(MEDIA_PATH)
    out: dict[str, str] = {}
    if not data:
        return out
    for it in data["items"]:
        if not it.get("narou") or it["kind"] != "anime" or it["start"] > day:
            continue
        for code in it["ncodes"]:
            if airing(it, day, day):
                out[code] = "アニメ放送中"
            else:
                out.setdefault(code, "アニメ化済")
    return out


def airing_anime(day: str, rk_dates: list[str], meta: dict) -> list[dict]:
    """今日放送中のなろう原作アニメと、その原作の今日の順位・直近30日の最高位。
    （原作が上位に入っていなくても全部出す。アニメが原作を押し上げているかを見るため）"""
    from media import MEDIA_PATH, airing
    from common import read_gz_json
    data = read_gz_json(MEDIA_PATH)
    if not data:
        return []
    today = {c: (pt, r) for c, pt, r in (read_ranking(day) or [])}
    best30: dict[str, int] = {}
    for d in [x for x in rk_dates if add_days(day, -29) <= x <= day]:
        for c, _pt, r in read_ranking(d) or []:
            if r < best30.get(c, 999):
                best30[c] = r
    out = []
    for it in data["items"]:
        if it["kind"] != "anime" or not it.get("narou") or not airing(it, day, day):
            continue
        codes = it.get("ncodes") or []
        # 原作が複数ある（本編と外伝など）ときは、今日いちばん上位のものを代表にする
        ranked = sorted(codes, key=lambda c: (today.get(c, (0, 999))[1], best30.get(c, 999)))
        code = ranked[0] if ranked else None
        pt, rank = today.get(code, (None, None)) if code else (None, None)
        rec = meta.get(code) if code else None
        out.append({
            "title": it["title"],
            "start": it["start"],
            "end": it.get("end_eff") or it.get("end"),
            "basis": it.get("basis", "actual"),
            "ncode": code,
            "novel_title": (rec or {}).get("t"),
            "rank": rank,
            "daily_point": pt,
            "best30": best30.get(code) if code else None,
        })
    out.sort(key=lambda x: (x["rank"] or 999, x["best30"] or 999, x["start"]))
    return out


def build_novels(day, rk_dates, meta):
    idx = rk_dates.index(day)
    today = read_ranking(day)
    # 連続日数・順位推移のため、過去のランキングを読み込む（欠測日で途切れる）
    past: list[dict] = []
    for j in range(idx - 1, max(-1, idx - MAX_STREAK - 1), -1):
        d = rk_dates[j]
        if d != add_days(day, -(idx - j)):
            break
        past.append({c: (pt, r) for c, pt, r in read_ranking(d)})
    prev = past[0] if past else None

    snap = {x["ncode"]: x for x in (read_snapshot(day) or [])}
    prev_snap = {x["ncode"]: x for x in (read_snapshot(add_days(day, -1)) or [])}
    kw_cache: dict = {}
    anime = anime_status(day)

    novels = []
    for code, pt, rank in today:
        rec = meta.get(code)
        s = snap.get(code, {})
        ps = prev_snap.get(code)
        words, media = novel_keywords(rec, kw_cache)
        streak = 1
        for p in past:
            if code in p:
                streak += 1
            else:
                break
        prev_rank = prev[code][1] if prev and code in prev else None
        prev_pt = prev[code][0] if prev and code in prev else None
        accel = pt - prev_pt if prev_pt is not None else None
        gf = (rec or {}).get("gf")
        age = (parse_date(day) - parse_date(gf)).days if gf else None
        fav = s.get("fav")
        fav_delta = fav - ps["fav"] if fav is not None and ps and ps.get("fav") is not None else None

        tags = []
        if prev is not None and prev_rank is None:
            tags.append("NEW")
        if accel is not None and prev_pt and accel >= max(50, prev_pt * 0.5):
            tags.append("急加速")
        if streak >= 14:
            tags.append("ロングラン")
        if age is not None and age <= 30:
            tags.append("新作")
        if code in anime:
            tags.append(anime[code])
        elif media:
            tags.append("書籍化等")
        trace = [p.get(code, (None, None))[1] for p in reversed(past[:TRACE_DAYS - 1])] + [rank]
        genre = (rec or {}).get("g")
        novels.append({
            "ncode": code,
            "title": (rec or {}).get("t") or "（削除・非公開）",
            "writer": (rec or {}).get("w", ""),
            "genre": genre,
            "genre_name": GENRE_MAP.get(genre, str(genre or "")),
            "rank": rank,
            "prev_rank": prev_rank,
            "daily_point": pt,
            "accel": accel,
            "fav": fav,
            "fav_delta": fav_delta,
            "global_point": s.get("global_point"),
            "length": s.get("length"),
            "age_days": age,
            "streak": streak,
            "streak_capped": streak > MAX_STREAK,
            "first_seen": (rec or {}).get("fr"),
            "keywords": words[:10],
            "tags": tags,
            "trace": [None] * (TRACE_DAYS - len(trace)) + trace,
        })
    return novels


def _pt(v):
    return "–" if v is None else f"{v * 100:.0f}%"


def auto_summary(report: dict, rows: list[dict]) -> list[str]:
    """数値から決まった書き方で作る3行の要約（解釈は加えない）。"""
    s = report["summary"]
    lines = []
    # 1. 市場の動き
    if s["turnover"] is not None:
        base = [r["turnover"] for r in rows[-8:-1] if r.get("turnover") is not None]
        avg = sum(base) / len(base) if base else None
        cmp = ""
        if avg is not None:
            diff = s["turnover"] - avg
            cmp = "（直近7日の平均並み）" if abs(diff) < 0.02 else f"（直近7日の平均より{'高い' if diff > 0 else '低い'}）"
        lines.append(f"上位100作のうち{_pt(s['turnover'])}が入れ替わり{cmp}、"
                     f"新たにランク入りした作品は{s['new_entries']}作。上位10作が日間ポイントの{_pt(s['top10_share'])}を占める。")
    else:
        lines.append(f"上位10作が日間ポイントの{_pt(s['top10_share'])}を占める。")
    # 2. キーワード
    up = [f"「{k['key']}」" for k in report["rising_keywords"][:3]]
    down = [f"「{k['key']}」" for k in report["cooling_keywords"][:2]]
    parts = []
    if up:
        parts.append(f"{'・'.join(up)}を含む作品の占有率が直近3日で伸び")
    if down:
        parts.append(f"{'・'.join(down)}が減速")
    lines.append(("、".join(parts) + "。") if parts else "キーワードの占有率に大きな変化はない。")
    # 3. 作品
    risers = report["risers"][:1]
    airing = report.get("airing_anime", [])
    bits = []
    if risers:
        r = risers[0]
        bits.append(f"前日から最も伸びたのは『{r['title']}』（{r['rank']}位、日間{r['daily_point']:,}pt）")
    if airing:
        ranked = [a for a in airing if a["rank"]]
        bits.append(f"放送中のなろう原作アニメは{len(airing)}本で、原作が今日の上位300作に入っているのは{len(ranked)}作"
                    + (f"（最上位は『{ranked[0]['title']}』の{ranked[0]['rank']}位）" if ranked else ""))
    if bits:
        lines.append("、".join(bits) + "。")
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    args = ap.parse_args()

    hdates = history_dates()
    if not hdates:
        print("no history yet", file=sys.stderr)
        sys.exit(1)
    day = args.date or hdates[-1]
    rows = read_history(until=day, limit=SERIES_DAYS + RECENT_DAYS + BASELINE_DAYS)
    if not rows or rows[-1]["date"] != day:
        print(f"history row for {day} not found", file=sys.stderr)
        sys.exit(1)
    series_rows = rows[-SERIES_DAYS:]
    today = rows[-1]
    meta = load_meta()

    rk_dates = ranking_dates()
    novels = build_novels(day, rk_dates, meta)
    anime_now = airing_anime(day, rk_dates, meta)
    risers = [x for x in novels if x["accel"] is not None and x["accel"] > 0]
    risers.sort(key=lambda x: x["accel"] / max(x["daily_point"] - x["accel"], 30), reverse=True)
    newcomers = [x for x in novels if "NEW" in x["tags"]]
    long_runners = sorted(novels, key=lambda x: (-x["streak"], x["rank"]))

    genre_list = []
    for code, (count, dp) in sorted(today["genres"].items(), key=lambda kv: kv[1][1], reverse=True):
        genre_list.append({
            "code": code,
            "name": GENRE_MAP.get(int(code), code) if code.isdigit() else code,
            "count": count,
            "dp": dp,
            "share": round(dp / today["total_dp"], 4),
            "spark": [round(r["genres"].get(code, [0, 0])[1] / (r["total_dp"] or 1), 4) for r in series_rows],
        })

    keyword_table = trend_table(rows, series_rows, "keywords", 60)
    pair_table = trend_table(rows, series_rows, "pairs", 60, min_count=5)
    prev_date = rows[-2]["date"] if len(rows) >= 2 else None

    report = {
        "generated_at": datetime.now(JST).isoformat(timespec="seconds"),
        "date": day,
        "compared_with": prev_date,
        "days_of_history": len(hdates),
        "first_date": hdates[0],
        "summary": {
            "n": today["n"],
            "total_dp": today["raw_dp"],
            "turnover": today["turnover"],
            "new_entries": today["new_entries"],
            "top10_share": today["top10_share"],
            "coverage": today["coverage"],
        },
        "series": {
            "dates": [r["date"] for r in series_rows],
            "turnover": [r.get("turnover") for r in series_rows],
            "top10_share": [r.get("top10_share") for r in series_rows],
            "total_dp": [r.get("raw_dp") for r in series_rows],
            "new_entries": [r.get("new_entries") for r in series_rows],
        },
        "genres": genre_list,
        "keywords": keyword_table,
        "rising_keywords": movers(keyword_table),
        "saturating_keywords": [x for x in keyword_table
                                if x["signal"] == "saturating" and x["count"] >= MOVER_MIN_COUNT][:10],
        "cooling_keywords": sorted(
            [x for x in keyword_table if x["signal"] == "cooling" and x["count"] >= MOVER_MIN_COUNT],
            key=lambda x: x["change"] or 0,
        )[:10],
        "rising_pairs": movers(pair_table),
        "top_pairs": pair_table[:20],
        "novels": novels[:TOP_N],
        "risers": risers[:15],
        "newcomers": newcomers[:15],
        "long_runners": long_runners[:10],
        "airing_anime": anime_now,
    }
    report["auto_summary"] = auto_summary(report, rows)
    write_json(REPORT_PATH, report)
    print(f"report {day}: compared_with={prev_date}, history={len(hdates)} days, turnover={today['turnover']}")


if __name__ == "__main__":
    main()
