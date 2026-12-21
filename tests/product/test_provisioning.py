"""T7 资源预置包络：来源/上限/磁盘底线/许可/清理守卫/审计（离线 fixture）。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.provisioning import (
    GIB, HARD_DISK_FLOOR_BYTES, ProvisioningEnvelope, ensure_platform_ready,
    envelope_from_config)


def _env(tmp_path: Path, **kw) -> ProvisioningEnvelope:
    return ProvisioningEnvelope(tmp_path / "root", **kw)


def test_default_envelope_sources_limits_and_whitelist(tmp_path):
    e = _env(tmp_path)
    d = e.to_dict()
    assert d["allowed_hosts"] == ["hf-mirror.com"]
    assert d["min_free_bytes"] == 20 * GIB
    assert d["max_batch_download_bytes"] == 10 * GIB
    assert "apache-2.0" in d["open_licenses"]
    assert e.check_source("https://hf-mirror.com/models/x") == "hf-mirror.com"
    assert e.check_source("hf-mirror.com") == "hf-mirror.com"
    for bad in ("https://huggingface.co/x", "https://evil.example/x",
                "http://hf-mirror.com/x", "https://*.example.com/x",
                "ftp://hf-mirror.com/x"):
        with pytest.raises(ProductError) as ei:
            e.check_source(bad)
        assert ei.value.code in ("PROVISIONING_SOURCE_DENIED",
                                 "PROVISIONING_SOURCE_INVALID")
    e2 = _env(tmp_path, allowed_sources=["hf-mirror",
                                         "https://download.pytorch.org/whl"])
    assert "download.pytorch.org" in e2.allowed_hosts
    with pytest.raises(ProductError) as ei2:
        _env(tmp_path, allowed_sources=["*"])
    assert ei2.value.code == "PROVISIONING_SOURCE_INVALID"


def test_config_validation_rejects_out_of_boundary_config(tmp_path):
    root = tmp_path / "prod"
    ok = ProductConfig(root=root, provisioning={
        "allowed_sources": ["hf-mirror", "mirrors.aliyun.com"],
        "max_batch_download_bytes": 2 * GIB,
        "min_free_bytes": 25 * GIB,
        "cleanup_roots": ["cache", "tmp"],
        "download_root": "cache/downloads",
    })
    ok.validate()
    assert ok.to_dict()["provisioning"]["max_batch_download_bytes"] == 2 * GIB
    cfg2 = ProductConfig.from_dict(ok.to_dict())
    assert cfg2.provisioning == ok.provisioning
    for bad, code in [
        ({"allow_restricted_licenses": True},
         "PROVISIONING_RESTRICTED_NEEDS_APPROVAL"),
        ({"min_free_bytes": 10 * GIB}, "PROVISIONING_DISK_FLOOR_INVALID"),
        ({"max_batch_download_bytes": 0}, "PROVISIONING_CONFIG_INVALID"),
        ({"cleanup_roots": ["../evil"]}, "PROVISIONING_PATH_INVALID"),
        ({"cleanup_roots": [str(tmp_path / "outside_cache")]},
         "PROVISIONING_PATH_OUTSIDE_ROOT"),
        ({"cleanup_roots": ["/etc"]}, "PROVISIONING_PATH_FORBIDDEN"),
        ({"task_owned_roots": ["/mnt/artifacts/embodied-kb/data"]},
         "PROVISIONING_PATH_FORBIDDEN"),
        ({"task_owned_roots": ["/home/vipuser/sim-praxis"]},
         "PROVISIONING_PATH_FORBIDDEN"),
        ({"mystery_key": 1}, "PROVISIONING_CONFIG_INVALID"),
    ]:
        with pytest.raises(ProductError) as ei:
            ProductConfig(root=root, provisioning=bad).validate()
        assert ei.value.code == code, (bad, ei.value.code, ei.value.detail)


def test_evaluate_download_batch_boundaries(tmp_path):
    e = _env(tmp_path, max_batch_download_bytes=1000,
             min_free_bytes=HARD_DISK_FLOOR_BYTES)
    item = {"name": "w.bin", "url": "https://hf-mirror.com/w.bin",
            "bytes": 400, "license": "apache-2.0"}
    plan = e.evaluate_download_batch([item], free_bytes=HARD_DISK_FLOOR_BYTES + 500)
    assert plan["status"] == "within_envelope" and plan["auto_approved"] is True
    assert plan["total_bytes"] == 400
    # 单批上限
    with pytest.raises(ProductError) as ei:
        e.evaluate_download_batch(
            [item, dict(item, name="w2.bin", bytes=700)],
            free_bytes=50 * GIB)
    assert ei.value.code == "PROVISIONING_BATCH_CAP_EXCEEDED"
    # 磁盘底线
    with pytest.raises(ProductError) as ei2:
        e.evaluate_download_batch([item], free_bytes=HARD_DISK_FLOOR_BYTES + 399)
    assert ei2.value.code == "PROVISIONING_DISK_FLOOR"
    # 受限/未知许可仍请示
    for lic in ("llama-3-community", "unknown", ""):
        with pytest.raises(ProductError) as ei3:
            e.evaluate_download_batch(
                [dict(item, license=lic)], free_bytes=50 * GIB)
        assert ei3.value.code == "PROVISIONING_LICENSE_RESTRICTED"
    # 非白名单来源
    with pytest.raises(ProductError) as ei4:
        e.evaluate_download_batch(
            [dict(item, url="https://example.org/w.bin")], free_bytes=50 * GIB)
    assert ei4.value.code == "PROVISIONING_SOURCE_DENIED"
    # 路径越界
    with pytest.raises(ProductError) as ei5:
        e.evaluate_download_batch(
            [dict(item, dest_rel="../escape")], free_bytes=50 * GIB)
    assert ei5.value.code == "PROVISIONING_PATH_INVALID"


def test_apply_download_batch_fixture_audit_and_failure(tmp_path):
    e = _env(tmp_path)
    payload = b"x" * 128
    item = {"name": "sub/model.bin", "url": "https://hf-mirror.com/m",
            "bytes": 128, "license": "apache-2.0",
            "sha256": hashlib.sha256(payload).hexdigest()}

    def fetcher(it, dest):
        dest.write_bytes(payload)
        return len(payload)

    rec = e.apply_download_batch([item], fetcher, free_bytes=50 * GIB)
    assert rec["status"] == "applied" and rec["total_bytes_actual"] == 128
    out = e.download_root / "sub" / "model.bin"
    assert out.read_bytes() == payload
    lines = [json.loads(x) for x in e.audit_log.read_text().splitlines()]
    assert lines[-1]["action"] == "download_batch"
    assert lines[-1]["status"] == "applied"
    assert lines[-1]["items"][0]["sha256"] == item["sha256"]

    # 大小不符 / sha 不符 / fetcher 抛错 → 拒绝并写失败审计
    with pytest.raises(ProductError) as ei:
        e.apply_download_batch(
            [dict(item, name="big.bin", bytes=64)],
            lambda it, d: d.write_bytes(payload), free_bytes=50 * GIB)
    assert ei.value.code == "PROVISIONING_DOWNLOAD_SIZE_MISMATCH"
    with pytest.raises(ProductError) as ei2:
        e.apply_download_batch(
            [dict(item, name="badsha.bin", sha256="0" * 64)],
            lambda it, d: d.write_bytes(payload), free_bytes=50 * GIB)
    assert ei2.value.code == "PROVISIONING_DOWNLOAD_SHA_MISMATCH"

    def boom(it, d):
        raise RuntimeError("net down")

    with pytest.raises(RuntimeError):
        e.apply_download_batch(
            [dict(item, name="boom.bin")], boom, free_bytes=50 * GIB)
    lines2 = [json.loads(x) for x in e.audit_log.read_text().splitlines()]
    assert lines2[-1]["status"] == "failed" and "net down" in lines2[-1]["error"]


def test_cleanup_ls_before_rm_audit_and_guard_rejections(tmp_path):
    root = tmp_path / "root"
    cache = root / "cache"
    sub = cache / "job1"
    sub.mkdir(parents=True)
    (sub / "a.tmp").write_bytes(b"12345")
    (sub / "b.tmp").write_bytes(b"678")
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("keep", encoding="utf-8")
    e = ProvisioningEnvelope(root)
    # 越界/通配/根自身/相对段/符号链接全部拒绝
    for bad, code in [
        (str(sub / "*"), "PROVISIONING_PATH_INVALID"),
        (str(cache), "PROVISIONING_PATH_FORBIDDEN"),
        (str(other), "PROVISIONING_PATH_FORBIDDEN"),
        (str(root), "PROVISIONING_PATH_FORBIDDEN"),
        (str(root / "cache" / ".." / "other"), "PROVISIONING_PATH_INVALID"),
    ]:
        with pytest.raises(ProductError) as ei:
            e.cleanup_task_paths([bad], apply=True)
        assert ei.value.code == code, (bad, ei.value.code)
    link = cache / "link_out"
    link.symlink_to(other)
    with pytest.raises(ProductError) as ei2:
        e.cleanup_task_paths([str(link)], apply=True)
    assert ei2.value.code == "PROVISIONING_PATH_SYMLINK"
    assert (other / "keep.txt").is_file()

    # dry-run 只 ls + 审计，不删除
    plan = e.cleanup_task_paths([str(sub)], apply=False)
    assert plan["applied"] is False and plan["total_bytes"] == 8
    assert (sub / "a.tmp").is_file()
    lines = [json.loads(x) for x in e.audit_log.read_text().splitlines()]
    assert lines[-1]["action"] == "cleanup_plan"
    listed = lines[-1]["targets"][0]["listing"]
    assert any(e["path"].endswith("a.tmp") for e in listed)
    # 真删：先 listed 审计，后 applied 审计；路径消失；他方文件不动
    res = e.cleanup_task_paths([str(sub)], apply=True)
    assert res["applied"] is True and not sub.exists()
    assert (other / "keep.txt").is_file()
    lines2 = [json.loads(x) for x in e.audit_log.read_text().splitlines()]
    assert [l["action"] for l in lines2[-2:]] == ["cleanup", "cleanup"]
    assert [l["status"] for l in lines2[-2:]] == ["listed", "applied"]
    # 缺失路径安全跳过
    miss = e.cleanup_task_paths([str(cache / "not_there")], apply=True)
    assert miss["missing"] and miss["applied"] is True


def test_ensure_platform_ready_auto_provisions_within_envelope(tmp_path):
    root = tmp_path / "root"
    src = root / "cache_src"
    manifest = root / "manifest.json"
    prof = tmp_path / "profile.json"
    prof.write_text(json.dumps({
        "schema": "simpraxis.product.platform_profile.v1",
        "profile_id": "fixture_auto", "image": "fixture/image:1",
        "readonly_mounts": [{"source": str(src), "target": "/opt/cache",
                             "manifest": str(manifest)}],
        "writable_mounts": [{"key": "home", "target": "/home/runner"}],
    }), encoding="utf-8")
    body = b"model-bytes-1234"
    man_bytes = json.dumps({
        "schema": "simpraxis.product.platform_cache_manifest.v1",
        "files": [{"relpath": "m.bin", "bytes": len(body),
                   "sha256": hashlib.sha256(body).hexdigest()}],
        "generated_utc": "2026-12-21T00:00:00Z"}).encode("utf-8")
    e = ProvisioningEnvelope(root, download_root="cache/prov")
    items = [
        {"name": "m.bin", "url": "https://hf-mirror.com/m.bin",
         "bytes": len(body), "license": "apache-2.0"},
        {"name": "manifest.json", "url": "https://hf-mirror.com/manifest.json",
         "bytes": len(man_bytes), "license": "apache-2.0"},
    ]
    calls: list[str] = []

    def fetcher(it, dest):
        calls.append(it["name"])
        if it["name"] == "m.bin":
            dest.write_bytes(body)
        else:
            dest.write_bytes(man_bytes)
        return len(dest.read_bytes())

    def install_after(dest_root: Path) -> None:
        src.mkdir(parents=True, exist_ok=True)
        (src / "m.bin").write_bytes(body)
        manifest.write_bytes(man_bytes)

    # 模拟安装后置步骤：包络下载完把文件落到平台源目录
    orig_apply = e.apply_download_batch

    def apply_and_install(*a, **k):
        rec = orig_apply(*a, **k)
        install_after(e.download_root)
        return rec

    e.apply_download_batch = apply_and_install  # type: ignore[method-assign]
    out = ensure_platform_ready(
        e, prof, plan_items=items, fetcher=fetcher,
        writable_root=tmp_path / "wr", free_bytes=50 * GIB)
    assert out["status"] == "auto_provisioned" and out["provisioned"] is True
    assert calls == ["m.bin", "manifest.json"]
    assert out["receipt"]["status"] == "applied"
    # 已就绪时不再预置
    out2 = ensure_platform_ready(
        e, prof, plan_items=items, fetcher=fetcher,
        writable_root=tmp_path / "wr", free_bytes=50 * GIB)
    assert out2["status"] == "ready" and out2["provisioned"] is False
    # 越界来源在调用 fetcher 之前拒绝
    e3 = ProvisioningEnvelope(root, download_root="cache/prov2")
    called = []
    with pytest.raises(ProductError) as ei:
        e3.apply_download_batch(
            [{"name": "x", "url": "https://huggingface.co/x", "bytes": 1,
              "license": "apache-2.0"}],
            lambda it, d: called.append(1), free_bytes=50 * GIB)
    assert ei.value.code == "PROVISIONING_SOURCE_DENIED" and called == []


def test_envelope_from_config_uses_config_values(tmp_path):
    cfg = ProductConfig(root=tmp_path / "prod", provisioning={
        "allowed_sources": ["hf-mirror", "example.com"],
        "max_batch_download_bytes": GIB,
    })
    cfg.validate()
    env = envelope_from_config(cfg)
    assert env.allowed_hosts == ("hf-mirror.com", "example.com")
    assert env.max_batch_download_bytes == GIB
