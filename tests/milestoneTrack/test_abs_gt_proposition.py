"""S2e §2.4：双侧量级命题 ``abs_gt(δ)`` 的两层判定语义回归。

纪律（用户 2026-11-29 授权面）：
- 两层判定不得混写：``rubric.judge_proposition``（三值主张层）与
  ``verdicts.classify_v2``（五值研究判词层）对同一区间的返回**语义不同**；
- ``abs_gt`` 在五值层**永不因符号相反而返回 REFUTED**；
- 既有方向型/等效命题判定逐字不变；``rubric_sha256()``（legacy）不变，
  旧预注册/旧判件可复验。
"""
from __future__ import annotations

from decimal import Decimal as D

import pytest

from orchestrator.hk import verdicts as V
from orchestrator.rsi_r1 import contrasts as C
from orchestrator.rsi_r1 import rubric as R

D1 = D("0.01")

# 旧的 legacy 量表 sha（abs_gt 不进 hashed propositions）；改动 δ/α/CI 或并入
# propositions 都会使该常量失配——这就是「旧判件可复验」的机器锚。
LEGACY_RUBRIC_SHA = "1d4c15a9b2f605b338af651be92f7febd0dadd90c8717dfe5b77566f2bc12971"
ABS_GT_RUBRIC_SHA = "0706184423585f01fd85328ec529e8d77556d66c83fab4d2e9f6fce380794e22"


def test_rubric_sha_legacy_unchanged_and_abs_gt_variant_distinct():
    assert R.rubric_sha256() == LEGACY_RUBRIC_SHA
    assert R.rubric_sha256(include_abs_gt=True) == ABS_GT_RUBRIC_SHA
    assert "abs_gt" not in R.rubric_document()["statistics"]["propositions"]
    assert R.rubric_document(include_abs_gt=True)["statistics"]["propositions"][-1] == "abs_gt"


# ---------------------------------------------------------------------------
# 三值主张层（rubric.judge_proposition）
# ---------------------------------------------------------------------------

def test_three_value_supported_both_directions():
    assert R.judge_proposition("abs_gt", D1, D("-0.05"), D("-0.02")) == "SUPPORTED"
    assert R.judge_proposition("abs_gt", D1, D("0.02"), D("0.05")) == "SUPPORTED"


def test_three_value_direction_flip_does_not_change_verdict():
    """方向翻转（同量级）结论恒等——方向相反不得判 REFUTED。"""
    for lo, hi in (("0.02", "0.05"), ("-0.05", "-0.02")):
        assert R.judge_proposition("abs_gt", D1, D(lo), D(hi)) == "SUPPORTED"
    for lo, hi in (("0.002", "0.005"), ("-0.005", "-0.002")):
        assert R.judge_proposition("abs_gt", D1, D(lo), D(hi)) == "REFUTED"


def test_three_value_equivalent_band_is_refuted_for_abs_gt():
    assert R.judge_proposition("abs_gt", D1, D("-0.005"), D("0.005")) == "REFUTED"


def test_three_value_straddling_and_point_are_inconclusive():
    assert R.judge_proposition("abs_gt", D1, D("-0.005"), D("0.02")) == "INCONCLUSIVE"
    assert R.judge_proposition("abs_gt", D1, D("-0.02"), D("0.02")) == "INCONCLUSIVE"
    # 恰在 δ 边界（L=-δ, U=δ）也不够 SUPPORTED（严格 >）
    assert R.judge_proposition("abs_gt", D1, D("-0.01"), D("0.01")) == "INCONCLUSIVE"
    assert R.judge_proposition("abs_gt", D1, D("0.0"), D("0.0")) == "INCONCLUSIVE"


def test_three_value_illegal_inputs_rejected():
    with pytest.raises(ValueError):
        R.judge_proposition("abs_gt", D("0"), D("0.02"), D("0.05"))
    with pytest.raises(ValueError):
        R.judge_proposition("abs_gt", D("-0.01"), D("0.02"), D("0.05"))
    with pytest.raises(ValueError):
        R.judge_proposition("abs_gt", D1, D("0.05"), D("0.02"))
    with pytest.raises(ValueError):
        R.judge_proposition("no_such", D1, D("0.02"), D("0.05"))


def test_legacy_propositions_unchanged():
    """方向型/等效命题的既有判定逐字不变（防回归）。"""
    assert R.judge_proposition("decrease_gt", D1, D("-0.05"), D("-0.02")) == "SUPPORTED"
    assert R.judge_proposition("decrease_gt", D1, D("-0.005"), D("0.005")) == "REFUTED"
    assert R.judge_proposition("increase_gt", D1, D("0.02"), D("0.05")) == "SUPPORTED"
    assert R.judge_proposition("equivalent", D1, D("-0.005"), D("0.005")) == "SUPPORTED"
    assert R.judge_proposition("equivalent", D1, D("0.02"), D("0.05")) == "REFUTED"
    # 等价带是开区间：恰 [-δ, δ] 不够 SUPPORTED
    assert R.judge_proposition("equivalent", D1, D("-0.01"), D("0.01")) == "INCONCLUSIVE"


