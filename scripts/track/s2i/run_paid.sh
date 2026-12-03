#!/usr/bin/env bash
# S2i 付费基线 ops 启动器（不属冻结面；冻结执行器 scripts/track/s2i/run_live.py 原样调用）。
# 作用：跑 E1–E5 付费基线，同时每 60s 向 stdout 吐心跳，喂 run_watched.sh 的静默检测。
# 关键：从 **/tmp** 起跑 run_live（PYTHONPATH 指仓库），使 MuJoCo 的 MUJOCO_LOG.TXT 落 /tmp
# 而不污染仓库根被 git 跟踪的 MUJOCO_LOG.TXT（否则 hygiene/drift 类测试误红）。
set -uo pipefail
REPO=/home/vipuser/sim-praxis
export PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}"
export MUJOCO_GL=egl
ARGS=("$@")
[ ${#ARGS[@]} -eq 0 ] && ARGS=(--all)
( while true; do echo "[hb] $(date -u +%H:%M:%SZ) s2i-paid alive"; sleep 60; done ) &
HB=$!
trap 'kill "$HB" 2>/dev/null' EXIT
cd /tmp || exit 1
/mnt/venvs/simpraxis/bin/python "$REPO/scripts/track/s2i/run_live.py" "${ARGS[@]}"
RC=$?
echo "[hb] run_live exit rc=$RC"
exit "$RC"
