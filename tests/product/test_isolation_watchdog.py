"""T3.1/AC09：隔离负控 + 看门狗死亡/静默签名（显式私有路径，无旧默认）。"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

from orchestrator.product.errors import ProductError
from orchestrator.product.isolation import (
    IsolationError, IsolationPlan, Material, sanitized_env, stage_materials,
    validate_isolation)
from orchestrator.product.watchdog_adapter import run_watched_command


def _good_material(tmp_path: Path) -> Material:
    p = tmp_path / "material.txt"
    p.write_text("hello material\n", encoding="utf-8")
    return Material(src_path=str(p), dest_name="material.txt",
                    sha256=hashlib.sha256(p.read_bytes()).hexdigest())


def test_isolation_positive_and_stage_readonly(tmp_path):
    ws = tmp_path / "ws"
    mat = _good_material(tmp_path)
    plan = IsolationPlan(workspace=ws, materials=[mat], mounts=[],
                         network_mode="none", env_passthrough={"LANG": "C"})
    validate_isolation(plan)
    staged = stage_materials(plan, tmp_path / "staged")
    assert staged[0].read_text() == "hello material\n"
    assert oct(staged[0].stat().st_mode & 0o777) == "0o400"
    assert sanitized_env(plan) == {"LANG": "C"}


def test_isolation_negative_controls(tmp_path):
    ws = tmp_path / "ws"
    mat = _good_material(tmp_path)
    # 越界挂载
    with pytest.raises(IsolationError) as e1:
        validate_isolation(IsolationPlan(
            workspace=ws, materials=[mat],
            mounts=["/home/vipuser/access", "/var/run/docker.sock"]))
    assert any("越界挂载" in x for x in e1.value.problems)
    # 非许可外联
    with pytest.raises(IsolationError) as e2:
        validate_isolation(IsolationPlan(
            workspace=ws, materials=[mat], network_mode="allowlist",
            network_allowlist=["api.example.com"], network_approved=False))
    assert any("非许可外联" in x for x in e2.value.problems)
    with pytest.raises(IsolationError):
        validate_isolation(IsolationPlan(
            workspace=ws, materials=[mat], network_mode="bridge"))
    # 隐藏输入可见（位于 workspace 或与投递资料同名均拒绝）
    hidden = ws / "hidden" / "truth.json"
    with pytest.raises(IsolationError) as e3:
        validate_isolation(IsolationPlan(
            workspace=ws, materials=[mat], hidden_inputs=[str(hidden)]))
    assert any("隐藏输入" in x for x in e3.value.problems)
    with pytest.raises(IsolationError) as e3b:
        validate_isolation(IsolationPlan(
            workspace=ws, materials=[mat],
            hidden_inputs=[str(ws / "material.txt")]))
    assert any("隐藏输入" in x for x in e3b.value.problems)
    # 错摘要方案
    bad = Material(src_path=mat.src_path, dest_name="material.txt",
                   sha256="0" * 64)
    with pytest.raises(IsolationError) as e4:
        validate_isolation(IsolationPlan(workspace=ws, materials=[bad]))
    assert any("资料摘要不符" in x for x in e4.value.problems)
    # 凭据透传
    with pytest.raises(IsolationError) as e5:
        validate_isolation(IsolationPlan(
            workspace=ws, materials=[mat],
            env_passthrough={"ANTHROPIC_AUTH_TOKEN": "x"}))
    assert any("凭据环境变量" in x for x in e5.value.problems)
    # 资料来自禁区
    with pytest.raises(IsolationError):
        validate_isolation(IsolationPlan(
            workspace=ws, materials=[Material(
                src_path="/home/vipuser/access/user_access_methods.txt",
                dest_name="a.txt", sha256="0")]))


def test_watchdog_requires_explicit_paths(tmp_path):
    with pytest.raises(ProductError) as ei:
        run_watched_command(name="x", cmd=[sys.executable, "-c", "pass"],
                            watchdog_root=None,
                            ledger_path=tmp_path / "l",
                            pause_state_path=tmp_path / "p",
                            cwd=tmp_path)
    assert ei.value.code == "WATCHDOG_PARAM_REQUIRED"


def test_watchdog_death_and_silence_signatures(tmp_path):
    wd = tmp_path / "wd"
    common = dict(watchdog_root=wd, ledger_path=tmp_path / "ledger.jsonl",
                  pause_state_path=tmp_path / "pause.json", cwd=tmp_path,
                  poll_s=0.2, max_ticks=100, timeout_s=20.0)
    # 死亡签名：非零退出 → watch_loop rc=3
    r = run_watched_command(
        name="death", cmd=[sys.executable, "-c", "import sys; sys.exit(7)"],
        **common)
    assert r["exit_code"] == 7
    assert r["watch_loop_rc"] == 3
    # 静默签名：进程活着但无输出超过静默帽 → watch_loop rc=4
    r2 = run_watched_command(
        name="silent",
        cmd=[sys.executable, "-c", "import time; time.sleep(5)"],
        silence_s=1, **common)
    assert r2["run_watched_rc"] == 0
    assert r2["watch_loop_rc"] == 4
