"""T0.2 写入阻断与边界负控（AC02 后半 / AC05）。

证明：
* 产品源码只 import 标准库与 orchestrator.product.*，无 Q34c 专属分支；
* 封存旧账的写入口全部被 ``SealedLedgerError`` 拒绝（含生产默认路径）；
* 产品代码路径不写任何旧默认目录（旧飞书库/旧 recall/旧 phase26 watchdog 等）；
* 渲染与核验全程零网络、零飞书发送、零 KB 写入、零重新求解；
* 证据核验只读核验根内相对路径，越界/绝对路径 fail-closed；
* 产物只落调用方给定目录。
"""
from __future__ import annotations

import ast
import socket
import sys
import urllib.request
from pathlib import Path

import pytest

from orchestrator.common import runtime_paths as rp
from orchestrator.common.runtime_paths import (
    SealedLedgerError, assert_not_sealed_ledger, open_ledger_append)

PRODUCT_DIR = Path(__file__).resolve().parents[2] / "orchestrator" / "product"
_ALLOWED_IMPORT_ROOTS = {
    "__future__", "argparse", "base64", "dataclasses", "hashlib", "html", "json",
    "pathlib", "re", "sys", "typing", "time", "sqlite3", "uuid", "os",
    "fcntl", "shutil", "hmac", "tempfile", "subprocess", "math",
    "collections", "urllib", "datetime", "yaml", "mujoco", "numpy",
    "importlib", "http", "threading", "socket", "ssl",
    # V5：产品语义索引延迟加载既有缓存 mpnet（不换模型/不触网下载）
    "fastembed",
}
_ALLOWED_ORCH_PREFIXES = (
    "orchestrator.product", "orchestrator.common.fsutil",
    "orchestrator.common.clock", "orchestrator.common.validators",
    "orchestrator.solutions.resolver",
    "orchestrator.rsi_bridge.session_ledger",
    "orchestrator.track.session_runner",
)
_FORBIDDEN_IMPORT_PREFIXES = (
    "orchestrator.gateway", "orchestrator.graph",
    "orchestrator.feishu_gateway", "orchestrator.common.runtime_paths",
    "orchestrator.common.watched", "memory_flywheel",
)


def _product_files() -> list[Path]:
    return sorted(PRODUCT_DIR.glob("*.py"))


