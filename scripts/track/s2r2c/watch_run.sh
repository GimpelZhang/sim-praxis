#!/usr/bin/env bash
# S2-R2c 看门狗包装器：工程内置 watchdog（run-watched + watch-loop）包裹长跑。
# 账 2929（rsi_s2r2c）；--ledger/--pause-state 显式指到本战役。
# 用法：scripts/track/s2r2c/watch_run.sh <label> [--silence-s N] -- <cmd...>
set -uo pipefail
_here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_repo="$(cd "$_here/../../.." && pwd)"
_py="${SIMPRAXIS_PYTHON:-/mnt/venvs/simpraxis/bin/python}"
export PYTHONPATH="$_repo${PYTHONPATH:+:$PYTHONPATH}"
label=""
if [ $# -gt 0 ] && [[ "$1" != --* ]]; then label="$1"; shift; fi
[ -n "$label" ] || { echo "usage: $0 <label> [--silence-s N] -- <cmd...>" >&2; exit 2; }
extra=()
while [ $# -gt 0 ] && [ "$1" != "--" ]; do extra+=("$1"); shift; done
if [ "${1:-}" = "--" ]; then shift; fi
if [ $# -eq 0 ]; then echo "watch_run: 缺少 -- 之后的被监控命令" >&2; exit 2; fi
_meta="$("$_py" - <<'PY'
from orchestrator.common.runtime_paths import (
    rsi_s2r2c_watchdog_dir, rsi_s2r2c_ledger_path,
    rsi_s2r2c_gateway_state_path)
print("|".join(map(str, (rsi_s2r2c_watchdog_dir(),
                        rsi_s2r2c_ledger_path(),
                        rsi_s2r2c_gateway_state_path()))))
PY
)" || { echo "watch_run: 无法解析 S2-R2c 路径" >&2; exit 2; }
IFS='|' read -r WD_ROOT LEDGER PAUSE <<<"$_meta"
mkdir -p "$WD_ROOT/runs" && chmod 700 "$WD_ROOT" "$WD_ROOT/runs" 2>/dev/null || true
max_ticks="${S2R2C_WATCH_MAX_TICKS:-8640}"
poll_s="${S2R2C_WATCH_POLL_S:-15}"
"$_repo/scripts/ops/run_watched.sh" "$label" --watchdog-root "$WD_ROOT" \
    "${extra[@]}" -- "$@" &
RUN_PID=$!
RUN_DIR=""
for _ in $(seq 1 240); do
    RUN_DIR="$(ls -dt "$WD_ROOT"/runs/"$label"-* 2>/dev/null | head -1 || true)"
    if [ -n "$RUN_DIR" ] && [ -f "$RUN_DIR/meta.json" ]; then break; fi
    sleep 0.25
done
if [ -z "$RUN_DIR" ] || [ ! -f "$RUN_DIR/meta.json" ]; then
    echo "watch_run: run 目录未创建（watchdog 启动失败）" >&2
    kill "$RUN_PID" 2>/dev/null || true; wait "$RUN_PID" 2>/dev/null || true
    exit 5
fi
"$_repo/scripts/ops/watch_loop.sh" --run-dir "$RUN_DIR" --watchdog-root "$WD_ROOT" \
    --ledger "$LEDGER" --pause-state "$PAUSE" --notifier none \
    --max-ticks "$max_ticks" --poll-s "$poll_s" &
WL_PID=$!
wait "$RUN_PID"; RUN_RC=$?
for _ in $(seq 1 40); do kill -0 "$WL_PID" 2>/dev/null || break; sleep 0.5; done
if kill -0 "$WL_PID" 2>/dev/null; then kill "$WL_PID" 2>/dev/null || true; fi
wait "$WL_PID" 2>/dev/null || true
echo "watch_run: label=$label run-watched_rc=$RUN_RC run_dir=$RUN_DIR"
exit "$RUN_RC"
