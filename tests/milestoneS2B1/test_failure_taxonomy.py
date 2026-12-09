"""失败类八枚举与归因（AC-03/AC-13）。"""
from __future__ import annotations

import pytest

from scripts.track.s2b import failure_taxonomy as FT


def test_enumerated_classes_and_single_instrument():
    assert len(FT.FAILURE_CLASSES) == 9   # 8 原枚举 + WALL_CLOCK_EXCEEDED
    assert FT.INSTRUMENT_CLASSES == {"HARNESS_BUG"}
    assert FT.WALL_CLASSES == {"WALL_CLOCK_EXCEEDED"}
    assert FT.SUPPLIER_CLASSES == {"SUPPLIER_STALL"}
    assert set(FT.DIFFICULTY_CLASSES) == set(FT.FAILURE_CLASSES) - {
        "HARNESS_BUG", "WALL_CLOCK_EXCEEDED", "SUPPLIER_STALL"}
    assert set(FT.CLASS_DESCRIPTIONS) == set(FT.FAILURE_CLASSES)


def test_validate_requires_exactly_one_known_class():
    with pytest.raises(FT.TaxonomyError) as exc:
        FT.validate_attempt({"attempt_id": "a"})
    assert exc.value.code == "MISSING_FAILURE_CLASS"
    with pytest.raises(FT.TaxonomyError):
        FT.validate_attempt({"failure_class": "NOT_A_CLASS"})
    rec = FT.validate_attempt({"failure_class": "HARNESS_BUG"})
    assert rec["is_instrument"] is True
    rec = FT.validate_attempt({"failure_class": "VRAM_OOM"})
    assert rec["is_instrument"] is False


def test_classify_precedence():
    assert FT.classify_signals({"objective_unmet": True,
                                "vram_oom": True}) == "VRAM_OOM"
    assert FT.classify_signals({"harness_bug": True,
                                "vram_oom": True}) == "HARNESS_BUG"
    assert FT.classify_signals({"supplier_stall": True,
                                "adapt_crash": True}) == "SUPPLIER_STALL"


def test_classify_requires_true_signal_and_bool():
    with pytest.raises(FT.TaxonomyError) as exc:
        FT.classify_signals({})
    assert exc.value.code == "SIGNAL_REQUIRED"
    with pytest.raises(FT.TaxonomyError) as exc:
        FT.classify_signals({"vram_oom": "yes"})
    assert exc.value.code == "SIGNAL_NOT_BOOL"


def test_supplier_not_in_difficulty_count():
    summary = FT.summarize([{"failure_class": "SUPPLIER_STALL"},
                            {"failure_class": "VRAM_OOM"}])
    assert summary["supplier_count"] == 1
    assert summary["difficulty_count"] == 1


def test_summarize_counts_and_prevents_unnamed_attempts():
    summary = FT.summarize([
        {"failure_class": "VRAM_OOM"},
        {"failure_class": "HARNESS_BUG"},
        {"failure_class": "VRAM_OOM"},
    ])
    assert summary["total"] == 3
    assert summary["instrument_count"] == 1
    assert summary["difficulty_count"] == 2
    assert summary["nonzero"] == {"VRAM_OOM": 2, "HARNESS_BUG": 1}
    with pytest.raises(FT.TaxonomyError):
        FT.summarize([{}])


def test_wall_class_present_and_not_difficulty():
    assert "WALL_CLOCK_EXCEEDED" in FT.FAILURE_CLASSES
    assert FT.WALL_CLASSES == {"WALL_CLOCK_EXCEEDED"}
    assert "WALL_CLOCK_EXCEEDED" not in FT.DIFFICULTY_CLASSES
    assert "WALL_CLOCK_EXCEEDED" not in FT.INSTRUMENT_CLASSES
    summary = FT.summarize([{"failure_class": "WALL_CLOCK_EXCEEDED"},
                            {"failure_class": "OBJECTIVE_UNMET"}])
    assert summary["wall_count"] == 1
    assert summary["difficulty_count"] == 1
    assert summary["instrument_count"] == 0
