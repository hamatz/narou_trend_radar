"""Wikipedia日本語版「YYYY年の日本」から、その年の出来事を機械的に抜き出して保存する。

  python scripts/events.py            # 欠けている年と、今年（7日以上前に取得していれば）を更新
  python scripts/events.py --all      # 2013年〜今年をすべて取り直す
  python scripts/events.py --year 2015

方針（「卒業アルバム」方式）:
  - 何を載せるかは選ばない。「できごと」節の項目をすべて、日付つきでそのまま残す
  - 要約や言い換えはしない（ウィキ記法を外して平文にするだけ）
  - 解釈を含む「世相」の説明文は使わず、外部機関が決める「今年の漢字」「新語・流行語大賞」だけを拾う
  - なろうのデータとの関連づけは一切しない

出典の文章は CC BY-SA 4.0。保存ファイルとダッシュボードに出典ページと版を明記する。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

from common import DATA_DIR, JST, read_gz_json, write_gz_json

EVENTS_DIR = DATA_DIR / "events"
FIRST_YEAR = 2013
API = "https://ja.wikipedia.org/w/api.php"
USER_AGENT = "narou-trend-radar/1.0 (https://github.com/hamatz/narou_trend_radar)"
REFRESH_DAYS = 7  # 今年のページは更新が続くので、この日数ごとに取り直す
PARSER_VERSION = 2  # 抜き出し方を変えたら上げる（保存済みの年も取り直す）


# ---------- 取得 ----------
def fetch_wikitext(title: str) -> tuple[str, int] | None:
    q = {
        "action": "parse", "page": title, "prop": "wikitext|revid",
        "format": "json", "formatversion": 2, "redirects": 1,
    }
    req = urllib.request.Request(f"{API}?{urllib.parse.urlencode(q)}", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as res:
        data = json.loads(res.read().decode("utf-8"))
    if "error" in data:
        return None
    return data["parse"]["wikitext"], data["parse"]["revid"]


# ---------- ウィキ記法 → 平文 ----------
_REF = re.compile(r"<ref[^>/]*/>|<ref[^>]*>.*?</ref>", re.S)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_TEMPLATE = re.compile(r"\{\{([^{}]*)\}\}")
_FILE = re.compile(r"\[\[(?:File|ファイル|画像|Image|Category|カテゴリ):[^\]]*\]\]", re.I)
_LINK = re.compile(r"\[\[([^\[\]|]*)(?:\|([^\[\]]*))?\]\]")
_EXTLINK = re.compile(r"\[(?:https?:)?//[^\s\]]+\s*([^\]]*)\]")


def _template(m: re.Match) -> str:
    parts = [p.strip() for p in m.group(1).split("|")]
    name = parts[0].lower()
    args = [p for p in parts[1:] if "=" not in p]
    if name in ("仮リンク", "illm", "ill2") and args:
        return args[0]
    if name in ("lang", "lang-en", "en", "nihongo") and args:
        return args[-1]
    if name in ("nowrap", "small", "smaller", "big", "ruby", "読み仮名", "jis2004フォント", "linktext") and args:
        return args[0]
    return ""


def link_targets(s: str) -> list[str]:
    out = []
    for m in _LINK.finditer(s):
        t = m.group(1).strip()
        if t and not re.fullmatch(r"\d+月\d+日|\d+年", t) and not t.startswith(":wikt:"):
            out.append(t.split("#")[0])
    return out


def _strip_files(s: str) -> str:
    """[[ファイル:...]] を、中に入れ子のリンクがあっても丸ごと消す。"""
    out, i = [], 0
    pat = re.compile(r"\[\[(?:File|ファイル|画像|Image):", re.I)
    while True:
        m = pat.search(s, i)
        if not m:
            out.append(s[i:])
            return "".join(out)
        out.append(s[i:m.start()])
        depth, j = 0, m.start()
        while j < len(s):
            if s.startswith("[[", j):
                depth += 1
                j += 2
            elif s.startswith("]]", j):
                depth -= 1
                j += 2
                if depth == 0:
                    break
            else:
                j += 1
        i = j


def to_plain(s: str) -> str:
    s = _strip_files(s)
    s = _REF.sub("", s)
    s = _COMMENT.sub("", s)
    for _ in range(5):
        s2 = _TEMPLATE.sub(_template, s)
        if s2 == s:
            break
        s = s2
    s = _FILE.sub("", s)
    s = _LINK.sub(lambda m: (m.group(2) if m.group(2) is not None else m.group(1)).replace(":wikt:", ""), s)
    s = _EXTLINK.sub(lambda m: m.group(1), s)
    s = _TAG.sub("", s)
    s = s.replace("'''", "").replace("''", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


# ---------- 解析 ----------
_SECTION = re.compile(r"^(=+)\s*(.*?)\s*\1\s*$")
_DATE_LEAD = re.compile(r"^\[\[(\d+)月(\d+)日\]\](?:\s*[〜~～\-–―]\s*\[\[\d+月\d+日\]\])?\s*(?:[-–―－:：]\s*)?(.*)$")


def sections(wikitext: str) -> dict[str, str]:
    """「レベル:見出し」→ 本文。同じ見出しが複数あれば最初のもの。"""
    out: dict[str, list[str]] = {}
    stack: list[str] = []
    cur = None
    for line in wikitext.split("\n"):
        m = _SECTION.match(line)
        if m:
            level = len(m.group(1))
            stack = stack[: level - 2] + [m.group(2)]
            cur = "/".join(stack)
            out.setdefault(cur, [])
            continue
        if cur is not None:
            out[cur].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def parse_events(year: int, wikitext: str) -> list[dict]:
    secs = sections(_REF.sub("", _COMMENT.sub("", wikitext)))
    events = []
    for month in range(1, 13):
        body = secs.get(f"できごと/{month}月")
        if body is None:
            continue
        day, mon = None, month  # 「* [[1月1日]]」だけの行の下に「** 項目」が並ぶ形式のため
        for line in body.split("\n"):
            m = re.match(r"^(\*+)\s*(.*)$", line)
            if not m:
                continue
            depth, rest = len(m.group(1)), m.group(2).strip()
            if depth >= 3:
                continue  # 補足の補足は省く
            if depth == 1:
                dm = _DATE_LEAD.match(rest)
                if dm:
                    mon, day = int(dm.group(1)), int(dm.group(2))
                    rest = dm.group(3).strip()
                    if not rest:
                        continue  # 日付だけの行
                else:
                    day, mon = None, month   # 「上旬」「日付不明」など
            text = to_plain(rest)
            if not text or len(text) < 4:
                continue
            events.append({
                "date": f"{year}-{mon:02d}-{day:02d}" if day else f"{year}-{month:02d}",
                "text": text,
                "links": link_targets(rest)[:5],
            })
    return events


def parse_year_markers(year: int, wikitext: str) -> dict:
    """今年の漢字・新語流行語大賞（年間大賞）。見つからなければ空。
    2023年までは「YYYY年の漢字」「YYYY年の流行語」節に太字で、
    2024年以降は「今年の漢字」「流行語」節に箇条書きで書かれている。"""
    secs = sections(_REF.sub("", _COMMENT.sub("", wikitext)))
    out = {}
    for key, body in secs.items():
        leaf = key.split("/")[-1]
        if leaf in (f"{year}年の漢字", "今年の漢字") and "kanji" not in out:
            m = (re.search(r"「'''(.*?)'''」", body)
                 or re.search(r"\[\[:wikt:[^|\]]+\|([^\]]+)\]\]", body)
                 or re.search(r"[『「]([^』」]{1,3})[』」]", body))
            if m:
                out["kanji"] = to_plain(m.group(1))
        if leaf in (f"{year}年の流行語", "流行語", "新語・流行語大賞") and "buzzwords" not in out:
            lines = body.split("\n")
            words: list[str] = []
            # 新しい書式: 「年間大賞」の行の下に続く箇条書き
            for i, ln in enumerate(lines):
                if re.match(r"^[:;*\s]*年間大賞", ln):
                    for nxt in lines[i + 1:]:
                        mm = re.match(r"^:?\*\*+\s*(.*)$", nxt.strip())
                        if not mm:
                            break
                        w = re.split(r"[（(]", to_plain(mm.group(1)))[0].strip()
                        if w:
                            words.append(w)
                    break
            # 古い書式: 最初の太字の行の受賞語
            if not words:
                first = next((ln for ln in lines if "'''" in ln), "")
                words = [to_plain(w) for w in re.findall(r"'''(.*?)'''", first)]
            if words:
                out["buzzwords"] = words
    return out


# ---------- 保存 ----------
def update_year(year: int, force: bool = False) -> str:
    path = EVENTS_DIR / f"{year}.json.gz"
    old = read_gz_json(path)
    now = datetime.now(JST)
    if old and not force and old.get("parser", 1) >= PARSER_VERSION:
        fetched = datetime.fromisoformat(old["source"]["fetched_at"])
        is_closed = year < now.year - 1 or (year == now.year - 1 and now.month > 3)
        if is_closed or (now - fetched).days < REFRESH_DAYS:
            return "skip"
    title = f"{year}年の日本"
    got = fetch_wikitext(title)
    if got is None:
        return "missing"
    wikitext, revid = got
    if old and old["source"]["revid"] == revid and old.get("parser", 1) >= PARSER_VERSION:
        return "unchanged"
    data = {
        "year": year,
        "parser": PARSER_VERSION,
        "source": {
            "title": title,
            "url": f"https://ja.wikipedia.org/wiki/{urllib.parse.quote(title)}",
            "revid": revid,
            "permalink": f"https://ja.wikipedia.org/w/index.php?oldid={revid}",
            "license": "CC BY-SA 4.0",
            "fetched_at": now.isoformat(timespec="seconds"),
        },
        "markers": parse_year_markers(year, wikitext),
        "events": parse_events(year, wikitext),
    }
    write_gz_json(path, data)
    return f"{len(data['events'])} events"


BUNDLE_TEXT_MAX = 160


def build_bundle(out_path) -> None:
    """ダッシュボード用にまとめた events.json を作る（デプロイ時に生成し、リポジトリには入れない）。"""
    years, months = {}, {}
    for p in sorted(EVENTS_DIR.glob("*.json.gz")):
        d = read_gz_json(p)
        years[str(d["year"])] = {"markers": d.get("markers", {}), "source": d["source"]}
        for e in d["events"]:
            key = e["date"][:7]
            day = e["date"][8:10] if len(e["date"]) > 7 else ""
            t = e["text"]
            if len(t) > BUNDLE_TEXT_MAX:
                t = t[:BUNDLE_TEXT_MAX] + "…"
            months.setdefault(key, []).append([day, t])
    for k in months:
        months[k].sort(key=lambda x: x[0] or "99")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"years": years, "months": months}, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8")
    print(f"bundle: {out_path} ({len(years)} years, {sum(map(len, months.values()))} events)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--year", type=int)
    ap.add_argument("--bundle", help="ダッシュボード用の events.json をこのパスに書き出して終了")
    args = ap.parse_args()
    if args.bundle:
        from pathlib import Path
        build_bundle(Path(args.bundle))
        return
    this_year = datetime.now(JST).year
    years = [args.year] if args.year else list(range(FIRST_YEAR, this_year + 1))
    for i, y in enumerate(years):
        try:
            result = update_year(y, force=args.all or bool(args.year))
        except Exception as e:  # Wikipedia 側の失敗でなろうの集計を止めない
            print(f"{y}: failed ({e})", file=sys.stderr)
            continue
        print(f"{y}: {result}")
        if result not in ("skip",) and i < len(years) - 1:
            time.sleep(1)


if __name__ == "__main__":
    main()
