"""公式日間ランキングを期間指定で取り込み、作品メタデータを補う（再開可能）。

  python scripts/backfill.py --from 2013-05-01 --to 2013-12-31
  python scripts/backfill.py --year 2014

既に取り込んだ日は飛ばすので、途中で止まっても同じコマンドで続きから再開できる。
"""
from __future__ import annotations

import argparse
import time

import narou
from common import (
    FIRST_RANKING_DATE, date_range, load_meta, meta_from_api, ranking_path,
    read_ranking, save_meta_additions, today_jst, update_first_ranked, write_ranking,
)

SAVE_EVERY = 30  # 何日ごとにメタデータを確定保存するか


def resolve_meta(meta: dict, pending: dict[str, str], from_snapshot: dict[str, dict] | None = None) -> int:
    """pending = {ncode: 初めて見た日}。未知の作品のメタデータを取得して保存する。"""
    if not pending:
        return 0
    from_snapshot = from_snapshot or {}
    new_codes = [c for c in pending if c not in meta]
    found: dict[str, dict] = {}
    need_api = []
    for c in new_codes:
        if c in from_snapshot:
            found[c] = from_snapshot[c]
        else:
            need_api.append(c)
    if need_api:
        found.update(narou.novel_meta(need_api))

    by_month: dict[str, dict] = {}
    for c in new_codes:
        first = pending[c]
        rec = meta_from_api(found[c]) | {"fr": first} if c in found else None
        meta[c] = rec
        by_month.setdefault(first[:7], {})[c] = rec
    for month, add in by_month.items():
        save_meta_additions(add, month)

    # 既知の作品で、より古い登場日が見つかったもの
    new_set = set(new_codes)
    older = {c: d for c, d in pending.items() if c not in new_set and meta.get(c)
             and (not meta[c].get("fr") or d < meta[c]["fr"])}
    if older:
        update_first_ranked(meta, older)
    return len(new_codes)


def ingest(dates: list[str], meta: dict, from_snapshot: dict[str, dict] | None = None,
           verbose: bool = True, strict: bool = True) -> list[str]:
    """dates のうち未取得のランキングを取り込む。取り込んだ日付のリストを返す。
    strict=False のときは、ランキングAPIに拒否されても警告だけ出して続ける。"""
    done: list[str] = []
    pending: dict[str, str] = {}
    t0 = time.time()
    for i, d in enumerate(dates):
        rows = read_ranking(d)
        if rows is None:
            try:
                rows = narou.ranking(d)
            except narou.Forbidden as e:
                if strict:
                    raise
                print(f"{d}: ranking API refused ({e}); skipped")
                continue
            if rows is None:
                if verbose:
                    print(f"{d}: ranking not available")
                continue
            write_ranking(d, rows)
            done.append(d)
        for code, _pt, _rank in rows:
            if code not in pending or d < pending[code]:
                pending[code] = d
        if (i + 1) % SAVE_EVERY == 0:
            n = resolve_meta(meta, pending, from_snapshot)
            pending.clear()
            if verbose:
                print(f"{d}: {i + 1}/{len(dates)} days, +{n} novels, {time.time() - t0:.0f}s")
    n = resolve_meta(meta, pending, from_snapshot)
    if verbose:
        print(f"finished: {len(done)} new days, +{n} novels in last batch, {time.time() - t0:.0f}s")
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", dest="end")
    ap.add_argument("--year", type=int)
    args = ap.parse_args()

    if args.year:
        start, end = f"{args.year}-01-01", f"{args.year}-12-31"
    else:
        start, end = args.start or FIRST_RANKING_DATE, args.end or today_jst()
    start = max(start, FIRST_RANKING_DATE)
    end = min(end, today_jst())
    dates = [d for d in date_range(start, end)]
    missing = [d for d in dates if not ranking_path(d).exists()]
    print(f"backfill {start}..{end}: {len(dates)} days, {len(missing)} to fetch")
    meta = load_meta()
    ingest(dates, meta)


if __name__ == "__main__":
    main()
