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
    assert "`comparison`: object {data: string(same|different|unknown) 必填，不可为 null, " \
           "metric: string(same|different|unknown) 必填，不可为 null, " \
           "budget: string(same|different|unknown) 必填，不可为 null} 可选（null 等同缺省）" in design_text
    assert "`conditions`: array of {key: object [扁平标量对象] 必填，不可为 null, " \
           "n_main: integer >= 1 必填，不可为 null} 可选（null 等同缺省）" in design_text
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


# ---------------------- nullable 语义与 canonical 表/渲染一致性 ----------------------
_ALL_CANONICAL_TABLES = (
    DF.COMPARISON_FIELDS, DF.COMPONENT_FIELDS, DF.MEASUREMENT_FIELDS,
    DF.EPISODE_FIELDS, DF.MEDIA_ITEM_FIELDS, DF.CANDIDATE_FIELDS,
    DF.KB_USAGE_FIELDS, DF.CLAIM_FIELDS, DF.SUMMARY_FIELDS,
    DF.EXTRA_FIELD_FIELDS, DF.PLAN_CELL_FIELDS, DF.PLAN_REQ_FIELDS,
    DF.EPISODE_PLAN_FIELDS, DF.BASELINE_FIELDS)


def _expected_marker(spec):
    if spec["required"]:
        return " 必填，可 null" if spec.get("nullable") else " 必填，不可为 null"
    return " 可选，可 null" if spec.get("nullable") else " 可选（null 等同缺省）"


def test_full_field_table_nullability_and_enum_match_validator():
    specs = []
    for table in _ALL_CANONICAL_TABLES:
        specs.extend(_walk_field_specs(table))
    assert specs
    seen_nullable = False
    for spec in specs:
        name = spec["name"]
        desc = DF._type_desc(spec)
        marker = _expected_marker(spec)
        assert desc.endswith(marker), (name, desc, marker)
        if spec.get("nullable"):
            seen_nullable = True
        # 1) missing：required 报缺少必需字段；optional 不报
        issues = []
        DF._validate_fields({}, [spec], "x", issues)
        if spec["required"]:
            assert any(x["path"] == f"x.{name}" and
                       x["message"] == "缺少必需字段" for x in issues), (
                           name, issues)
        else:
            assert issues == [], (name, issues)
        # 2) 显式 None：optional 跳过；required 非 nullable 报不能为 null；
        #    required nullable 接受
        issues = []
        DF._validate_fields({name: None}, [spec], "x", issues)
        if not spec["required"] or spec.get("nullable"):
            assert issues == [], (name, spec["required"],
                                  spec.get("nullable"), issues)
        else:
            assert any(x["path"] == f"x.{name}" and
                       x["message"] == "不能为 null" for x in issues), (
                           name, issues)
        # 3) enum：合法值通过，错值报枚举非法；desc 带全枚举
        if spec.get("enum"):
            vals = list(spec["enum"])
            enum_txt = "string(" + "|".join(vals) + ")"
            assert enum_txt in desc, (name, desc, enum_txt)
            issues = []
            DF._validate_fields({name: vals[0]}, [spec], "x", issues)
            assert issues == [], (name, vals[0], issues)
            issues = []
            DF._validate_fields({name: "__BAD_ENUM__"}, [spec], "x", issues)
            assert any(x["path"] == f"x.{name}" and
                       x["message"].startswith("枚举非法：") for x in issues), (
                           name, issues)
    # canonical 表中确有一个显式 nullable 字段（EXTRA_FIELD_FIELDS.unit）
    assert seen_nullable
    unit = next(f for f in DF.EXTRA_FIELD_FIELDS if f["name"] == "unit")
    assert DF._type_desc(unit) == "string 可选，可 null"
    assert "单位或 null" not in DF._fields_text(DF.EXTRA_FIELD_FIELDS)


