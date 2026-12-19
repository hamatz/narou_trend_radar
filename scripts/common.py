"""共通設定とファイル入出力。"""
from __future__ import annotations

import gzip
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
INSIGHT_DIR = DATA_DIR / "insights"
HISTORY_PATH = DATA_DIR / "history.jsonl"
REPORT_PATH = DATA_DIR / "latest_report.json"

# 集計対象: 日間ポイント順の上位何件を「ランキング圏」とみなすか
UNIVERSE_SIZE = 300
# 入れ替わり率などを測る「上位」の幅
TOP_N = 100
# ダッシュボードに載せる時系列の長さ（日）
SERIES_DAYS = 60
# キーワード勢いの比較基準（直近何日の平均と比べるか）
BASELINE_DAYS = 7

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
CONTEST_RE = re.compile(r"(大賞|コンテスト|ネトコン|小説賞|企画|キャンペーン|参加作品|応募)")
# 外部要因（書籍化など）のシグナル。トレンドからは外し、作品のフラグに使う
MEDIA_RE = re.compile(r"(書籍化|コミカライズ|アニメ化|発売|重版|映画化|ドラマ化)")


def today_jst() -> str:
    return datetime.now(JST).strftime("%Y-%m-%d")


def normalize_keyword(kw: str) -> str:
    return unicodedata.normalize("NFKC", kw).strip()


def split_keywords(raw: str) -> tuple[list[str], bool]:
    """キーワード文字列を分割し、(トレンド用キーワード, 外部要因フラグ) を返す。"""
    words: list[str] = []
    media = False
    seen = set()
    for w in (raw or "").split():
        w = normalize_keyword(w)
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


def snapshot_path(date: str) -> Path:
    return SNAPSHOT_DIR / f"{date}.json.gz"


def write_snapshot(date: str, items: list[dict]) -> Path:
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = snapshot_path(date)
    payload = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # mtime=0 で同じ内容なら同じバイト列になり、無駄なコミットが出ない
    path.write_bytes(gzip.compress(payload, mtime=0))
    return path


def read_snapshot(date: str) -> list[dict] | None:
    path = snapshot_path(date)
    if not path.exists():
        return None
    return json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))


def read_history() -> list[dict]:
    if not HISTORY_PATH.exists():
        return []
    rows = []
    for line in HISTORY_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    rows.sort(key=lambda r: r["date"])
    return rows


def write_history(rows: list[dict]) -> None:
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(rows, key=lambda r: r["date"])
    text = "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows)
    HISTORY_PATH.write_text(text, encoding="utf-8")


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
