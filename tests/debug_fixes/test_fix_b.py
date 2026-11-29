"""评审 2026-11-28 L2 批次（fixer B）回归测试。

覆盖：
* L2-01 hk 守卫「声明即执行 / 未物化即记 deferred」负控；
* L2-04 G-BUDGET 不再恒真（预算耗尽即 BUDGET_UNREACHABLE）；
* L2-07 claim_guard 默认 True；
* L2-05 判别力折缺失不再静默放行（含显式 opt-out）；
* L2-03 gate_source=autonomous 红印 + require_human_gate 拒无 ref 批准；
* L2-08 token 帽 post-hoc 语义 + 发前 max_tokens 钳制；
* L2-10 m_t save() 路径闸；
* L2-11 触点 _ctx 白名单投影。
"""
from __future__ import annotations

import json

import pytest

from orchestrator.agentic.caps import (KIND_TOKEN_CAP, BudgetTracker,
                                       CapExceeded)
from orchestrator.hk import sparse_memory
from orchestrator.hk.design_runner import run_design
from orchestrator.hk.design_space import DomainBrief
from orchestrator.hk.driver import (GateDecision, ResearchDriver,
                                    public_view)
from orchestrator.hk.guards import GuardViolation
from orchestrator.hk.sparse_memory import SparseMemory, SparseMemoryError
from tests.milestoneS0._fakes import (GateScript, approve, fake_actor,
                                      fake_analyzer, fake_batch_runner,
                                      fake_confirmer, reject, spec)


def _driver(tmp_path, *, claim_guard: bool = False, gate1=None, gate2=None,
            gate_source: str = "human", require_human_gate: bool = False):
    return ResearchDriver(
        gate1_hook=gate1 or (lambda card: GateDecision(approved=True)),
        gate2_hook=gate2 or (lambda card, stage: GateDecision(approved=True)),
        actor=fake_actor([]),
        evidence_root=tmp_path / "ev",
        batch_runner=fake_batch_runner,
        analyzer=fake_analyzer,
        confirmer=fake_confirmer,
        claim_guard=claim_guard,
        gate_source=gate_source,
        require_human_gate=require_human_gate,
    )


# ---------------------------------------------------------------------------
# L2-01 / L2-04：守卫对账
# ---------------------------------------------------------------------------
def test_every_declared_guard_is_enforced_or_deferred(tmp_path):
    drv = _driver(tmp_path, claim_guard=False)
    outcome = drv.run_campaign({"goal": "x"}, {"s1": spec()})
    assert outcome["status"] == "done", outcome

    ledger = json.loads(
        (tmp_path / "ev" / "runs" / "s1_run001" / "guard_ledger.json").read_text())
    status = {(row["skill"], row["guard"]): row for row in ledger["rows"]}
    for row in ledger["rows"]:
        assert row["status"] in ("enforced", "deferred")
        if row["status"] == "deferred":
            assert row["reason"].strip(), row  # 绝不静默跳过

    # 每个技能声明集合 ⊆ ledger 覆盖集合（enforced ∪ deferred）
    by_skill: dict[str, set[str]] = {}
    for row in ledger["rows"]:
        by_skill.setdefault(row["skill"], set()).add(row["guard"])
    for key in ("K0", "K1", "K2", "K3", "K4", "K5", "K6", "K7", "K8"):
        declared = set((drv.skills[key].descriptor.metadata or {}).get("guards") or [])
        assert declared <= by_skill.get(key, set()), (key, declared)

    # 已物化的守卫真被 enforce（非全 deferred）
    assert status[("K0", "G-PREREG")]["status"] == "enforced"
    assert status[("K1", "G-PREREG")]["status"] == "enforced"
    assert status[("K2", "G-BUDGET")]["status"] == "enforced"
    assert status[("K3", "G-BUDGET")]["status"] == "enforced"
    # 返工后：G-SEND-ONCE(K3/K7) 与 G-FREEZE(K6/K7) 必须 enforced（不再 deferred）。
    for skill, guard in (("K3", "G-SEND-ONCE"), ("K7", "G-SEND-ONCE"),
                         ("K6", "G-FREEZE"), ("K7", "G-FREEZE")):
        assert status[(skill, guard)]["status"] == "enforced", (skill, guard)
    # 仍未物化的两条保持 deferred 且带原因。
    for skill, guard in (("K4", "G-BYTES"), ("K5", "G-NOPROG")):
        row = status[(skill, guard)]
        assert row["status"] == "deferred" and row["reason"].strip(), row


