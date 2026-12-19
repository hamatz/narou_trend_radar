# Narou Trend Radar

「小説家になろう」の日間ポイント上位300作品を毎日記録し、**本家のランキングでは見えない時系列の変化**を可視化する定点観測システムです。
GitHub Actions（毎朝 JST 7:17）で収集・集計し、GitHub Pages のダッシュボードで公開します。サーバー不要・ほぼ無料で動きます。

## 何が見えるか

| 指標 | 内容 |
|---|---|
| キーワードの勢い | 各キーワードを含む作品の日間pt合計が全体に占める割合（占有率）を、直近3日とその前7日で比較。上昇・新登場／飽和の兆候／減速に分類 |
| 飽和の兆候 | 作品数は減っていないのに1作あたりの伸びが落ちているキーワード（テンプレの陳腐化） |
| 伸びている組み合わせ | 同じ作品に付くキーワードの組（例: 現代ダンジョン×配信）の占有率の伸び |
| 入れ替わり率 | 上位100作のうち前日に居なかった作品の割合（市場の新陳代謝） |
| 上位10作の占有率 | 一極集中の度合い |
| 作品ごと | 前日比（加速度）、ブクマ増、ランキング圏の連続日数、14日間の順位推移、NEW／急加速／ロングラン／新作／書籍化等のタグ |
| AIブリーフィング（任意） | Gemini が上の数値を読んで、概念クラスタ・注目作・明日見るべき点を短くまとめる |

時系列の指標は2日目から、キーワードの勢い判定は4日目ごろから意味を持ち始め、2週間ほどで安定します。

## 構成

```
scripts/fetch.py        なろうAPIから日間・週間pt上位を取得 → data/snapshots/YYYY-MM-DD.json.gz
scripts/analyze.py      時系列指標を計算 → data/history.jsonl（1行1日）, data/latest_report.json
scripts/llm_insight.py  （任意）Gemini で解説を生成 → data/insights/YYYY-MM-DD.json, レポートにマージ
index.html              ダッシュボード（依存ライブラリなし）
.github/workflows/trend-radar.yml  毎日の実行と Pages へのデプロイ
```

- 取得・集計は Python 標準ライブラリのみ。LLM を使うときだけ `google-genai` を入れます。
- データは Git リポジトリ自体に溜まります（スナップショットは gzip、1日あたり数十KB）。
- 集計ロジックを変えたくなったら、過去のスナップショットから `analyze.py --date` で作り直せます。

## セットアップ

1. GitHub で新しいリポジトリを作り、このフォルダの中身を `main` ブランチに push します。
   ```bash
   git init -b main
   git add .
   git commit -m "init: narou trend radar"
   git remote add origin https://github.com/<you>/narou-trend-radar.git
   git push -u origin main
   ```
2. **Settings → Pages → Build and deployment → Source** を **GitHub Actions** にします。
3. **Actions** タブ → *Narou Trend Radar* → **Run workflow** で初回を手動実行します。
   完了すると `https://<you>.github.io/narou-trend-radar/` にダッシュボードが出ます。
4. （任意）AIブリーフィングを使う場合
   - **Settings → Secrets and variables → Actions → Secrets** に `GEMINI_API_KEY` を登録
   - モデルを変えたいときは同じ画面の **Variables** に `GEMINI_MODEL` を登録（未設定なら `gemini-flash-lite-latest`）
   - キーが無い日や API エラーの日も、数値の集計と公開はそのまま続きます

Public リポジトリなら Actions は無料です。Private でも1回1〜2分なので、無料枠（月2,000分）の数%に収まります。

## ローカルで試す

```bash
python scripts/fetch.py          # 今日の分を取得
python scripts/analyze.py        # 集計
python -m http.server 8000       # http://localhost:8000 で表示
```

## 調整できるところ

- `scripts/common.py`
  - `UNIVERSE_SIZE`（集計対象の件数, 既定300）、`TOP_N`（入れ替わり率の上位幅, 既定100）
  - `STOP_KEYWORDS` / `CONTEST_RE`：トレンドから除外するキーワード（R15、コンテスト参加タグなど）
  - `MEDIA_RE`：書籍化・コミカライズなど外部要因とみなすキーワード
- `scripts/analyze.py`
  - `RECENT_DAYS` / `BASELINE_DAYS`：勢いの比較窓（直近3日 vs その前7日）
  - `label()`：上昇・減速・飽和の判定しきい値

## 注意

- なろう API への負荷を避けるため、取得は1日1回・2リクエストのみです。頻度を上げる場合も控えめに。
- GitHub は60日間リポジトリに動きが無いと定期実行を止めますが、このワークフローは毎日データをコミットするので止まりません。
- AIブリーフィングは解釈です。数値はダッシュボードの集計を正としてください。
