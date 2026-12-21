"""T7 轻量安装分层：钉版、锁覆盖、缺件阻塞与缺依赖提示（离线）。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from orchestrator.product import install_layers as IL
from orchestrator.product.errors import ProductError


def test_requirements_lock_partition_and_hard_rule_pins():
    rep = IL.lock_partition_report()
    assert rep["lock_total"] == 105
    assert rep["missing_from_layers"] == []
    for layer in IL.LAYERS:
        req = dict(IL.layer_requirements(layer))
        assert req, layer
    by = {layer: dict(IL.layer_requirements(layer))
          for layer in IL.LAYERS}
    assert by["knowledge"]["numpy"] == "1.26.4"
    assert by["knowledge"]["fastembed"] == "0.9.0"
    assert by["knowledge"]["PyYAML"] == "6.0.3"
    assert by["feishu"]["lark-oapi"] == "1.7.4"
    assert by["mujoco"]["mujoco"] == "3.15.0"
    assert by["mujoco"]["numpy"] == "1.26.4"
    assert by["maniskill"]["mani_skill"] == "3.0.1"
    assert by["maniskill"]["sapien"] == "3.0.3"
    assert by["maniskill"]["torch"] == "2.4.1+cu124"
    assert by["isaac"]["robocasa"] == "1.0.0"
    assert by["isaac"]["robosuite"] == "1.5.2"
    assert by["isaac"]["torch"] == "2.5.1+cu124"
    # core 不得强装平台依赖
    core_names = {n for n, _ in IL.layer_requirements("core")}
    assert not (core_names & {"mujoco", "mani_skill", "sapien", "torch",
                              "robocasa", "robosuite", "fastembed"})


def test_layer_status_missing_and_mismatch_are_precise():
    st = IL.layer_status("core", installed={})
    assert st["ok"] is False
    names = {m["name"] for m in st["missing"]}
    assert "pytest" in names
    assert "requirements/layers/core.txt" in st["install_hint"]
    st2 = IL.layer_status(
        "core", installed={n: v for n, v in IL.layer_requirements("core")})
    assert st2["ok"] is True
    bad = dict(IL.layer_requirements("core"))
    first = next(iter(bad))
    installed = {n: (("0.0.0" if n == first else v))
                 for n, v in IL.layer_requirements("core")}
    st3 = IL.layer_status("core", installed=installed)
    assert st3["ok"] is False
    assert st3["mismatched"][0]["name"] == first
    assert st3["mismatched"][0]["expected"] == bad[first]
    assert st3["mismatched"][0]["found"] == "0.0.0"


def test_platform_check_only_selects_needed_layers_and_blocks_with_message():
    core_ok = {n: v for n, v in IL.layer_requirements("core")}
    assert IL.check_platform("core", installed=core_ok)["ok"] is True
    res = IL.check_platform("maniskill", installed=core_ok)
    assert res["ok"] is False
    assert [s["layer"] for s in res["layers"]] == ["core", "knowledge",
                                                   "maniskill"]
    with pytest.raises(ProductError) as ei:
        IL.require_platform("maniskill", installed=core_ok)
    assert ei.value.code == "PLATFORM_DEPENDENCY_MISSING"
    assert "mani_skill==3.0.1" in ei.value.detail
    assert "sim-praxis/sandbox:phase0" in ei.value.detail
    # 选 isaac 才检查 isaac，不要求 maniskill
    res_i = IL.check_platform("robocasa", installed=core_ok)
    layers_i = {s["layer"] for s in res_i["layers"]}
    assert "isaac" in layers_i and "maniskill" not in layers_i
    with pytest.raises(ProductError) as ei2:
        IL.require_platform("unknown_platform")
    assert ei2.value.code == "UNKNOWN_PLATFORM"


def test_unknown_layer_rejected():
    with pytest.raises(ProductError) as ei:
        IL.layer_requirements("gpu_magic")
    assert ei.value.code == "UNKNOWN_LAYER"


def test_cli_import_defers_heavy_dependencies():
    code = (
        "import sys; sys.path.insert(0, '.');"
        "import orchestrator.product.cli;"
        "heavy={'numpy','yaml','fastembed','lancedb','lark_oapi','requests',"
        "'mujoco','torch'};"
        "loaded=sorted(m for m in sys.modules if m.split('.')[0] in heavy);"
        "print(','.join(loaded))")
    r = subprocess.run([sys.executable, "-c", code],
                       cwd=str(Path(__file__).resolve().parents[2]),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-400:]
    assert r.stdout.strip() == ""


def test_missing_numpy_and_yaml_messages_are_actionable(monkeypatch):
    import builtins
    from orchestrator.product import semantic_index as SI
    from orchestrator.product import migration as M

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name in ("numpy", "yaml"):
            raise ModuleNotFoundError(f"No module named {name!r}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ProductError) as ei:
        SI._numpy()
    assert ei.value.code == "DEPENDENCY_MISSING"
    assert "knowledge 层" in ei.value.detail and "numpy==1.26.4" in ei.value.detail
    with pytest.raises(ProductError) as ei2:
        M._yaml()
    assert ei2.value.code == "DEPENDENCY_MISSING"
    assert "knowledge 层" in ei2.value.detail and "PyYAML==6.0.3" in ei2.value.detail
