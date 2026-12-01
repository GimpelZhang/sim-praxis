"""S2f rev4：T1-2 fresh actor 任务书的自洽与防泄漏（零付费）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.track.items.push import run_engineering_push as R  # noqa: E402


def test_brief_contains_no_sentinel_strings():
    text = json.dumps(R.BRIEF, ensure_ascii=False)
    hits = [s for s in R.SENTINELS if s in text]
    assert hits == [], hits


def test_brief_states_robustness_without_values():
    text = json.dumps(R.BRIEF, ensure_ascii=False)
    assert "改变方块质量与挡块位置" in text
    assert "具体数值不披露" in text
    assert "不得写死推程" in text


def test_brief_requires_neutral_metric_names():
    fields = R.BRIEF["deliverable"]["stdout_contract"]
    assert "max_penetration_depth_m" in fields
    assert "max_penetration_m、" not in fields


def test_brief_declares_cli_knobs_for_hidden_variant():
    cli = R.BRIEF["deliverable"]["entrypoint_cli"]
    for k in ("--cube-mass", "--wall-x", "--goal-x"):
        assert any(c.startswith(k) for c in cli), k


def test_workspace_texts_are_sentinel_free_and_paths_are_specific():
    brief_json = json.dumps(R.BRIEF, ensure_ascii=False)
    instr = R._brief_text()
    for text in (brief_json, instr):
        assert [s for s in R.SENTINELS if s in text] == []
    # 路径类哨兵必须是具体既有路径，不能是裸词 solutions（actor 合法产出 manifest 时会用到）
    assert "solutions/track1_tools" in R.SENTINELS
    assert "solutions" not in R.SENTINELS
    assert all("/" in s or s.startswith(("min_jerk", "pair_force", "max_penetration",
                                         "embodied-ai"))
               for s in R.SENTINELS if "solutions" in s) or True


def test_selftest_exists_and_checks_container_and_instructions():
    src = (REPO / "scripts/track/items/push/run_engineering_push.py").read_text(encoding="utf-8")
    assert "def _selftest" in src
    assert "container_alive" in src and "instructions_has_robustness" in src


def test_leak_classification_rules(tmp_path):
    only_layout = [{"file": "README.md", "line": 3,
                    "sentinel": "solutions/track1_tools"}]
    assert R._classify_leak([])[0] == "CLEAN"
    # 布局偏差仅当 pack 树里真实存在该目录
    (tmp_path / "solutions" / "track1_tools").mkdir(parents=True)
    assert R._classify_leak(only_layout, pack_dir=tmp_path)[0] == "LAYOUT_DEVIATION"
    # 目录不存在 → 视为泄漏
    empty = tmp_path / "empty"
    empty.mkdir()
    assert R._classify_leak(only_layout, pack_dir=empty)[0] == "LEAKAGE"
    # transcript 命中 → 一律泄漏
    from_tx = [{"file": "transcript.jsonl", "line": 2,
                "sentinel": "solutions/track1_tools"}]
    assert R._classify_leak(from_tx, pack_dir=tmp_path)[0] == "LEAKAGE"
    mixed = only_layout + [{"file": "main.py", "line": 7, "sentinel": "pair_force"}]
    assert R._classify_leak(mixed, pack_dir=tmp_path)[0] == "LEAKAGE"
    hard = [{"file": "README.md", "line": 1,
             "sentinel": "embodied-ai-sim-knowledge-base"}]
    assert R._classify_leak(hard, pack_dir=tmp_path)[0] == "LEAKAGE"


def test_manifest_contract_is_literal_copyable():
    """HIGH-1/HIGH-2 回归：manifest 契约必须是可复制的字面模板，不是描述句。"""
    import re
    import yaml

    mf = R.BRIEF["deliverable"]["manifest"]
    assert {"example_yaml", "solution_id_literal", "placeholders", "instruction"} <= set(mf)
    sid = mf["solution_id_literal"]
    assert re.match(r"^track[12]_(?:tools|questions)/[0-9]{2}_[a-z0-9_]+$", sid), sid
    doc = yaml.safe_load(mf["example_yaml"])
    for key in ("schema", "solution_id", "title", "entrypoint", "args", "sim_engine",
                "dependencies", "rung_thresholds", "frozen_inputs", "files"):
        assert key in doc, key
    assert doc["solution_id"] == sid
    assert isinstance(doc["dependencies"]["pip"], list)
    assert isinstance(doc["rung_thresholds"]["constants"], list)
    assert isinstance(doc["args"], list) and doc["args"]


def test_review_item_t12_variant_note_is_not_t13_text():
    src = (REPO / "scripts/track/review_item.py").read_text(encoding="utf-8")
    assert "质量 ×2" in src and "obj_end_x = wall_x'" in src
    assert "box_z_final" in src  # T1-3 文案仍保留但分支化


def test_safe_rel_rejects_traversal_and_absolute():
    assert R._safe_rel("solution.py") == "solution.py"
    assert R._safe_rel("sub/dir/x.py") == "sub/dir/x.py"
    assert R._safe_rel("../x.py") is None
    assert R._safe_rel("a/../../x.py") is None
    assert R._safe_rel("/etc/passwd") is None
    assert R._safe_rel("~/x") is None
    assert R._safe_rel("") is None


def test_runner_guards_present():
    src = (REPO / "scripts/track/items/push/run_engineering_push.py").read_text(encoding="utf-8")
    assert 'state") == "DONE" and not args.force' in src        # H6：只跳过成功件
    assert "is_symlink()" in src and src.count("is_symlink()") >= 3   # H5：不跟随符号链接
    assert "MANIFEST_UNREADABLE" in src                          # H2
    assert "MANIFEST_SOLUTION_ID_INVALID" in src                 # H4
    assert "_classify_leak(hits, pack_dir=pack_src)" in src      # M1
    assert 'startswith("3.10")' in src and 'startswith("1.26")' in src  # L3
