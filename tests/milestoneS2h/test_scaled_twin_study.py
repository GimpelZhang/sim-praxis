"""S2h T2-4 降档 study 单元测试（零 LLM、零仿真：_spawn 全 monkeypatch）。"""
from __future__ import annotations

import json

from orchestrator.track import scaled_twin_study as S


def _fake_spawn_factory(scale: float = 1000.0, sat: int = 16):
    """吞吐 = scale * sqrt(min(N, sat))（16 核饱和后的形状），哈希确定。"""
    calls = {"n": 0}

    def _spawn(count: int, steps: int = S.STEPS) -> dict:
        calls["n"] += 1
        tput = scale * (min(count, sat) ** 0.5) * (1 + 0.002 * (calls["n"] % 3))
        return {"instances": count, "steps_each": steps, "wall_s": 1.0,
                "steps_per_s_total": tput,
                "per_instance": [{"steps": steps, "sec": 1.0,
                                  "qpos": [0.0], "hash": f"h{i}"}
                                 for i in range(count)]}
    return _spawn


def test_measure_tier_reports_ci_and_consistency(monkeypatch):
    monkeypatch.setattr(S, "_spawn", _fake_spawn_factory())
    row = S.measure_tier(4, reps=5, steps=10, single_throughput=1000.0)
    assert row["instances"] == 4 and row["reps"] == 5
    assert row["ci"]["lower"] > 0 and row["ci"]["upper"] >= row["ci"]["lower"]
    assert row["consistency"]["n_diffs"] == 0


def test_full_study_top_tier_and_extrapolation(monkeypatch):
    monkeypatch.setattr(S, "_spawn", _fake_spawn_factory())
    out = S.full_study(reps=5, steps=10)
    assert out["top_tier"] is not None and len(out["measured_tiers"]) >= 4
    ex = out["extrapolation"]
    assert ex["ok"] and ex["extrapolated"] is True and ex["n_executed"] == 0
    assert ex["band"][0] < ex["steps_per_s_total"] < ex["band"][1]
    assert out["oversubscribed_tier"] is not None
    assert out["verdict"] == "SUPPORTED"


def test_eff_floor_stops_tier(monkeypatch):
    # 吞吐恒定（加实例不加吞吐）→ 首档 2 即满足边际但 eff 随档下降；top 应停在低档
    monkeypatch.setattr(S, "_spawn",
                        lambda count, steps=S.STEPS: {
                            "instances": count, "steps_each": steps, "wall_s": 1.0,
                            "steps_per_s_total": 1000.0,
                            "per_instance": [{"steps": steps, "sec": 1.0,
                                              "qpos": [0.0], "hash": f"h{i}"}
                                             for i in range(count)]})
    out = S.full_study(reps=5, steps=10)
    assert out["verdict"] == "REFUTED" or out["top_tier"] == 2
