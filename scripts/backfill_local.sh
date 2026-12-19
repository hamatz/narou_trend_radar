#!/usr/bin/env bash
# 過去の公式ランキングを手元のPCから取り込み、集計し直して GitHub に push する。
# （なろうのランキングAPIは GitHub Actions からのアクセスを拒否することがあるため、手元で実行する）
#
#   bash scripts/backfill_local.sh                 # 2013-05-01 から今日まで
#   bash scripts/backfill_local.sh 2013-05-01 2016-12-31
#
# 全期間で 1.5 時間前後。途中で止めても、同じコマンドで続きから再開できる。
set -euo pipefail
cd "$(dirname "$0")/.."

FROM="${1:-2013-05-01}"
TO="${2:-$(TZ=Asia/Tokyo date +%F)}"

python3 -c 'import sys; assert sys.version_info >= (3, 9), "Python 3.9 以上が必要です"'

git pull --rebase
python3 scripts/backfill.py --from "$FROM" --to "$TO"
python3 scripts/build_history.py --all
python3 scripts/analyze.py

git add -A data/
if git diff --cached --quiet; then
  echo "変更はありません"
  exit 0
fi
git commit -q -m "data: backfill $FROM..$TO"
# 実行中に毎日の自動更新が入っていた場合は、手元で作り直した集計を優先する
# （次の毎日の実行で直近8日分は作り直される）
git pull -q --rebase -X theirs
git push
echo "push しました。数分後にダッシュボードへ反映されます。"
