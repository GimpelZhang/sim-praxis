#!/usr/bin/env bash
# S2j 长跑包装：run_watched.sh + 自动发现 run-dir + watch_loop.sh guard。
#
# 现有机制（scripts/ops/README_watchdog.md 模板 A）的手动版容易把 guard 起在
# 错误的 run-dir（RD 为空 → guard 盯 "." 永不终态）。本壳只做一件事：起
# run-watched 后**轮询发现**其 run 目录，再把 guard 挂到同一目录；不改变任何
# 看门狗语义。用法：
#   scripts/track/s2j/watch_exec.sh <name> [--cwd DIR] [--silence-s N] -- <cmd...>
set -euo pipefail
name="${1:?name}"; shift
SILENCE=600
args=()
while [ $# -gt 0 ]; do
  case "$1" in
    --silence-s) SILENCE="$2"; args+=("$1" "$2"); shift 2;;
    --) shift; break;;
    *) args+=("$1"); shift;;
  esac
done
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
wd_root="${SIMPRAXIS_DATA_ROOT:-/mnt/artifacts/simpraxis}/phase26/watchdog"
mkdir -p "$wd_root/runs"

"$repo/scripts/ops/run_watched.sh" "$name" "${args[@]}" -- "$@" &
RP=$!
RD=""
for _ in $(seq 1 120); do
  RD="$(ls -dt "$wd_root"/runs/"$name"-* 2>/dev/null | head -n 1 || true)"
  if [ -n "$RD" ] && [ -f "$RD/meta.json" ]; then break; fi
  sleep 0.5
done
if [ -z "$RD" ] || [ ! -f "$RD/meta.json" ]; then
  echo "WATCH_EXEC: run dir not found for $name" >&2
  wait "$RP" || true
  exit 97
fi
echo "WATCH_EXEC: RD=$RD" >&2
"$repo/scripts/ops/watch_loop.sh" guard --run-dir "$RD" \
    --watchdog-root "$wd_root" --poll-s 15 --silence-s "$SILENCE" \
    --notifier none &
GP=$!
RC=0
wait "$RP" || RC=$?
# guard 应在目标终态后自行退出（0/3/4）；给 30s 收尾，超时则回收。
for _ in $(seq 1 30); do
  if ! kill -0 "$GP" 2>/dev/null; then break; fi
  sleep 1
done
GRC=0
if kill -0 "$GP" 2>/dev/null; then
  kill "$GP" 2>/dev/null || true
  GRC=99
else
  wait "$GP" || GRC=$?
fi
echo "WATCH_EXEC: run_rc=$RC guard_rc=$GRC RD=$RD" >&2
exit "$RC"