def test_extra_fields_example_null_rejected_and_non_null_passes(tmp_path):
    # 非 null 的合法构造通过
    dout_ok = tmp_path / "ok"
    dout_ok.mkdir()
    d = _design_dout(dout_ok)
    plan, _ = LS.LiveProductionService._design_schema_checks(
        None, "pt-contract-test", d)
    assert plan["public_contract"]["extra_fields"] == VALID_EXTRA
    # example:null 构造必须 DESIGN_CONTRACT_INVALID（同一路径+消息）
    for idx in range(len(VALID_EXTRA)):
        (tmp_path / f"bad{idx}").mkdir(exist_ok=True)
        dout_bad = _design_dout(tmp_path / f"bad{idx}")
        p = dout_bad / "acceptance_design.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc["public_contract"]["extra_fields"][idx]["example"] = None
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        issues = DF.validate_design_public_contract(
            doc["public_contract"])
        assert any(x["path"] ==
                   f"public_contract.extra_fields[{idx}].example" and
                   x["message"] == "不能为 null" for x in issues), issues
        try:
            LS.LiveProductionService._design_schema_checks(
                None, "pt-contract-test", dout_bad)
        except ProductError as exc:
            assert exc.code == "DESIGN_CONTRACT_INVALID"
            assert f"extra_fields[{idx}].example" in str(exc)
            assert "不能为 null" in str(exc)
        else:
            raise AssertionError("example:null 必须被拒")
    # EXTRA_FIELD_FIELDS.example 语义：required=True, nullable=False
    ex = next(f for f in DF.EXTRA_FIELD_FIELDS if f["name"] == "example")
    assert ex["required"] is True and not ex.get("nullable")
    assert DF._type_desc(ex).endswith(" 必填，不可为 null")


# ---------------------- canonical schema + 设计会话内自检脚本 ----------------------
def _assert_schema_matches_spec(spec, node):
    assert node["name"] == spec["name"]
    assert node["type"] == spec["type"]
    assert node["required"] == bool(spec["required"])
    assert node["nullable"] == bool(spec.get("nullable", False))
    if spec.get("enum") is not None:
        assert node.get("enum") == list(spec["enum"])
    if isinstance(spec.get("fields"), list):
        assert len(node["fields"]) == len(spec["fields"])
        for ch, cnode in zip(spec["fields"], node["fields"]):
            _assert_schema_matches_spec(ch, cnode)
    else:
        assert not node.get("fields")
    item = spec.get("item")
    if isinstance(item, list):
        assert isinstance(node.get("item"), list) and \
            len(node["item"]) == len(item)
        for ch, cnode in zip(item, node["item"]):
            _assert_schema_matches_spec(ch, cnode)
    elif isinstance(item, _abc.Mapping):
        _assert_schema_matches_spec(item, node["item"])
    else:
        assert not node.get("item")
    if spec.get("min") is not None:
        assert node.get("min") == spec["min"]
    if spec.get("pattern") is not None:
        assert node.get("pattern") == spec["pattern"].pattern


def test_design_contract_schema_generated_from_canonical_tables():
    schema = DF.design_contract_schema()
    assert schema["schema"] == DF.DESIGN_CONTRACT_SCHEMA
    assert schema["delivery_format_version"] == DF.DELIVERY_FORMAT_VERSION
    pub = schema["public_contract"]
    _assert_schema_matches_spec(
        DF._f("episode_plan", "object", fields=DF.EPISODE_PLAN_FIELDS),
        pub["episode_plan"])
    _assert_schema_matches_spec(
        DF._f("extra_fields", "array", required=False,
              item=DF.EXTRA_FIELD_FIELDS), pub["extra_fields"])
    _assert_schema_matches_spec(
        DF._f("claim_baseline", "object", required=False,
              fields=DF.BASELINE_FIELDS), pub["claim_baseline"])
    # 递归到 comparison 子字段 / extra_fields example nullable 语义
    comp = next(f for f in pub["claim_baseline"]["fields"]
                if f["name"] == "comparison")
    assert {f["name"]: f["nullable"] for f in comp["fields"]} == {
        "data": False, "metric": False, "budget": False}
    ex = next(f for f in pub["extra_fields"]["item"]
              if f["name"] == "example")
    assert ex["required"] is True and ex["nullable"] is False
    unt = next(f for f in pub["extra_fields"]["item"]
               if f["name"] == "unit")
    assert unt["required"] is False and unt["nullable"] is True
    assert json.loads(json.dumps(schema)) == schema  # 可 JSON 序列化


def _run_selfcheck(tmp_path: Path, doc: dict, label: str):
    import subprocess
    import sys
    inputs = LS.design_contract_input_files()
    assert json.loads(inputs["DESIGN_CONTRACT_SCHEMA.json"]) == \
        DF.design_contract_schema()
    script = tmp_path / f"{label}_selfcheck.py"
    script.write_text(inputs["design_selfcheck.py"], encoding="utf-8")
    docp = tmp_path / f"{label}_acceptance_design.json"
    docp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run(
        [sys.executable, "-I", str(script), "--design-selfcheck", str(docp)],
        capture_output=True, text=True, timeout=30)
    return r.returncode, r.stdout, r.stderr


