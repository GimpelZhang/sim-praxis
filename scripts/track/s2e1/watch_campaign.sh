#!/usr/bin/env bash
# S2-E1 看门狗包装器：工程内置 watchdog（run-watched + watch-loop）包裹战役驱动。
# 账 2924（rsi_s2e1）；--ledger/--pause-state 显式指到本战役，避免落到缺省账。
#
# 用法：scripts/track/s2e1/watch_campaign.sh <label> [--silence-s N] -- <cmd...>
#
# 纪律：凡可能 >5 分钟的进程一律经本壳包装；付费 actor 只监控不改判
# （不自动重启，避免重复计费）；rc=0 为权威干净终态。驱动心跳每 120s
# 打 stdout 防静默误判。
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
if [ $# -eq 0 ]; then echo "watch_campaign: 缺少 -- 之后的被监控命令" >&2; exit 2; fi

_meta="$("$_py" - <<'PY'
from orchestrator.common.runtime_paths import (
    rsi_s2e1_watchdog_dir, rsi_s2e1_ledger_path,
    rsi_s2e1_gateway_state_path)
print("|".join(map(str, (rsi_s2e1_watchdog_dir(),
                        rsi_s2e1_ledger_path(),
                        rsi_s2e1_gateway_state_path()))))
PY
)" || { echo "watch_campaign: 无法解析 S2-E1 路径" >&2; exit 2; }
IFS='|' read -r WD_ROOT LEDGER PAUSE <<<"$_meta"
mkdir -p "$WD_ROOT/runs" && chmod 700 "$WD_ROOT" "$WD_ROOT/runs" 2>/dev/null || true

# 战役上限：8 单元 × 12h + 余量（15s × 28800 = 5 天）；到帽是 PENDING 保护，
# 驱动可重入，重跑从已完成单元之后继续。
max_ticks="${S2E1_WATCH_MAX_TICKS:-28800}"
poll_s="${S2E1_WATCH_POLL_S:-15}"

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
    echo "watch_campaign: run 目录未创建（watchdog 启动失败）" >&2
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

echo "watch_campaign: label=$label run-watched_rc=$RUN_RC run_dir=$RUN_DIR"
exit "$RUN_RC"