def test_send_once_same_run_double_send_rejected(tmp_path):
    drv = _driver(tmp_path, claim_guard=False)
    # 预置本 run 的 K3 槽（模拟同 run 二次发送）→ 执行到 K3 即 SLOT_ALREADY_SENT。
    drv._sent_slots.add(drv._send_slot("s1", 1, "K3"))
    result = drv.run_stage("s1", spec())
    assert result.status == "human_failure"
    assert result.code == "SLOT_ALREADY_SENT"


def test_send_once_new_run_after_reject_passes(tmp_path):
    drv = _driver(tmp_path, claim_guard=False,
                  gate2=GateScript([reject("补充对照"), approve()]))
    outcome = drv.run_campaign({"goal": "x"}, {"s1": spec()})
    assert outcome["status"] == "done", outcome
    assert outcome["stages"]["s1"]["run_idx"] == 2
    # run1 与 run2 的发送槽各自独立，新 run 不被旧槽误伤。
    assert "s1:1:K3" in drv._sent_slots and "s1:2:K3" in drv._sent_slots


def test_freeze_mutation_after_k6_rejected(tmp_path):
    drv = _driver(tmp_path, claim_guard=False)
    drv._frozen_analysis_sha = "frozen-abc"
    with pytest.raises(GuardViolation) as excinfo:
        drv._process_declared_guards(
            "K7", "s1", "x" * 64, run_idx=1,
            value={"analysis_sha256": "changed", "frozen": True})
    assert excinfo.value.code == "FROZEN_MUTATION"


def test_freeze_unchanged_passes(tmp_path):
    drv = _driver(tmp_path, claim_guard=False)
    drv._frozen_analysis_sha = "frozen-abc"
    rows = drv._process_declared_guards(
        "K7", "s1", "x" * 64, run_idx=1,
        value={"analysis_sha256": "frozen-abc", "frozen": True})
    by_guard = {row["guard"]: row["status"] for row in rows}
    assert by_guard["G-FREEZE"] == "enforced"
    assert by_guard["G-SEND-ONCE"] == "enforced"


def test_g_budget_trips_when_budget_exhausted(tmp_path):
    drv = _driver(tmp_path, claim_guard=False)
    drv.budget_remaining = 0
    result = drv.run_stage("s1", spec())
    assert result.status == "human_failure"
    assert result.code == "BUDGET_UNREACHABLE"


# ---------------------------------------------------------------------------
# L2-07：claim_guard 默认 True
# ---------------------------------------------------------------------------
def test_claim_guard_defaults_true(tmp_path):
    drv = ResearchDriver(
        gate1_hook=lambda card: GateDecision(approved=True),
        gate2_hook=lambda card, stage: GateDecision(approved=True),
        actor=fake_actor([]), evidence_root=tmp_path / "ev",
        batch_runner=fake_batch_runner, analyzer=fake_analyzer,
        confirmer=fake_confirmer)  # 不传 claim_guard → 取默认
    assert drv.claim_guard is True


# ---------------------------------------------------------------------------
# L2-05：判别力折缺失不再静默放行
# ---------------------------------------------------------------------------
_BRIEF = DomainBrief(
    brief_id="t_brief", question="x 与 y 的交互强度？",
    competing_explanations=({"id": "e_weak", "desc": "弱交互"},
                            {"id": "e_strong", "desc": "强交互"}),
    factor_axes=({"name": "x", "values": ["lo", "hi"], "scene_param": "x_p"},
                 {"name": "y", "values": ["lo2", "hi2"], "scene_param": "y_p"}),
    metrics=("m",), scene_id="S",
    constraints={"max_conditions": 6},
    pilot_quota={"max_iterations": 3, "runs_per_iteration": 16},
)

_GOOD_DESIGN = {
    "conditions": [
        {"id": "c1", "factors": {"x": "hi", "y": "hi2"}},
        {"id": "c2", "factors": {"x": "hi", "y": "lo2"}},
        {"id": "c3", "factors": {"x": "lo", "y": "hi2"}},
        {"id": "c4", "factors": {"x": "lo", "y": "lo2"}}],
    "primary_contrast": {"id": "axb", "treatment_high": "c1", "treatment_low": "c3",
                         "control_high": "c2", "control_low": "c4",
                         "proposition": "increase_gt"},
    "negative_control": {"base": "c1", "sham": "c3"}, "metric": "m"}


