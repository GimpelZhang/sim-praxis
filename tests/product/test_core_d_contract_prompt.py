"""D 批契约提示与校验一致性的离线回归（无网络/无容器/无 skip）。"""
from __future__ import annotations

import copy
import json
import collections.abc as _abc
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
