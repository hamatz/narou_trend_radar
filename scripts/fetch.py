"""毎日の取得。

1. ライブのスナップショット（日間・週間pt上位。ブクマ数・文字数など詳細つき）
2. 公式日間ランキング（集計の正本）を今日と直近の取りこぼし分だけ取り込み、
   新しく現れた作品のメタデータを補う
"""
from __future__ import annotations

import argparse

import narou
from backfill import ingest
from common import (
    UNIVERSE_SIZE, add_days, date_range, load_meta, ranking_path, today_jst, write_ranking,
    write_snapshot,
)

# n=ncode t=タイトル w=作者 s=あらすじ bg=大ジャンル g=ジャンル k=キーワード
# nt=種別 e=連載状態 ga=話数 l=文字数 gf=初回掲載日 gl=最終掲載日
# gp=総合pt dp=日間pt wp=週間pt mp=月間pt f=ブクマ数 imp=感想数 ah=評価者数 a=評価pt
FIELDS = "n-t-w-s-bg-g-k-nt-e-ga-l-gf-gl-gp-dp-wp-mp-f-imp-ah-a"
ORDERS = ["dailypoint", "weeklypoint"]
STORY_MAX = 300


def slim(item: dict) -> dict:
    story = (item.get("story") or "").replace("\r", "").replace("\n", " ").strip()
    return {
        "ncode": str(item["ncode"]).upper(),
        "title": item.get("title", ""),
        "writer": item.get("writer", ""),
        "story": story[:STORY_MAX],
        "biggenre": item.get("biggenre"),
        "genre": item.get("genre"),
        "keyword": item.get("keyword", ""),
        "novel_type": item.get("novel_type"),
        "end": item.get("end"),
        "episodes": item.get("general_all_no", 0),
        "length": item.get("length", 0),
        "first_up": item.get("general_firstup"),
        "last_up": item.get("general_lastup"),
        "global_point": item.get("global_point", 0),
        "daily_point": item.get("daily_point", 0),
        "weekly_point": item.get("weekly_point", 0),
        "monthly_point": item.get("monthly_point", 0),
        "fav": item.get("fav_novel_cnt", 0),
        "impressions": item.get("impression_cnt", 0),
        "raters": item.get("all_hyoka_cnt", 0),
        "rating_point": item.get("all_point", 0),
    }


def fetch_snapshot() -> list[dict]:
    merged: dict[str, dict] = {}
    for order in ORDERS:
        rows = narou.novel_search({"of": FIELDS, "order": order, "lim": UNIVERSE_SIZE})
        for rank, raw in enumerate(rows, start=1):
            item = merged.setdefault(str(raw["ncode"]).upper(), slim(raw))
            item[f"rank_{order}"] = rank
        print(f"snapshot {order}: {len(rows)} items")
    return sorted(merged.values(), key=lambda x: x.get("rank_dailypoint") or 10**6)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=today_jst())
    args = ap.parse_args()

    items = fetch_snapshot()
    print(f"saved {write_snapshot(args.date, items)} ({len(items)} novels)")

    # 今日の日間ランキング: 小説APIの日間ポイント順は公式ランキングと同じ値なので、
    # スナップショットから作る（ランキングAPIは GitHub Actions からだと拒否されることがある）
    today_rank = sorted(
        ([x["ncode"], x["daily_point"], x["rank_dailypoint"]] for x in items if x.get("rank_dailypoint") and x["rank_dailypoint"] <= UNIVERSE_SIZE),
        key=lambda r: r[2],
    )
    if not ranking_path(args.date).exists():
        write_ranking(args.date, today_rank)

    # 取りこぼした直近の日はランキングAPIで補う（拒否されたら諦めて続行）
    meta = load_meta()
    dates = list(date_range(add_days(args.date, -7), args.date))
    ingest(dates, meta, from_snapshot={x["ncode"]: x for x in items}, strict=False)


if __name__ == "__main__":
    main()
