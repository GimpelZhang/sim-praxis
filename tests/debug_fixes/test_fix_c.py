"""评审 2026-11-28 lane C 修复回归（L3-01..12 / L4-01..10 中 lane C 项）。

每个用例断言「被修复的行为本身」，覆盖：原件唯一取件、续跑隔离的 reused 披露、
报告绑定、claim list 归一化、STUDY_UNSUPPORTED/PARAM_MISSING/秒窗停止、
JSON NaN 拒绝、正式引用白名单、负下标拒绝、push 面软链、链头锚、原子写等。
"""
from __future__ import annotations

import importlib.util
import json
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

_REPO = Path(__file__).resolve().parents[2]


def _load_script(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, _REPO / rel)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# L3-01：确认批原件唯一取件（排除 replay-*、排序、歧义 fail-closed）
# ---------------------------------------------------------------------------

def test_unique_artifact_excludes_replay_and_is_deterministic(tmp_path: Path):
    from orchestrator.rsi_r1 import artifact_selector as SEL

    def err(code, detail):
        return RuntimeError(f"{code}:{detail}")

    obs = tmp_path / "observations"
    (obs / "confirm-1").mkdir(parents=True)
    (obs / "replay-A").mkdir(parents=True)
    (obs / "confirm-1" / "r1.jsonl").write_text("{}", encoding="utf-8")
    (obs / "replay-A" / "r1.jsonl").write_text("{}", encoding="utf-8")
    path = SEL.unique_artifact(obs, "*/r1.jsonl", make_error=err)
    assert path.parent.name == "confirm-1"
    # 仅剩复跑目录 ⇒ 排除后 0 命中 ⇒ RAW_AMBIGUOUS（绝不读复跑自身）
    (obs / "confirm-1" / "r1.jsonl").unlink()
    with pytest.raises(RuntimeError) as exc:
        SEL.unique_artifact(obs, "*/r1.jsonl", make_error=err)
    assert str(exc.value).startswith("RAW_AMBIGUOUS")
    # 两份确认目录 ⇒ 多命中 ⇒ RAW_AMBIGUOUS
    (obs / "confirm-2").mkdir()
    (obs / "confirm-1" / "r1.jsonl").write_text("{}", encoding="utf-8")
    (obs / "confirm-2" / "r1.jsonl").write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError) as exc2:
        SEL.unique_artifact(obs, "*/r1.jsonl", make_error=err)
    assert str(exc2.value).startswith("RAW_AMBIGUOUS")


# ---------------------------------------------------------------------------
# L3-02：续跑重建的收据必须标 reused，且不得通过"fresh isolation"断言
# ---------------------------------------------------------------------------

def _receipt(isolation):
    from orchestrator.rsi_r1 import review_receipt as RRc

    return RRc.build_receipt(
        review_id="rv1", reviewer_id="critic1", session_id="s1", process_id=1,
        prompt=b"p", schema=b"s", source=b"src", packet=b"packet",
        request=b"req", response=b"resp", access_log=b"log",
        input_allowlist=["packet.json"], started_at_utc="2026-11-15T00:00:00Z",
        ended_at_utc="2026-11-15T00:00:01Z", isolation=isolation)


def test_reused_isolation_must_not_pass_fresh_assertion():
    from orchestrator.rsi_r1 import review_receipt as RRc

    iso = RRc.IsolationEvidence(
        fresh_context=True, fresh_process=True, env_scrubbed=True,
        cache_dir="/tmp/x", other_review_inputs_present=False,
        created_by="scheduler",
        evidence=({"kind": "input_allowlist", "sha256": "a" * 64},),
        reused=True, reuse_reason="续跑重建")
    receipt = _receipt(iso)
    with pytest.raises(RRc.ReceiptError) as exc:
        RRc.verify_receipt(receipt, review_id="rv1", reviewer_id="critic1",
                           packet_sha256=receipt["packet_sha256"])
    assert exc.value.code == "REVIEW_ISOLATION_REUSED"
    # 结构校验路径显式允许复用时放行，且 reused 事实仍留在收据里
    RRc.verify_receipt(receipt, review_id="rv1", reviewer_id="critic1",
                       packet_sha256=receipt["packet_sha256"],
                       require_fresh=False)
    assert receipt["isolation"]["reused"] is True
    # 旧格式（无 reused 字段）向后兼容解析为非复用
    old = dict(receipt["isolation"])
    old.pop("reused")
    old.pop("reuse_reason")
    parsed = RRc.IsolationEvidence.from_dict(old)
    assert parsed.reused is False


