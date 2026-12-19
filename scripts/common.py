"""共通設定とファイル入出力。

データの置き場所（すべて日付・月単位の小さなファイルに分け、毎日の更新で
既存ファイルを書き換えないようにしている = Git の履歴が膨らまない）

  data/rankings/YYYY/YYYY-MM-DD.json.gz  公式日間ランキング [ [ncode, pt, rank], ... ]（正本）
  data/novels/YYYY-MM.json.gz            作品メタデータ（その月に初めて見た作品）
  data/snapshots/YYYY-MM-DD.json.gz      その日のライブ取得（ブクマ数など詳細。2026-12-19〜）
  data/history/YYYY/YYYY-MM-DD.json.gz   日次の集計行
  data/monthly/YYYY-MM.json.gz           月次の集計
  data/longterm.json                     全期間ダッシュボード用
  data/latest_report.json                今日のダッシュボード用
"""
from __future__ import annotations

import gzip
import json
import re
import unicodedata
from datetime import date as Date, datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RANKING_DIR = DATA_DIR / "rankings"
META_DIR = DATA_DIR / "novels"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
HISTORY_DIR = DATA_DIR / "history"
MONTHLY_DIR = DATA_DIR / "monthly"
INSIGHT_DIR = DATA_DIR / "insights"
REPORT_PATH = DATA_DIR / "latest_report.json"
LONGTERM_PATH = DATA_DIR / "longterm.json"
LEGACY_HISTORY = DATA_DIR / "history.jsonl"

FIRST_RANKING_DATE = "2013-05-01"  # ランキングAPIで取れる最古の日

UNIVERSE_SIZE = 300   # 公式日間ランキングの件数
TOP_N = 100           # 入れ替わり率などを測る上位の幅
SERIES_DAYS = 60      # 日次グラフの長さ
BASELINE_DAYS = 7     # 勢いの比較基準（直近の前の何日）
RECENT_DAYS = 3       # 「直近」とみなす日数（今日を含む）

GENRE_MAP = {
    101: "異世界〔恋愛〕", 102: "現実世界〔恋愛〕",
    201: "ハイファンタジー", 202: "ローファンタジー",
    301: "純文学", 302: "ヒューマンドラマ", 303: "歴史", 304: "推理",
    305: "ホラー", 306: "アクション", 307: "コメディー",
    401: "VRゲーム", 402: "宇宙", 403: "空想科学", 404: "パニック",
    9901: "童話", 9902: "詩", 9903: "エッセイ", 9904: "リプレイ",
    9999: "その他", 9801: "ノンジャンル",
}

# トレンド分析から外すキーワード（属性表示・注意書き系）
STOP_KEYWORDS = {
    "R15", "残酷な描写あり", "ボーイズラブ", "ガールズラブ",
    "日常", "シリアス", "ほのぼの", "ハッピーエンド", "コメディ", "ラブコメ",
    "男主人公", "女主人公", "主人公最強", "恋愛", "ファンタジー", "異世界",
}
# コンテスト・企画タグ（流行とは別物なので除外）
CONTEST_RE = re.compile(
    r"(大賞|コンテスト|ネトコン|小説賞|企画|キャンペーン|参加作品|応募|文芸展|"
    r"^ESN|ドリコム|なろうラジオ|童話20\d\d|ホラー20\d\d|(19|20)\d\d$)"
)
# 表記ゆれの寄せ（明らかに同じ語だけ。概念の束ねはLLMに任せる）
SYNONYMS = {
    "ざまあ": "ざまぁ", "ざまぁ系": "ざまぁ", "ざまあ系": "ざまぁ",
    "異世界転生もの": "異世界転生", "転生": "異世界転生",
    "異世界転移もの": "異世界転移", "転移": "異世界転移",
    "悪役令嬢もの": "悪役令嬢", "婚約破棄もの": "婚約破棄",
    "スローライフ系": "スローライフ", "もふもふ系": "もふもふ",
}
# 外部要因（書籍化など）のシグナル。トレンドからは外し、作品のフラグに使う
MEDIA_RE = re.compile(r"(書籍化|コミカライズ|アニメ化|発売|重版|映画化|ドラマ化|電子書籍)")


# ---------- 日付 ----------
def today_jst() -> str:
    return datetime.now(JST).strftime("%Y-%m-%d")


def parse_date(s: str) -> Date:
    return datetime.strptime(s[:10], "%Y-%m-%d").date()


def date_range(start: str, end: str):
    d, e = parse_date(start), parse_date(end)
    while d <= e:
        yield d.isoformat()
        d += timedelta(days=1)


