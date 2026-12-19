"""キーワードの地図（よく一緒に付くキーワードが近くに来る2次元の配置）と、その月ごとの熱さ。

  python scripts/kwmap.py --needs-layout   # 配置の計算が必要なら終了コード0、不要なら1
  python scripts/kwmap.py --layout         # 配置を計算して data/map/keyword_layout.json に保存（scikit-learn が必要）
  python scripts/kwmap.py --layout --refit # 既存の配置を捨てて全面的に計算し直す
  python scripts/kwmap.py --bundle PATH    # ダッシュボード用の月ごとの占有率をまとめる（標準ライブラリのみ）

配置の作り方:
  1. 全期間の月次集計で占有率が大きい言葉（20人以上の作者が使っているもの）を選ぶ
  2. 作品ごとのキーワードの共起を数え、PPMI → SVD で各言葉をベクトルにする
  3. t-SNE で2次元に並べる
既存の配置がある場合は、すでに置かれた言葉は動かさず、新しい言葉だけを、ベクトルが似た既存の言葉の
近くに置き足す（月ごとに地図が動いて見えないように）。新しい言葉が多すぎるときだけ全面的に計算し直し、
そのときも以前の配置と向きが揃うように回転・反転を合わせる。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime

from common import (
    DATA_DIR, JST, MONTHLY_DIR, history_dates, load_meta, read_gz_json, read_history_row,
    split_keywords,
)

LAYOUT_PATH = DATA_DIR / "map" / "keyword_layout.json"
VOCAB_SIZE = 500        # 全期間の占有率の上位
RECENT_EXTRA = 80       # 直近3か月で目立つ言葉を追加で入れる上限
MIN_WRITERS = 20        # 作者固有のタグを除くため、これ以上の作者が使っている言葉だけ
REFRESH_DAYS = 7
REFIT_RATIO = 0.3       # 新しい言葉がこの割合を超えたら全面的に計算し直す
RECENT_DAYS = 30        # 地図の最後のコマ「直近30日」


def _months() -> list[dict]:
    return [m for m in (read_gz_json(p) for p in sorted(MONTHLY_DIR.glob("*.json.gz"))) if m]


def choose_vocab(months: list[dict], writers: dict[str, set]) -> list[str]:
    ok = lambda k: len(writers.get(k, ())) >= MIN_WRITERS
    total = Counter()
    for m in months:
        for k, (_c, dp) in m["keywords"].items():
            total[k] += dp / (m["total_dp"] or 1)
    vocab = [k for k, _ in total.most_common(VOCAB_SIZE * 2) if ok(k)][:VOCAB_SIZE]
    recent = Counter()
    for m in months[-3:]:
        for k, (_c, dp) in m["keywords"].items():
            recent[k] += dp / (m["total_dp"] or 1)
    have = set(vocab)
    extra = [k for k, _ in recent.most_common(RECENT_EXTRA * 3) if k not in have and ok(k)][:RECENT_EXTRA]
    return vocab + extra


def needs_layout() -> bool:
    old = json.loads(LAYOUT_PATH.read_text(encoding="utf-8")) if LAYOUT_PATH.exists() else None
    if not old:
        return True
    age = (datetime.now(JST) - datetime.fromisoformat(old["generated_at"])).days
    return age >= REFRESH_DAYS


def compute_layout(refit: bool = False) -> str:
    import numpy as np
    from sklearn.decomposition import TruncatedSVD
    from sklearn.manifold import TSNE
    from sklearn.preprocessing import normalize

    meta = load_meta()
    writers: dict[str, set] = defaultdict(set)
    docs = []
    for v in meta.values():
        if not v:
            continue
        words, _ = split_keywords(v.get("k", ""))
        docs.append(words)
        for w in words:
            writers[w].add(v.get("w", ""))
    months = _months()
    vocab = choose_vocab(months, writers)
    vi = {k: i for i, k in enumerate(vocab)}

    # 共起 → PPMI → SVD
    n = len(vocab)
    C = np.zeros((n, n))
    for words in docs:
        ids = sorted({vi[w] for w in words if w in vi})
        for a in ids:
            C[a, ids] += 1
    np.fill_diagonal(C, 0)
    row, col, tot = C.sum(1, keepdims=True), C.sum(0, keepdims=True), C.sum()
    with np.errstate(divide="ignore", invalid="ignore"):
        pmi = np.log(C * tot / (row * col))
    P = np.nan_to_num(np.maximum(pmi, 0), nan=0.0, posinf=0.0, neginf=0.0)
    E = normalize(TruncatedSVD(min(48, n - 1), random_state=0).fit_transform(P))

    old = json.loads(LAYOUT_PATH.read_text(encoding="utf-8")) if LAYOUT_PATH.exists() else None
    old_xy = (old or {}).get("words", {})
    kept = [w for w in vocab if w in old_xy]
    new = [w for w in vocab if w not in old_xy]

    if refit or not old_xy or len(new) > REFIT_RATIO * len(vocab):
        Y = TSNE(2, perplexity=min(25, n // 4), metric="cosine", init="pca", random_state=0).fit_transform(E)
        Y = _to_unit(Y)
        if kept:  # 以前の配置と向きを揃える（直交プロクラステス）
            idx = [vi[w] for w in kept]
            A = Y[idx] - Y[idx].mean(0)
            B = np.array([old_xy[w] for w in kept]) - np.array([old_xy[w] for w in kept]).mean(0)
            U, _s, Vt = np.linalg.svd(A.T @ B)
            Y = _to_unit((Y - Y[idx].mean(0)) @ (U @ Vt))
        xy = {w: Y[vi[w]].round(4).tolist() for w in vocab}
        mode = "refit"
    else:
        # 既存の言葉は動かさず、新しい言葉は似た既存の言葉5つの位置の重み付き平均に置く
        xy = {w: old_xy[w] for w in kept}
        K = np.array([E[vi[w]] for w in kept])
        KXY = np.array([old_xy[w] for w in kept])
        rng = np.random.default_rng(0)
        for w in new:
            sim = K @ E[vi[w]]
            top = np.argsort(-sim)[:5]
            wts = np.maximum(sim[top], 1e-3)
            p = (KXY[top] * wts[:, None]).sum(0) / wts.sum() + rng.normal(0, 0.008, 2)
            xy[w] = np.clip(p, 0.0, 1.0).round(4).tolist()
        mode = f"incremental (+{len(new)})"

    LAYOUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    LAYOUT_PATH.write_text(json.dumps({
        "generated_at": datetime.now(JST).isoformat(timespec="seconds"),
        "method": "keyword co-occurrence (PPMI) -> SVD(48) -> t-SNE, cosine",
        "mode": mode,
        "words": xy,
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return f"{len(xy)} words, {mode}"


def _to_unit(Y):
    lo, hi = Y.min(0), Y.max(0)
    return 0.03 + 0.94 * (Y - lo) / (hi - lo)


def build_bundle(out_path) -> None:
    """月ごと（＋直近30日）の各言葉の占有率を、1万分率の整数でまとめる。"""
    if not LAYOUT_PATH.exists():
        print("no keyword layout yet")
        return
    layout = json.loads(LAYOUT_PATH.read_text(encoding="utf-8"))
    words = list(layout["words"])
    frames, shares = [], []
    for m in _months():
        tot = m["total_dp"] or 1
        frames.append(m["month"])
        shares.append([round(m["keywords"].get(w, [0, 0])[1] / tot * 10000) for w in words])
    # 直近30日（日次の集計行から）
    days = history_dates()[-RECENT_DAYS:]
    if days:
        acc = Counter()
        tot = 0
        for d in days:
            r = read_history_row(d)
            tot += r["total_dp"]
            for w in words:
                acc[w] += r["keywords"].get(w, [0, 0])[1]
        frames.append("recent")
        shares.append([round(acc[w] / (tot or 1) * 10000) for w in words])
    out = {
        "generated_at": datetime.now(JST).isoformat(timespec="seconds"),
        "layout_generated_at": layout["generated_at"],
        "recent_range": [days[0], days[-1]] if days else None,
        "words": words,
        "xy": [layout["words"][w] for w in words],
        "frames": frames,
        "share": shares,  # share[フレーム][言葉] = 占有率 × 10000
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"kwmap bundle: {len(words)} words x {len(frames)} frames")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--needs-layout", action="store_true")
    ap.add_argument("--layout", action="store_true")
    ap.add_argument("--refit", action="store_true")
    ap.add_argument("--bundle")
    args = ap.parse_args()
    if args.needs_layout:
        sys.exit(0 if needs_layout() else 1)
    if args.layout:
        print("keyword layout:", compute_layout(refit=args.refit))
    if args.bundle:
        from pathlib import Path
        build_bundle(Path(args.bundle))


if __name__ == "__main__":
    main()
