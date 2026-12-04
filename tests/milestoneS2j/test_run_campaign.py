"""H_k 战役化接线（AC-02/AC-09/AC-10/AC-11）：K 链全通 + Gate 打回路径。"""
from __future__ import annotations

import json

import pytest

from scripts.track.s2j import campaigns as C
from scripts.track.s2j import run_campaign as R


@pytest.mark.parametrize("cid", C.CAMPAIGN_IDS)
def test_positive_control_all_campaigns(cid, tmp_path):
    camp = C.get_campaign(cid)
    res = R.dry_run_campaign(camp, (), tmp_path)
    assert res["state"] == "DONE", res.get("detail")
    assert res["final"] is True
    assert res["first_attempt"] is True
    assert res["stage_first_failure"] is None
    # K 链全走：八个阶段都有记录
    for stage in ("K1", "K3", "K4", "K5", "freeze", "K7", "confirm", "K8"):
        assert res["stages"][stage]["approved"] is True, stage
    # 证据落盘：K0/K2 与每阶段尝试文件
    stage_root = tmp_path / "stages" / cid
    assert (stage_root / "K0_registered.json").is_file()
    assert (stage_root / "K2_batch_plan.json").is_file()
    assert (stage_root / "K8_claim.json").is_file()
    # R-01：actor 触点（K1/K4/K8）各 1 个 fresh 会话；宿主验证点不占会话。
    # 阶段级归因仍在 K 层（K3/K5/freeze/K7 的失败由宿主验收记录）。
    assert res["sessions"] >= 3


@pytest.mark.parametrize("defect", sorted(R.NEGATIVE_PLANS))
def test_negative_controls_reject_with_reason_codes(defect, tmp_path):
    camp = C.get_campaign("MS1")
    plan = R.NEGATIVE_PLANS[defect]
    res = R.dry_run_campaign(camp, (defect,), tmp_path)
    codes = R._all_reason_codes(res)
    assert res["state"] == plan["outcome"], (res["state"], res.get("detail"))
    assert res["stage_first_failure"] == plan["stage"]
    assert plan["code"] in codes
    assert res["first_attempt"] is False


def test_actor_repaired_negative_reaches_done(tmp_path):
    camp = C.get_campaign("MS1")
    res = R.dry_run_campaign(camp, ("plan_missing_conditions",), tmp_path)
    assert res["state"] == "DONE"
    assert res["first_attempt"] is False
    assert res["actor_first_failure"] == "K1"
    assert res["sessions"] >= 4  # 3 个触点 + 1 次修复会话


def test_instrument_does_not_claim_actor_first_failure(tmp_path):
    camp = C.get_campaign("MS1")
    res = R.dry_run_campaign(camp, ("freeze_nonfinite",), tmp_path)
    assert res["state"] == "BLOCKED_INSTRUMENT"
    assert res["blocked_stage"] == "freeze"
    assert res["actor_first_failure"] is None
    assert res["stage_first_failure"] == "freeze"
    assert res["reject_categories"]["instrument"] >= 1


def test_confirm_gate_reject_is_instrument(tmp_path):
    camp = C.get_campaign("MS1")
    res = R.dry_run_campaign(camp, ("confirm_mismatch",), tmp_path)
    assert res["state"] == "BLOCKED_INSTRUMENT"
    assert res["gate_rejects"]["confirm"][0]["codes"] == \
        ["CONFIRM_RERUN_MISMATCH"]
    assert res["reject_categories"]["instrument"] >= 1
    assert res["actor_first_failure"] is None


def test_delivery_defect_blocks_before_actor(monkeypatch, tmp_path):
    """E5 型投递缺陷：投影审计拒绝 → BLOCKED_INSTRUMENT，不消耗 actor 修复。"""
    camp = C.get_campaign("MS1")
    actor = R.SyntheticActor(camp)
    engine = R.SyntheticEngine(camp)
    real = R.audit_stage_request

    def flaky(stage, expected, actual):
        res = real(stage, expected, actual)
        if stage == "K1":
            res = dict(res, approved=False,
                       problems=[{"path": "stage_brief.acceptance",
                                  "kind": "missing"}])
        return res

    monkeypatch.setattr(R, "audit_stage_request", flaky)
    runner = R.CampaignRunner(camp, actor, engine, dry_run=True,
                              evidence_root=tmp_path)
    res = runner.run()
    assert res["state"] == "BLOCKED_INSTRUMENT"
    assert res["blocked_stage"] == "K1"
    assert res["sessions"] == 0


def test_dry_run_all_campaigns(tmp_path):
    res = R.dry_run_all(tmp_path)
    assert res["ok"] is True
    assert set(res["campaigns"]) == set(C.CAMPAIGN_IDS)


def test_multi_fault_dryrun_writes_json(tmp_path, capsys):
    out = tmp_path / "dry.json"
    rc = R.main(["--dry-run", "--campaign", "MS1", "--out", str(out)])
    assert rc == 0
    doc = json.loads(out.read_text())
    assert doc["ok"] is True
    assert doc["campaigns"]["MS1"]["positive"]["state"] == "DONE"


def test_k4_and_freeze_rejections_route_to_repair_with_reasons(tmp_path):
    """AC-04/D-04-3：K4/freeze 打回必须把理由码送到 actor 修复会话。"""
    for defect, stage, code in (
            ("analysis_source_empty", "K4", "ANALYSIS_PROGRAM_EMPTY"),
            ("freeze_criteria_missing", "freeze", "FREEZE_CRITERIA_MISSING")):
        camp = C.get_campaign("MS1")
        actor = R.SyntheticActor(camp, (defect,))
        engine = R.SyntheticEngine(camp, (defect,))
        seen = []

        def session_fn(name, request, _actor=actor):
            seen.append((name, list(request.get("reasons") or [])))
            return _actor(name, request)

        runner = R.CampaignRunner(camp, session_fn, engine, dry_run=True,
                                  evidence_root=tmp_path / defect)
        res = runner.run()
        assert res["state"] == "DONE", (defect, res.get("detail"))
        assert res["stage_first_failure"] == stage, defect
        assert res["actor_first_failure"] == stage, defect
        assert ("write_analysis_repair", [code]) in seen, (defect, seen)


def test_repair_audit_rejects_unregistered_or_missing_reasons(tmp_path):
    camp = C.get_campaign("MS1")
    actor = R.SyntheticActor(camp)
    engine = R.SyntheticEngine(camp)
    runner = R.CampaignRunner(camp, actor, engine, dry_run=True,
                              evidence_root=tmp_path)
    try:
        runner._repair_call("write_analysis_repair",
                            {"stage_brief": C.stage_brief(camp, "K4"),
                             "reasons": ["BOGUS_CODE"]},
                            expected_reasons=["BOGUS_CODE"])
    except R.DeliveryError as exc:
        assert any(p.get("kind") == "unregistered" for p in exc.problems)
    else:  # pragma: no cover
        raise AssertionError("未预注册理由码应被拒")
