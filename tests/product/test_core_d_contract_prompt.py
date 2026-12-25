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


# ---------------------- 通用递归渲染回归（嵌套 fields= / item 全覆盖） ----------------------
from collections import abc as _abc

_DESIGN_ROOT_TABLES = (
    DF.EPISODE_PLAN_FIELDS, DF.EXTRA_FIELD_FIELDS, DF.BASELINE_FIELDS)
_FORMAT_ROOT_TABLES = (
    DF.EPISODE_FIELDS, DF.MEASUREMENT_FIELDS, DF.SUMMARY_FIELDS,
    DF.MEDIA_ITEM_FIELDS, DF.CANDIDATE_FIELDS, DF.KB_USAGE_FIELDS,
    DF.CLAIM_FIELDS, DF.COMPONENT_FIELDS, DF.COMPARISON_FIELDS,
    DF.EPISODE_PLAN_FIELDS, DF.EXTRA_FIELD_FIELDS)


def _walk_field_specs(fields):
    """递归遍历所有 canonical 字段表（fields=、item list、item dict）。"""
    for spec in fields:
        yield spec
        if isinstance(spec.get("fields"), list):
            yield from _walk_field_specs(spec["fields"])
        item = spec.get("item")
        if isinstance(item, list):
            yield from _walk_field_specs(item)
        elif isinstance(item, _abc.Mapping):
            yield from _walk_field_specs([item])


def _assert_render_contains_schema(text, root_tables):
    specs = []
    for table in root_tables:
        specs.extend(_walk_field_specs(table))
    assert specs
    for spec in specs:
        desc = DF._type_desc(spec)
        assert spec["name"] in text, ("缺字段名", spec["name"])
        assert desc in text, ("缺类型描述", spec["name"], desc)
        if spec.get("enum"):
            for val in spec["enum"]:
                assert val in text, ("缺枚举值", spec["name"], val)
        if not spec["required"]:
            assert "可选" in desc, ("缺可选标记", spec["name"])
        # 递归结构：父描述必须带出子字段名/枚举/可选标记
        children = []
        if isinstance(spec.get("fields"), list):
            children = list(spec["fields"])
        elif isinstance(spec.get("item"), list):
            children = list(spec["item"])
        elif isinstance(spec.get("item"), _abc.Mapping):
            children = [spec["item"]]
        for ch in children:
            assert ch["name"] in desc, (
                "父描述漏子字段", spec["name"], ch["name"], desc)
            for val in (ch.get("enum") or ()):
                assert val in desc, (
                    "父描述漏子枚举", spec["name"], ch["name"], val, desc)
            if not ch["required"]:
                assert "可选" in desc, (
                    "父描述漏子可选", spec["name"], ch["name"], desc)


def test_recursive_render_covers_all_nested_fields_for_design_and_format():
    design_text = DF.render_design_contract_text()
    _assert_render_contains_schema(design_text, _DESIGN_ROOT_TABLES)
    assert "`comparison`: object {data: string(same|different|unknown), " \
           "metric: string(same|different|unknown), " \
           "budget: string(same|different|unknown)} 可选" in design_text
    assert "`conditions`: array of {key: object [扁平标量对象], " \
           "n_main: integer >= 1} 可选" in design_text
    format_text = DF._format_tables_text()
    _assert_render_contains_schema(format_text, _FORMAT_ROOT_TABLES)
    assert "`claims`: array of {" in format_text
    assert "comparison: object {data: string(same|different|unknown)" in format_text
    # fields_text 也走同一递归（无特判）
    fields_txt = DF._fields_text(DF.CLAIM_FIELDS)
    assert "`comparison`: object {data: string(same|different|unknown)" in fields_txt
    # 非 comparison 的合成嵌套 schema 也走同一递归（无特判）
    synthetic = [DF._f("outer", "object", fields=[
        DF._f("inner", "object", required=False, fields=[
            DF._f("x", "string", enum=("a", "b"))]),
        DF._f("arr", "array", item=[DF._f("k", "integer", min=1)]),
    ])]
    syn_txt = DF._fields_text(synthetic)
    for needle in ("outer", "inner", "x", "string(a|b)", "可选",
                   "arr", "k", "integer >= 1"):
        assert needle in syn_txt, needle


def _dout_with_baseline(root: Path, baseline: dict | None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    dout = _design_dout(root)
    p = dout / "acceptance_design.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    if baseline is None:
        doc["public_contract"].pop("claim_baseline", None)
    else:
        doc["public_contract"]["claim_baseline"] = baseline
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return dout


def test_schema_constructed_claim_baseline_valid_and_invalid(tmp_path):
    # 由 COMPARISON_FIELDS 枚举构造的合法 claim_baseline 通过宿主 schema 检查
    valid_cmp = {
        spec["name"]: spec["enum"][i % len(spec["enum"])]
        for i, spec in enumerate(DF.COMPARISON_FIELDS)
    }
    assert set(valid_cmp) == {"data", "metric", "budget"}
    valid = {"comparison": valid_cmp,
             "components": [{"name": "pkg", "origin": "upstream"}]}
    assert DF.validate_claim_baseline_declaration(valid) == []
    dout = _dout_with_baseline(tmp_path / "valid", valid)
    plan, meta = LS.LiveProductionService._design_schema_checks(
        None, "pt-contract-test", dout)
    assert plan["public_contract"]["claim_baseline"] == valid
    assert len(meta["controls"]) == 3
    # 缺少任一 required 子字段 → DESIGN_CONTRACT_INVALID 且报对应路径
    for spec in DF.COMPARISON_FIELDS:
        if not spec["required"]:
            continue
        bad_cmp = dict(valid_cmp)
        bad_cmp.pop(spec["name"])
        bad = {"comparison": bad_cmp}
        issues = DF.validate_claim_baseline_declaration(bad)
        assert any(x["path"] ==
                   f"public_contract.claim_baseline.comparison.{spec['name']}" and
                   "缺少必需字段" in x["message"] for x in issues), issues
        dout_bad = _dout_with_baseline(
            tmp_path / f"missing-{spec['name']}", bad)
        try:
            LS.LiveProductionService._design_schema_checks(
                None, "pt-contract-test", dout_bad)
        except ProductError as exc:
            assert exc.code == "DESIGN_CONTRACT_INVALID"
            assert f"comparison.{spec['name']}" in str(exc)
        else:
            raise AssertionError("缺子字段必须被拒")
    # 错枚举 → 被拒（每个 comparison 枚举字段）
    for spec in DF.COMPARISON_FIELDS:
        bad_cmp = dict(valid_cmp)
        bad_cmp[spec["name"]] = "not_in_enum"
        bad = {"comparison": bad_cmp}
        issues = DF.validate_claim_baseline_declaration(bad)
        assert any(x["path"] ==
                   f"public_contract.claim_baseline.comparison.{spec['name']}" and
                   "枚举非法" in x["message"] for x in issues), issues
        dout_bad = _dout_with_baseline(
            tmp_path / f"enum-{spec['name']}", bad)
        try:
            LS.LiveProductionService._design_schema_checks(
                None, "pt-contract-test", dout_bad)
        except ProductError as exc:
            assert exc.code == "DESIGN_CONTRACT_INVALID"
            assert f"comparison.{spec['name']}" in str(exc)
            assert "枚举非法" in str(exc)
        else:
            raise AssertionError("错枚举必须被拒")