def test_combine_surfaces_reused_isolation():
    from orchestrator.rsi_r1 import review_receipt as RRc
    from orchestrator.rsi_r1 import review_rubric_v13 as RV

    iso = RRc.IsolationEvidence(
        fresh_context=True, fresh_process=True, env_scrubbed=True,
        cache_dir="/tmp/x", other_review_inputs_present=False,
        created_by="scheduler",
        evidence=({"kind": "input_allowlist", "sha256": "a" * 64},),
        reused=True, reuse_reason="续跑重建")
    receipt = _receipt(iso)
    packet = {"block_table": []}
    packet_bytes = (json.dumps(packet, sort_keys=True) + "\n").encode()
    receipt["packet_sha256"] = "f" * 64

    def review(rid, reviewer):
        return {"schema": RV.REVIEW_SCHEMA, "review_id": rid,
                "reviewer_id": reviewer, "packet_sha256": "f" * 64,
                "items": {item: {"verdict": "PASS", "reason": "ok",
                                 "refs": [{"pointer": "/block_table"}]
                                 if item != "block_table" else
                                 [{"pointer": "/block_table"}]}
                          for item in RV.ITEMS_V13}}

    out = RV.combine_reviews(
        [review("rv1", "critic1"), review("rv2", "critic2")],
        receipts=[dict(receipt, review_id="rv1", reviewer_id="critic1"),
                  dict(receipt, review_id="rv2", reviewer_id="critic2")],
        expected_packet_sha256="f" * 64,
        evidence={"packet.json": packet_bytes})
    assert out.reused_isolation is True
    assert out.to_dict()["reused_isolation"] is True


# ---------------------------------------------------------------------------
# L3-04：claim_consistency 接受 list 形态 contrasts（不再裸 AttributeError）
# ---------------------------------------------------------------------------

def test_claim_consistency_accepts_list_contrasts():
    from orchestrator.rsi_r1 import analysis_receipt as AR

    hypotheses = {"h1": {"contrast_id": "c1", "metric_id": "m",
                         "proposition": "decrease_gt"}}
    output = {"contrasts": [{"contrast_id": "c1", "estimate": 0.1,
                             "lower": 0.05, "upper": 0.15, "n_blocks": 2}]}
    claims = [{"hypothesis_id": "h1", "metric_id": "m",
               "proposition": "decrease_gt", "estimate": 0.1,
               "lower": 0.05, "upper": 0.15, "n_blocks": 2}]
    assert AR.claim_consistency(claims, output, hypotheses=hypotheses) == []


# ---------------------------------------------------------------------------
# L3-05 / L3-07 / L3-08：judge 分支显式拒绝、参数域错误、秒窗停止
# ---------------------------------------------------------------------------

def _artifact():
    record = {"run_id": "r1", "block_id": "b01", "spec_hash": "s",
              "time_s": [0.0, 0.1], "qpos": [[0.0], [0.0]],
              "qvel": [[0.0], [0.0]]}
    return {"record": record,
            "meta": {"run_id": "r1", "spec_hash": "s",
                     "condition_id": "c"}}


def test_recompute_metrics_rejects_unsupported_study():
    from orchestrator.rsi_r1 import judge as J

    spec = SimpleNamespace(run_id="r1", block_id="b01", spec_hash="s",
                           condition_id="c", physical_params={})
    with pytest.raises(J.JudgeError) as exc:
        J.recompute_metrics(plan=SimpleNamespace(study_id="C"),
                            artifacts={"r1": _artifact()},
                            specs={"r1": spec})
    assert exc.value.code == "STUDY_UNSUPPORTED"


def test_recompute_metrics_missing_physical_param_is_domain_error():
    from orchestrator.rsi_r1 import judge as J

    spec = SimpleNamespace(run_id="r1", block_id="b01", spec_hash="s",
                           condition_id="c", physical_params={})
    with pytest.raises(J.JudgeError) as exc:
        J.recompute_metrics(plan=SimpleNamespace(study_id="B"),
                            artifacts={"r1": _artifact()},
                            specs={"r1": spec})
    assert exc.value.code == "PARAM_MISSING"


