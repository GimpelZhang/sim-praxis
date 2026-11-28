#!/usr/bin/env bash
# S2d R2 确认集战役：H 集 6 × 两臂（v2 先、v3 后），可断点续跑（run_confirm 跳过已完成）。
# 用法：bash scripts/s2d/run_r2_campaign.sh <candidate_dir> [--fake]
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
PY=/mnt/venvs/simpraxis/bin/python
CAND=${1:?need candidate dir}
shift || true
EXTRA=("$@")
echo "[$(date -u +%FT%TZ)] R2 campaign start (candidate=$CAND)"
rc=0
"$PY" scripts/s2d/run_confirm.py --harness v2 "${EXTRA[@]}" || rc=$?
echo "[$(date -u +%FT%TZ)] v2 arm rc=$rc"
"$PY" scripts/s2d/run_confirm.py --harness v3 --candidate-dir "$CAND" "${EXTRA[@]}" || rc=$?
echo "[$(date -u +%FT%TZ)] v3 arm rc=$rc"
exit $rc