def test_product_imports_only_stdlib_and_own_package():
    for f in _product_files():
        tree = ast.parse(f.read_text(encoding="utf-8"))
        # B3 实证批：仅 feishu_live.py 允许复用既有真实飞书传输/事件解析模块；
        # 离线模块仍禁止导入旧网关/旧账/旧图。
        _b3_live_ok = {"orchestrator.feishu_gateway.client",
                       "orchestrator.feishu_gateway.cards"}

        def _ok(mod: str) -> bool:
            if f.name == "feishu_live.py" and mod in _b3_live_ok:
                return True
            for bad in _FORBIDDEN_IMPORT_PREFIXES:
                assert not mod.startswith(bad), (f.name, mod)
            if mod.split(".")[0] in _ALLOWED_IMPORT_ROOTS:
                return True
            return any(mod == p or mod.startswith(p + ".")
                       for p in _ALLOWED_ORCH_PREFIXES)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    assert _ok(a.name), (f.name, a.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if node.level:
                    continue
                assert _ok(mod), (f.name, mod)


def test_product_has_no_q34c_specific_branch():
    # B3 T4b 联调授权（用户 2026-12-19 逐字）明确以第一批 Q34c 报告/媒体为回放素材；
    # 仅 t4b_live.py 允许出现该授权回放标记，其余产品模块仍禁止 Q34c 专属分支。
    replay_ok = {"t4b_live.py"}
    for f in _product_files():
        if f.name in replay_ok:
            continue
        src = f.read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                low = node.value.lower()
                assert "q34c" not in low, f.name
                assert "s2r2c" not in low, f.name
                assert "2929" not in node.value, f.name


def test_sealed_ledger_open_rejected_and_no_write(monkeypatch, tmp_path):
    for env_name in ("SIMPRAXIS_PHASE1_ROOT", "SIMPRAXIS_PHASE2_ROOT",
                     "SIMPRAXIS_PHASE25_ROOT", "SIMPRAXIS_PHASE26_ROOT",
                     "SIMPRAXIS_PHASE27_ROOT", "SIMPRAXIS_PHASE281_ROOT"):
        monkeypatch.setenv(env_name, str(tmp_path / env_name.lower()))
    fns = (rp.phase1_ledger_path, rp.phase2_ledger_path,
           rp.phase25_ledger_path, rp.phase26_ledger_path,
           rp.phase27_ledger_path, rp.phase281_ledger_path)
    for fn in fns:
        p = fn()
        with pytest.raises(SealedLedgerError):
            assert_not_sealed_ledger(p)
        with pytest.raises(SealedLedgerError):
            open_ledger_append(p)
        assert not p.exists()
    # 缺省 open_ledger_append 指向 phase26 封存账 → 同样被拒
    with pytest.raises(SealedLedgerError):
        open_ledger_append()
    assert list(tmp_path.rglob("ledger.jsonl")) == []


def test_production_default_sealed_paths_rejected_readonly(monkeypatch):
    for env_name in ("SIMPRAXIS_PHASE1_ROOT", "SIMPRAXIS_PHASE2_ROOT",
                     "SIMPRAXIS_PHASE25_ROOT", "SIMPRAXIS_PHASE26_ROOT",
                     "SIMPRAXIS_PHASE27_ROOT", "SIMPRAXIS_PHASE281_ROOT"):
        monkeypatch.delenv(env_name, raising=False)
    p1 = rp.phase1_ledger_path()
    assert str(p1).startswith("/mnt/artifacts/simpraxis/")
    with pytest.raises(SealedLedgerError):
        open_ledger_append(p1)
    # 生产路径尝试写必须在 mkdir/open 之前被拒（不产生任何写）
    with pytest.raises(SealedLedgerError):
        open_ledger_append(Path(
            "/mnt/artifacts/simpraxis/phase25/quota/ledger.jsonl"))


def _live_doc_for_guards(root: Path, rel: str = "evidence/media/pic.png"):
    med = root / rel
    med.parent.mkdir(parents=True, exist_ok=True)
    med.write_bytes(b"\x89PNG\r\n\x1a\nframe")
    import hashlib
    return {
        "schema": "simpraxis.product.live_result.v1", "task_id": "t1",
        "delivery_format_version": 2, "status": "accepted",
        "answer": "合成答案", "headline": "合成",
        "qualification": "未声明主张（本单不构成复现主张）",
        "limits": [], "unknowns": [], "rerun_entry": "echo ok",
        "media": [{"id": "ev-media", "kind": "image",
                   "source_rel": "pic.png", "evidence_rel": rel,
                   "path": str(med), "bytes": med.stat().st_size,
                   "sha256": hashlib.sha256(med.read_bytes()).hexdigest(),
                   "caption": "图", "what_it_shows": "帧"}],
        "candidates": [],
        "claims": [],
        "aggregate_summary": {"schema": "simpraxis.product.aggregate.v1",
                              "n_episodes_total": 1,
                              "conditions": [],
                              "denominators": {"overall_main": 1}}}


def test_product_paths_do_not_touch_old_default_dirs(monkeypatch, tmp_path):
    old = tmp_path / "old_roots"
    for env_name in ("SIMPRAXIS_PHASE1_ROOT", "SIMPRAXIS_PHASE2_ROOT",
                     "SIMPRAXIS_PHASE25_ROOT", "SIMPRAXIS_PHASE26_ROOT",
                     "SIMPRAXIS_PHASE27_ROOT", "SIMPRAXIS_PHASE281_ROOT",
                     "SIMPRAXIS_GATEWAY_STATE"):
        monkeypatch.setenv(env_name, str(old / env_name.lower()))
    monkeypatch.setenv("SIMPRAXIS_DATA_ROOT", str(old / "data"))
    monkeypatch.setenv("KB_ROOT", str(old / "kb"))
    from orchestrator.feishu_gateway import store as fstore

    def _boom(*_a, **_kw):
        raise AssertionError("产品代码不得构造 PendingStore（默认旧库）")

    monkeypatch.setattr(fstore.PendingStore, "__init__", _boom)
    assert fstore.default_db_path() == (
        old / "simpraxis_phase1_root" / "state" / "pending_gates.db")
    from orchestrator.product import report_render as rr
    root = tmp_path / "task_root"
    out = tmp_path / "fresh_out"
    res = rr.write_report(_live_doc_for_guards(root), task_dir=root,
                          out_path=out / "report.html")
    assert res["evidence_ok"] is True
    assert not old.exists() or list(old.rglob("*")) == [] or all(
        p.is_dir() for p in old.rglob("*"))
    assert not (old / "simpraxis_phase1_root" / "state"
                / "pending_gates.db").exists()
    assert not (old / "simpraxis_phase26_root" / "watchdog").exists()
    assert not (old / "simpraxis_phase2_root" / "recall").exists()
    created = sorted(p.name for p in out.iterdir())
    assert created == ["report.html", "report_external.html"]


def test_render_zero_network_zero_feishu_send(monkeypatch, tmp_path):
    calls: list[str] = []

    def _deny_socket(*a, **kw):
        calls.append("socket")
        raise AssertionError("禁止网络访问")

    monkeypatch.setattr(socket, "create_connection", _deny_socket)
    monkeypatch.setattr(urllib.request, "urlopen", _deny_socket)
    try:
        import requests
        monkeypatch.setattr(requests.Session, "request", _deny_socket)
    except Exception:
        requests = None
    from orchestrator.feishu_gateway import client as fclient
    for meth in ("_post_json", "_post_multipart", "send_media", "send_text",
                 "send_video_native", "upload_file", "upload_image"):
        if hasattr(fclient.FeishuGateway, meth):
            monkeypatch.setattr(
                fclient.FeishuGateway, meth,
                lambda *a, _m=meth, **kw: calls.append(f"feishu:{_m}"))
    monkeypatch.setattr(fclient.requests, "post",
                        lambda *a, **kw: calls.append("feishu:requests.post"))
    from orchestrator.product import report_render as rr
    root = tmp_path / "task_root"
    out = tmp_path / "out"
    res = rr.write_report(_live_doc_for_guards(root), task_dir=root,
                          out_path=out / "report.html")
    assert res["evidence_ok"] is True
    assert calls == []
    for banned in ("FeishuGateway", "QuotaLedger", "VectorEngine",
                   "build_card_payload", "render_card_preview",
                   "render_candidates"):
        assert not hasattr(rr, banned)


def test_product_import_does_not_pull_old_engines():
    """子进程隔离导入：只载入 product 模块，不牵连旧网关/KB 摄入模块。"""
    import subprocess
    code = (
        "import sys; sys.path.insert(0, %r); "
        "import orchestrator.product.report_render, "
        "orchestrator.product.evidence_check, "
        "orchestrator.product.delivery_format, "
        "orchestrator.product.delivery_host, "
        "orchestrator.product.result_schema, "
        "orchestrator.product.sanitize, "
        "orchestrator.product.config, "
        "orchestrator.product.errors, "
        "orchestrator.product.question_bank, "
        "orchestrator.product.task_store, "
        "orchestrator.product.gate1, "
        "orchestrator.product.budget, "
        "orchestrator.product.session_meter, "
        "orchestrator.product.isolation, "
        "orchestrator.product.watchdog_adapter, "
        "orchestrator.product.session_adapter, "
        "orchestrator.product.retrieval, "
        "orchestrator.product.host_verify, "
        "orchestrator.product.writer, "
        "orchestrator.product.usage, "
        "orchestrator.product.feishu_offline, "
        "orchestrator.product.toy_task, "
        "orchestrator.product.worker, "
        "orchestrator.product.toy_pipeline, "
        "orchestrator.product.migration, "
        "orchestrator.product.session_launch, "
        "orchestrator.product.cli; "
        "bad=[m for m in sys.modules if m.startswith(("
        "'orchestrator.feishu_gateway', 'memory_flywheel', "
        "'orchestrator.gateway', 'orchestrator.graph'))]; "
        "assert not bad, bad"
    ) % str(PRODUCT_DIR.parents[1])
    r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def test_evidence_check_cannot_escape_root(tmp_path):
    import hashlib
    from orchestrator.product import evidence_check as EC
    root = tmp_path / "root"
    (root / "evidence" / "media").mkdir(parents=True)
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"outside")
    doc = _live_doc_for_guards(root, rel="../outside.bin")
    doc["media"][0]["sha256"] = hashlib.sha256(b"outside").hexdigest()
    rep = EC.verify_live_result(doc, root)
    assert rep.ok is False
    assert "ev-media" in rep.missing_ids
    assert rep.by_id()["ev-media"].detail.startswith("路径越界")