def test_stop_time_uses_seconds_window():
    from orchestrator.rsi_r1 import judge as J

    times = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5]
    # 全程静止：窗口从 0.0 起即可证实（0.2 s 覆盖 0.0..0.2）
    assert J._stop_time(times, [0.0] * 6) == 0.0
    # 0.3 起才静止，余量恰好 0.2 s ⇒ 0.3
    vx = [1.0, 1.0, 1.0, 0.0, 0.0, 0.0]
    assert J._stop_time(times, vx) == 0.3
    # 最后一刻才静止：剩余不足 0.2 s ⇒ 右删失 None（不许当停稳）
    assert J._stop_time(times, [1.0, 1.0, 1.0, 1.0, 1.0, 0.0]) is None


# ---------------------------------------------------------------------------
# L3-06：判决件禁止把 NaN/Inf 写成非法 JSON
# ---------------------------------------------------------------------------

def test_write_report_rejects_nan(tmp_path: Path):
    from orchestrator.rsi_r1 import judge as J

    with pytest.raises(ValueError):
        J.write_report(tmp_path / "r.json", {"v": float("nan")})
    assert not (tmp_path / "r.json").exists()


# ---------------------------------------------------------------------------
# L3-10 / L3-12：正式引用叶子/白名单；负下标不当末元素
# ---------------------------------------------------------------------------

def test_formal_ref_rejects_first_token_only_and_negative_index():
    from orchestrator.rsi_r1 import review_ref_policy as RREF

    packet = {"study": "A", "block_table": [{"block_id": "b0"}],
              "primary_contrast": {"effect": 1.0}}
    raw = json.dumps(packet).encode()
    formal = RREF.RefResolver(raw, mode="formal")
    # 完整叶子照常接受
    assert formal.resolve({"pointer": "/primary_contrast/effect"})[
        "pointer_prefix"] == "/primary_contrast/effect"
    # 单凭首段存在（study 是标量）不再算引用
    with pytest.raises(RREF.RefPolicyError) as exc:
        formal.resolve({"pointer": "/study/foo"})
    assert exc.value.code == "REF_UNRESOLVED"
    # 负下标不得解析到末元素
    with pytest.raises(RREF.RefPolicyError) as exc2:
        formal.resolve({"pointer": "/block_table/-1/block_id"})
    assert exc2.value.code == "REF_UNRESOLVED"


def test_g2_pointer_rejects_negative_index():
    from orchestrator.rsi_r1 import g2_validation as GV

    with pytest.raises(GV.G2.G2Error) as exc:
        GV._resolve_pointer({"a": [1, 2]}, "/a/-1")
    assert exc.value.code == "BINDING_INVALID"
    assert GV._resolve_pointer({"a": [1, 2]}, "/a/1") == 2


# ---------------------------------------------------------------------------
# L4-01：push 面拒绝软链（含软链到目录）
# ---------------------------------------------------------------------------

def test_push_surface_rejects_symlink(tmp_path: Path):
    cps = _load_script("check_push_surface",
                       "scripts/kb/check_push_surface.py")
    closed = tmp_path / "closed"
    closed.mkdir()
    (closed / "secret.txt").write_text("closed", encoding="utf-8")
    staging = tmp_path / "stage"
    staging.mkdir()
    (staging / "ok.txt").write_text("ok", encoding="utf-8")
    (staging / "leak").symlink_to(closed, target_is_directory=True)
    leaked = cps.scan(staging, {})
    row = next(item for item in leaked if item["path"] == "leak")
    assert "symlink" in row["reasons"]


# ---------------------------------------------------------------------------
# L4-03：链头锚让尾部截断可发现（memory_store 与 session_ledger）
# ---------------------------------------------------------------------------

def test_memory_store_detects_tail_truncation(tmp_path: Path):
    from orchestrator.rsi_bridge.memory_store import (ResearchMemory,
                                                      ResearchMemoryError)

    root = tmp_path / "research_memory"
    mem = ResearchMemory(root, journal="rm")
    mem.append(lesson_id="L1", lesson="a", evidence=["e"], counterexample="c")
    mem.append(lesson_id="L2", lesson="b", evidence=["e"], counterexample="c")
    assert (root / "rm.jsonl.head.json").is_file()
    path = root / "rm.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    with pytest.raises(ResearchMemoryError):
        ResearchMemory(root, journal="rm")


