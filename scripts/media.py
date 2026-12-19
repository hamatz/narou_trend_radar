"""Wikipedia日本語版の一覧ページから、テレビアニメとテレビドラマの放送時期を抜き出す。

  python scripts/media.py           # 7日以上前に取得していれば取り直す
  python scripts/media.py --force

出典:
  アニメ: 「日本のテレビアニメ作品一覧 (2010年代 前半/後半, 2020年代 前半/後半)」… 開始日・終了日つき
  ドラマ: 「日本のテレビドラマ一覧 (2010年代/2020年代)」… クール（四半期）単位
  なろう原作の判定: 「Category:小説家になろうの小説」の記事、または作品ページ
                    （ncode.syosetu.com）へのリンクを持つ記事と、一覧の作品記事が一致するもの

方針は events.py と同じ: 選別・要約はせず、一覧の行をそのまま記録する。
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.parse
from datetime import datetime

from common import DATA_DIR, JST, read_gz_json, write_gz_json
from events import API, USER_AGENT, to_plain

MEDIA_PATH = DATA_DIR / "media" / "media.json.gz"
FIRST_YEAR = 2013
REFRESH_DAYS = 7
PARSER_VERSION = 3  # 抜き出し方を変えたら上げる（7日待たずに取り直す）
DRAMA_DATES_PATH = DATA_DIR / "media" / "drama_dates.json.gz"
# 終了日が一覧に無いアニメ（多くは放送中）の推定: 12話前後の作品の実際の放送日数の中央値（77日=11週）
ASSUMED_ANIME_DAYS = 77
ASSUMED_DRAMA_DAYS = 63  # ドラマ（10話前後）の推定
ANIME_PAGES = [
    "日本のテレビアニメ作品一覧 (2010年代 前半)",
    "日本のテレビアニメ作品一覧 (2010年代 後半)",
    "日本のテレビアニメ作品一覧 (2020年代 前半)",
    "日本のテレビアニメ作品一覧 (2020年代 後半)",
]
DRAMA_PAGES = [
    "日本のテレビドラマ一覧 (2010年代)",
    "日本のテレビドラマ一覧 (2020年代)",
]
NAROU_CATEGORY = "Category:小説家になろうの小説"
NCODE_RE = re.compile(r"ncode\.syosetu\.com/(n\d{4}[a-z]{1,3})", re.I)


# ---------- API ----------
def api(params: dict) -> dict:
    import json
    import urllib.request
    q = {"format": "json", "formatversion": 2, **params}
    req = urllib.request.Request(f"{API}?{urllib.parse.urlencode(q)}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as res:
        data = json.loads(res.read().decode("utf-8"))
    time.sleep(0.5)
    return data


def page_wikitext(title: str) -> tuple[str, int]:
    d = api({"action": "parse", "page": title, "prop": "wikitext|revid", "redirects": 1})
    return d["parse"]["wikitext"], d["parse"]["revid"]


def narou_articles() -> tuple[set[str], dict[str, list[str]]]:
    """(なろう原作の記事名, 記事名→ncode のリスト)"""
    cat: set[str] = set()
    cont: dict = {}
    while True:
        d = api({"action": "query", "list": "categorymembers", "cmtitle": NAROU_CATEGORY,
                 "cmlimit": 500, "cmtype": "page", **cont})
        cat.update(x["title"] for x in d["query"]["categorymembers"])
        if "continue" not in d:
            break
        cont = d["continue"]
    ncodes: dict[str, list[str]] = {}
    cont = {}
    while True:
        d = api({"action": "query", "list": "exturlusage", "euquery": "ncode.syosetu.com",
                 "euprotocol": "https", "eunamespace": 0, "eulimit": 500, **cont})
        for x in d["query"]["exturlusage"]:
            m = NCODE_RE.search(x["url"])
            if m:
                lst = ncodes.setdefault(x["title"], [])
                code = m.group(1).upper()
                if code not in lst:
                    lst.append(code)
        if "continue" not in d:
            break
        cont = d["continue"]
    return cat, ncodes


def resolve_redirects(titles: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        d = api({"action": "query", "titles": "|".join(chunk), "redirects": 1})
        for r in d["query"].get("normalized", []):
            out[r["from"]] = r["to"]
        redirects = {r["from"]: r["to"] for r in d["query"].get("redirects", [])}
        for t in chunk:
            n = out.get(t, t)
            out[t] = redirects.get(n, n)
    return out


# ---------- 表の解析 ----------
_LINK = re.compile(r"\[\[([^\[\]|]+)(?:\|([^\[\]]*))?\]\]")
_HEAD = re.compile(r"^(=+)\s*(.*?)\s*\1\s*$")
_MD = re.compile(r"(?:(\d{4})年)?\s*(\d{1,2})月\s*(\d{1,2})日")


def _rows(table_text: str) -> list[list[str]]:
    """wikitable の行をセルのリストにする。
    「|a||b||c」（1行にまとめる書き方）と「|a」「|b」…（1セル1行の書き方）の両方を読む。"""
    rows = []
    for chunk in re.split(r"\n\|-[^\n]*", table_text):
        cells: list[str] = []
        for ln in chunk.split("\n"):
            if not ln.strip() or ln.startswith(("!", "{|", "|}", "|+")):
                continue
            if ln.startswith("|"):
                cells += [c.strip() for c in ln[1:].lstrip("|").split("||")]
            elif cells:
                cells[-1] = (cells[-1] + " " + ln.strip()).strip()  # セルの続きの行
        if cells:
            rows.append(cells)
    return rows


def _first_link(cell: str) -> tuple[str | None, str]:
    m = _LINK.search(cell)
    label = to_plain(cell).strip(" |")
    if not m:
        return None, label
    target = m.group(1).split("#")[0].strip()
    return target or None, label


def parse_anime(wikitext: str) -> list[dict]:
    items = []
    year = None
    for block in re.split(r"(?m)^(?==)", wikitext):
        first = block.split("\n", 1)[0]
        h = _HEAD.match(first)
        if h:
            ym = re.match(r"(\d{4})年", h.group(2))
            if ym:
                year = int(ym.group(1))
        if year is None or year < FIRST_YEAR or "{|" not in block:
            continue
        for cells in _rows(block):
            if len(cells) < 2:
                continue
            dates = _MD.findall(to_plain(cells[0]))
            if not dates:
                continue
            sy, sm, sd = dates[0]
            sy = int(sy) if sy else year
            start = f"{sy}-{int(sm):02d}-{int(sd):02d}"
            end = None
            if len(dates) > 1:
                ey, em, ed = dates[1]
                ey = int(ey) if ey else (sy if int(em) >= int(sm) else sy + 1)
                end = f"{ey}-{int(em):02d}-{int(ed):02d}"
            target, label = _first_link(cells[1])
            items.append({
                "kind": "anime",
                "start": start,
                "end": end,
                "precision": "day",
                "title": label,
                "article": target,
                "studio": to_plain(cells[2]) if len(cells) > 2 else "",
                "station": to_plain(cells[3]) if len(cells) > 3 else "",
                "episodes": to_plain(cells[4]) if len(cells) > 4 else "",
            })
    return items


_QUARTER = re.compile(r"(\d{1,2})月\s*[-–〜~]\s*(\d{1,2})月")


def parse_drama(wikitext: str) -> list[dict]:
    items = []
    year = None
    for block in re.split(r"(?m)^(?==)", wikitext):
        first = block.split("\n", 1)[0]
        h = _HEAD.match(first)
        if h:
            ym = re.match(r"(\d{4})年", h.group(2))
            year = int(ym.group(1)) if ym else None
        if year is None or year < FIRST_YEAR or "{|" not in block:
            continue
        for table in re.findall(r"\{\|.*?\n\|\}", block, re.S):
            cap = re.search(r"^\|\+\s*(.*)$", table, re.M)
            qm = _QUARTER.search(cap.group(1)) if cap else None
            if not qm:
                continue
            m1, m2 = int(qm.group(1)), int(qm.group(2))
            end_month_last = {2: 28, 4: 30, 6: 30, 9: 30, 11: 30}.get(m2, 31)
            for cells in _rows(table):
                if len(cells) < 2 or not _LINK.search(cells[0]) and not cells[0]:
                    continue
                target, label = _first_link(cells[0])
                if not label:
                    continue
                items.append({
                    "kind": "drama",
                    "start": f"{year}-{m1:02d}-01",
                    "end": f"{year}-{m2:02d}-{end_month_last}",
                    "precision": "quarter",
                    "title": label,
                    "article": target,
                    "genre": to_plain(cells[1]) if len(cells) > 1 else "",
                    "station": to_plain(cells[2]) if len(cells) > 2 else "",
                })
    return items


def _base(title: str) -> str:
    return re.sub(r"\s*\((?:テレビ)?(?:アニメ|ドラマ)[^)]*\)\s*$", "", title)


def mark_narou(items: list[dict], cat: set[str], ncodes: dict[str, list[str]], redirects: dict[str, str]) -> None:
    for it in items:
        it["narou"] = False
        it["ncodes"] = []
        a = it.get("article")
        if not a:
            continue
        cands = []
        for t in (a, redirects.get(a, a)):
            cands += [t, _base(t)]
        for c in cands:
            if c in cat or c in ncodes:
                it["narou"] = True
                it["narou_article"] = c
                it["ncodes"] = ncodes.get(c, [])
                break


# ---------- 放送期間の確定・推定 ----------
# 各行に end_eff（実効的な終了日）と basis（根拠）を付ける。
#   actual   … 一覧または作品記事に書かれた開始日・終了日
#   episodes … 終了日は無いが「全N話」から週1回として計算
#   assumed  … 終了日も話数も無い（多くは放送中）。アニメ11週・ドラマ9週と推定
#   quarter  … ドラマで作品記事から日付が取れず、クール（3か月）単位のまま
_EP = re.compile(r"全\s*(\d+)\s*(?:話|回)")


def fill_anime_estimates(items: list[dict]) -> None:
    for it in items:
        if it["kind"] != "anime":
            continue
        if it.get("end"):
            it["end_eff"], it["basis"] = it["end"], "actual"
            continue
        m = _EP.search(it.get("episodes") or "")
        if m and "回（" not in (it.get("episodes") or ""):
            it["end_eff"], it["basis"] = _add_days(it["start"], (int(m.group(1)) - 1) * 7), "episodes"
        else:
            it["end_eff"], it["basis"] = _add_days(it["start"], ASSUMED_ANIME_DAYS), "assumed"


_PERIOD_LINE = re.compile(r"^\|\s*放送期間\s*=\s*(.*)$", re.M)
_FULL_DATE = re.compile(r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日")
_PART_DATE = re.compile(r"(?:(\d{4})年)?\s*(\d{1,2})月\s*(\d{1,2})日")


def parse_periods(wikitext: str) -> list[list]:
    """作品記事のインフォボックスの「放送期間」から [開始日, 終了日 or None] のリストを取る。"""
    out = []
    for raw in _PERIOD_LINE.findall(wikitext):
        text = to_plain(raw)
        m = _FULL_DATE.search(text)
        if not m:
            continue
        sy, sm, sd = int(m.group(1)), int(m.group(2)), int(m.group(3))
        start = f"{sy}-{sm:02d}-{sd:02d}"
        rest = text[m.end():]
        end = None
        dash = re.match(r"\s*[-–〜~－]\s*(.*)", rest)
        if dash:
            tail = dash.group(1).strip()
            e = _PART_DATE.match(tail)
            d_only = re.match(r"(\d{1,2})日", tail)
            if e:
                ey = int(e.group(1)) if e.group(1) else (sy if int(e.group(2)) >= sm else sy + 1)
                end = f"{ey}-{int(e.group(2)):02d}-{int(e.group(3)):02d}"
            elif d_only:  # 「3月22日 - 29日」のように同じ月で日だけ書く形
                end = f"{sy}-{sm:02d}-{int(d_only.group(1)):02d}"
        out.append([start, end])
    return out


def drama_dates(articles: list[str], redirects: dict[str, str]) -> dict[str, list]:
    """ドラマ記事ごとの放送期間。一度取れた記事は保存して再利用し、放送中（終了日なし）と新しい記事だけ取り直す。"""
    cache = read_gz_json(DRAMA_DATES_PATH) or {}
    todo = []
    for a in articles:
        got = cache.get(a)
        if got is None or any(e is None for _, e in got):
            todo.append(a)
    for i in range(0, len(todo), 20):
        chunk = todo[i:i + 20]
        canon = {a: redirects.get(a, a) for a in chunk}
        d = api({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                 "titles": "|".join(sorted(set(canon.values())))})
        content = {}
        for pg in d["query"].get("pages", []):
            revs = pg.get("revisions")
            if revs:
                content[pg["title"]] = revs[0]["slots"]["main"]["content"]
        for a in chunk:
            cache[a] = parse_periods(content.get(canon[a], ""))
    if todo:
        write_gz_json(DRAMA_DATES_PATH, dict(sorted(cache.items())))
    print(f"  drama articles: {len(articles)} ({len(todo)} fetched)")
    return cache


def apply_drama_dates(items: list[dict], dates: dict[str, list]) -> None:
    for it in items:
        if it["kind"] != "drama":
            continue
        q_start, q_end = it["start"], it["end"]
        it["end"] = None
        best = None
        for s, e in dates.get(it.get("article") or "", []):
            if _add_days(q_start, -45) <= s <= q_end:
                if best is None or abs(_days(s, q_start)) < abs(_days(best[0], q_start)):
                    best = (s, e)
        if best:
            it["start"], it["precision"] = best[0], "day"
            if best[1]:
                it["end"], it["end_eff"], it["basis"] = best[1], best[1], "actual"
            else:
                it["end_eff"], it["basis"] = _add_days(best[0], ASSUMED_DRAMA_DAYS), "assumed"
        else:
            it["end_eff"], it["basis"] = q_end, "quarter"


def _days(a: str, b: str) -> int:
    from datetime import date
    return (date.fromisoformat(a) - date.fromisoformat(b)).days


# ---------- 実行 ----------
def update(force: bool = False) -> str:
    old = read_gz_json(MEDIA_PATH)
    now = datetime.now(JST)
    if old and not force and old.get("parser", 1) >= PARSER_VERSION:
        fetched = datetime.fromisoformat(old["fetched_at"])
        if (now - fetched).days < REFRESH_DAYS:
            return "skip"
    sources, items = [], []
    for title in ANIME_PAGES + DRAMA_PAGES:
        try:
            text, revid = page_wikitext(title)
        except Exception as e:
            print(f"  {title}: failed ({e})", file=sys.stderr)
            continue
        parsed = parse_anime(text) if title in ANIME_PAGES else parse_drama(text)
        items += parsed
        sources.append({"title": title, "revid": revid,
                        "url": f"https://ja.wikipedia.org/wiki/{urllib.parse.quote(title)}"})
        print(f"  {title}: {len(parsed)} rows")
    if not items:
        return "failed"
    cat, ncodes = narou_articles()
    articles = sorted({it["article"] for it in items if it.get("article")})
    redirects = resolve_redirects(articles)
    mark_narou(items, cat, ncodes, redirects)
    fill_anime_estimates(items)
    dramas = sorted({it["article"] for it in items if it["kind"] == "drama" and it.get("article")})
    apply_drama_dates(items, drama_dates(dramas, redirects))
    items.sort(key=lambda x: (x["start"], x["kind"], x["title"]))
    write_gz_json(MEDIA_PATH, {
        "fetched_at": now.isoformat(timespec="seconds"),
        "parser": PARSER_VERSION,
        "license": "CC BY-SA 4.0",
        "sources": sources,
        "items": items,
    })
    n_narou = sum(1 for it in items if it["narou"])
    return f"{len(items)} items ({n_narou} narou-original)"


def airing(it: dict, start: str, end: str) -> bool:
    """期間 [start, end]（YYYY-MM-DD）に放送中だったか（終了日が無いものは推定の終了日 end_eff で判定）。"""
    s = it["start"]
    e = it.get("end") or it.get("end_eff") or _add_days(s, ASSUMED_ANIME_DAYS)
    return s <= end and e >= start


def _add_days(d: str, n: int) -> str:
    from datetime import date, timedelta
    return (date.fromisoformat(d) + timedelta(days=n)).isoformat()


def build_bundle(out_path) -> None:
    """ダッシュボード用の media.json（デプロイ時に生成）。
    なろう原作アニメの原作について、月ごとのランキング状況（ランクイン日数・最高位）も添える。"""
    import json
    from collections import defaultdict
    from common import load_meta, ranking_dates, read_ranking

    data = read_gz_json(MEDIA_PATH)
    if not data:
        print("no media data")
        return
    items = []
    targets: set[str] = set()
    for it in sorted(data["items"], key=lambda x: (x["start"], x["kind"], x["title"])):
        # [種別, 開始, 実効終了日, 題名, なろう原作, ncode, 制作会社/ジャンル, 根拠]
        # 根拠: "" = 実際の日付, "e" = 話数から計算, "a" = 推定（放送中など）, "q" = クール単位
        items.append([
            0 if it["kind"] == "anime" else 1, it["start"], it.get("end_eff") or it.get("end") or "", it["title"],
            1 if it["narou"] else 0, it["ncodes"], it.get("studio") or it.get("genre") or "",
            {"actual": "", "episodes": "e", "assumed": "a", "quarter": "q"}.get(it.get("basis", "actual"), ""),
        ])
        if it["narou"] and it["kind"] == "anime":
            targets.update(it["ncodes"])

    days = defaultdict(lambda: defaultdict(int))
    best: dict = defaultdict(dict)
    for d in ranking_dates():
        m = d[:7]
        for code, _pt, rank in read_ranking(d) or []:
            if code in targets:
                days[code][m] += 1
                if rank < best[code].get(m, 999):
                    best[code][m] = rank
    meta = load_meta()
    traces = {}
    for code in sorted(targets):
        rec = meta.get(code) or {}
        traces[code] = {
            "title": rec.get("t") or "",
            "months": {m: [days[code][m], best[code][m]] for m in sorted(days[code])},
        }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"sources": data["sources"], "fetched_at": data["fetched_at"],
                                    "items": items, "traces": traces}, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8")
    print(f"media bundle: {len(items)} items, {len(traces)} narou traces")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--bundle", help="ダッシュボード用の media.json をこのパスに書き出して終了")
    args = ap.parse_args()
    if args.bundle:
        from pathlib import Path
        build_bundle(Path(args.bundle))
        return
    try:
        print(f"media: {update(args.force)}")
    except Exception as e:  # Wikipedia 側の失敗でなろうの集計を止めない
        print(f"media: failed ({e})", file=sys.stderr)


if __name__ == "__main__":
    main()
