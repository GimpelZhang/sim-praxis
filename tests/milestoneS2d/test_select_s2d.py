"""S2d R2 统计：paired-permutation 符号检验（成本主指标）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "s2d"))

from select_s2d import _perm_p  # noqa: E402


def test_all_six_same_direction_p_one_over_64():
    diffs = [-1.0, -2.0, -1.0, -3.0, -1.0, -1.0]
    assert abs(_perm_p(diffs) - 1 / 64) < 1e-12


def test_mixed_direction_p_above_005():
    diffs = [-1.0, +2.0, -1.0, -3.0, -1.0, -1.0]
    assert _perm_p(diffs) > 0.05


def test_empty_is_one():
    assert _perm_p([]) == 1.0
