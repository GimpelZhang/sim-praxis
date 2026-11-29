"""评审 2026-11-28 lane F 修复回归（L2-06 生产者侧）。

消费方 ``verify_probe_artifacts`` 已把 Stage0 报告钉在来源绑定
``probe_artifacts{相对报告目录路径: sha256}`` 上（缺字段/篡改/无一在场即
fail-closed）。本用例覆盖两个 Stage0 **生产者**：真实探针写出的见证件必须被
登记、哈希由落盘后字节现算、并由消费者按报告目录复算通过；篡改见证件一个
字节必须被判「哈希不符」。用例不跑真探针/GPU，只调其报告装配与写盘路径。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

from orchestrator.graph import task7_libero as t7
from orchestrator.graph import task8_fluid as t8f

_REPO = Path(__file__).resolve().parents[2]
_PROBES = _REPO / "sandbox" / "probes"


def _load_probe(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(
        module_name, _PROBES / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # genesis 探针含 dataclass + ``from __future__ import annotations``：
    # dataclasses 解析 KW_ONLY 字符串时按 __module__ 查 sys.modules，故须
    # exec 前在册（与 orchestrator/graph/task8_fluid.py 的装载方式一致）。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


genesis_probe = _load_probe(
    "simpraxis_test_probe_genesis_fluid_fix_f", "probe_genesis_fluid.py")
libero_probe = _load_probe(
    "simpraxis_test_probe_libero_compat_fix_f", "probe_libero_compat.py")


# ---------------------------------------------------------------------------
# Task8 流体探针：成功/失败两条报告路径都必须带来源绑定
# ---------------------------------------------------------------------------

def _fluid_attempts() -> list[dict]:
    return [{
        "api_used": "sph.Liquid",
        "n_particles": 3,
        "steps": genesis_probe.STAGE0_STEPS,
        "completed_steps": genesis_probe.STAGE0_STEPS,
        "finite_coords": True,
        "passed": True,
        "vram_abort": False,
        "vram_peak_gb": 1.5,
        "baseline_mib": 300.0,
        "reductions": 0,
        "position_accessor": "get_particles_pos",
        "failure_verbatim": None,
    }]


def _fluid_report(tmp_path: Path, *, ok: bool, outcome: str) -> dict:
    return genesis_probe.assemble_report(
        ok=ok, outcome=outcome, reflected={"top": [], "nested": {}},
        attempts=_fluid_attempts() if ok else [],
        gpu={"name": "Fake A800", "baseline_mib": 300.0, "peak_mib": 1500.0},
        versions={"python": "3.10.99", "genesis": "1.3.3",
                  "torch": "2.4.1"},
        wall_s=1.0)


def _write_fluid_success(tmp_path: Path) -> Path:
    out = tmp_path / "stage0_fluid_report.json"
    positions = np.array([[0.0, 0.0, 0.4],
                          [0.1, -0.1, 0.41],
                          [-0.1, 0.1, 0.39]])
    digest = genesis_probe.frame_position_digest(positions, 0, True)
    report = _fluid_report(
        tmp_path, ok=True, outcome=genesis_probe.OUTCOME_FIRST_FAMILY)
    genesis_probe._write_report_with_evidence(
        str(out), report, attempts=_fluid_attempts(),
        frame_traces=[{"api_path": "sph.Liquid", "reductions": 0,
                       "frames": [digest]}])
    return out


def test_fluid_probe_success_report_binds_artifacts(tmp_path):
    out = _write_fluid_success(tmp_path)
    written = json.loads(out.read_text(encoding="utf-8"))

    arts = written["probe_artifacts"]
    assert arts, "生产者必须登记至少一件真实见证件"
    assert out.name not in arts, "报告自身不得列入来源绑定"
    for rel, sha in arts.items():
        assert sha == hashlib.sha256(
            (tmp_path / rel).read_bytes()).hexdigest()
    # 消费方按报告目录复算：登记哈希与落盘字节一致即放行。
    t8f.verify_probe_artifacts(written, tmp_path)

    # 见证件里落的是真实坐标摘要（min/max/mean 由实际位置归约，不是造值）。
    trace = json.loads((tmp_path / next(iter(arts))).read_text(encoding="utf-8"))
    frame = trace["frame_traces"][0]["frames"][0]
    assert frame["n_particles"] == 3
    assert frame["min_xyz"] == [-0.1, -0.1, 0.39]
    assert frame["max_xyz"] == [0.1, 0.1, 0.41]


def test_fluid_probe_success_report_tampered_artifact_fails(tmp_path):
    out = _write_fluid_success(tmp_path)
    written = json.loads(out.read_text(encoding="utf-8"))
    art = tmp_path / next(iter(written["probe_artifacts"]))
    art.write_bytes(art.read_bytes() + b"\n")
    with pytest.raises(t8f.GraphStateError, match="哈希不符"):
        t8f.verify_probe_artifacts(written, tmp_path)


def test_fluid_probe_failure_report_also_binds_artifacts(tmp_path):
    out = tmp_path / "stage0_fluid_report.json"
    failure = "反射/init 阶段即失败：RuntimeError: synthetic CUDA init 失败"
    report = _fluid_report(
        tmp_path, ok=False, outcome=genesis_probe.OUTCOME_BOTH_FAIL)
    genesis_probe._write_report_with_evidence(
        str(out), report, attempts=[], frame_traces=[], failure=failure)

    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["probe_artifacts"], "失败路径也必须可回链到见证件"
    t8f.verify_probe_artifacts(written, tmp_path)
    trace = json.loads(
        (tmp_path / next(iter(written["probe_artifacts"]))).read_text(
            encoding="utf-8"))
    assert trace["failure_verbatim"] == failure
    assert trace["outcome"] == genesis_probe.OUTCOME_BOTH_FAIL


# ---------------------------------------------------------------------------
# Task7 LIBERO 探针：真实日志/配置件登记为来源绑定
# ---------------------------------------------------------------------------

def test_libero_probe_finalize_binds_real_logs(tmp_path, monkeypatch):
    out = tmp_path / "stage0_compat_report.json"
    work_dir = tmp_path / "stage0_compat_report_assets"
    logs = work_dir / "logs"
    logs.mkdir(parents=True)
    pip_log = logs / "pip_robosuite_bddl.log"
    pip_log.write_text("$ pip install ...\nrc=0\n", encoding="utf-8")
    import_log = logs / "import_libero.log"
    import_log.write_text("[stderr]\nModuleNotFoundError: synthetic\n",
                          encoding="utf-8")
    config = work_dir / "libero_config" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("benchmark_root: /synthetic\n", encoding="utf-8")

    report = {
        # 一个在场、一个缺件（orchestration.log 未写）——缺件不得登记。
        "install_steps": [
            {"log_path": str(pip_log)},
            {"log_path": str(logs / "orchestration.log")},
        ],
    }
    # 只验证绑定的落盘路径，不复跑完整 schema 校验（生产报告由
    # execute_probe 构造，schema 校验保持原样单点）。
    monkeypatch.setattr(libero_probe, "validate_report", lambda _obj: [])
    libero_probe.finalize_probe_report(out, report, work_dir)

    written = json.loads(out.read_text(encoding="utf-8"))
    arts = written["probe_artifacts"]
    assert "stage0_compat_report_assets/logs/pip_robosuite_bddl.log" in arts
    assert "stage0_compat_report_assets/logs/import_libero.log" in arts
    assert "stage0_compat_report_assets/libero_config/config.yaml" in arts
    assert not any("orchestration.log" in key for key in arts), \
        "未写出的可选件不得登记（否则不可复算）"
    assert out.name not in arts
    assert arts["stage0_compat_report_assets/logs/pip_robosuite_bddl.log"] \
        == hashlib.sha256(pip_log.read_bytes()).hexdigest()
    t7.verify_probe_artifacts(written, tmp_path)

    pip_log.write_text("$ pip install ...\nrc=1\n", encoding="utf-8")
    with pytest.raises(t7.GraphStateError, match="哈希不符"):
        t7.verify_probe_artifacts(written, tmp_path)
