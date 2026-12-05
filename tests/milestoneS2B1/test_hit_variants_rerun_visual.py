"""验收四层②③④：视觉证据/隐藏变体统计/独立复跑（AC-02）。"""
from __future__ import annotations

import json
import math
import os

import pytest

from scripts.track.s2b import hit_variants as HV
from scripts.track.s2b import host_rerun as HR
from scripts.track.s2b import visual_evidence as VE


# ---------------------------------------------------------------------------
# 隐藏变体
# ---------------------------------------------------------------------------

def test_generate_variants_deterministic_and_banded():
    base = {"xy_m": 0.5, "yaw_rad": 0.0, "size_scale": 1.0, "friction": 1.0}
    a = HV.generate_variants(base, n=5, seed=7)
    b = HV.generate_variants(base, n=5, seed=7)
    assert a == b
    assert [v["variant_id"] for v in a] == [f"v{i:03d}" for i in range(5)]
    for v in a:
        assert abs(v["scene"]["xy_m"] - 0.5) <= HV.DEFAULT_BAND["xy_m"] + 1e-12
        assert abs(v["scene"]["yaw_rad"]) <= HV.DEFAULT_BAND["yaw_rad"] + 1e-12
        assert abs(v["scene"]["size_scale"] - 1.0) <= HV.DEFAULT_BAND["size_scale"] + 1e-12
        assert abs(v["scene"]["friction"] - 1.0) <= HV.DEFAULT_BAND["friction"] + 1e-12


def test_generate_variants_rejects_bad_inputs():
    with pytest.raises(HV.VariantError):
        HV.generate_variants({}, n=0)
    with pytest.raises(HV.VariantError):
        HV.generate_variants({"xy_m": 0.0}, band={"xy_m": -1}, n=1)


def test_seal_and_load_requires_0600(tmp_path):
    p = tmp_path / "hidden.json"
    doc = HV.generate_variants({"xy_m": 0.0}, n=3, seed=1)
    HV.seal_variants(doc, p)
    assert oct(p.stat().st_mode & 0o777) == "0o600"
    loaded = HV.load_sealed(p)
    assert loaded["n"] == 3
    os.chmod(p, 0o644)
    with pytest.raises(HV.VariantError) as exc:
        HV.load_sealed(p)
    assert exc.value.code == "SEALED_MODE"


def test_success_rate_wilson():
    out = HV.success_rate([True, True, False, False])
    assert out["rate"] == 0.5
    assert 0.0 < out["wilson_low"] < 0.5 < out["wilson_high"] < 1.0
    empty = HV.success_rate([])
    assert empty["rate"] is None and empty["wilson_low"] is None


def test_noise_floor_matches_s2h_formula():
    batches = [[1.0, 1.01, 0.99], [2.0, 2.02, 1.98]]
    out = HV.noise_floor(batches)
    assert out["n_batches"] == 2
    assert out["floor_rel"] == pytest.approx(
        math.sqrt(out["within_ms"] + out["between_ms"]))
    with pytest.raises(HV.VariantError):
        HV.noise_floor([[1.0]])


# ---------------------------------------------------------------------------
# 独立复跑
# ---------------------------------------------------------------------------

def test_compare_same_seed_detects_drift():
    ref = {"qpos": [0.0, 1.0], "meta": {"steps": 10}}
    same = HR.compare_same_seed(ref, {"qpos": [0.0, 1.0], "meta": {"steps": 10}})
    assert same["reproduced"] is True and same["max_abs_diff"] == 0.0
    drift = HR.compare_same_seed(ref, {"qpos": [0.0, 1.001],
                                       "meta": {"steps": 10}})
    assert drift["reproduced"] is False
    assert drift["max_abs_diff"] > 1e-6


def test_compare_detects_missing_and_length_changes():
    ref = {"a": [1, 2]}
    assert HR.compare_same_seed(ref, {"a": [1]})["reproduced"] is False
    assert HR.compare_same_seed(ref, {})["reproduced"] is False


def test_cross_seed_stats():
    out = HR.cross_seed_stats({"0": 1.0, "1": 3.0})
    assert out["n"] == 2 and out["mean"] == 2.0
    assert out["stdev"] == pytest.approx(math.sqrt(2.0))
    single = HR.cross_seed_stats({"0": 1.0})
    assert single["stdev"] is None


# ---------------------------------------------------------------------------
# 视觉证据
# ---------------------------------------------------------------------------

def test_evidence_archive_manifest_not_judged(tmp_path):
    arc = VE.EvidenceArchive(tmp_path, "sess-1")
    arc.add_frame(step=0, data=b"png0", meta={"camera": "front"})
    arc.add_frame(step=10, data=b"png10")
    arc.add_clip(name="rollout", data=b"mp4", suffix=".mp4")
    manifest = arc.finalize()
    assert manifest["judged"] is False
    assert len(manifest["entries"]) == 3
    assert manifest["total_bytes"] == len(b"png0") + len(b"png10") + len(b"mp4")
    path = tmp_path / "sess-1" / "manifest.json"
    assert json.loads(path.read_text())["session_id"] == "sess-1"
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_evidence_rejects_duplicate_and_bad_suffix(tmp_path):
    arc = VE.EvidenceArchive(tmp_path, "s")
    arc.add_frame(step=0, data=b"x")
    with pytest.raises(VE.EvidenceError):
        arc.add_frame(step=0, data=b"y")
    with pytest.raises(VE.EvidenceError):
        arc.add_frame(step=1, data=b"y", suffix=".exe")