def test_design_gate_incomplete_without_discriminability():
    r = run_design(_BRIEF, lambda n, c, v: dict(_GOOD_DESIGN),
                   nc_check=lambda d: (True, ""),
                   pilot_effect=lambda d: 0.5)
    assert r.status == "DESIGN_NOT_READY"
    assert r["gate_reports"][0]["code"] == "DESIGN_GATE_INCOMPLETE"


def test_design_gate_opt_out_stamps_skipped_by_caller():
    r = run_design(_BRIEF, lambda n, c, v: dict(_GOOD_DESIGN),
                   nc_check=lambda d: (True, ""),
                   pilot_effect=lambda d: 0.5,
                   allow_missing_discriminability=True)
    assert r.status == "DESIGN_READY"
    assert r["gate_reports"][0]["public"]["discriminability"] == "skipped_by_caller"


def test_design_gate_incomplete_without_nc():
    r = run_design(_BRIEF, lambda n, c, v: dict(_GOOD_DESIGN),
                   pilot_effect=lambda d: 0.5,
                   discriminability=lambda d: {"min_pair_diff": 0.01})
    assert r.status == "DESIGN_NOT_READY"
    assert r["gate_reports"][0]["code"] == "DESIGN_GATE_INCOMPLETE"
    assert r["gate_reports"][0]["public"]["nc_check"] == "missing"


def test_design_gate_nc_opt_out_stamps_skipped():
    r = run_design(_BRIEF, lambda n, c, v: dict(_GOOD_DESIGN),
                   pilot_effect=lambda d: 0.5,
                   discriminability=lambda d: {"min_pair_diff": 0.01},
                   allow_missing_nc=True)
    assert r.status == "DESIGN_READY"
    assert r["gate_reports"][0]["public"]["nc_check"] == "skipped_by_caller"


# ---------------------------------------------------------------------------
# L2-03：gate_source 红印 + require_human_gate
# ---------------------------------------------------------------------------
def test_autonomous_gate_stamps_bypassed(tmp_path):
    drv = _driver(tmp_path, claim_guard=False, gate_source="autonomous")
    outcome = drv.run_campaign({"goal": "x"}, {"s1": spec()})
    assert outcome["status"] == "done", outcome
    assert outcome["gate_bypassed"] is True
    assert outcome["stages"]["s1"]["gate_bypassed"] is True
    evidence = json.loads((tmp_path / "ev" / "runs" / "s1_run001"
                           / "gate2_decision.json").read_text())
    assert evidence["gate_bypassed"] is True
    assert evidence["gate_source"] == "autonomous"


def test_require_human_gate_rejects_unref_autonomous_at_gate1(tmp_path):
    drv = _driver(tmp_path, claim_guard=False, gate_source="autonomous",
                  require_human_gate=True)
    outcome = drv.run_campaign({"goal": "x"}, {"s1": spec()})
    assert outcome == {"status": "human_failure",
                       "code": "GATE_SOURCE_UNVERIFIED", "stage": "gate1"}


def test_require_human_gate_rejects_unref_autonomous_at_gate2(tmp_path):
    drv = _driver(
        tmp_path, claim_guard=False, gate_source="autonomous",
        require_human_gate=True,
        gate1=lambda card: GateDecision(approved=True, ref="feishu:t:gate1"),
        gate2=lambda card, stage: GateDecision(approved=True, ref=""))
    outcome = drv.run_campaign({"goal": "x"}, {"s1": spec()})
    stage = outcome["stages"]["s1"]
    assert stage["status"] == "human_failure"
    assert stage["code"] == "GATE_SOURCE_UNVERIFIED"


def test_human_gate_default_preserves_no_stamp(tmp_path):
    drv = _driver(tmp_path, claim_guard=False)
    outcome = drv.run_campaign({"goal": "x"}, {"s1": spec()})
    assert outcome["gate_bypassed"] is False
    assert outcome["gate_source"] == "human"


# ---------------------------------------------------------------------------
# L2-08：token 帽 post-hoc + 发前钳制
# ---------------------------------------------------------------------------
def test_budget_tracker_projection_and_clamp():
    budget = BudgetTracker(token_cap=100)
    budget.add_usage(10, 10)                     # tokens_used=20
    assert budget.projected_tokens(20, 20) == 60
    assert budget.remaining_tokens() == 80
    assert budget.clamp_max_tokens(1000) == 80
    assert budget.clamp_max_tokens(1000, input_tokens=30) == 50
    assert budget.clamp_max_tokens(30) == 30
    with pytest.raises(CapExceeded) as excinfo:
        budget.add_usage(50, 50)                 # 投影 120 > 100
    assert excinfo.value.kind == KIND_TOKEN_CAP
    assert budget.tokens_used == 20              # 不做部分记账

    unlimited = BudgetTracker()
    assert unlimited.remaining_tokens() == -1
    assert unlimited.clamp_max_tokens(999) == 999


