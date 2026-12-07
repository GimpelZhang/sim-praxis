"""阶段请求投影审计（AC-08/AC-10）：隐藏面不得进 actor 可见 request。"""
from __future__ import annotations

import pytest

from scripts.track.s2b import stage_projection_audit as AUDIT
from scripts.track.s2b import briefs as B


def _task(**extra):
    base = {"task_id": "t", "objective": "o",
            "state_thresholds": {"min_trajectory_steps": 20},
            "hidden_band": {"xy_m": 0.02}, "hidden_seed": 1000,
            "hidden_band_scale": 0.5,
            "failure_class_map": {"x": "y"}}
    base.update(extra)
    return base


def test_visible_task_strips_hidden_fields():
    v = AUDIT.visible_task(_task())
    assert "hidden_band" not in v and "hidden_seed" not in v
    assert "hidden_band_scale" not in v
    assert "failure_class_map" not in v
    assert v["task_id"] == "t"


def test_audit_rejects_hidden_leak():
    brief = B.stage_brief(chain={"key": "c"}, stage="T1-RUN",
                          task=_task())
    res = AUDIT.audit_stage_request("T1-RUN", brief)
    assert res["ok"] is False
    assert any("HIDDEN_LEAK" in p for p in res["problems"])


def test_audit_passes_visible_task():
    brief = B.stage_brief(chain={"key": "c"}, stage="T1-RUN",
                          task=AUDIT.visible_task(_task()))
    assert AUDIT.audit_stage_request("T1-RUN", brief)["ok"] is True
    batch = B.stage_brief(chain={"key": "c"}, stage="T1-BATCH",
                          task=AUDIT.visible_task(_task()),
                          upstream={"T1-RUN": {}})
    assert AUDIT.audit_stage_request("T1-BATCH", batch)["ok"] is True


def test_audit_missing_stage_fields():
    res = AUDIT.audit_stage_request("T1-RUN", {"task": {}})
    assert res["ok"] is False
    assert any(p.startswith("MISSING:") for p in res["problems"])