def add_days(s: str, n: int) -> str:
    return (parse_date(s) + timedelta(days=n)).isoformat()


# ---------- キーワード ----------
def normalize_keyword(kw: str) -> str:
    return unicodedata.normalize("NFKC", kw).strip()


def split_keywords(raw: str) -> tuple[list[str], bool]:
    """キーワード文字列を分割し、(トレンド用キーワード, 外部要因フラグ) を返す。"""
    words: list[str] = []
    media = False
    seen = set()
    for w in (raw or "").split():
        w = normalize_keyword(w)
        w = SYNONYMS.get(w, w)
        if not w or w in seen:
            continue
        seen.add(w)
        if MEDIA_RE.search(w):
            media = True
            continue
        if w in STOP_KEYWORDS or CONTEST_RE.search(w):
            continue
        words.append(w)
    return words, media


# ---------- gzip JSON ----------
def write_gz_json(path: Path, obj) -> bool:
    """内容が同じなら書かない（mtime=0 で毎回同じバイト列になる）。書いたら True。"""
    data = gzip.compress(
        json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0
    )
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return True


def read_gz_json(path: Path):
    if not path.exists():
        return None
    return json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))


def write_json(path: Path, obj, indent=1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")


# ---------- 日付ファイル ----------
def _day_path(base: Path, d: str) -> Path:
    return base / d[:4] / f"{d}.json.gz"


def _list_days(base: Path) -> list[str]:
    return sorted(p.name[:10] for p in base.glob("*/*.json.gz"))


def ranking_path(d: str) -> Path:
    return _day_path(RANKING_DIR, d)


def read_ranking(d: str) -> list[list] | None:
    return read_gz_json(ranking_path(d))


def write_ranking(d: str, rows: list[list]) -> bool:
    return write_gz_json(ranking_path(d), rows)


def ranking_dates() -> list[str]:
    return _list_days(RANKING_DIR)


def history_path(d: str) -> Path:
    return _day_path(HISTORY_DIR, d)


def read_history_row(d: str) -> dict | None:
    return read_gz_json(history_path(d))


def history_dates() -> list[str]:
    return _list_days(HISTORY_DIR)


def read_history(until: str | None = None, limit: int | None = None) -> list[dict]:
    dates = [d for d in history_dates() if until is None or d <= until]
    if limit:
        dates = dates[-limit:]
    return [read_history_row(d) for d in dates]


def snapshot_path(d: str) -> Path:
    return SNAPSHOT_DIR / f"{d}.json.gz"


def write_snapshot(d: str, items: list[dict]) -> Path:
    write_gz_json(snapshot_path(d), items)
    return snapshot_path(d)


def read_snapshot(d: str) -> list[dict] | None:
    return read_gz_json(snapshot_path(d))


# ---------- 作品メタデータ ----------
# 1作品 = {"t":タイトル, "w":作者, "g":ジャンル, "k":キーワード, "gf":初回掲載, "nt":種別,
#          "s":あらすじ(先頭200字), "fr":初めてランキングで見た日}
# 削除・非公開で取れなかった作品は None（再取得しないための印）
STORY_CHARS = 200


def meta_from_api(item: dict) -> dict:
    story = (item.get("story") or "").replace("\r", "").replace("\n", " ").strip()
    return {
        "t": item.get("title", ""),
        "w": item.get("writer", ""),
        "g": item.get("genre"),
        "k": item.get("keyword", ""),
        "gf": (item.get("general_firstup") or item.get("first_up") or "")[:10],
        "nt": item.get("novel_type"),
        "s": story[:STORY_CHARS],
    }


def load_meta() -> dict[str, dict | None]:
    meta: dict[str, dict | None] = {}
    for p in sorted(META_DIR.glob("*.json.gz")):
        meta.update(read_gz_json(p))
    return meta


def save_meta_additions(additions: dict[str, dict | None], month: str) -> None:
    """新しく見つけた作品を、その月のシャードに追記する。"""
    if not additions:
        return
    path = META_DIR / f"{month}.json.gz"
    shard = read_gz_json(path) or {}
    shard.update(additions)
    write_gz_json(path, dict(sorted(shard.items())))


def update_first_ranked(meta: dict, firsts: dict[str, str]) -> None:
    """既存作品の「初めてランキングで見た日」を、より古い日が見つかったら更新する。"""
    for p in sorted(META_DIR.glob("*.json.gz")):
        shard = read_gz_json(p)
        changed = False
        for code, d in firsts.items():
            rec = shard.get(code)
            if rec and (not rec.get("fr") or d < rec["fr"]):
                rec["fr"] = d
                meta[code] = rec
                changed = True
        if changed:
            write_gz_json(p, shard)
