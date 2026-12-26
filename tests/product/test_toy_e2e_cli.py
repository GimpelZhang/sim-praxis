"""T2–T6 离线端到端玩具任务 + CLI 入口（run/status/report/cancel/resume/worker）。"""
from __future__ import annotations

import json
import socket
import urllib.request
from pathlib import Path

from orchestrator.product.cli import main as cli_main
from orchestrator.product.config import ProductConfig
from orchestrator.product.task_store import TaskStore
from orchestrator.product.toy_pipeline import run_toy_e2e

KB = Path("/home/vipuser/embodied-ai-sim-knowledge-base")
BANK1 = Path("/home/vipuser/文档/track_1_samples.txt")
BANK2 = Path("/home/vipuser/文档/track_2_samples.txt")


def _cfg(tmp_path, **kw):
    return ProductConfig(root=tmp_path / "product", track1_bank=BANK1,
                         track2_bank=BANK2, **kw)


def _write_cfg(cfg: ProductConfig, path: Path) -> Path:
    path.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False), encoding="utf-8")
    return path


def test_toy_e2e_full_offline_chain(tmp_path):
    cfg = _cfg(tmp_path, external_contact_scope=["none"],
               authorized_link_hosts=["reports.example.com"])
    sb = tmp_path / "sandbox"
    out = run_toy_e2e(cfg, sb, kb_root=KB)
    assert out["final_state"] == "delivered"
    assert out["result_status"] == "success"
    kinds = " ".join(out["state_transitions"])
    for needle in ("task_confirmed", "gate1_requested", "gate1_decision_recorded",
                   "task_queued", "lease_acquired", "task_verifying",
                   "task_delivered"):
        assert needle in kinds, (needle, kinds)
    assert out["worker"]["started"] == 1
    assert out["callback"]["accepted"] is True
    assert out["callback"]["kb_state"] == "已签收，待入库"
    assert out["writer_receipt"]["version"] == "v0001"
    assert out["lookup_status"] == "ok"
    assert "signed:toy-c1" in out["lookup_hits"]
    assert out["notification"]["status"] == "sent"
    for lv in ("hit", "delivered", "observed_read",
               "actual_invoked_modified", "independently_verified"):
        assert out["usage"]["levels"][lv]["count"] == 1
    assert out["zero_paid"] and out["zero_external_calls"]
    rep = json.loads((sb / "toy_e2e_report.json").read_text(encoding="utf-8"))
    assert rep["task_id"] == out["task_id"]
    # 任务根与写入器都在沙盒内，未触 KB 仓
    td = cfg.root / "tasks" / out["task_id"]
    # 至少两次检索时机（启动时 + 报错后）且日志五要素在场
    rlog = [json.loads(x) for x in (td / "evidence" / "retrieval.jsonl")
            .read_text(encoding="utf-8").splitlines()]
    assert {x["phase"] for x in rlog} >= {"startup", "after_error"}
    assert all("delivered_digests" in x and "destination" in x for x in rlog)
    assert (td / "result" / "result.json").is_file()
    assert (sb / "kb_store" / "current.json").is_file()
    assert (sb / "e2e_gate.sqlite").is_file()


def test_cli_run_status_report_resume_cancel_and_worker(tmp_path, capsys):
    cfg = _cfg(tmp_path)
    cfgp = _write_cfg(cfg, tmp_path / "cfg.json")
    # 接单（歧义一次问清）
    assert cli_main(["--config", str(cfgp), "run", "用纸浅跑 ManiSkill"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "needs_clarification"
    # 明确题号 → 接单并显示理解/预算/外联/接收人
    assert cli_main(["--config", str(cfgp), "run", "请用纸浅回答 track_2 题号 24", "--clause", "条款一：可测", "--clause", "条款二：真实证据", "--clause", "条款三：可复跑"]) == 0
    out = json.loads(capsys.readouterr().out)
    tid = out["task_id"]
    assert out["state"] == "awaiting_confirmation"
    u = out["understood"]
    assert u["track"] == 2 and u["question_no"] == 24
    assert u["budget_caps"]["max_sessions"] == 6
    assert u["results_recipient"] == "human:owner"
    assert "expected_external_contact" in u and "acceptance_target" in u
    # 同一提交重试 → 同一任务号
    assert cli_main(["--config", str(cfgp), "run", "请用纸浅回答 track_2 题号 24", "--clause", "条款一：可测", "--clause", "条款二：真实证据", "--clause", "条款三：可复跑"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["task_id"] == tid and out2["created"] is False
    # status / report / cancel / resume 共用 task_id
    assert cli_main(["--config", str(cfgp), "status", tid]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["task"]["task_id"] == tid and st["has_result"] is False
    assert cli_main(["--config", str(cfgp), "report", tid]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["result"] is None
    assert cli_main(["--config", str(cfgp), "confirm", tid]) == 0
    capsys.readouterr()
    assert cli_main(["--config", str(cfgp), "resume", tid]) == 0
    capsys.readouterr()
    assert cli_main(["--config", str(cfgp), "cancel", tid, "--reason", "x"]) == 0
    can = json.loads(capsys.readouterr().out)
    assert can["state"] == "cancelled"
    assert can["result_status"] == "user_cancelled"
    # worker --once 在无排队任务时 started=0
    assert cli_main(["--config", str(cfgp), "worker", "--once",
                     "--kb-root", str(KB)]) == 0
    w = json.loads(capsys.readouterr().out)
    assert w["started"] == 0


def test_worker_runs_as_independent_process(tmp_path):
    """关闭前台后工作进程仍可独立完成（CLI worker 子进程）。"""
    import subprocess
    import sys
    from orchestrator.product.gate1 import (
        apply_decision, create_gate1_request, fixture_payload)
    from orchestrator.product.toy_pipeline import submit_toy_task
    cfg = _cfg(tmp_path)
    cfgp = _write_cfg(cfg, tmp_path / "cfg.json")
    store = TaskStore(cfg.root)
    task = submit_toy_task(store, cfg)
    tid = task["task_id"]
    store.confirm_task(tid)
    req = create_gate1_request(store, tid, checklist=["c1"],
                               environment={"mode": "offline_toy"},
                               external_contact_scope=["none"], media_scope=[])
    assert apply_decision(store, tid, fixture_payload(
        task_id=tid, bound_digest=req.bound_digest, expires_at_ms=10**15,
        approver_id=cfg.human_approver_id), config=cfg, now_ms=1000).ok
    store.close()
    r = subprocess.run(
        [sys.executable, "-m", "orchestrator.product.cli",
         "--config", str(cfgp), "worker", "--once", "--kb-root", str(KB)],
        capture_output=True, text=True, timeout=60,
        cwd="/home/vipuser/sim-praxis",
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": "/home/vipuser/sim-praxis"})
    assert r.returncode == 0, r.stderr[-500:]
    out = json.loads(r.stdout)
    assert out["started"] == 1
    store2 = TaskStore(cfg.root)
    t = store2.get_task(tid)
    assert t["state"] == "delivered" and t["result_status"] == "success"


def test_toy_e2e_zero_network(monkeypatch, tmp_path):
    def _deny(*a, **kw):
        raise AssertionError("禁止网络访问")

    monkeypatch.setattr(socket, "create_connection", _deny)
    monkeypatch.setattr(urllib.request, "urlopen", _deny)
    import requests
    monkeypatch.setattr(requests.Session, "request", _deny)
    cfg = _cfg(tmp_path)
    out = run_toy_e2e(cfg, tmp_path / "sb", kb_root=KB)
    assert out["final_state"] == "delivered"