def test_session_ledger_detects_tail_truncation(tmp_path: Path):
    from orchestrator.rsi_bridge.session_ledger import (SessionLedger,
                                                        SessionLedgerError)

    path = tmp_path / "s.jsonl"
    ledger = SessionLedger(path)
    ledger.start(session_id="s1", model="m", task="t")
    ledger.finish(session_id="s1", usage=None, exit_status="ok")
    assert (tmp_path / "s.jsonl.head.json").is_file()
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(lines[0] + "\n", encoding="utf-8")
    with pytest.raises(SessionLedgerError) as exc:
        SessionLedger(path)
    assert exc.value.code == "TAIL_TRUNCATED"


# ---------------------------------------------------------------------------
# L4-04：逐方案先写后删（add 失败前不删旧块）
# ---------------------------------------------------------------------------

def test_ingest_solutions_adds_before_deleting(monkeypatch):
    import importlib

    IS = importlib.import_module("memory_flywheel.scripts.ingest_solutions")
    events = []

    class FakeTable:
        def search(self, _):
            table = self

            class Q:
                def select(self, columns):
                    return self

                def to_list(self):
                    return [{"id": "keep", "solution_id": "s1"},
                            {"id": "old", "solution_id": "s1"}]
            return Q()

        def add(self, recs):
            events.append(("add", sorted(r["id"] for r in recs)))

        def delete(self, expr):
            events.append(("delete", expr))

    table = FakeTable()
    ing = object.__new__(IS.SolutionIngester)
    ing.kb_root = Path("/tmp/kb")
    ing.uri = "/tmp/x"
    ing.config = {"dim": 1}
    ing.dim = 1
    ing._embedder = None
    ing.old_table_rows = lambda: {"kb_chunks": 1542, "phase1_learnings": 44}
    ing.discover_solution_dirs = lambda: [Path("s1")]
    ing.build_records = lambda sdir, commit: [
        {"id": "keep", "solution_id": "s1", "text": "a", "kind": "readme"},
        {"id": "new", "solution_id": "s1", "text": "b", "kind": "readme"}]
    ing.embed = lambda texts: [[0.1] for _ in texts]
    ing.table = lambda create=False: table
    ing.count = lambda: 2
    monkeypatch.setattr(IS, "kb_head", lambda root: "d" * 64)
    ing.ingest(expect_kb_rows=1542, expect_learnings=44,
               require_baseline=False)
    kinds = [k for k, _ in events]
    assert kinds == ["add", "delete"]
    assert events[0][1] == ["new"]          # 已存在的 keep 不重复写
    assert events[1][1] == "id = 'old'"     # 只删不在新集合里的旧 id


# ---------------------------------------------------------------------------
# L4-08 / L4-09 / L4-10：裸 dict image 拒绝；原子写 0600
# ---------------------------------------------------------------------------

def test_model_config_rejects_bare_dict_image():
    from orchestrator.rsi_bridge.model_config import (ModelConfigError,
                                                      _assert_text_only)

    with pytest.raises(ModelConfigError):
        _assert_text_only([{"role": "user",
                            "content": {"type": "image", "source": {}}}])
    _assert_text_only([{"role": "user", "content": "纯文本"}])
    _assert_text_only([{"role": "user",
                        "content": [{"type": "text", "text": "x"}]}])


def test_run_calibration_forwards_permit_namespace(monkeypatch):
    """原漏网点：内层 check_permit 必须转发调用方账套（R1N=2907，非默认 R13）。"""
    from orchestrator.rsi_r1 import r13_review_run as RR

    seen = {}

    def spy(ctx, *, namespace=None):
        seen["ns"] = namespace
        raise RuntimeError("stop-after-permit")

    monkeypatch.setattr(RR, "check_permit", spy)
    marker = object()
    with pytest.raises(RuntimeError):
        RR.run_calibration(object(), Path("/tmp/out"), envelope="env",
                           namespace=marker)
    assert seen["ns"] is marker


