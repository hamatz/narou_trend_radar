"""なろう小説APIから日間・週間ポイント上位を取得し、日次スナップショットを保存する。

外部ライブラリ不要（標準ライブラリのみ）。
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from common import UNIVERSE_SIZE, today_jst, write_snapshot

API_URL = "https://api.syosetu.com/novelapi/api/"
USER_AGENT = "narou-trend-radar/1.0 (+https://github.com/)"

# 出力項目（of パラメータ）
#   n=ncode t=タイトル w=作者 s=あらすじ bg=大ジャンル g=ジャンル k=キーワード
#   nt=種別 e=連載状態 ga=話数 l=文字数 gf=初回掲載日 gl=最終掲載日
#   gp=総合pt dp=日間pt wp=週間pt mp=月間pt f=ブクマ数 imp=感想数 ah=評価者数 a=評価pt nu=最終更新
FIELDS = "n-t-w-s-bg-g-k-nt-e-ga-l-gf-gl-gp-dp-wp-mp-f-imp-ah-a-nu"

# 取得するランキング（order, 件数）。lim の上限は 500。
RANKINGS = [("dailypoint", UNIVERSE_SIZE), ("weeklypoint", UNIVERSE_SIZE)]

STORY_MAX = 300  # スナップショットに残すあらすじの長さ（リポジトリ肥大化対策）


def call_api(params: dict, retries: int = 3) -> list[dict]:
    query = {"out": "json", "gzip": 5, "of": FIELDS, **params}
    url = f"{API_URL}?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                body = res.read()
            try:
                body = gzip.decompress(body)
            except OSError:
                pass  # 非圧縮で返ってきた場合
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, list) or not data or "allcount" not in data[0]:
                raise ValueError(f"unexpected response: {str(data)[:200]}")
            return data[1:]
        except (urllib.error.URLError, ValueError, TimeoutError) as e:
            last_err = e
            wait = 5 * (attempt + 1)
            print(f"API error ({e}); retry in {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError(f"API request failed: {last_err}")


def slim(item: dict) -> dict:
    story = (item.get("story") or "").replace("\r", "").replace("\n", " ").strip()
    if len(story) > STORY_MAX:
        story = story[:STORY_MAX] + "…"
    return {
        "ncode": str(item["ncode"]).upper(),
        "title": item.get("title", ""),
        "writer": item.get("writer", ""),
        "story": story,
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


def fetch_all() -> list[dict]:
    merged: dict[str, dict] = {}
    for i, (order, limit) in enumerate(RANKINGS):
        if i:
            time.sleep(2)  # サーバーに優しく
        rows = call_api({"order": order, "lim": limit})
        for rank, raw in enumerate(rows, start=1):
            item = slim(raw)
            entry = merged.setdefault(item["ncode"], item)
            entry[f"rank_{order}"] = rank
        print(f"fetched {order}: {len(rows)} items")
    items = list(merged.values())
    items.sort(key=lambda x: x.get("rank_dailypoint") or 10**6)
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=today_jst(), help="保存する日付 (YYYY-MM-DD)")
    args = ap.parse_args()

    items = fetch_all()
    path = write_snapshot(args.date, items)
    print(f"saved {path} ({len(items)} novels)")


if __name__ == "__main__":
    main()
