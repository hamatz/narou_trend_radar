"""なろう公式API の薄いクライアント（標準ライブラリのみ）。"""
from __future__ import annotations

import gzip
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


class Forbidden(RuntimeError):
    """なろう側にアクセスを拒否された（403）。リトライしても無駄なので即座に上げる。"""

NOVEL_API = "https://api.syosetu.com/novelapi/api/"
RANK_API = "https://api.syosetu.com/rank/rankget/"
USER_AGENT = "narou-trend-radar/1.0 (+https://github.com/)"

# 作品メタデータとして取る項目
META_FIELDS = "n-t-w-s-g-k-nt-gf"
META_BATCH = 200  # ncode をまとめて問い合わせる件数（URL 長の上限対策）

_last_call = 0.0
MIN_INTERVAL = 1.0  # 連続アクセスの最小間隔（秒）


def _get(url: str, retries: int = 3) -> bytes:
    global _last_call
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    err: Exception | None = None
    for attempt in range(retries):
        wait = _last_call + MIN_INTERVAL - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                body = res.read()
            _last_call = time.time()
            try:
                return gzip.decompress(body)
            except OSError:
                return body
        except urllib.error.HTTPError as e:
            _last_call = time.time()
            if e.code == 403:
                body = e.read()[:300].decode("utf-8", "replace")
                raise Forbidden(f"HTTP 403 from {url.split('?')[0]} : {body}") from None
            err = e
            print(f"  request failed ({e}); retry {attempt + 1}", file=sys.stderr)
            time.sleep(10 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError) as e:
            _last_call = time.time()
            err = e
            print(f"  request failed ({e}); retry {attempt + 1}", file=sys.stderr)
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"request failed: {url[:120]} ({err})")


def novel_search(params: dict) -> list[dict]:
    q = {"out": "json", "gzip": 5, **params}
    data = json.loads(_get(f"{NOVEL_API}?{urllib.parse.urlencode(q)}").decode("utf-8"))
    if not isinstance(data, list) or not data or "allcount" not in data[0]:
        raise RuntimeError(f"unexpected novel api response: {str(data)[:200]}")
    return data[1:]


def ranking(day: str) -> list[list] | None:
    """公式日間ランキング（300件）。まだ集計されていない日・範囲外の日は None。
    返り値: [[ncode, pt, rank], ...]"""
    rtype = day.replace("-", "") + "-d"
    q = {"out": "json", "gzip": 5, "rtype": rtype}
    text = _get(f"{RANK_API}?{urllib.parse.urlencode(q)}").decode("utf-8")
    if not text.startswith("["):
        return None  # "Error: Invalid date." など
    data = json.loads(text)
    if not data:
        return None
    return [[str(x["ncode"]).upper(), int(x["pt"]), int(x["rank"])] for x in data]


def novel_meta(ncodes: list[str]) -> dict[str, dict]:
    """ncode のリストから作品情報を引く。見つからない（削除・非公開）作品は返り値に含まれない。"""
    found: dict[str, dict] = {}
    for i in range(0, len(ncodes), META_BATCH):
        chunk = ncodes[i:i + META_BATCH]
        rows = novel_search({"of": META_FIELDS, "lim": 500, "ncode": "-".join(c.lower() for c in chunk)})
        for r in rows:
            found[str(r["ncode"]).upper()] = r
    return found
