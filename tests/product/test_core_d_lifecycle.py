"""D 批重跑 Phase 1 生命周期收敛回归（W1–W6，离线替身，无网络/无容器/无 skip）。

覆盖计划 §3.1 与 §3.2 的 12 类回归：W1 封口原地重开、W2 启动/结案 CAS、
W3 可信证据与只读取证、W4 仅可信时结算、W5 发布后代次 fencing、
W6 linked retry 门槛。所有用例只使用临时目录与替身。
"""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import pytest

from orchestrator.product import cli as CLI
from orchestrator.product import live_service as LS
from orchestrator.product.errors import ProductError
from orchestrator.product.task_store import TaskStore
from tests.product import test_core_d_revision_attempt as RV


def _cli_revision(tmp_path: Path, cfg, capsys, tid: str):
    cfgp = tmp_path / "cfg.json"
    cfgp.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                    encoding="utf-8")
    rc = CLI.main(["--config", str(cfgp), "revision", tid,
                   "--reason", "phase1-refuse"])
    out = json.loads(capsys.readouterr().out)
    return rc, out


# ------------------------------ W1 封口原地重开 ------------------------------
def test_w1_cli_revision_refuses_delivered_and_blocked_without_mutation(
        tmp_path, capsys):
    cfg = RV._cfg(tmp_path)
    store = TaskStore(cfg.root)

    # delivered / external_blocked
    tid_ext, _ = RV._approved_task(store, cfg, "W1 external_blocked")
    RV._deliver_blocked(store, tid_ext)
    ekey = TaskStore.effect_key(tid_ext, 1, "session-design", "1" * 64)
    store.reserve_effect(tid_ext, ekey, "session_budget",
                         payload={"session_id": "design-1", "phase": "design"})
    before_task = store.get_task(tid_ext)
    before_result = (store.task_dir(tid_ext) / "result" / "result.json").read_bytes()
    before_effects = store.list_effects(tid_ext)
    rc, out = _cli_revision(tmp_path, cfg, capsys, tid_ext)
    assert rc == 2
    assert out["error"] == "REVISION_DISABLED_USE_RETRY"
    assert "cli retry" in out["detail"]
    assert store.get_task(tid_ext) == before_task
    assert (store.task_dir(tid_ext) / "result" / "result.json").read_bytes() == before_result
    assert store.list_effects(tid_ext) == before_effects
    assert not (store.task_dir(tid_ext) / "result" / "revisions").exists()

    # blocked（deterministic_closeout）
    tid_blk, _ = RV._approved_task(store, cfg, "W1 blocked")
    store.queue_task(tid_blk)
    doc = {"schema": "simpraxis.product.live_result.v1",
           "task_id": tid_blk, "status": "blocked", "detail": "budget"}
    store.deterministic_closeout(tid_blk, doc,
                                 result_status="resource_exhausted")
    before_task = store.get_task(tid_blk)
    rc2, out2 = _cli_revision(tmp_path, cfg, capsys, tid_blk)
    assert rc2 == 2 and out2["error"] == "REVISION_DISABLED_USE_RETRY"
    assert "cli retry" in out2["detail"]
    assert store.get_task(tid_blk) == before_task

    # delivered / success
    tid_ok, _ = RV._approved_task(store, cfg, "W1 delivered success")
    slot = store.acquire_execution_slot(tid_ok, "w1-owner", 60)
    store.fenced_publish(tid_ok, "w1-owner", int(slot["lease_generation"]),
                         {"schema": "x", "status": "accepted"}, "success")
    before_task = store.get_task(tid_ok)
    rc3, out3 = _cli_revision(tmp_path, cfg, capsys, tid_ok)
    assert rc3 == 2 and out3["error"] == "REVISION_DISABLED_USE_RETRY"
    assert store.get_task(tid_ok) == before_task
