#!/usr/bin/env bash
# S2i 付费基线 ops 启动器（不属冻结面；冻结的执行器 scripts/track/s2i/run_live.py 原样调用）。
# 作用：跑 E1–E5 付费基线，同时每 60s 向 stdout 吐心跳，喂 run_watched.sh 的静默检测
# （run_live 在长会话期间 stdout 静默；心跳防 watchdog 误判静默而杀）。
#
# 用法：source scripts/00_env.sh 后
#   run_watched.sh s2i-paid --silence-s 900 --watchdog-root <rsi_s2i/watchdog> -- \
#       bash scripts/track/s2i/run_paid.sh [--all | --task E1 ...]
set -uo pipefail
cd /home/vipuser/sim-praxis || exit 1
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
export MUJOCO_GL=egl
ARGS=("$@")
[ ${#ARGS[@]} -eq 0 ] && ARGS=(--all)
( while true; do echo "[hb] $(date -u +%H:%M:%SZ) s2i-paid alive"; sleep 60; done ) &
HB=$!
trap 'kill "$HB" 2>/dev/null' EXIT
/mnt/venvs/simpraxis/bin/python scripts/track/s2i/run_live.py "${ARGS[@]}"
RC=$?
echo "[hb] run_live exit rc=$RC"
exit "$RC"
