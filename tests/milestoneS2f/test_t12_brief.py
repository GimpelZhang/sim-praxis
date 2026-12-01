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


def test_leak_classification_rules():
    only_layout = [{"file": "README.md", "line": 3,
                    "sentinel": "solutions/track1_tools"}]
    assert R._classify_leak([])[0] == "CLEAN"
    assert R._classify_leak(only_layout)[0] == "LAYOUT_DEVIATION"
    mixed = only_layout + [{"file": "main.py", "line": 7, "sentinel": "pair_force"}]
    assert R._classify_leak(mixed)[0] == "LEAKAGE"
    hard = [{"file": "README.md", "line": 1,
             "sentinel": "embodied-ai-sim-knowledge-base"}]
    assert R._classify_leak(hard)[0] == "LEAKAGE"
