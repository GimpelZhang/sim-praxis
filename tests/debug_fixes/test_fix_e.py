"""评审 2026-11-28 lane E 回归测试（L2-02 / L2-06 / L2-09 / L2-12）。

- L2-02：``--cli decide`` 非 TTY 自批阻断 + operator 身份留痕；
  ``task6._opinion_payload`` 对无 operator 的 cli 意见 fail-loud。
- L2-06：Stage0 报告来源绑定 ``probe_artifacts{path: sha256}``（缺字段/篡改/
  全部不可复算一律 fail-closed）。
- L2-09：``node_done`` 重放保留既有 ``DONE.json`` 的 ``ts_iso``。
- L2-12：图内最早共同入口拒绝 ``gate_bypassed_locally=true`` 的提案。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import pytest

from orchestrator.feishu_gateway import cli as gwcli
from orchestrator.feishu_gateway.store import PendingStore
from orchestrator.graph import nodes
from orchestrator.graph import task6 as task6_mod
from orchestrator.graph import task7_libero as t7
from orchestrator.graph import task8_fluid as t8f

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4}$")


# ---------------------------------------------------------------------------
# 公共夹具
# ---------------------------------------------------------------------------

def _claim(tmp_path, thread="t-fix-e", gate=1):
    store = PendingStore(tmp_path / "pending.db")
    assert store.claim_pending(thread, gate, task_title="fix-e Q?")
    return store


def _feed(monkeypatch, answers):
    seq = iter(answers)

    def fake_input(_prompt: str = "") -> str:
        return next(seq)

    monkeypatch.setattr("builtins.input", fake_input)


class _TtyStdin:
    def isatty(self) -> bool:
        return True


class _NoTtyStdin:
    def isatty(self) -> bool:
        return False


def _argv(tmp_path, *extra):
    return ["--cli", "--db", str(tmp_path / "pending.db"), "decide",
            "--thread", "t-fix-e", "--gate", "1", *extra]


# ---------------------------------------------------------------------------
# L2-02：decide 非 TTY 自批阻断 + operator 身份
# ---------------------------------------------------------------------------

def test_decide_non_tty_without_flag_rejected(tmp_path, monkeypatch, capsys):
    store = _claim(tmp_path)
    monkeypatch.setattr(sys, "stdin", _NoTtyStdin())
    monkeypatch.setattr("builtins.input",
                        lambda *_a, **_k: pytest.fail("非 TTY 不得进入交互"))
    rc = gwcli.main(_argv(tmp_path))
    assert rc == 2
    assert "非 TTY" in capsys.readouterr().err
    row = store.get_pending("t-fix-e", 1)
    assert row["status"] == "PENDING" and row["decision"] is None
    store.close()


def test_decide_allow_non_tty_requires_operator(tmp_path, monkeypatch,
                                                capsys):
    store = _claim(tmp_path)
    monkeypatch.setattr(sys, "stdin", _NoTtyStdin())
    monkeypatch.delenv(gwcli._OPERATOR_ENV, raising=False)
    monkeypatch.setattr("builtins.input",
                        lambda *_a, **_k: pytest.fail("缺 operator 不得进入交互"))
    rc = gwcli.main(_argv(tmp_path, "--allow-non-tty"))
    assert rc == 2
    assert "--operator" in capsys.readouterr().err
    assert store.get_pending("t-fix-e", 1)["status"] == "PENDING"
    store.close()


def test_decide_allow_non_tty_with_operator_records_operator(
        tmp_path, monkeypatch):
    store = _claim(tmp_path)
    monkeypatch.setattr(sys, "stdin", _NoTtyStdin())
    _feed(monkeypatch, ["y", "批准：break-glass 原文"])
    rc = gwcli.main(_argv(tmp_path, "--allow-non-tty",
                          "--operator", "ou_fix_e"))
    assert rc == 0
    row = store.get_pending("t-fix-e", 1)
    assert row["status"] == "DECIDED" and row["source"] == "cli"
    assert row["operator_open_id"] == "ou_fix_e"
    store.close()


def test_decide_tty_operator_falls_back_to_env(tmp_path, monkeypatch):
    store = _claim(tmp_path)
    monkeypatch.setattr(sys, "stdin", _TtyStdin())
    monkeypatch.setenv(gwcli._OPERATOR_ENV, "ou_from_env")
    _feed(monkeypatch, ["n", "打回：按意见重做"])
    rc = gwcli.main(_argv(tmp_path))
    assert rc == 0
    row = store.get_pending("t-fix-e", 1)
    assert row["decision"] == "reject_with_comments"
    assert row["operator_open_id"] == "ou_from_env"
    store.close()


def test_opinion_payload_rejects_cli_without_operator(tmp_path, monkeypatch):
    store = _claim(tmp_path)
    # 直接经 store 落 cli 决策（模拟旧/旁路写入，operator 为 NULL）
    assert store.mark_decided("t-fix-e", 1, decision="approve",
                              source="cli", choice=0,
                              human_notes="批准：无身份")
    shim = type("S", (), {"store": store})()
    with pytest.raises(task6_mod.GraphStateError, match="operator_open_id"):
        task6_mod._opinion_payload(
            shim, "t-fix-e", 1,
            {"human_notes": "批准：无身份", "source": "cli"})
    store.close()


def test_opinion_payload_card_form_without_operator_unchanged(tmp_path):
    store = _claim(tmp_path)
    assert store.mark_decided("t-fix-e", 1, decision="approve",
                              source="card_form", choice=0,
                              human_notes="批准：卡片通道原文")
    shim = type("S", (), {"store": store})()
    payload = task6_mod._opinion_payload(
        shim, "t-fix-e", 1,
        {"human_notes": "批准：卡片通道原文", "source": "card_form"})
    assert payload["source"] == "card_form"
    assert payload["human_notes"] == "批准：卡片通道原文"
    store.close()


def test_opinion_payload_cli_with_operator_passes(tmp_path, monkeypatch):
    store = _claim(tmp_path)
    monkeypatch.setattr(sys, "stdin", _NoTtyStdin())
    _feed(monkeypatch, ["y", "批准：带身份的 break-glass"])
    assert gwcli.main(_argv(tmp_path, "--allow-non-tty",
                            "--operator", "ou_fix_e")) == 0
    row = store.get_pending("t-fix-e", 1)
    shim = type("S", (), {"store": store})()
    payload = task6_mod._opinion_payload(
        shim, "t-fix-e", 1,
        {"human_notes": row["human_notes"], "source": "cli"})
    assert payload["source"] == "cli"
    assert payload["human_notes"] == "批准：带身份的 break-glass"
    store.close()


# ---------------------------------------------------------------------------
# L2-06：Stage0 来源绑定
# ---------------------------------------------------------------------------

def _good_s0(**overrides) -> dict:
    report = {
        "schema": t8f.STAGE0_REPORT_SCHEMA,
        "ok": True,
        "outcome": "sph_ok",
        "reflected_materials": {"top": ["Weird"],
                                "nested": {"Weird": ["Liquid"]}},
        "attempts": [{
            "api_used": "Weird.Liquid",
            "n_particles": 1000,
            "steps": t8f.STAGE0_STEPS,
            "completed_steps": t8f.STAGE0_STEPS,
            "finite_coords": True,
            "passed": True,
            "vram_abort": False,
            "position_accessor": "get_particles_pos",
            "vram_peak_gb": 1.2,
            "reductions": 0,
            "failure_verbatim": None,
        }],
        "gpu": {"name": "Fake A800", "baseline_mib": 300.0, "peak_mib": 1228.8},
        "versions": {"python": "3.10.99", "genesis": "1.3.3", "torch": "2.4.1"},
        "ts_utc": "2026-10-26T00:00:00Z",
        "wall_s": 12.3,
    }
    report.update(overrides)
    return report


def _write_bound_report(tmp_path: Path, *, tamper=False, bind=None) -> Path:
    """写真实探针产物 + 报告（probe_artifacts 指向同目录产物）。"""
    probe_log = tmp_path / "genesis_reflect.log"
    probe_log.write_text("GPU: Fake A800\nParticles: 1000\n", encoding="utf-8")
    sha = hashlib.sha256(probe_log.read_bytes()).hexdigest()
    if tamper:
        sha = "0" * 64
    report = _good_s0(probe_artifacts=bind if bind is not None
                      else {probe_log.name: sha})
    path = tmp_path / t8f.STAGE0_REPORT_NAME
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return path


def test_probe_artifacts_bound_report_passes(tmp_path):
    path = _write_bound_report(tmp_path)
    report = t8f.load_stage0_report(path)
    assert report["outcome"] == "sph_ok"
    # Gate1 提案路径（state → stage0_report_from_state）同源放行
    state = {"chosen": {t8f.STAGE0_REPORT_STATE_KEY: str(path)}}
    assert t8f.stage0_report_from_state(state)["outcome"] == "sph_ok"


def test_probe_artifacts_tampered_hash_fails(tmp_path):
    path = _write_bound_report(tmp_path, tamper=True)
    with pytest.raises(t8f.GraphStateError, match="哈希不符"):
        t8f.load_stage0_report(path)


def test_probe_artifacts_missing_binding_fails(tmp_path):
    path = tmp_path / t8f.STAGE0_REPORT_NAME
    path.write_text(json.dumps(_good_s0(), ensure_ascii=False),
                    encoding="utf-8")
    with pytest.raises(t8f.GraphStateError, match="probe_artifacts"):
        t8f.load_stage0_report(path)


def test_probe_artifacts_all_files_absent_fails(tmp_path):
    path = _write_bound_report(
        tmp_path, bind={"absent_probe.log": "a" * 64})
    with pytest.raises(t8f.GraphStateError, match="无一在场"):
        t8f.load_stage0_report(path)


def test_task7_probe_artifacts_helper(tmp_path):
    art = tmp_path / "compat.log"
    art.write_text("rc=0\n", encoding="utf-8")
    good = hashlib.sha256(art.read_bytes()).hexdigest()
    t7.verify_probe_artifacts({"probe_artifacts": {art.name: good}}, tmp_path)
    with pytest.raises(t7.GraphStateError, match="哈希不符"):
        t7.verify_probe_artifacts(
            {"probe_artifacts": {art.name: "b" * 64}}, tmp_path)
    with pytest.raises(t7.GraphStateError, match="probe_artifacts"):
        t7.verify_probe_artifacts({}, tmp_path)


def test_task7_stage0_report_from_state_enforces_binding(tmp_path, monkeypatch):
    p = tmp_path / "stage0_compat_report.json"
    p.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(t7._probe, "load_report", lambda _p: {"schema": "x"})
    with pytest.raises(t7.GraphStateError, match="probe_artifacts"):
        t7.load_stage0_report(p)
    state = {"chosen": {t7.STAGE0_REPORT_STATE_KEY: str(p)}}
    with pytest.raises(t7.GraphStateError, match="probe_artifacts"):
        t7.stage0_report_from_state(state)


# ---------------------------------------------------------------------------
# L2-09：DONE.json 重放保留 ts_iso
# ---------------------------------------------------------------------------

def _done_deps(tmp_path):
    return nodes.GraphDeps(run_dir=tmp_path)


def test_node_done_replay_preserves_ts_iso(tmp_path):
    deps = _done_deps(tmp_path)
    state = {"thread_id": "t-fix-e", "track": "track1"}
    out = tmp_path / nodes.DONE_JSON
    out.write_text(json.dumps({"status": "done",
                               "ts_iso": "2020-01-02T03:04:05Z"}),
                   encoding="utf-8")
    nodes.node_done(state, deps)
    assert json.loads(out.read_text(encoding="utf-8"))["ts_iso"] \
        == "2020-01-02T03:04:05Z"


def test_node_done_first_write_sets_ts_iso(tmp_path):
    deps = _done_deps(tmp_path)
    state = {"thread_id": "t-fix-e", "track": "track1"}
    nodes.node_done(state, deps)
    ts = json.loads((tmp_path / nodes.DONE_JSON).read_text(
        encoding="utf-8"))["ts_iso"]
    assert _TS_RE.fullmatch(ts)


# ---------------------------------------------------------------------------
# L2-12：--no-gate 红印提案在 earliest common point fail-closed
# ---------------------------------------------------------------------------

def test_node_direction_rejects_local_gate_bypass():
    deps = nodes.GraphDeps(direction=lambda _s: {
        "proposals": [{"name": "旁路提案"}],
        "gate_bypassed_locally": True})
    with pytest.raises(nodes.GraphStateError, match="gate_bypassed_locally"):
        nodes.node_direction({}, deps)


def test_node_direction_rejects_per_proposal_bypass_stamp():
    deps = nodes.GraphDeps(direction=lambda _s: {
        "proposals": [{"name": "旁路提案", "gate_bypassed_locally": True}]})
    with pytest.raises(nodes.GraphStateError, match="gate_bypassed_locally"):
        nodes.node_direction({}, deps)


def test_node_direction_normal_seam_unchanged():
    deps = nodes.GraphDeps(direction=lambda _s: {
        "proposals": [{"name": "正常提案"}],
        "gate_bypassed_locally": False})
    out = nodes.node_direction({"thread_id": "t-fix-e"}, deps)
    assert out["proposals"] == [{"name": "正常提案"}]