def test_budget_tracker_records_last_input_tokens():
    budget = BudgetTracker(token_cap=1000)
    assert budget.last_input_tokens == 0
    budget.add_usage(30, 20)
    assert budget.last_input_tokens == 30          # 发前估计的输入侧
    assert budget.clamp_max_tokens(999) == 950     # 1000-50-30


def test_effective_max_tokens_accounts_for_last_input():
    from orchestrator.agentic.model import build_gateway_model

    class _Gateway:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def model_id(self, stage: str) -> str:
            return "unit-fake-model"

        def call(self, stage, messages, **kwargs):
            self.calls.append(kwargs)
            return "ok", (1, 1)

    gw = _Gateway()
    budget = BudgetTracker(token_cap=1000)
    budget.tokens_used = 800
    budget.last_input_tokens = 150                 # 输入估计须计入发前钳位
    model = build_gateway_model(gw, budget=budget)
    model.generate([{"role": "user",
                     "content": [{"type": "text", "text": "hi"}]}])
    # 发前钳 = cap - used - last_input = 1000-800-150 = 50
    assert gw.calls[0]["max_tokens"] == 50


# ---------------------------------------------------------------------------
# L2-10：m_t save() 路径闸
# ---------------------------------------------------------------------------
def test_sparse_save_rejects_outside_run_and_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMPRAXIS_S0_CLOSED_ROOT", str(tmp_path / "closed"))
    memory = SparseMemory(run_dir=tmp_path / "run")
    memory.put("defects", {"d1": "non-manifold"})
    with pytest.raises(SparseMemoryError):
        memory.save(tmp_path / "elsewhere" / "sparse_state.json")
    run_ok = memory.save(tmp_path / "run" / "sparse_state.json")
    assert run_ok.exists()
    closed_ok = memory.save(tmp_path / "closed" / "m_t" / "sparse_state.json")
    assert closed_ok.exists()
    assert sparse_memory.closed_root() == tmp_path / "closed"


def test_sparse_save_resolves_symlinks(tmp_path, monkeypatch):
    closed = tmp_path / "closed"
    closed.mkdir()
    monkeypatch.setenv("SIMPRAXIS_S0_CLOSED_ROOT", str(closed))
    run = tmp_path / "run"
    (run / "real").mkdir(parents=True)
    (run / "alias").symlink_to(run / "real")        # 合法软链：解析后仍在 run 内
    outside = tmp_path / "outside"
    outside.mkdir()
    (closed / "escape").symlink_to(outside)         # 逃逸软链：解析后越界
    memory = SparseMemory(run_dir=run)
    memory.put("defects", {"d1": "x"})
    assert memory.save(run / "alias" / "s.json").exists()   # 两侧 resolve，不误拒
    with pytest.raises(SparseMemoryError):
        memory.save(closed / "escape" / "s.json")           # 不许经软链逃逸


# ---------------------------------------------------------------------------
# L2-11：触点 _ctx 白名单投影
# ---------------------------------------------------------------------------
def test_public_view_whitelist_redacts_private_keys():
    ctx = {"stage_id": "s1", "run_dir": "/runs/s1", "diagnose": {"d": 1},
           "assignment_salt": "SECRET-SALT", "registered_spec": {"x": 1},
           "nc_sensitivity": {"y": 2}, "driver": object(),
           "brand_new_private": "LEAK"}
    view = public_view(ctx)
    assert view == {"stage_id": "s1", "run_dir": "/runs/s1", "diagnose": {"d": 1}}
    rendered = json.dumps(view, default=str)
    assert "SECRET-SALT" not in rendered and "LEAK" not in rendered


def test_touchpoint_value_only_carries_public_ctx():
    ctx = {"run_dir": "/runs/s1", "assignment_salt": "SECRET-SALT",
           "registered_spec": {"x": 1}, "driver": object()}
    injected = ResearchDriver._touchpoint_value({"k": 1}, ctx)
    assert injected["k"] == 1
    assert injected["_ctx"] == {"run_dir": "/runs/s1"}
