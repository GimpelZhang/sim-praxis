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
