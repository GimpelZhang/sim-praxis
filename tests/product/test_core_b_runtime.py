"""Core B1：契约形成、契约 sha 进 Gate1 绑定、配置化数据根（零活库访问）。"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from orchestrator.product import contract_form as CF
from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.gate1 import (
    apply_decision, can_start, current_binding, fixture_payload)
from orchestrator.product.task_store import TaskStore
from orchestrator.product.writer_core import (
    ProductionWriterAdapter, candidate_summary_digest)


def _cfg(tmp_path: Path, extra=None, *, external_scope=None) -> ProductConfig:
    tmp_path.mkdir(parents=True, exist_ok=True)
    b1 = tmp_path / "b1.txt"
    b1.write_text("Track 1: tools\n1. mujoco\nmu\n", encoding="utf-8")
    b2 = tmp_path / "b2.txt"
    b2.write_text("Track 2: q\n1. q\n", encoding="utf-8")
    return ProductConfig(
        root=tmp_path / "prod", track1_bank=b1, track2_bank=b2,
        run_mode="production", human_approver_id="human:owner",
        external_contact_scope=list(external_scope or ["provider only"]),
        extra=dict(extra or {}))


def _mk_task(cfg: ProductConfig, *, statement: str, track: int = 1,
             toolchain: str | None = "mujoco",
             external: list[str] | None = None,
             media: list[str] | None = None):
    store = TaskStore(cfg.root)
    task, _ = store.create_task(
        submission_key=f"sub-{track}-{abs(hash(statement))}",
        statement=statement, track=track, question_no=1,
        toolchain=toolchain, title="合成标题", question_snapshot=None,
        budget=cfg.budget_dict,
        environment={"mode": "production", "run_mode": "production", "acceptance_clauses": ["验收条款一：可复算的事实可测", "验收条款二：真实证据非自报", "验收条款三：可独立复跑"]},
        external_contact_scope=list(external or []),
        media_scope=list(media or []))
    return store, task["task_id"]


PLATFORMS = {
    "mujoco": {
        "image": "sim-praxis/sandbox:phase0",
        "platform_profile": "/tmp/mujoco_profile.json",
        "design_timeout_s": 1800, "solve_timeout_s": 2000,
    },
}


def test_contract_form_fields_digest_and_gate1_binding(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, {"platforms": PLATFORMS,
                          "contract_defaults": {"media_scope": ["report", "video"]}})
    store, tid = _mk_task(
        cfg, statement="使用纸浅，帮我做一个 mujoco 的稳定输出验证",
        toolchain="mujoco", external=["task-scope", "provider only"])
    task = store.get_task(tid)
    r1 = CF.build_contract(task, cfg)
    r2 = CF.build_contract(task, cfg)
    assert r1["status"] == "ok" and r2["status"] == "ok"
    c = r1["contract"]
    assert CF.canonical_contract_bytes(c) == CF.canonical_contract_bytes(
        r2["contract"])
    # checklist：用户原话逐字 + 固定通用条款；不按题目写专属判据
    assert c["checklist"][0] == task["statement"]
    assert c["checklist"][1:-1] == task["environment"]["acceptance_clauses"]
    assert c["checklist"][-1] == CF.COMMON_CLAUSE
    # environment 来自 extra.platforms.<toolchain>，超时策略入契约
    env = c["environment"]
    assert env["image"] == "sim-praxis/sandbox:phase0"
    assert env["platform_profile"] == "/tmp/mujoco_profile.json"
    assert env["timeouts"] == {"design_timeout_s": 1800,
                               "solve_timeout_s": 2000,
                               "gate1_timeout_s": 3600,
                               "signoff_timeout_s": 3600}
    assert env["platform_resolution"] == {
        "key": "mujoco", "source": "toolchain", "toolchain": "mujoco"}
    assert env["acceptance_clauses"] == task["environment"][
        "acceptance_clauses"]
    assert "contract_sha256" not in c and "contract_sha256" not in env
    # 外联/媒体取配置与工单；1.1 语义
    assert c["external_contact_scope"] == ["task-scope", "provider only"]
    assert c["media_scope"] == ["report", "video"]
    assert c["signoff_required"] is True
    assert c["require_candidates"] is True
    assert c["contract_version"] == 1
    assert c["acceptance_level"] == "L3"
    # 落盘 + 正文 canonical sha 进任务 environment
    wr = CF.write_task_contract(store, cfg, tid)
    assert wr["status"] == "ok" and wr["changed"] is True
    sha = wr["contract_sha256"]
    body = store.task_path(tid, "state", "contract.json").read_bytes()
    assert hashlib.sha256(body).hexdigest() == sha
    assert json.loads(body) == c
    task = store.get_task(tid)
    assert task["environment"]["contract_sha256"] == sha
    # 幂等重写
    wr2 = CF.write_task_contract(store, cfg, tid)
    assert wr2["contract_sha256"] == sha and wr2["changed"] is False

    # 发 Gate1 卡：契约 sha 进 environment → 进绑定摘要；卡上列超时与预算
    gw_sent = []
    cards = []

    class FakeCS:
        def card(self, task_id, kind):
            return None

        def callbacks(self, task_id):
            return []

        def close(self):
            pass

    class FakeGW:
        def send_product_card(self, card, **kw):
            cards.append(card)
            gw_sent.append(kw)
            return True

        def stop_ws(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(LC, "open_card_channel",
                        lambda ev: (FakeGW(), FakeCS()))
    (tmp_path / "ev").mkdir(parents=True, exist_ok=True)
    store.confirm_task(tid)
    res = LC.send_gate1_and_wait(
        cfg=cfg, store=store, task_id=tid, checklist=c["checklist"],
        contract=c, evidence_dir=tmp_path / "ev", timeout_s=0)
    assert res["status"] == "waiting_gate1_callback"
    task = store.get_task(tid)
    assert task["environment"]["contract_sha256"] == sha
    assert current_binding(store, tid) == task["gate1_digest"]
    card_text = json.dumps(cards[0], ensure_ascii=False)
    assert "超时策略" in card_text and "1800s" in card_text and "2000s" in card_text
    assert "预算硬帽" in card_text
    assert task["gate1_digest"] in card_text
    # 真人批准后 can_start 通过
    payload = fixture_payload(
        task_id=tid, bound_digest=task["gate1_digest"],
        expires_at_ms=10**15, approver_id=cfg.human_approver_id,
        source="human_card", nonce="b1-n")
    dec = apply_decision(store, tid, payload, config=cfg, now_ms=1000)
    assert dec.ok and dec.code == "APPROVED"
    assert can_start(store, tid, config=cfg, now_ms=2000) == (True, "ok")
    # 契约正文可校验（配置/工单未变）
    assert CF.verify_task_contract(store, cfg, tid) == c

    # 契约变了须重新批准：文件篡改 → CONTRACT_CHANGED
    cp = store.task_path(tid, "state", "contract.json")
    cp.write_bytes(cp.read_bytes() + b" ")
    with pytest.raises(ProductError) as ei:
        CF.verify_task_contract(store, cfg, tid)
    assert ei.value.code == "CONTRACT_CHANGED"
    # 配置平台镜像变化（未重写契约）→ 验契约拒；重写后绑定摘要变化，can_start 拒
    cfg.extra["platforms"]["mujoco"]["image"] = "sim-praxis/sandbox:phase0-v2"
    with pytest.raises(ProductError) as ei2:
        CF.verify_task_contract(store, cfg, tid)
    assert ei2.value.code == "CONTRACT_CHANGED"
    wr3 = CF.write_task_contract(store, cfg, tid)
    assert wr3["status"] == "ok" and wr3["contract_sha256"] != sha
    assert wr3["needs_reapproval"] is True
    task_changed = store.get_task(tid)
    assert task_changed["environment"]["contract_sha256"] == wr3[
        "contract_sha256"]
    ok, reason = can_start(store, tid, config=cfg, now_ms=3000)
    assert not ok and reason == "binding_digest_changed"
    assert CF.verify_task_contract(store, cfg, tid)["environment"][
        "image"].endswith("-v2")


def test_contract_form_research_track2_default_platform(tmp_path):
    extra = {
        "platforms": {"research_box": {
            "image": "research:1", "platform_profile": "/tmp/r.json",
            "solve_timeout_s": 1234}},
        "default_research_platform": "research_box",
    }
    cfg = _cfg(tmp_path, extra)
    store, tid = _mk_task(
        cfg, statement="用纸浅回答：合成研究问题？", track=2,
        toolchain=None, media=["report"])
    contract = CF.build_contract(store.get_task(tid), cfg)
    assert contract["status"] == "ok"
    c = contract["contract"]
    assert c["signoff_required"] is False
    assert c["require_candidates"] is False
    assert c["contract_version"] == 2
    env = c["environment"]
    assert env["image"] == "research:1"
    assert env["platform_profile"] == "/tmp/r.json"
    assert env["timeouts"]["solve_timeout_s"] == 1234
    assert env["timeouts"]["design_timeout_s"] == 2400
    assert env["platform_resolution"] == {
        "key": "research_box", "source": "default_research_platform",
        "toolchain": ""}
    # 卡上显示默认研究平台来源与超时
    card = LC.build_gate1_card(
        task=store.get_task(tid), bound_digest="a" * 64,
        checklist=c["checklist"], contract=c, cfg=cfg,
        expires_at_ms=123, callback_prefix="g")
    text = json.dumps(card, ensure_ascii=False)
    assert "default_research_platform" in text and "research_box" in text
    assert "1234s" in text


def test_contract_form_needs_clarification_no_guess(tmp_path):
    # 平台键未配置且无 default_research_platform → 不猜
    cfg = _cfg(tmp_path, {"platforms": PLATFORMS})
    store, tid = _mk_task(cfg, statement="做一个 gazebo 任务",
                          toolchain="gazebo")
    r = CF.build_contract(store.get_task(tid), cfg)
    assert r["status"] == "needs_clarification" and r["clarifications"]
    wr = CF.write_task_contract(store, cfg, tid)
    assert wr["status"] == "needs_clarification"
    assert not store.task_path(tid, "state", "contract.json").exists()
    assert "contract_sha256" not in (store.get_task(tid)["environment"] or {})
    # track_2 无 toolchain 且无 default_research_platform → 不设隐含 track_2 平台
    cfg2 = _cfg(tmp_path / "c2", {
        "platforms": {"track_2": {"image": "implicit:1"}}})
    store2, tid2 = _mk_task(cfg2, statement="研究题？", track=2,
                            toolchain=None)
    r2 = CF.build_contract(store2.get_task(tid2), cfg2)
    assert r2["status"] == "needs_clarification"
    # 平台缺 image → 不猜镜像
    cfg3 = _cfg(tmp_path / "c3", {"platforms": {"mujoco": {}}})
    store3, tid3 = _mk_task(cfg3, statement="mujoco 任务")
    r3 = CF.build_contract(store3.get_task(tid3), cfg3)
    assert r3["status"] == "needs_clarification"
    assert "image" in r3["clarifications"][0]


def test_b_live_service_roots_from_config_and_zero_live_access(
        tmp_path, monkeypatch):
    # 1) 配置化三根 + evidence/feishu 缺省落产品根
    fake_data = tmp_path / "fake_data"
    fake_prod = fake_data / "product"
    fake_prod.mkdir(parents=True)
    fake_kb = tmp_path / "fake_kb"
    shutil.copytree(Path("/home/vipuser/sim-praxis/tests/fixtures/solutions"),
                    fake_kb / "solutions")
    extra = {"data_root": str(fake_data), "kb_root": str(fake_kb),
             "data_product_root": str(fake_prod)}
    cfg = _cfg(tmp_path / "p1", extra)
    contract = {"title": "t", "checklist": ["c"],
                "environment": {"image": "im"}, "signoff_required": True,
                "require_candidates": True}
    svc = LS.LiveProductionService(cfg, contract=contract)
    assert svc.data_root == str(fake_data)
    assert svc.kb_root == str(fake_kb)
    assert svc.data_product_root == str(fake_prod)
    assert svc.evidence_root == Path(cfg.root) / "evidence"
    assert svc.feishu_dir == svc.evidence_root / "feishu_state"
    assert svc._live_product_root_allowed() is False
    # 2) 缺省值等于现行常量；默认配置指向活库根（仅属性判断，不做活库 IO）
    cfg_def = _cfg(tmp_path / "p2")
    svc_def = LS.LiveProductionService(
        cfg_def, contract=contract,
        evidence_root=tmp_path / "p2" / "ev",
        feishu_dir=tmp_path / "p2" / "ev" / "fs")
    assert svc_def.data_root == LS.DATA_ROOT
    assert svc_def.kb_root == LS.KB_ROOT
    assert svc_def.data_product_root == LS.DATA_PRODUCT_ROOT
    assert svc_def._live_product_root_allowed() is True

    # 3) 配置指向非活库根时，模块全局量被设成陷阱路径也读不到/写不到
    trap = tmp_path / "LIVE_TRAP"
    for sub in ("data/product", "kb"):
        (trap / sub).mkdir(parents=True, exist_ok=True)
        (trap / sub / "SENTINEL").write_text("untouched\n", encoding="utf-8")
    monkeypatch.setattr(LS, "DATA_ROOT", str(trap / "data"))
    monkeypatch.setattr(LS, "DATA_PRODUCT_ROOT", str(trap / "data" / "product"))
    monkeypatch.setattr(LS, "KB_ROOT", str(trap / "kb"))

    def snap(root: Path):
        return sorted((str(p.relative_to(root)),
                       hashlib.sha256(p.read_bytes()).hexdigest())
                      for p in root.rglob("*") if p.is_file())

    trap_before = snap(trap)
    store, tid = _mk_task(cfg, statement="读取配置根的任务")
    task = store.get_task(tid)
    # 读取：_retrieve_kb 只向配置 kb_root / data_product_root 取数
    seen = []

    class FakeIdx:
        def __init__(self, kb_root, *, signed_root=None,
                     semantic_index_dir=False):
            seen.append((str(kb_root), signed_root))
        def search(self, query, *, top_k=10, phase="startup", log_path=None):
            return {"status": "ok", "mode": "lexical_fallback", "hits": []}

    from orchestrator.product import retrieval as RT
    monkeypatch.setattr(RT, "RetrievalIndex", FakeIdx)
    # 准备配置根下的已签收 current（用于 signed 分支）
    seed_ad = ProductionWriterAdapter(
        str(fake_prod), private_kb_root=str(fake_data),
        kb_source=str(fake_kb))
    seed = {"id": "S1", "title": "seed", "problem": "p", "approach": "a",
            "applicable_conditions": "c", "failed_attempts": "无",
            "limitations": "l", "content": "# seed\n\nseed_unique\n",
            "entry": None, "files": [],
            "candidate_version_digest": "a" * 64}
    seed_ad.deliver(seed, {
        "schema": "simpraxis.product.kb_approval.v1",
        "kb_state": "已签收，待入库", "candidate_digest": "a" * 64,
        "target_scope": "private_kb", "approver_id": "ou_owner",
        "decision_id": "seed-cb",
        "signoff_receipt": {
            "schema": "simpraxis.product.signoff_receipt.v1",
            "decision_id": "seed-cb", "approver_id": "ou_owner",
            "candidate_digest": "a" * 64,
            "candidate_summary_digest": candidate_summary_digest(seed),
            "purpose": "private_kb_signoff",
            "visibility_scope": "private"}})
    kb_doc = svc._retrieve_kb(tid, task)
    assert kb_doc["status"]["public"]["status"] == "ok"
    assert seen and all(k == str(fake_kb) for k, _ in seen)
    # 公开方案 staging 读配置 kb_root
    hits = [{"source": "public",
             "source_id": "solution:track1_tools/01_maniskill_pushcube",
             "kind": "solution", "relpath": "manifest.yaml",
             "title": "Fixture PushCube", "version": "sapien >= 3.0.3",
             "sha256": "0" * 64, "locator": "x", "snippet": "x"}]
    stage_in = tmp_path / "stage"
    stage_in.mkdir()
    staged = svc._stage_kb_assets(tid, hits, stage_in)
    assert len(staged) == 1 and "error" not in staged[0]
    # 写库用配置的 data_root/product_root（不碰陷阱/活库）
    cand = {"id": "C1", "title": "c1", "problem": "p", "approach": "a",
            "applicable_conditions": "cond", "failed_attempts": "无",
            "limitations": "l", "content": "# c1\n\nuniq\n", "entry": None,
            "files": [], "candidate_version_digest": "b" * 64}
    decs = {"C1": {"operator_open_id": "ou_owner", "callback_id": "cb-1"}}
    store.confirm_task(tid)
    store.queue_task(tid)
    lease_rt = store.acquire_execution_slot(tid, "kb-owner-rt", 60)
    assert lease_rt is not None
    store.fenced_publish(tid, "kb-owner-rt",
                         int(lease_rt["lease_generation"]),
                         {"schema": "simpraxis.product.live_result.v1",
                          "task_id": tid, "status": "accepted"},
                         "success", release_slot=False)
    df_rt = store.delivery_fence(tid)
    assert df_rt is not None
    res = svc._write_candidates_to_kb(
        tid, task, [cand], decs,
        fence=("delivery", "kb-owner-rt", int(df_rt["generation"])))
    assert res["receipts"][0]["version"] == "v0002"
    assert res["current_version_after"] == "v0002"
    assert "error" not in res
    assert snap(trap) == trap_before
