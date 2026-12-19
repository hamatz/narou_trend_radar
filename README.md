# Narou Trend Radar

「小説家になろう」の公式日間ランキング（上位300作品）を**2013年5月から**さかのぼって記録し、**本家のランキングでは見えない時系列の変化**を可視化する定点観測システムです。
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
| 全期間（月次） | 2013年からのキーワード・市場指標の推移。好きなキーワードを入力して重ねられる |
| 月のアルバム | 月ごとによく読まれた作品、上位キーワード、前の3か月から伸びたキーワード |
| 出来事の年表 | Wikipedia日本語版「YYYY年の日本」の「できごと」を全件、グラフとアルバムに並べて表示（関連づけはしない） |
| AIブリーフィング（任意） | Gemini が上の数値を読んで、概念クラスタ・注目作・明日見るべき点を短くまとめる |


## 構成

```
scripts/fetch.py          毎日の取得（ライブのスナップショット＋公式ランキング＋新しい作品のメタデータ）
scripts/backfill.py       過去の公式ランキングを期間指定で取り込む（再開可能）
scripts/build_history.py  日次の集計行・月次集計・全期間データ（longterm.json）を作る
scripts/analyze.py        今日のダッシュボード用レポート（latest_report.json）を作る
scripts/llm_insight.py    （任意）Gemini で解説を生成してレポートにマージ
scripts/narou.py          なろう公式API クライアント（1秒以上の間隔を空けて叩く）
scripts/events.py         Wikipedia「YYYY年の日本」から出来事を抜き出す（data/events/YYYY.json.gz）
index.html                ダッシュボード（依存ライブラリなし）
```

データは日付・月単位の小さな gzip ファイルに分けてあり、毎日の更新で既存ファイルを書き換えません（Git の履歴が膨らまないため）。

```
data/rankings/YYYY/YYYY-MM-DD.json.gz   公式日間ランキング（集計の正本）
data/novels/YYYY-MM.json.gz             作品メタデータ（タイトル・キーワード・あらすじ先頭など）
data/snapshots/YYYY-MM-DD.json.gz       ライブ取得（ブクマ数など。運用開始日以降のみ）
data/history/YYYY/YYYY-MM-DD.json.gz    日次の集計行
data/monthly/YYYY-MM.json.gz            月次の集計
data/longterm.json, latest_report.json  ダッシュボード用
```

全期間を取り込んだ後のリポジトリは 50〜80MB 程度の見込みです。集計ロジックを変えたときは `python scripts/build_history.py --all` で全期間を作り直せます。

## 過去分の取り込み

なろうのランキングAPIは GitHub Actions からのアクセスを拒否する（403）ため、過去分は**手元のPCから一度だけ**取り込みます。

```bash
git pull
bash scripts/backfill_local.sh                         # 2013-05-01 から今日まで（1.5時間前後）
bash scripts/backfill_local.sh 2013-05-01 2016-12-31   # 期間を区切る場合
```

- Python 3.9 以上が必要です（追加のライブラリは不要）
- 途中で止めても、同じコマンドで続きから再開します
- 最後に全期間を集計し直して push し、ダッシュボードに「全期間（月次）」表示と「月のアルバム」が出ます
- 毎日の自動実行はランキングAPIを使いません（小説APIの日間ポイント順が公式ランキングと同じ値のため、そこから作ります）

### 古いデータを見るときの注意

- **削除・非公開になった作品**は詳細が取れず、キーワードやジャンルの集計から外れます（2013年で約3割、2018年で約2割）。古い時期ほど「今も残っている作品」に偏ります
- **キーワード・ジャンルは取得時点のもの**です。作者が後から書き換えている場合があります（書籍化系のタグは集計から除外済み）
- サイトの規模が年々変わるので、ポイントの絶対値ではなく「全体に占める割合」で比べています

## 出来事の年表について

卒業アルバムの「この年はこんなことがありました」のように、社会の出来事を**関連づけずに並べて**見るための機能です。

- 出典は Wikipedia日本語版の各年のページ「YYYY年の日本」の「できごと」節。**選別も要約もせず**、全件をウィキ記法から平文にしただけで保存します
- 解釈を含む「世相」の説明文は使わず、外部機関が決める「今年の漢字」「新語・流行語大賞（年間大賞）」だけを拾います
- 年によって記載の細かさが違います（2013年は約270件、2026年は800件超）。件数の多さは出来事の多さではありません
- 毎日の実行で、まだ無い年を取り込み、今年のページは7日ごとに取り直します。Wikipedia へのアクセスが失敗しても、なろうの集計は止まりません
- 文章は CC BY-SA 4.0。保存ファイルとダッシュボードに出典ページと版を記録・表示しています
- 手元で取り込む場合は `python3 scripts/events.py --all`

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
python scripts/fetch.py                 # 今日の分を取得
python scripts/build_history.py         # 集計
python scripts/analyze.py               # レポート作成
python -m http.server 8000       # http://localhost:8000 で表示
```

## 調整できるところ

- `scripts/common.py`
  - `TOP_N`（入れ替わり率の上位幅, 既定100）
  - `STOP_KEYWORDS` / `CONTEST_RE`：トレンドから除外するキーワード（R15、コンテスト参加タグなど）
  - `MEDIA_RE`：書籍化・コミカライズなど外部要因とみなすキーワード
- `scripts/common.py` の `RECENT_DAYS` / `BASELINE_DAYS`：勢いの比較窓（直近3日 vs その前7日）、`SYNONYMS`：表記ゆれの寄せ
- `scripts/analyze.py`
  - `label()`：上昇・減速・飽和の判定しきい値

## 注意

- なろう API への負荷を避けるため、アクセスは1秒以上の間隔を空けています。毎日の処理は数リクエストです。
- GitHub は60日間リポジトリに動きが無いと定期実行を止めますが、このワークフローは毎日データをコミットするので止まりません。
- AIブリーフィングは解釈です。数値はダッシュボードの集計を正としてください。
