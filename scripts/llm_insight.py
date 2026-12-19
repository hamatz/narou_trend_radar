"""定量レポートをLLM（Gemini）に読ませて「編集長メモ」を生成し、レポートにマージする。

- GEMINI_API_KEY が無い／API が失敗した場合は何もせず正常終了（定量データの更新は止めない）
- モデルは環境変数 GEMINI_MODEL で切り替え（既定: gemini-flash-lite-latest）
- LLM が入力に無い ncode を挙げた場合は除外する（幻覚ガード）
"""
from __future__ import annotations

import json
import os
import sys
from typing import Literal

from common import INSIGHT_DIR, REPORT_PATH, load_meta, read_snapshot, write_json

MODEL = os.environ.get("GEMINI_MODEL") or "gemini-flash-lite-latest"
MAX_NOVELS = 25
STORY_CHARS = 200


def build_payload(report: dict) -> tuple[dict, set[str]]:
    meta = load_meta()
    story = {c: (m or {}).get("s", "") for c, m in meta.items()}
    for n in read_snapshot(report["date"]) or []:
        story[n["ncode"]] = n.get("story", "")[:STORY_CHARS]

    picked: dict[str, dict] = {}
    for group in ("risers", "newcomers", "novels"):
        for n in report.get(group, []):
            if len(picked) >= MAX_NOVELS:
                break
            if n["ncode"] in picked:
                continue
            picked[n["ncode"]] = {
                "ncode": n["ncode"],
                "title": n["title"],
                "writer": n["writer"],
                "genre": n["genre_name"],
                "rank": n["rank"],
                "prev_rank": n["prev_rank"],
                "daily_point": n["daily_point"],
                "accel": n["accel"],
                "streak_days": n["streak"],
                "age_days": n["age_days"],
                "tags": n["tags"],
                "keywords": n["keywords"],
                "story": story.get(n["ncode"], ""),
            }

    def kw_rows(rows, n=12):
        return [
            {k: r[k] for k in ("key", "count", "share", "recent_share", "base_share", "change", "signal")} | {"last7": r["spark"][-7:]}
            for r in rows[:n]
        ]

    series = report.get("series", {})
    payload = {
        "date": report["date"],
        "compared_with": report.get("compared_with"),
        "days_of_history": report.get("days_of_history"),
        "summary": report.get("summary"),
        "recent_market": {k: v[-14:] for k, v in series.items()},
        "genres": [{k: g[k] for k in ("name", "count", "share")} | {"last7": g["spark"][-7:]} for g in report.get("genres", [])[:8]],
        "rising_keywords": kw_rows(report.get("rising_keywords", [])),
        "saturating_keywords": kw_rows(report.get("saturating_keywords", []), 8),
        "cooling_keywords": kw_rows(report.get("cooling_keywords", []), 8),
        "rising_pairs": kw_rows(report.get("rising_pairs", []), 10),
        "top_keywords": kw_rows(report.get("keywords", []), 20),
        "novels": list(picked.values()),
    }
    return payload, set(picked)


PROMPT = """あなたは Web 小説投稿サイト「小説家になろう」の定点観測アナリストです。
以下は日間ポイント上位{n}作品の集計と、過去の履歴から計算した時系列指標です。
本家のランキングを眺めるだけでは見えない「変化」を読み解いてください。

指標の読み方:
- share: そのキーワードを持つ作品の日間ポイント合計が全体に占める割合
- recent_share / base_share: 直近3日の平均 share と、その前7日間の平均 share。change はその変化率
- signal: rising=上昇 / new=新登場 / saturating=作品数は維持だが1作あたりの伸びが低下 / cooling=減速 / stable
- accel: 前日からの日間ポイントの増減。streak_days: ランキング圏に連続で居る日数
- tags の「アニメ放送中」「アニメ化済」「書籍化等」は外部要因（アニメ・書籍化等）の可能性を示す

書き方のルール:
1. 表記ゆれや近い概念のキーワードは束ねてクラスタとして扱う（例:「婚約破棄」「ざまぁ」「悪役令嬢」）
2. 純粋なテーマの勢いと、人気作者・書籍化などの外部要因によるスパイクを区別する
3. 主張には必ず入力に含まれる ncode を根拠として挙げる。入力に無い作品名や数値を作らない
4. 履歴が浅い（days_of_history が 7 未満）場合は、その旨を踏まえて断定を避ける
5. 日本語で、簡潔な分析調で書く

入力データ(JSON):
{payload}
"""


def main():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print("GEMINI_API_KEY is not set; skipping LLM insight.")
        return
    if not REPORT_PATH.exists():
        print("latest_report.json not found; skipping.", file=sys.stderr)
        return

    try:
        from google import genai
        from google.genai import types
        from pydantic import BaseModel, Field
    except ImportError as e:
        print(f"google-genai not installed ({e}); skipping.", file=sys.stderr)
        return

    class Cluster(BaseModel):
        theme: str = Field(description="クラスタ名（例: 追放×スローライフ）")
        signal: Literal["rising", "saturating", "mutant", "cooling"] = Field(
            description="rising=上昇, saturating=飽和の兆候, mutant=異色の組み合わせ, cooling=減速"
        )
        keywords: list[str] = Field(description="束ねたキーワード")
        evidence_ncodes: list[str] = Field(description="根拠となる作品の ncode")
        reason: str = Field(description="構造的な理由（1〜2文）")

    class Pick(BaseModel):
        ncode: str
        label: Literal["初動加速", "異色の組み合わせ", "ロングラン", "外部要因の疑い", "既存強者"]
        comment: str = Field(description="注目ポイント（1文）")

    class Insight(BaseModel):
        headline: str = Field(description="今日の見出し（35文字以内）")
        briefing: str = Field(description="時系列の変化を踏まえた市場の動き（3〜5文）")
        clusters: list[Cluster] = Field(description="動いている概念クラスタ（3〜5個）")
        picks: list[Pick] = Field(description="注目作品（3〜5件）")
        watch_next: str = Field(description="明日以降に注視すべき点（1〜2文）")

    report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    payload, valid = build_payload(report)
    prompt = PROMPT.format(
        n=report.get("summary", {}).get("n", "?"),
        payload=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
    )

    try:
        client = genai.Client(api_key=api_key)
        res = client.models.generate_content(
            model=MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=Insight,
                temperature=0.3,
            ),
        )
        insight = json.loads(res.text)
    except Exception as e:  # LLM 側の失敗で全体を止めない
        print(f"LLM call failed: {e}", file=sys.stderr)
        return

    # 幻覚ガード: 入力に無い ncode は落とす
    for c in insight.get("clusters", []):
        c["evidence_ncodes"] = [x.upper() for x in c.get("evidence_ncodes", []) if x.upper() in valid]
    insight["picks"] = [p for p in insight.get("picks", []) if p.get("ncode", "").upper() in valid]

    usage = getattr(res, "usage_metadata", None)
    insight["_meta"] = {
        "model": MODEL,
        "input_tokens": getattr(usage, "prompt_token_count", None),
        "output_tokens": getattr(usage, "candidates_token_count", None),
        "thinking_tokens": getattr(usage, "thoughts_token_count", None),
    }

    write_json(INSIGHT_DIR / f"{report['date']}.json", insight)
    report["llm_insight"] = insight
    write_json(REPORT_PATH, report)
    print(f"insight: {insight.get('headline')}  ({insight['_meta']})")


if __name__ == "__main__":
    main()