# ---------------------------------------------------------------------------
# 五值研究判词层（verdicts.classify_v2）
# ---------------------------------------------------------------------------

def test_five_value_supported_both_directions():
    assert V.classify_v2("abs_gt", "0.01", "-0.05", "-0.02", n_blocks=32) == "SUPPORTED"
    assert V.classify_v2("abs_gt", "0.01", "0.02", "0.05", n_blocks=32) == "SUPPORTED"


def test_five_value_never_refuted_by_sign():
    """五值层：方向相反对 abs_gt 只会是 SUPPORTED/INCONCLUSIVE，永不 REFUTED。"""
    for lo, hi in (("-0.05", "-0.02"), ("0.02", "0.05"), ("-0.005", "0.02"),
                   ("-0.02", "0.02"), ("0.0", "0.0")):
        assert V.classify_v2("abs_gt", "0.01", lo, hi, n_blocks=32) != "REFUTED"


def test_five_value_equivalent_band_and_crossing_and_point():
    assert V.classify_v2("abs_gt", "0.01", "-0.005", "0.005", n_blocks=32) == "EQUIVALENT"
    assert V.classify_v2("abs_gt", "0.01", "-0.02", "0.02", n_blocks=32) == "NOT_DETECTED"
    # 跨零（但不属等效带）→ NOT_DETECTED（计划表第二行语义）
    assert V.classify_v2("abs_gt", "0.01", "-0.005", "0.02", n_blocks=32) == "NOT_DETECTED"
    # 骑跨 δ 边界但不跨零 → INCONCLUSIVE
    assert V.classify_v2("abs_gt", "0.01", "0.005", "0.02", n_blocks=32) == "INCONCLUSIVE"
    assert V.classify_v2("abs_gt", "0.01", "0.0", "0.0", n_blocks=32) == "INCONCLUSIVE"
    assert V.classify_v2("abs_gt", "0.01", "0.02", "0.05", n_blocks=1) == "INCONCLUSIVE"


def test_five_value_legacy_unchanged():
    assert V.classify_v2("decrease_gt", "0.01", "-0.05", "-0.02", n_blocks=32) == "SUPPORTED"
    assert V.classify_v2("decrease_gt", "0.01", "0.02", "0.05", n_blocks=32) == "REFUTED"
    assert V.classify_v2("increase_gt", "0.01", "0.02", "0.05", n_blocks=32) == "SUPPORTED"
    assert V.classify_v2("equivalent", "0.01", "-0.005", "0.005", n_blocks=32) == "SUPPORTED"


def test_layers_are_distinct_by_construction():
    """带内非退化区间：三值层 REFUTED、五值层 EQUIVALENT——不同层级结论，不得字符串直等。"""
    lo, hi = D("-0.005"), D("0.005")
    assert R.judge_proposition("abs_gt", D1, lo, hi) == "REFUTED"
    assert V.classify_v2("abs_gt", "0.01", str(lo), str(hi), n_blocks=32) == "EQUIVALENT"


# ---------------------------------------------------------------------------
# 登记面（contrasts 校验）
# ---------------------------------------------------------------------------

def _contrast(**kw):
    doc = {
        "schema": C.CONTRAST_SCHEMA, "schema_version": 1, "id": "did_abs",
        "kind": C.KIND_DID, "metric": "rebound_height_m", "proposition": "abs_gt",
        "delta": "0.001",
        "terms": [{"condition_id": c, "weight": w} for c, w in
                  (("hh", "1"), ("hl", "-1"), ("lh", "-1"), ("ll", "1"))],
    }
    doc.update(kw)
    return C.ContrastV13.from_dict(doc)


def test_contrast_accepts_abs_gt_and_keeps_delta_fixed():
    c = _contrast().validate()
    assert c.proposition == "abs_gt"
    with pytest.raises(C.ContrastError) as ei:
        _contrast(delta="0.002").validate()
    assert ei.value.code == "DELTA_DRIFT"


def test_contrast_still_rejects_unknown_proposition():
    with pytest.raises(C.ContrastError) as ei:
        _contrast(proposition="unknown_gt").validate()
    assert ei.value.code == "PROPOSITION_INVALID"


def test_design_space_vocab_includes_abs_gt():
    from orchestrator.hk import design_space as DS
    assert "abs_gt" in DS.VALID_PROPOSITIONS
    for legacy in ("increase_gt", "decrease_gt", "equivalent"):
        assert legacy in DS.VALID_PROPOSITIONS
