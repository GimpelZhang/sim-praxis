"""R2' 孪生变体 study 单元测试（_spawn 全 monkeypatch；零仿真）。"""
from __future__ import annotations

from orchestrator.track import r2p_twin_study as S


def _fake(count, steps, seeds=None):
    tput = 1000.0 * (count ** 0.5) * (1 + 0.002 * (steps % 3))
    return {"instances": count, "steps_each": steps, "wall_s": 1.0,
            "steps_per_s_total": tput,
            "per_instance": [{"steps": steps, "sec": 1.0, "qpos": [0.0],
                              "hash": f"h{i}"} for i in range(count)]}


def test_hetero_ratio_present(monkeypatch):
    monkeypatch.setattr(S, "_spawn", _fake)
    m = S.run_hetero(tier=4)
    assert m["throughput_ratio_het_over_hom"]["non_degenerate"] is True
    assert m["heterogeneous"]["completion_rate"]


def test_fault_and_contention(monkeypatch):
    monkeypatch.setattr(S, "_spawn", _fake)
    f = S.run_fault(tier=4)
    assert f["other_instances_state_matches_clean"] is True
    assert f["recovery_overhead_ratio"]["ratio"] > 0
    c = S.run_contention(tier=4, burners=1, dur=0.2)
    assert c["degradation_ratio_loaded_over_clean"]["ratio"] > 0


def test_coldstart_and_holdout(monkeypatch):
    monkeypatch.setattr(S, "_spawn", _fake)
    c = S.run_coldstart(tier=4, sequences=2, batches=3)
    assert c["ratio_median"] > 0 and "ratio_ci" in c
    assert c["verdict"] in ("SUPPORTED", "REFUTED", "INCONCLUSIVE")
    h = S.run_holdout(fit_tiers=(2, 4), holdout=8)
    assert h["predicted"] > 0 and h["actual"] > 0
    assert "within_band" in h
