"""D 批契约提示与校验一致性的离线回归（无网络/无容器/无 skip）。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from orchestrator.product import delivery_format as DF
from orchestrator.product import live_service as LS
from orchestrator.product.errors import ProductError

VALID_PLAN = {
    "no_episodes": False,
    "conditions": [
        {"key": {"layout": "home", "obstacle": False}, "n_main": 1},
    ],
    "required_measurements": [
        {"name": "coverage_fraction", "unit": "1"},
    ],
}
VALID_EXTRA = [
    {"path": "metrics.coverage", "type": "number", "unit": "1",
     "required": True, "example": 0.9},
    {"path": "run_meta.plan_file", "type": "string", "unit": None,
     "required": True, "example": "plan.json"},
    {"path": "events", "type": "array", "unit": "none",
     "required": False, "example": []},
]


def _design_dout(tmp_path: Path, plan: dict | None = None) -> Path:
    dout = tmp_path / "design_out"
    dout.mkdir()
    plan_obj = {
        "schema": "simpraxis.product.l3_acceptance_design.v1",
        "task_id": "pt-contract-test",
        "summary": "离线替身设计",
        "public_contract": {
            "requirements": ["r1"],
            "episode_plan": VALID_PLAN if plan is None else plan,
            "extra_fields": VALID_EXTRA,
        },
        "criteria": [{
            "id": "c1", "requirement": "r1", "observable": "o",
            "unit": "u", "source": "user_requirement",
            "boundary": "b", "method": "m"}],
        "hidden_inputs": {"hidden_initial_state": {"state": {"x": 1}}},
        "verifier_entry": "verify.py",
        "controls_manifest": "controls/controls.json",
    }
    (dout / "acceptance_design.json").write_text(
        json.dumps(plan_obj, ensure_ascii=False), encoding="utf-8")
    (dout / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    controls = dout / "controls"
    controls.mkdir()
    (controls / "controls.json").write_text(json.dumps([
        {"kind": "positive", "workspace": "controls/positive",
         "expected_accepted": True},
        {"kind": "fake_success", "workspace": "controls/fake_success",
         "expected_accepted": False},
        {"kind": "boundary_error", "workspace": "controls/boundary_error",
         "expected_accepted": False},
    ]), encoding="utf-8")
    return dout


def test_design_prompt_derived_from_canonical_field_tables():
    text = DF.render_design_contract_text()
    assert text in LS.DESIGN_PROMPT
    assert "conditions[{key,n_main}]" not in LS.DESIGN_PROMPT
    assert "key: object [扁平标量对象]" in text
    assert "n_main: integer >= 1" in text
    assert "no_episodes" in text and "必填" in text
    enum_line = "允许的 `extra_fields[].type` 枚举：" + "|".join(
        DF.EXTRA_FIELD_TYPES)
    assert enum_line in text
    for spec in (DF.EPISODE_PLAN_FIELDS + DF.EXTRA_FIELD_FIELDS +
                 DF.BASELINE_FIELDS):
        assert f"`{spec['name']}`" in text


def test_design_contract_valid_object_form_passes(tmp_path):
    assert DF.validate_episode_plan_declaration(VALID_PLAN) == []
    assert DF.validate_extra_fields_declaration(VALID_EXTRA) == []
    dout = _design_dout(tmp_path)
    plan, meta = LS.LiveProductionService._design_schema_checks(
        None, "pt-contract-test", dout)
    assert plan["public_contract"]["episode_plan"] == VALID_PLAN
    assert plan["public_contract"]["extra_fields"] == VALID_EXTRA
    assert len(meta["controls"]) == 3


def test_design_contract_rejects_wrong_key_type_and_non_enum_type(tmp_path):
    bad_key = copy.deepcopy(VALID_PLAN)
    bad_key["conditions"][0]["key"] = "public_main"
    issues = DF.validate_episode_plan_declaration(bad_key)
    assert any(x["path"] ==
               "public_contract.episode_plan.conditions[0].key" and
               "扁平标量对象" in x["message"] for x in issues), issues

    missing_flag = copy.deepcopy(VALID_PLAN)
    del missing_flag["no_episodes"]
    issues = DF.validate_episode_plan_declaration(missing_flag)
    assert any(x["path"] == "public_contract.episode_plan.no_episodes" and
               "缺少必需字段" in x["message"] for x in issues), issues

    for bad_type in ("array<number>", "file_path_rel_workspace",
                     "array<file_path_rel_workspace>"):
        bad_extra = copy.deepcopy(VALID_EXTRA)
        bad_extra[0]["type"] = bad_type
        issues = DF.validate_extra_fields_declaration(bad_extra)
        assert any(x["path"] == "public_contract.extra_fields[0].type" and
                   "枚举非法" in x["message"] for x in issues), (
                       bad_type, issues)

    dout = _design_dout(tmp_path, plan=bad_key)
    try:
        LS.LiveProductionService._design_schema_checks(
            None, "pt-contract-test", dout)
    except ProductError as exc:
        assert exc.code == "DESIGN_CONTRACT_INVALID"
        assert "conditions[0].key" in str(exc)
    else:
        raise AssertionError("错条件键必须被拒")
