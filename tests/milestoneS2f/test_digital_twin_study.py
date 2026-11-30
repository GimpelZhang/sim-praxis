"""S2f 阶段 5：孪生实证三角色 + 协议 NC（重复/乱序版本被拒）。"""
from __future__ import annotations
from orchestrator.track import digital_twin_study as D

def test_twin_roles_and_nc():
    out = D.judge(D.run_once())
    assert out["scaling_performance"]["verdict"] == "SUPPORTED"
    assert out["state_consistency"]["n_diffs"] == 0
    nc = out["sync_protocol_nc"]
    assert nc["ok"] and nc["accepted"] == 3 and len(nc["rejected"]) == 2
