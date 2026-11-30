"""S2f 阶段 3 仪器：软体实证形态与诚实的不可区分判定。"""
from __future__ import annotations

from orchestrator.track import soft_body_study as S


def test_soft_body_study_shape():
    out = S.full_study()
    assert out["deformation_validity"]["verdict"] == "SUPPORTED"   # 有限、有位移
    assert out["pipeline_coupling"]["verdict"] == "SUPPORTED"      # 与刚体接触
    assert out["realtime_performance"]["verdict"] == "SUPPORTED"
    assert out["independent_rerun"]["n_diffs"] == 0
    # flexcomp 3.15 下载荷两水平当前**不可区分**——如实返回 False（首失败点）
    assert out["load_levels_distinguishable"]["ok"] is False
