#!/usr/bin/env bash
# S2-B2 看门狗包装器：用工程内置 watchdog（run-watched + watch-loop）包裹
# 长跑战役驱动，账套 2922（--ledger/--pause-state 显式指到 rsi_s2b2，避免
# 落到 phase26 缺省账——README § 已知坑）。
#
# 用法：
#   scripts/track/s2b2/watch_campaign.sh <label> [--silence-s N] -- <cmd...>
#
# 纪律（用户 2026-12-10 硬要求）：凡运行可能 >5 分钟的进程（校准/基线/批量
# 实跑/大下载）一律经本壳包装，禁止「发起后裸等」。退出码透传被监控命令。
# 付费 actor 只监控不改判（watch-loop 检测死亡/静默并记 triage，不自动重启，
# 避免重复计费）；rc=0 为权威干净终态。
set -uo pipefail

_here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_repo="$(cd "$_here/../../.." && pwd)"
_py="${SIMPRAXIS_PYTHON:-/mnt/venvs/simpraxis/bin/python}"
export PYTHONPATH="$_repo${PYTHONPATH:+:$PYTHONPATH}"

label=""
if [ $# -gt 0 ] && [[ "$1" != --* ]]; then label="$1"; shift; fi
[ -n "$label" ] || { echo "usage: $0 <label> [--silence-s N] -- <cmd...>" >&2; exit 2; }

# 透传至 run-watched 的选项（到 -- 为止）
extra=()
while [ $# -gt 0 ] && [ "$1" != "--" ]; do extra+=("$1"); shift; done
if [ "${1:-}" = "--" ]; then shift; fi
if [ $# -eq 0 ]; then echo "watch_campaign: 缺少 -- 之后的被监控命令" >&2; exit 2; fi

# 解析 S2-B2 根/账/暂停路径（单一真值来自 runtime_paths）
_meta="$("$_py" - <<'PY'
from orchestrator.common.runtime_paths import (
    rsi_s2b2_root, rsi_s2b2_ledger_path, rsi_s2b2_gateway_state_path)
print("|".join(map(str, (rsi_s2b2_root() / "watchdog",
                        rsi_s2b2_ledger_path(), rsi_s2b2_gateway_state_path()))))
PY
)" || { echo "watch_campaign: 无法解析 S2-B2 路径" >&2; exit 2; }
IFS='|' read -r WD_ROOT LEDGER PAUSE <<<"$_meta"
mkdir -p "$WD_ROOT/runs" && chmod 700 "$WD_ROOT" "$WD_ROOT/runs" 2>/dev/null || true

max_ticks="${S2B2_WATCH_MAX_TICKS:-480}"   # 轮询预算（15s×480≈2h 上限），防 PENDING 裸等
poll_s="${S2B2_WATCH_POLL_S:-15}"

# 1) 启动被监控子进程（run-watched 阻塞监督七件套+心跳）
"$_repo/scripts/ops/run_watched.sh" "$label" --watchdog-root "$WD_ROOT" \
    "${extra[@]}" -- "$@" &
RUN_PID=$!

# 2) 发现 run 目录（run-watched 同步创建）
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

# 3) 启动双签名监控（静默/死亡检测；notifier none=不触网不付费）
"$_repo/scripts/ops/watch_loop.sh" --run-dir "$RUN_DIR" --watchdog-root "$WD_ROOT" \
    --ledger "$LEDGER" --pause-state "$PAUSE" --notifier none \
    --max-ticks "$max_ticks" --poll-s "$poll_s" &
WL_PID=$!

# 4) 等子进程终态，再回收监控器（短暂宽限让它记录终态），杜绝后台残留
wait "$RUN_PID"; RUN_RC=$?
for _ in $(seq 1 40); do kill -0 "$WL_PID" 2>/dev/null || break; sleep 0.5; done
if kill -0 "$WL_PID" 2>/dev/null; then kill "$WL_PID" 2>/dev/null || true; fi
wait "$WL_PID" 2>/dev/null || true

echo "watch_campaign: label=$label run-watched_rc=$RUN_RC run_dir=$RUN_DIR"
exit "$RUN_RC"
