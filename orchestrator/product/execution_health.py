"""执行健康三态分类与接管审查（SimPraxis 1.1 A 批 T1）。

分开处理：进程死（dead）、存活但无进度（alive_no_progress）、存活但长时间
无 stdout（alive_silent_stdout）。判定以**步骤回执/证据更新/进程状态**交叉
为准，不因一次静默直接再起第二会话；本模块只给诊断结论，不执行重启。
"""
from __future__ import annotations

from typing import Any, Mapping

HEALTH_STATES = ("healthy", "dead", "alive_no_progress",
                 "alive_silent_stdout")


def classify_health(*, process_alive: bool,
                    last_progress_ms: "int | None",
                    last_stdout_ms: "int | None",
                    now_ms: int,
                    progress_stall_ms: int = 60_000,
                    stdout_silence_ms: int = 300_000,
                    exit_code: "int | None" = None,
                    last_receipt_ms: "int | None" = None,
                    last_evidence_update_ms: "int | None" = None,
                    ) -> dict[str, Any]:
    """返回 {"state", "reasons", "needs_restart": False, "signals"}。

    交叉判断：步骤回执或证据更新仍在推进时，stdout 静默仅记
    ``alive_silent_stdout`` 且不判无进度。进程死立即 ``dead``。
    """
    if not process_alive:
        return {
            "state": "dead",
            "reasons": ["process_exited" + (f":exit={exit_code}"
                                            if exit_code is not None else "")],
            "needs_restart": False,
            "restart_policy": "reconcile_side_effects_and_original_process_first",
            "signals": {"process_alive": False, "exit_code": exit_code},
        }
    progress_ts = [t for t in (last_progress_ms, last_receipt_ms,
                               last_evidence_update_ms)
                   if isinstance(t, int)]
    latest_progress = max(progress_ts) if progress_ts else None
    stalled = (latest_progress is not None
               and now_ms - latest_progress >= progress_stall_ms)
    silent = (last_stdout_ms is None
              or now_ms - last_stdout_ms >= stdout_silence_ms)
    reasons: list[str] = []
    if stalled:
        reasons.append("no_progress_beyond_stall_window")
    if silent:
        reasons.append("no_stdout_beyond_silence_window")
    if stalled:
        state = "alive_no_progress"
    elif silent:
        state = "alive_silent_stdout"
    else:
        state = "healthy"
    return {
        "state": state,
        "reasons": reasons or ["ok"],
        "needs_restart": False,
        "restart_policy": "never_restart_on_single_silence_without_check",
        "signals": {
            "process_alive": True,
            "last_progress_ms": latest_progress,
            "last_stdout_ms": last_stdout_ms,
            "progress_stall_ms": progress_stall_ms,
            "stdout_silence_ms": stdout_silence_ms,
        },
    }


def health_from_watchdog(result: Mapping[str, Any]) -> dict[str, Any]:
    """把 ``watchdog_adapter.run_watched_command`` 返回值映射为健康诊断。"""
    watch_rc = result.get("watch_loop_rc")
    exit_code = result.get("exit_code")
    if result.get("run_watched_rc") != 0:
        return {"state": "dead", "reasons": ["run_watched_nonzero"],
                "exit_code": exit_code, "watch_loop_rc": watch_rc}
    if watch_rc == 3:
        return {"state": "dead", "reasons": ["watchdog_death_signature"],
                "exit_code": exit_code, "watch_loop_rc": watch_rc}
    if watch_rc == 4:
        return {"state": "alive_silent_stdout",
                "reasons": ["watchdog_silence_signature"],
                "exit_code": exit_code, "watch_loop_rc": watch_rc}
    if watch_rc == 0:
        return {"state": "healthy", "reasons": ["ok"],
                "exit_code": exit_code, "watch_loop_rc": watch_rc}
    return {"state": "unknown", "reasons": [f"watch_loop_rc={watch_rc}"],
            "exit_code": exit_code, "watch_loop_rc": watch_rc}


def assess_takeover_decision(*, holding: Mapping[str, Any],
                             probe: Mapping[str, Any],
                             unresolved_effects: list[Mapping[str, Any]],
                             now_ms: int) -> dict[str, Any]:
    """接管前审查（不自动再起第二会话）。

    返回 action ∈ {``wait_alive``, ``needs_reconciliation``,
    ``take_over_no_new_session``, ``take_over_requeue``}。
    - 原进程/容器仍活 → wait_alive（不接管）。
    - 存在 reserved/unknown 副作用 → needs_reconciliation（停在待对账）。
    - 状态 verifying 且结果已产生 → 只接管发布/收尾，不再起新会话。
    - 运行中且进程已死、无未决副作用 → 允许接管（调用方递增代次）。
    """
    if probe.get("probe_trusted") is False:
        return {"action": "needs_reconciliation",
                "reason": "probe_untrusted",
                "detail": "process/container 状态未知，不得按 dead 接管",
                "restart": False}
    if probe.get("process_alive") is True or probe.get("container_running") is True:
        return {"action": "wait_alive",
                "reason": "original_process_or_container_still_alive",
                "restart": False}
    if unresolved_effects:
        return {"action": "needs_reconciliation",
                "reason": "unresolved_side_effects",
                "effects": [e.get("effect_key") for e in unresolved_effects],
                "restart": False}
    state = holding.get("state")
    if state == "verifying" and probe.get("result_published") is False and \
            probe.get("result_ready") is True:
        return {"action": "take_over_no_new_session",
                "reason": "verification_finished_publish_interrupted",
                "restart": False}
    if holding.get("lease_owner") is None or holding.get("slot_expired") \
            or holding.get("lease_expires_ms") is None \
            or holding["lease_expires_ms"] < now_ms:
        return {"action": "take_over_requeue",
                "reason": "holder_dead_no_unresolved_effects",
                "restart": True}
    return {"action": "wait_alive", "reason": "lease_not_expired",
            "restart": False}