def test_design_selfcheck_equivalence_with_host_validator(tmp_path):
    (tmp_path / "base").mkdir()
    dout = _design_dout(tmp_path / "base")
    base_doc = json.loads(
        (dout / "acceptance_design.json").read_text(encoding="utf-8"))
    # 合法样例通过
    rc, out, err = _run_selfcheck(tmp_path, base_doc, "ok")
    assert rc == 0 and "DESIGN CONTRACT OK" in out, (rc, out, err)
    # 错例：与宿主 validator 输出同一路径+消息
    cases = {}
    c1 = json.loads(json.dumps(base_doc))
    c1["public_contract"]["extra_fields"][0]["example"] = None
    cases["example_null"] = c1
    c2 = json.loads(json.dumps(base_doc))
    c2["public_contract"]["claim_baseline"] = {
        "comparison": {"data": "same"}}
    cases["missing_comparison_subfield"] = c2
    c3 = json.loads(json.dumps(base_doc))
    c3["public_contract"]["claim_baseline"] = {
        "comparison": {"data": "not_in_enum", "metric": "same",
                       "budget": "same"}}
    cases["wrong_enum"] = c3
    c4 = json.loads(json.dumps(base_doc))
    c4["public_contract"]["extra_fields"][0].pop("type")
    cases["missing_declared_field"] = c4
    for label, doc in cases.items():
        host_issues = DF.validate_design_document(doc)
        assert host_issues, label
        rc, out, err = _run_selfcheck(tmp_path, doc, label)
        assert rc == 1, (label, rc, out, err)
        expected_lines = [DF.format_issue_line(x) for x in host_issues]
        for ln in expected_lines:
            assert ln in out, (label, ln, out)
        assert "DESIGN CONTRACT CHECK FAILED" in out
        err_lines = [x for x in out.splitlines()
                     if x.startswith("DESIGN CONTRACT ERROR: ")]
        assert len(err_lines) == len(host_issues), (label, out, host_issues)


def test_design_prompt_nullable_rules_and_selfcheck_required():
    p = LS.DESIGN_PROMPT
    for needle in (
            "required 字段必须出现",
            "非 nullable 的 required 字段不得为 null",
            "optional 可省略（null 视为缺省",
            "显式 nullable 的 required 字段允许 null",
            "extra_fields[].example",
            "必填且不可为 null",
            "必须给非 null 示例值",
            "DESIGN_CONTRACT_SCHEMA.json",
            "design_selfcheck.py",
            "结束会话前必须运行并让其通过",
            "DESIGN CONTRACT OK",
            "design_out/design_selfcheck.txt",
            "宿主仍用同一权威 validator 复核",
            "不得只信自检"):
        assert needle in p, needle


# ---------------------- canonical format field 单一来源与静态自检 ----------------------
def _canonical_mapping():
    return {
        "records/episodes.jsonl.episode_id": "episodes.episode_id",
        "records/episodes.jsonl.measurements.name": "episodes.measurements[].name",
        "records/episodes.jsonl.media": "episodes.media",
        "records/episodes.jsonl.rerun_of": "episodes.rerun_of",
    }


def test_allowed_format_base_fields_single_source_and_schema():
    from orchestrator.product import delivery_host as DH
    base = DF.allowed_format_base_fields()
    assert base == DH._BASE_FIELDS
    for p in _canonical_mapping().values():
        assert p in base
    assert "records/episodes.jsonl.episode_id" not in base
    assert "records/episodes.jsonl" not in base
    schema = DF.design_contract_schema()
    assert schema["allowed_format_base_fields"] == sorted(base)
    aff = schema["allowed_format_fields"]
    assert aff["canonical_examples"] == _canonical_mapping()
    assert "文件路径不接受" in aff["rule"]
    assert "canonical" in aff["rule"]


