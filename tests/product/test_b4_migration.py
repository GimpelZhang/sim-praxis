"""B4 T8.1/T8.2：迁移清单、双包、恢复五项校验与篡改/回读负控（AC21 产品面）。"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from orchestrator.product.errors import ProductError
from orchestrator.product import migration as M


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _env_info() -> dict:
    return {
        "python": "3.10.12",
        "pins": {
            "mujoco": "3.15.0", "numpy": "1.26.4", "torch": "2.4.1+cu124",
            "lancedb": "0.40.0", "fastembed": "0.9.0",
            "langgraph": "0.2.28", "lark-oapi": "1.7.4",
            "pytest": "9.1.1", "PyYAML": "6.0.3", "trimesh": "5.1.1",
        },
    }


def _make_kb(tmp_path: Path):
    kb = tmp_path / "kb"
    (kb / "knowledge" / "sub").mkdir(parents=True)
    (kb / "knowledge" / "a.md").write_text("# A\nhello\n", encoding="utf-8")
    (kb / "knowledge" / "sub" / "b.md").write_text("# B\nworld\n",
                                                   encoding="utf-8")
    sol = kb / "solutions" / "track1_tools" / "01_demo"
    sol.mkdir(parents=True)
    (sol / "manifest.yaml").write_text(
        "schema: simpraxis.solution_manifest.v1\n"
        "id: demo\ntitle: Demo\ntoolchain: demo\n"
        "applicable_conditions: 演示适用条件\n"
        "files:\n  - path: demo.py\n", encoding="utf-8")
    (sol / "demo.py").write_text("print('demo')\n", encoding="utf-8")
    sk = kb / "skills"
    (sk / "demo").mkdir(parents=True)
    skill_py = sk / "demo" / "tool.py"
    skill_py.write_text("def clamp(x):\n    return x\n", encoding="utf-8")
    manifest = {
        "schema": "simpraxis.skills_manifest.v1",
        "skills": [{
            "name": "demo.tool", "relpath": "skills/demo/tool.py",
            "sha256": _sha(skill_py.read_bytes()),
            "entry": ["clamp"],
            "requires": {"python": ">=3.10", "numpy": "==1.26.4"},
            "provenance": {"kind": "new", "source": None, "evidence": "x"},
        }],
        "packages": [],
    }
    import yaml
    (sk / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "requirements.lock").write_text(
        "numpy==1.26.4\n", encoding="utf-8")
    return kb, repo


def _copy_public_payload(kb: Path, repo: Path, payload: Path) -> None:
    dest = payload / "public"
    for sub in ("knowledge", "solutions", "skills"):
        shutil.copytree(kb / sub, dest / sub)
    (dest / "requirements.lock").write_bytes(
        (repo / "requirements.lock").read_bytes())


def _build_public(tmp_path: Path):
    kb, repo = _make_kb(tmp_path)
    env = _env_info()
    mf = M.build_public_manifest(
        kb_root=kb, repo_root=repo, kb_commit="f317bd2", engine_commit="bb3b23c",
        external_repositories=[{
            "name": "real2worlds2real-repro",
            "url": "https://github.com/GimpelZhang/real2worlds2real-repro.git",
            "commit": "966f914", "license": "Apache-2.0",
            "bundled": False,
            "resolution": "git clone + git checkout <commit>"}],
        env_info=env)
    payload = tmp_path / "payload"
    _copy_public_payload(kb, repo, payload)
    mp, _side = M.write_manifest_with_digest(mf, tmp_path / "m" /
                                             "public_manifest.json")
    return mf, mp, payload, env


def test_public_manifest_build_and_clean_assertion(tmp_path):
    mf, mp, payload, env = _build_public(tmp_path)
    assert mf["schema"] == M.MANIFEST_SCHEMA
    assert mf["distribution"] == "public"
    assert mf["summary"]["documents"] == 2
    assert mf["summary"]["solution_manifests"] == 1
    assert mf["summary"]["skills"] == 1
    kinds = {it["kind"] for it in mf["items"]}
    assert {"document", "solution_manifest", "skills_manifest",
            "skill", "environment"} <= kinds
    assert mf["index_rebuild"]["vector_dim"] == 768
    assert mf["index_rebuild"]["index_files_carried"] is False
    assert mf["environment"]["venv_payload"] is False
    text = json.dumps(mf, ensure_ascii=False)
    assert "/home/" not in text and "/mnt/" not in text
    assert "ANTHROPIC_" not in text and "private-signed" not in text
    M.assert_public_manifest_clean(mf)


def test_public_restore_five_checks_and_materialize(tmp_path):
    _mf, mp, payload, env = _build_public(tmp_path)
    dest = tmp_path / "restored"
    rec = M.restore_package(
        mp, payload_roots={"public": payload / "public"}, dest_root=dest,
        authorized_private=False, env_info=env)
    assert rec["schema"] == M.RESTORE_SCHEMA
    assert rec["checks"] == {"hash": True, "version": True,
                             "dimension": True, "visibility": True,
                             "dependencies": True}
    assert rec["items_restored"] == rec["items_checked"]
    assert (dest / "public" / "knowledge" / "a.md").read_text(
        encoding="utf-8") == "# A\nhello\n"
    assert (dest / "public" / "skills" / "demo" / "tool.py").is_file()
    assert (dest / "restore_receipt.json").is_file()
    rr = json.loads((dest / "restore_receipt.json").read_text(encoding="utf-8"))
    assert rr["manifest_sha256"] == M._sha_file(mp)


def test_tamper_one_byte_rejected(tmp_path):
    _mf, mp, payload, env = _build_public(tmp_path)
    raw = mp.read_bytes()
    tampered = bytearray(raw)
    tampered[len(tampered) // 2] ^= 1
    mp.write_bytes(bytes(tampered))
    with pytest.raises(ProductError) as ei:
        M.restore_package(mp, payload_roots={"public": payload / "public"},
                          dest_root=tmp_path / "r", env_info=env)
    assert ei.value.code == "MANIFEST_DIGEST_MISMATCH"


def test_missing_asset_rejected(tmp_path):
    mf, mp, payload, env = _build_public(tmp_path)
    (payload / "public" / "knowledge" / "sub" / "b.md").unlink()
    with pytest.raises(ProductError) as ei:
        M.restore_package(mp, payload_roots={"public": payload / "public"},
                          dest_root=tmp_path / "r", env_info=env)
    assert ei.value.code == "ASSET_MISSING"


def test_unlicensed_item_rejected(tmp_path):
    mf, mp, payload, env = _build_public(tmp_path)
    mf2 = json.loads(json.dumps(mf))
    mf2["items"][0]["license"] = "unknown-license"
    mp2, _ = M.write_manifest_with_digest(mf2, tmp_path / "m" /
                                          "bad_license.json")
    with pytest.raises(ProductError) as ei:
        M.restore_package(mp2, payload_roots={"public": payload / "public"},
                          dest_root=tmp_path / "r", env_info=env)
    assert ei.value.code == "LICENSE_NOT_AUTHORIZED"


def test_dimension_mismatch_rejected(tmp_path):
    mf, mp, payload, env = _build_public(tmp_path)
    mf2 = json.loads(json.dumps(mf))
    mf2["index_rebuild"]["vector_dim"] = 512
    mp2, _ = M.write_manifest_with_digest(mf2, tmp_path / "m" /
                                          "bad_dim.json")
    with pytest.raises(ProductError) as ei:
        M.restore_package(mp2, payload_roots={"public": payload / "public"},
                          dest_root=tmp_path / "r", env_info=env)
    assert ei.value.code == "DIMENSION_MISMATCH"


def test_dependency_mismatch_and_missing_rejected(tmp_path):
    _mf, mp, payload, env = _build_public(tmp_path)
    bad_env = json.loads(json.dumps(env))
    bad_env["pins"]["numpy"] = "1.24.0"
    with pytest.raises(ProductError) as ei:
        M.restore_package(mp, payload_roots={"public": payload / "public"},
                          dest_root=tmp_path / "r", env_info=bad_env)
    assert ei.value.code == "DEPENDENCY_VERSION_MISMATCH"
    with pytest.raises(ProductError) as ei2:
        M.restore_package(mp, payload_roots={"public": payload / "public"},
                          dest_root=tmp_path / "r", env_info=None)
    assert ei2.value.code == "DEPENDENCY_ENV_REQUIRED"
    # 物品间依赖缺失
    mf2 = json.loads(mp.read_text(encoding="utf-8"))
    mf2["items"][0]["depends_on"] = ["skill:not-present"]
    mp2, _ = M.write_manifest_with_digest(mf2, tmp_path / "m" /
                                          "bad_dep.json")
    with pytest.raises(ProductError) as ei3:
        M.restore_package(mp2, payload_roots={"public": payload / "public"},
                          dest_root=tmp_path / "r", env_info=env)
    assert ei3.value.code == "DEPENDENCY_MISSING"


def test_path_dependency_original_dir_rejected(tmp_path):
    mf, mp, payload, env = _build_public(tmp_path)
    mf2 = json.loads(json.dumps(mf))
    mf2["items"][0]["payload_relpath"] = "/home/vipuser/sim-praxis/README.md"
    mp2, _ = M.write_manifest_with_digest(mf2, tmp_path / "m" /
                                          "bad_abs.json")
    with pytest.raises(ProductError) as ei:
        M.restore_package(mp2, payload_roots={"public": payload / "public"},
                          dest_root=tmp_path / "r", env_info=env)
    assert ei.value.code == "PATH_DEPENDENCY_FORBIDDEN"


def test_readback_via_symlink_rejected(tmp_path):
    mf, mp, payload, env = _build_public(tmp_path)
    target = Path("/home/vipuser/sim-praxis/README.md")
    assert target.is_file()
    link = payload / "public" / "knowledge" / "evil.md"
    link.symlink_to(target)
    mf2 = json.loads(json.dumps(mf))
    for it in mf2["items"]:
        if it["id"] == "doc:knowledge/evil.md":
            break
    else:
        it = {"id": "doc:knowledge/evil.md", "kind": "document",
              "logical_ref": "kb:knowledge/evil.md",
              "source_root": "public",
              "payload_relpath": "knowledge/evil.md",
              "sha256": _sha(target.read_bytes()),
              "size_bytes": target.stat().st_size,
              "version": "kb@f317bd2", "applicable": "x",
              "license": "Apache-2.0", "visibility": "public",
              "depends_on": []}
        mf2["items"].append(it)
    mp2, _ = M.write_manifest_with_digest(mf2, tmp_path / "m" /
                                          "bad_link.json")
    with pytest.raises(ProductError) as ei:
        M.restore_package(mp2, payload_roots={"public": payload / "public"},
                          dest_root=tmp_path / "r", env_info=env)
    assert ei.value.code == "READBACK_FORBIDDEN"


def test_public_manifest_rejects_private_or_credentials(tmp_path):
    mf, _mp, _payload, _env = _build_public(tmp_path)
    bad = json.loads(json.dumps(mf))
    bad["items"][0]["visibility"] = "private"
    with pytest.raises(ProductError) as ei:
        M.assert_public_manifest_clean(bad)
    assert ei.value.code == "PUBLIC_MANIFEST_LEAK"
    bad2 = json.loads(json.dumps(mf))
    bad2["items"][0]["logical_ref"] = "/home/vipuser/secret.md"
    with pytest.raises(ProductError) as ei2:
        M.assert_public_manifest_clean(bad2)
    assert ei2.value.code == "PUBLIC_MANIFEST_LEAK"


def test_private_manifest_license_only_and_authorized_restore(tmp_path):
    root = tmp_path / "product"
    v = root / "versions" / "v0002"
    (v / "signed").mkdir(parents=True)
    body = "# private asset\nsecret body\n"
    (v / "signed" / "X-1.md").write_text(body, encoding="utf-8")
    sha = _sha(body.encode("utf-8"))
    cur = {"version": 2, "version_name": "v0002",
           "version_dir": "versions/v0002",
           "items": [{
               "id": "X-1", "relpath": "signed/X-1.md", "sha256": sha,
               "version": "abc123def456", "title": "X",
               "applicable": "cond", "license": "private-signed",
               "target_scope": "private_kb",
               "candidate_digest": "cd" * 32,
               "approval_digest": "ad" * 32,
               "recorded_at_iso": "2026-12-19T00:00:00Z"}]}
    (root / "current.json").write_text(json.dumps(cur), encoding="utf-8")
    (v / "signed_manifest.json").write_text(json.dumps(
        {"schema": "simpraxis.product.signed_manifest.v1",
         "version": "v0002", "items": cur["items"]}), encoding="utf-8")
    (v / "index.json").write_text("{}", encoding="utf-8")
    (root / "receipts.jsonl").write_text(json.dumps({
        "receipt_id": "kbr-1", "candidate_id": "X-1", "version": "v0002",
        "created_at_iso": "2026-12-19T00:00:00Z"}) + "\n", encoding="utf-8")
    pm = M.build_private_manifest(product_root=root)
    assert pm["distribution"] == "authorized_private"
    asset = [it for it in pm["items"] if it["kind"] == "private_asset"][0]
    assert asset["acquisition"]["mode"] == "license_only"
    assert asset["acquisition"]["bundled"] is False
    assert asset["nondistributable"] is True
    assert asset["license"] == "private-signed"
    assert asset["visibility"] == "private"
    assert "/home/" not in json.dumps(pm) and "/mnt/" not in json.dumps(pm)
    assert pm["approval_references"][0]["receipt_id"] == "kbr-1"
    mp, _ = M.write_manifest_with_digest(pm, tmp_path / "m" /
                                         "private_manifest.json")
    # 私有清单仍须声明与公开相同的五检查 context（environment/index_rebuild）
    pm2 = dict(pm)
    # 公开/私有共用 index_rebuild/environment 契约；私有清单构建时补齐
    assert "index_rebuild" in pm2 and "environment" in pm2
    # 未授权不得恢复
    payload_private = tmp_path / "payload_private"
    shutil.copytree(root, payload_private / "product")
    # 私有 payload 结构：product/current.json 与 product/versions/...
    with pytest.raises(ProductError) as ei:
        M.restore_package(mp, payload_roots={"private": payload_private},
                          dest_root=tmp_path / "rp",
                          authorized_private=False, env_info=_env_info())
    assert ei.value.code == "VISIBILITY_NOT_AUTHORIZED"
    rec = M.restore_package(mp, payload_roots={"private": payload_private},
                            dest_root=tmp_path / "rp",
                            authorized_private=True, env_info=_env_info())
    assert rec["distribution"] == "authorized_private"
    assert (tmp_path / "rp" / "private" / "product" / "versions" / "v0002"
            / "signed" / "X-1.md").read_text(encoding="utf-8") == body


def test_permission_error_rejected_with_clear_code(tmp_path):
    _mf, mp, payload, env = _build_public(tmp_path)
    victim = payload / "public" / "knowledge" / "a.md"
    victim.chmod(0o000)
    try:
        with pytest.raises(ProductError) as ei:
            M.restore_package(mp, payload_roots={"public": payload / "public"},
                              dest_root=tmp_path / "r", env_info=env)
        assert ei.value.code == "ASSET_UNREADABLE"
    finally:
        victim.chmod(0o600)


def _write_private_fixture(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    from orchestrator.product.writer_core import (
        ProductionWriterAdapter, candidate_summary_digest)
    adapter = ProductionWriterAdapter(root, private_kb_root=root.parent)

    def _approval(cand, did):
        return {
            "schema": "simpraxis.product.kb_approval.v1",
            "kb_state": "已签收，待入库",
            "candidate_digest": cand["candidate_version_digest"],
            "target_scope": "private_kb", "approver_id": "fixture:r",
            "decision_id": did,
            "signoff_receipt": {
                "schema": "simpraxis.product.signoff_receipt.v1",
                "decision_id": did, "approver_id": "fixture:r",
                "candidate_digest": cand["candidate_version_digest"],
                "candidate_summary_digest": candidate_summary_digest(cand),
                "purpose": "private_kb_signoff",
                "visibility_scope": "private"}}

    def _cand(cid, files=None, content="# doc\nbody\n"):
        files = files or []
        body = {"id": cid, "title": cid, "problem": "p", "approach": "a",
                "applicable_conditions": "c", "failed_attempts": "f",
                "limitations": "l", "content": content, "entry": "",
                "files": [{"relpath": f["relpath"], "sha256": f["sha256"],
                           "text_sha256": hashlib.sha256(f["text"].encode()).hexdigest()}
                          for f in files]}
        dig = hashlib.sha256(M._canon(body).encode()).hexdigest()
        return {"id": cid, "kind": "solution_package" if files else "doc",
                "title": cid, "problem": "p", "approach": "a",
                "applicable_conditions": "c", "failed_attempts": "f",
                "limitations": "l", "content": content,
                "entry": files[0]["relpath"] if files else "",
                "files": files, "candidate_version_digest": dig}

    f1 = {"relpath": "run.py", "text": "print('iso')\n"}
    f2 = {"relpath": "lib/helper.py", "text": "X = 1\n"}
    for f in (f1, f2):
        f["sha256"] = hashlib.sha256(f["text"].encode()).hexdigest()
    pkg = _cand("iso-pkg", [f1, f2])
    adapter.deliver(pkg, _approval(pkg, "d1"))
    note = _cand("iso-note", content="# note\n")
    adapter.deliver(note, _approval(note, "d2"))
    adapter.revoke(candidate_id="iso-note", reason="fixture revoke")
    # 注意：此处不再交付新项，current 仍列 iso-note，但撤销清单必须使其不入包
    return adapter


def test_private_manifest_includes_package_files_and_excludes_revoked(tmp_path):
    root = tmp_path / "privproot"
    _write_private_fixture(root)
    pm = M.build_private_manifest(product_root=root)
    ids = {it["id"] for it in pm["items"]}
    assert "private:iso-pkg" in ids
    assert "private_file:iso-pkg:packages/iso-pkg/run.py" in ids
    assert "private_file:iso-pkg:packages/iso-pkg/lib/helper.py" in ids
    assert "private:iso-note" not in ids
    assert pm["summary"]["revoked_excluded"] == 1
    assert pm["summary"]["private_package_files"] == 2
    assert "approval:revocations.json" in ids
    # 恢复：包文件逐件恢复 0600，撤销项不复活，撤销文件随包可读
    payload = tmp_path / "payload_private"
    shutil.copytree(root, payload / "product")
    mp, _ = M.write_manifest_with_digest(pm, tmp_path / "m" /
                                         "private_manifest.json")
    rec = M.restore_package(mp, payload_roots={"private": payload},
                            dest_root=tmp_path / "restored",
                            authorized_private=True, env_info=_env_info())
    assert rec["items_restored"] == rec["items_checked"]
    vdir = tmp_path / "restored" / "private" / "product" / "versions"
    vname = (root / "current.json").read_text(encoding="utf-8")
    import json as _json
    vname = _json.loads(vname)["version_name"]
    run_py = vdir / vname / "packages" / "iso-pkg" / "run.py"
    assert run_py.is_file() and run_py.stat().st_mode & 0o777 == 0o600
    assert run_py.read_text(encoding="utf-8") == "print('iso')\n"
    restored_priv = tmp_path / "restored" / "private" / "product"
    assert (restored_priv / "revocations.json").is_file()
    # 缺包文件 → 清单构建即拒
    (root / "versions" / vname / "packages" / "iso-pkg" / "run.py").unlink()
    with pytest.raises(ProductError) as ei:
        M.build_private_manifest(product_root=root)
    assert ei.value.code == "ASSET_MISSING"