# ---------------------------------------------------------------------------
# L4-03 返工：head 是下界——journal 领先 head（fsync 后被杀）应可读并修头；
# head 领先 journal 才是真截断。
# ---------------------------------------------------------------------------

def _write_head(path: Path, count: int, head: str) -> None:
    path.write_text(json.dumps({"count": count, "head_sha256": head},
                               sort_keys=True) + "\n", encoding="utf-8")


def test_session_ledger_repairs_uncommitted_tail(tmp_path: Path):
    from orchestrator.rsi_bridge import session_ledger as SL

    path = tmp_path / "s.jsonl"
    ledger = SL.SessionLedger(path)
    ledger.start(session_id="s1", model="m", task="t")
    ledger.finish(session_id="s1", usage=None, exit_status="ok")
    # 模拟：journal 两行已 fsync，但 head 只推进到第 1 行（写入 head 前被杀）
    head_path = tmp_path / "s.jsonl.head.json"
    _write_head(head_path, 1, SL._row_hash(ledger.read()[0]))
    reloaded = SL.SessionLedger(path)
    assert [r["seq"] for r in reloaded.read()] == [1, 2]
    doc = json.loads(head_path.read_text(encoding="utf-8"))
    assert doc["count"] == 2
    assert doc["head_sha256"] == SL._row_hash(reloaded.read()[-1])


def test_memory_store_repairs_uncommitted_tail(tmp_path: Path):
    from orchestrator.rsi_bridge.memory_store import ResearchMemory

    root = tmp_path / "research_memory"
    mem = ResearchMemory(root, journal="rm")
    mem.append(lesson_id="L1", lesson="a", evidence=["e"], counterexample="c")
    mem.append(lesson_id="L2", lesson="b", evidence=["e"], counterexample="c")
    head_path = root / "rm.jsonl.head.json"
    _write_head(head_path, 1, mem.entries[0]["sha256"])
    again = ResearchMemory(root, journal="rm")
    assert [e["lesson_id"] for e in again.entries] == ["L1", "L2"]
    assert json.loads(head_path.read_text(encoding="utf-8"))["count"] == 2


def test_session_ledger_head_ahead_is_truncation(tmp_path: Path):
    from orchestrator.rsi_bridge.session_ledger import (SessionLedger,
                                                        SessionLedgerError)

    path = tmp_path / "s.jsonl"
    ledger = SessionLedger(path)
    ledger.start(session_id="s1", model="m", task="t")
    _write_head(tmp_path / "s.jsonl.head.json", 3, "a" * 64)
    with pytest.raises(SessionLedgerError) as exc:
        SessionLedger(path)
    assert exc.value.code == "TAIL_TRUNCATED"


# ---------------------------------------------------------------------------
# L2-06 返工：probe_artifacts 不得被绝对路径 / `..` / 目录外文件平凡满足
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("module_name", ["task7_libero", "task8_fluid"])
def test_probe_artifacts_require_in_report_dir(tmp_path: Path, module_name):
    import importlib

    mod = importlib.import_module(f"orchestrator.graph.{module_name}")
    art = tmp_path / "a.log"
    art.write_text("probe", encoding="utf-8")
    sha = __import__("hashlib").sha256(art.read_bytes()).hexdigest()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.log").write_text("outside", encoding="utf-8")
    (tmp_path / "link").symlink_to(outside, target_is_directory=True)

    def _verify(mapping):
        mod.verify_probe_artifacts({"probe_artifacts": mapping}, tmp_path)

    # 正常相对路径通过
    _verify({"a.log": sha})
    # 绝对路径拒绝
    with pytest.raises(mod.GraphStateError):
        _verify({str(art): sha})
    # `..` 拒绝
    with pytest.raises(mod.GraphStateError):
        _verify({"../outside/x.log": sha})
    # 经软链解析到报告目录之外拒绝
    with pytest.raises(mod.GraphStateError):
        _verify({"link/x.log": sha})


def test_budget_contract_write_is_atomic_0600(tmp_path: Path):
    from orchestrator.rsi_r0 import budget_contract as BC

    path = tmp_path / "protocol" / "pricing_contract.json"
    doc = BC.write_contract(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert BC.read_contract(path) == doc
    ok, detail = BC.contract_ok(doc)
    assert ok, detail
    assert not list(path.parent.glob(".pricing_contract.json.*"))