def test_design_prompt_format_field_canonical_mapping_and_path_rejection():
    p = LS.DESIGN_PROMPT
    for needle in (
            "文件路径不接受", "allowed_format_base_fields",
            "`records/episodes.jsonl.episode_id` → `episodes.episode_id`",
            "`records/episodes.jsonl.measurements.name` → `episodes.measurements[].name`",
            "`records/episodes.jsonl.media` → `episodes.media`",
            "`records/episodes.jsonl.rerun_of` → `episodes.rerun_of`",
            "AST 静态检查", "动态变量无法静态解析"):
        assert needle in p, needle


def _selfcheck_with_verify(tmp_path: Path, verify_src: str, label: str,
                           doc: dict | None = None):
    import subprocess
    import sys
    case = tmp_path / label
    case.mkdir(parents=True, exist_ok=True)
    base_root = case / "base"
    base_root.mkdir(exist_ok=True)
    dout = _design_dout(base_root)
    if doc is not None:
        (dout / "acceptance_design.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    (dout / "verify.py").write_text(verify_src, encoding="utf-8")
    script = case / "design_selfcheck.py"
    script.write_text(LS.design_contract_input_files()["design_selfcheck.py"],
                      encoding="utf-8")
    r = subprocess.run(
        [sys.executable, "-I", str(script), "--design-selfcheck",
         str(dout / "acceptance_design.json")],
        capture_output=True, text=True, timeout=30)
    return r.returncode, r.stdout, r.stderr


def _pt8e_verify_source(fields):
    lines = [
        "def validate_records(records):",
        "    errs = {}",
        "    def add(field, msg):",
        "        errs.setdefault(field, []).append(msg)",
    ]
    for f in fields:
        lines.append(f"    add({f!r}, 'bad')")
    lines += [
        "    return errs",
        "def main():",
        "    checks = []",
        "    def add(cid, ok, msg, category='observation', field=None):",
        "        checks.append({'category': category, 'field': field})",
        "    add('f_kw', True, 'ok', 'format', field=%r)" % fields[1],
        "    checks.append({'category': 'format', 'field': %r})" % fields[2],
        "    return checks",
    ]
    return "\n".join(lines) + "\n"


def test_selfcheck_static_rejects_pt8e_five_records_fields(tmp_path):
    bad_fields = [
        "records/episodes.jsonl",
        "records/episodes.jsonl.episode_id",
        "records/episodes.jsonl.measurements.name",
        "records/episodes.jsonl.media",
        "records/episodes.jsonl.rerun_of",
    ]
    rc, out, err = _selfcheck_with_verify(
        tmp_path, _pt8e_verify_source(bad_fields), "bad_pt8e")
    assert rc == 1, (rc, out, err)
    for f in bad_fields:
        assert f in out, (f, out)
    assert "DESIGN CONTRACT ERROR" in out
    assert "文件路径形式" in out or "文件路径" in out
    # 改 canonical 路径后通过
    good_fields = [
        "episodes.episode_id",
        "episodes.episode_id",
        "episodes.measurements[].name",
        "episodes.media",
        "episodes.rerun_of",
    ]
    rc2, out2, err2 = _selfcheck_with_verify(
        tmp_path, _pt8e_verify_source(good_fields), "good_pt8e")
    assert rc2 == 0, (rc2, out2, err2)
    assert "DESIGN CONTRACT OK" in out2
    # 动态 field 变量 → 警告/要求显式字面量（不静默）
    dyn_src = (
        "def main():\n"
        "    f = compute_field()\n"
        "    return {'category': 'format', 'field': f}\n")
    rc3, out3, err3 = _selfcheck_with_verify(tmp_path, dyn_src, "dyn")
    assert rc3 == 0, (rc3, out3, err3)
    assert "DESIGN CONTRACT WARNING" in out3
    assert "动态 field" in out3 and "显式" in out3


def test_selfcheck_and_host_classify_field_rules_do_not_drift(tmp_path):
    from orchestrator.product import delivery_host as DH
    body = {"public_contract": {
        "episode_plan": {"no_episodes": False,
                         "conditions": [{"key": {"k": "v"}, "n_main": 1}],
                         "required_measurements": [{"name": "mass", "unit": "kg"}]},
        "extra_fields": [{"path": "sim_meta.case_id", "type": "string",
                          "unit": None, "required": True, "example": "c"}]}}
    allowed = DF.allowed_verifier_fields(body)
    assert allowed == DH.allowed_verifier_fields(body)
    assert "episodes.measurements[].mass" in allowed
    assert "sim_meta.case_id" in allowed
    # 所有 allowed 字段被自检静态检查接受，且宿主 classify 判 format
    src = "CHECKS = [\n" + "".join(
        "  {'category': 'format', 'field': %r},\n" % f
        for f in sorted(allowed)) + "]\n"
    vp = tmp_path / "verify_allowed.py"
    vp.write_text(src, encoding="utf-8")
    sc = DF.static_check_verify_fields(vp, body)
    assert sc["issues"] == [], sc["issues"][:5]
    checks = [{"id": f"c{i}", "ok": True, "category": "format",
               "field": f} for i, f in enumerate(sorted(allowed))]
    cls = DH.classify_verifier_checks(checks, body)
    assert all(x["class"] == "format" for x in cls), (
        [x for x in cls if x["class"] != "format"][:5])
    # 未声明/路径形式：宿主判 instrument，自检静态检查报 error
    bad = [
        {"id": "b_path", "ok": False, "category": "format",
         "field": "records/episodes.jsonl.episode_id"},
        {"id": "b_json", "ok": False, "category": "format",
         "field": "result_summary.json"},
        {"id": "b_undeclared", "ok": False, "category": "format",
         "field": "episodes.nonexistent"},
    ]
    bad_cls = {x["check_id"]: x for x in DH.classify_verifier_checks(bad, body)}
    for cid in ("b_path", "b_json", "b_undeclared"):
        assert bad_cls[cid]["class"] == "instrument"
        assert bad_cls[cid]["reason"] == "format_field_not_declared"
    bad_src = "CHECKS = [\n" + "".join(
        "  {'category': 'format', 'field': %r},\n" % c["field"] for c in bad
    ) + "]\n"
    vp2 = tmp_path / "verify_bad.py"
    vp2.write_text(bad_src, encoding="utf-8")
    sc2 = DF.static_check_verify_fields(vp2, body)
    assert len(sc2["issues"]) >= 3
    # 缺 field / 缺 category 由宿主 classify 拒绝（静态检查只读 field 字面量）
    struct = DH.classify_verifier_checks([
        {"id": "no_field", "ok": False, "category": "format"},
        {"id": "no_cat", "ok": False},
        {"id": "obs", "ok": False, "category": "observation"},
    ], body)
    by = {x["check_id"]: x for x in struct}
    assert by["no_field"]["class"] == "instrument"
    assert by["no_field"]["reason"] == "format_check_missing_field"
    assert by["no_cat"]["class"] == "instrument"
    assert by["no_cat"]["reason"] == "missing_or_invalid_category"
    assert by["obs"]["class"] == "observation"


# ---------------------- host_run 两表去重与 hidden_inputs 自检一致性 ----------------------
def _hidden_pt_bebf(conflict=False, dup=False, missing_case=False,
                    bad_placeholder=False, missing_case_id=False,
                    abs_path=False):
    hc = [{"case_id": "h_a", "run_dir_rel": "runs/h_a", "tag": "hc"},
          {"case_id": "h_b", "run_dir_rel": "runs/h_b"}]
    runs = [{"case_id": "h_b", "run_dir_rel": "runs/h_b", "note": "run"},
            {"case_id": "h_a", "run_dir_rel": "runs/h_a",
             "state_file_rel": "s.json"}]
    if conflict:
        runs[1]["run_dir_rel"] = "runs/other_a"
    if dup:
        runs.append({"case_id": "h_b", "run_dir_rel": "runs/h_b"})
    if missing_case:
        hc.append({"case_id": "h_missing", "run_dir_rel": "runs/h_missing"})
    if missing_case_id:
        hc.append({"run_dir_rel": "runs/nocase"})
    if abs_path:
        hc[0]["run_dir_rel"] = "/abs/runs/h_a"
    doc = {
        "hidden_initial_state": {"cases": {
            "h_a": {"case_id": "h_a", "seed": 11},
            "h_b": {"case_id": "h_b", "seed": 22}}},
        "hidden_case": {"case_id": "h_a", "run_dir_rel": "runs/h_a"},
        "hidden_cases": hc,
        "host_run_protocol": {
            "command": ("python /workspace/t.py --case <hidden_case.case_id> "
                        "--out /workspace/runs/<hidden_case.case_id>"),
            "expected_hidden_run_dir_rel": "runs/<hidden_case.case_id>",
            "runs": runs},
    }
    if bad_placeholder:
        doc["host_run_protocol"]["command"] = "echo <unknown_placeholder>"
    return doc


def test_host_run_cases_dedupes_two_tables_order_and_meta():
    from orchestrator.product import live_session as LX
    cases, err = LX._host_run_cases(_hidden_pt_bebf())
    assert err == "" and len(cases) == 2
    assert [c["case_id"] for c in cases] == ["h_b", "h_a"]  # runs 顺序优先
    by = {c["case_id"]: c for c in cases}
    assert by["h_a"]["meta"]["tag"] == "hc"
    assert by["h_a"]["meta"]["state_file_rel"] == "s.json"
    assert by["h_b"]["meta"]["note"] == "run"
    # 跨表冲突、单表重复、missing state、missing case_id 明确拒绝
    assert LX._host_run_cases(_hidden_pt_bebf(conflict=True))[1] == \
        "host_run_case_conflict"
    assert LX._host_run_cases(_hidden_pt_bebf(dup=True))[1] == \
        "host_run_duplicate_case"
    assert LX._host_run_cases(_hidden_pt_bebf(missing_case=True))[1] == \
        "host_run_hidden_state_missing"
    assert LX._host_run_cases(_hidden_pt_bebf(missing_case_id=True))[1] == \
        "host_run_case_invalid"


def test_design_selfcheck_and_host_validate_hidden_inputs_equally(tmp_path):
    (tmp_path / "v").mkdir()
    dout = _design_dout(tmp_path / "v")
    doc = json.loads((dout / "acceptance_design.json").read_text(
        encoding="utf-8"))
    doc["hidden_inputs"] = _hidden_pt_bebf()
    # 合法 pt-bebf 形（hidden_cases 与 runs 一致同 case_id）通过自检
    rc, out, err = _run_selfcheck(tmp_path, doc, "hidden_ok")
    assert rc == 0 and "DESIGN CONTRACT OK" in out, (rc, out, err)
    # 合法同形通过宿主 schema 检查（同一 rules）
    hdout = tmp_path / "h_ok" / "design_out"
    hdout.mkdir(parents=True)
    (hdout / "acceptance_design.json").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    (hdout / "verify.py").write_text("print('{}')\n", encoding="utf-8")
    (hdout / "controls").mkdir()
    (hdout / "controls" / "controls.json").write_text(json.dumps([
        {"kind": "positive", "workspace": "controls/positive",
         "expected_accepted": True},
        {"kind": "fake_success", "workspace": "controls/fake_success",
         "expected_accepted": False},
        {"kind": "boundary_error", "workspace": "controls/boundary_error",
         "expected_accepted": False}]), encoding="utf-8")
    LS.LiveProductionService._design_schema_checks(None, "pt-contract-test",
                                                   hdout)
    # 冲突/重复/缺 cases/非法占位符/绝对路径：自检与宿主同路径+消息
    for label, kw in (
            ("conflict", {"conflict": True}),
            ("dup", {"dup": True}),
            ("missing_case", {"missing_case": True}),
            ("bad_ph", {"bad_placeholder": True}),
            ("abs_path", {"abs_path": True}),
            ("no_case_id", {"missing_case_id": True})):
        bad_doc = json.loads(json.dumps(doc))
        bad_doc["hidden_inputs"] = _hidden_pt_bebf(**kw)
        host_issues = DF.validate_design_document(bad_doc)
        assert host_issues, label
        rc, out, err = _run_selfcheck(tmp_path, bad_doc, "bad_" + label)
        assert rc == 1, (label, rc, out, err)
        for x in host_issues:
            assert DF.format_issue_line(x) in out, (
                label, DF.format_issue_line(x), out)
        # 宿主 schema 检查同样拒绝报 DESIGN_HIDDEN_INPUTS_INVALID
        bdout = tmp_path / ("h_" + label) / "design_out"
        bdout.mkdir(parents=True)
        (bdout / "acceptance_design.json").write_text(
            json.dumps(bad_doc, ensure_ascii=False), encoding="utf-8")
        (bdout / "verify.py").write_text("print('{}')\n", encoding="utf-8")
        (bdout / "controls").mkdir()
        (bdout / "controls" / "controls.json").write_text(
            (hdout / "controls" / "controls.json").read_text(
                encoding="utf-8"), encoding="utf-8")
        try:
            LS.LiveProductionService._design_schema_checks(
                None, "pt-contract-test", bdout)
        except ProductError as exc:
            assert exc.code == "DESIGN_HIDDEN_INPUTS_INVALID"
            assert any(DF.format_issue_line(x) in str(exc)
                       for x in host_issues[:4])
        else:
            raise AssertionError("不应通过：" + label)


def test_design_prompt_hidden_cases_runs_dedupe_rules():
    p = LS.DESIGN_PROMPT
    for needle in (
            "多例元数据合法组合与去重规则", "可二选一",
            "相同 case_id 的条目必须元数据完全一致",
            "宿主会按 runs 顺序优先、hidden_cases 补足去重合并",
            "同一列表内重复 case_id", "跨表同一 case_id 元数据冲突",
            "host_run_duplicate_case", "host_run_case_conflict",
            "hidden_cases=[", "runs"):
        assert needle in p, needle


def _pointer_case(tmp_path, label, hidden_file_obj, doc_override=None,
                  *, write_file=True):
    import subprocess
    import sys
    case = tmp_path / label
    case.mkdir(parents=True)
    dout = _design_dout(case)
    doc = json.loads((dout / "acceptance_design.json").read_text(
        encoding="utf-8"))
    if doc_override is not None:
        doc["hidden_inputs"] = doc_override
    else:
        doc["hidden_inputs"] = {"source_file": "hidden_inputs.json"}
    (dout / "acceptance_design.json").write_text(
        json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    if write_file and hidden_file_obj is not None:
        (dout / "hidden_inputs.json").write_text(
            json.dumps(hidden_file_obj, ensure_ascii=False), encoding="utf-8")
    script = case / "design_selfcheck.py"
    script.write_text(LS.design_contract_input_files()["design_selfcheck.py"],
                      encoding="utf-8")
    r = subprocess.run(
        [sys.executable, "-I", str(script), "--design-selfcheck",
         str(dout / "acceptance_design.json")],
        capture_output=True, text=True, timeout=30)
    return dout, r.returncode, r.stdout, r.stderr


def test_selfcheck_resolves_source_file_pointer_like_host(tmp_path):
    # 独立 hidden_inputs.json 合法 pt-bebf 一致形：自检通过 + 宿主通过
    good = _hidden_pt_bebf()
    dout, rc, out, err = _pointer_case(tmp_path, "valid", good)
    assert rc == 0 and "DESIGN CONTRACT OK" in out, (rc, out, err)
    plan, _ = LS.LiveProductionService._design_schema_checks(
        None, "pt-contract-test", dout)
    assert plan["hidden_inputs"] == good
    # 独立文件内冲突/重复/坏占位符：自检 rc=1，与宿主同路径+消息
    for label, kw in (("conflict", {"conflict": True}),
                      ("dup", {"dup": True}),
                      ("bad_ph", {"bad_placeholder": True})):
        hidden = _hidden_pt_bebf(**kw)
        dout, rc, out, err = _pointer_case(tmp_path, label, hidden)
        assert rc == 1, (label, rc, out, err)
        try:
            LS.LiveProductionService._design_schema_checks(
                None, "pt-contract-test", dout)
        except ProductError as exc:
            assert exc.code == "DESIGN_HIDDEN_INPUTS_INVALID"
            for line in str(exc).split("; "):
                assert line.split(": ", 1)[1] in out, (label, line, out)
        else:
            raise AssertionError("host should reject " + label)
    # source_file 越界 / 缺文件：自检 rc=1 且同路径消息；宿主同样拒绝
    for label, src, code, msg in (
            ("traversal", "../secret.json", "DESIGN_HIDDEN_INPUTS_INVALID",
             "hidden_inputs.source_file 非法：'../secret.json'"),
            ("missing", "hidden_inputs.json", "DESIGN_HIDDEN_INPUTS_MISSING",
             "hidden_inputs.source_file 缺失/非常规文件：'hidden_inputs.json'")):
        dout, rc, out, err = _pointer_case(
            tmp_path, label, None, {"source_file": src}, write_file=False)
        assert rc == 1, (label, rc, out, err)
        assert "[instrument] hidden_inputs.source_file: " + msg in out, (
            label, out)
        try:
            LS.LiveProductionService._design_schema_checks(
                None, "pt-contract-test", dout)
        except ProductError as exc:
            assert exc.code == code and msg in str(exc), (
                label, exc.code, str(exc))
        else:
            raise AssertionError("host should reject " + label)
