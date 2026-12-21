"""T8 迁移清单、双包与隔离恢复校验（AC21 产品面）。

* 版本化清单显式枚举：公开包（KB 内容仓 knowledge/solutions/skills、运行环境
  指纹、外部复现仓版本、索引重建说明）与授权私有包（私有签收资产与批准记录
  引用；不可分发资产仅给许可说明与获取指引，不打包本体）。
* 清单全部使用逻辑引用（无宿主绝对路径）；恢复前五项校验全过才恢复：
  哈希、版本、维度（768）、可见性、依赖。任一不符明确报错。
* 恢复只在调用方给定目标根内落盘；任何试图回读开发目录
  （引擎仓 / 原 KB 数据层 / 原内容仓）的路径解析一律拒绝。
* 旧 bundle v1（scripts/kb/bundle_kb_asset.py）不在本模块改写范围内。
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError


def _yaml():
    """延迟导入 PyYAML（T7 轻量分层：核心层导入/恢复路径不强制安装 PyYAML）。"""
    try:
        import yaml
    except Exception as exc:  # noqa: BLE001
        raise ProductError(
            "DEPENDENCY_MISSING",
            "knowledge 层缺少依赖 PyYAML==6.0.3（构建/恢复迁移清单需要）："
            f"{type(exc).__name__}: {exc}") from None
    return yaml

MANIFEST_SCHEMA = "simpraxis.product.migration_manifest.v1"
RESTORE_SCHEMA = "simpraxis.product.migration_restore.v1"

PUBLIC_LICENSES = ("Apache-2.0",)
PRIVATE_LICENSES = ("private-signed",)
REQUIRED_VECTOR_DIM = 768
EMBEDDING_MODEL = "paraphrase-multilingual-mpnet-base-v2"
REBUILD_COMMAND = "python -m memory_flywheel.scripts.ingest_kb --rebuild"

#: 开发目录原根：迁移根内任何路径都不得回读这些前缀
FORBIDDEN_DEV_PREFIXES = (
    "/home/vipuser/sim-praxis",
    "/mnt/artifacts/embodied-kb/data",
    "/home/vipuser/embodied-ai-sim-knowledge-base",
    "/home/vipuser/access",
    "/mnt/artifacts/simpraxis/phase1",
    "/mnt/artifacts/simpraxis/phase2",
)

_FORBIDDEN_PUBLIC_TOKENS = (
    "/home/", "/mnt/", "ANTHROPIC_", "ANTHROPIC_AUTH", "FEISHU_",
    "HF_TOKEN", "GITHUB_TOKEN", "private-signed", "private_kb",
    "data/product", "embodied-kb",
)

_PIN_PACKAGES = (
    "mujoco", "numpy", "torch", "lancedb", "fastembed", "langgraph",
    "lark-oapi", "pytest", "PyYAML", "trimesh",
)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: "Path | str") -> str:
    return _sha_bytes(Path(path).read_bytes())


def _canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def detect_environment() -> dict[str, Any]:
    """当前解释器/关键依赖指纹（只读；不打包 venv 本体）。"""
    pins: dict[str, str] = {}
    for name in _PIN_PACKAGES:
        try:
            pins[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            pins[name] = "MISSING"
    return {"python": sys.version.split()[0], "pins": pins}


def _check_pin_matches(env_info: Mapping[str, Any] | None) -> None:
    if env_info is None:
        raise ProductError("DEPENDENCY_ENV_REQUIRED",
                           "恢复校验需要显式环境指纹（五项校验之一）")


def _canonical_path(p: Path) -> Path:
    """路径规范化单点（测试可 monkeypatch 模拟解析结果）。"""
    return p.resolve(strict=False)


def _resolve_payload(root: Path, relpath: str, *,
                     forbidden: "tuple[str, ...]" = FORBIDDEN_DEV_PREFIXES
                     ) -> Path:
    """在 root 内解析相对 payload 路径；符号链接逃逸/回读开发目录即拒。"""
    if not isinstance(relpath, str) or not relpath or relpath.startswith("/"):
        raise ProductError("PATH_DEPENDENCY_FORBIDDEN",
                           f"禁止绝对路径依赖：{relpath!r}")
    p = Path(relpath)
    if any(part in ("..", "") for part in p.parts) or p.is_absolute():
        raise ProductError("PATH_DEPENDENCY_FORBIDDEN",
                           f"路径含越界分量：{relpath!r}")
    cand = root / p
    resolved = _canonical_path(cand)
    root_res = _canonical_path(root)
    rp = str(resolved)
    for pref in forbidden:
        if rp == pref or rp.startswith(pref + "/"):
            raise ProductError("READBACK_FORBIDDEN",
                               f"迁移根路径试图回读开发目录：{relpath!r}")
    if str(root_res) != rp and not rp.startswith(str(root_res) + "/"):
        raise ProductError("PATH_DEPENDENCY_FORBIDDEN",
                           f"路径逃出迁移根：{relpath!r}")
    return cand


def _assert_rel_targets(manifest: Mapping[str, Any]) -> None:
    for item in manifest.get("items") or []:
        rel = item.get("payload_relpath")
        if rel is None:
            continue
        if not isinstance(rel, str) or not rel or rel.startswith("/") \
                or any(part in ("..", "") for part in Path(rel).parts):
            raise ProductError("PATH_DEPENDENCY_FORBIDDEN",
                               f"清单含绝对/越界路径依赖：{rel!r}")
        ref = str(item.get("logical_ref", ""))
        if ref.startswith("/") or "\\" in ref:
            raise ProductError("PATH_DEPENDENCY_FORBIDDEN",
                               f"清单 logical_ref 非法：{ref!r}")


def _solution_manifest_info(sdir: Path) -> dict[str, Any]:
    mf = sdir / "manifest.yaml"
    raw = mf.read_bytes()
    try:
        meta = _yaml().safe_load(raw.decode("utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        raise ProductError("SOLUTION_MANIFEST_INVALID",
                           f"{mf.name} 解析失败：{exc}") from None
    files = sorted(p for p in sdir.rglob("*")
                   if p.is_file() and "__pycache__" not in p.parts
                   and p.suffix != ".pyc")
    file_map = {}
    for p in files:
        rel = p.relative_to(sdir).as_posix()
        file_map[rel] = _sha_file(p)
    digest = _sha_bytes(_canon(file_map).encode("utf-8"))
    applicable = ""
    if isinstance(meta, dict):
        applicable = str(meta.get("applicable_conditions")
                         or meta.get("applicable")
                         or meta.get("summary") or meta.get("description")
                         or "")
    return {"meta": meta, "sha256": _sha_bytes(raw), "size": len(raw),
            "files_digest": digest, "file_count": len(file_map),
            "files_map": file_map,
            "applicable": applicable}


def build_public_manifest(*, kb_root: "str | Path", repo_root: "str | Path",
                          kb_commit: str, engine_commit: str,
                          external_repositories: "list[dict[str, Any]]",
                          env_info: Mapping[str, Any] | None = None,
                          ) -> dict[str, Any]:
    """构建可分发公开清单（严格只含公开许可资产与逻辑引用）。"""
    kb = Path(kb_root)
    repo = Path(repo_root)
    env = dict(env_info or detect_environment())
    items: list[dict[str, Any]] = []

    knowledge = kb / "knowledge"
    if not knowledge.is_dir():
        raise ProductError("KB_TREE_MISSING", f"缺 knowledge/：{knowledge}")
    doc_files = sorted(p for p in knowledge.rglob("*") if p.is_file())
    for p in doc_files:
        rel = p.relative_to(kb).as_posix()
        data = p.read_bytes()
        items.append({
            "id": f"doc:{rel}", "kind": "document",
            "logical_ref": f"kb:{rel}", "source_root": "public",
            "payload_relpath": rel, "sha256": _sha_bytes(data),
            "size_bytes": len(data), "version": f"kb@{kb_commit}",
            "applicable": "公开知识文档（KB 内容仓 knowledge/）",
            "license": "Apache-2.0", "visibility": "public",
            "depends_on": [],
        })

    solutions = kb / "solutions"
    sol_dirs = sorted({p.parent for p in solutions.glob("*/*/manifest.yaml")})
    for sdir in sol_dirs:
        info = _solution_manifest_info(sdir)
        rel = (sdir / "manifest.yaml").relative_to(kb).as_posix()
        items.append({
            "id": f"solution:{rel}", "kind": "solution_manifest",
            "logical_ref": f"kb:{rel}", "source_root": "public",
            "payload_relpath": rel, "sha256": info["sha256"],
            "size_bytes": info["size"], "version": f"kb@{kb_commit}",
            "applicable": info["applicable"] or "已发布复现方案清单 v1",
            "license": "Apache-2.0", "visibility": "public",
            "depends_on": [], "file_count": info["file_count"],
            "files_digest": info["files_digest"],
        })
        for frel in sorted(info["files_map"]):
            if frel == "manifest.yaml":
                continue
            fpath = sdir / frel
            rel_kb = (sdir / frel).relative_to(kb).as_posix()
            items.append({
                "id": f"solution_file:{rel_kb}", "kind": "solution_file",
                "logical_ref": f"kb:{rel_kb}", "source_root": "public",
                "payload_relpath": rel_kb,
                "sha256": info["files_map"][frel],
                "size_bytes": fpath.stat().st_size,
                "version": f"kb@{kb_commit}",
                "applicable": "已发布复现方案文件（随方案 manifest 校验）",
                "license": "Apache-2.0", "visibility": "public",
                "depends_on": [f"solution:{rel}"],
            })

    skills_mf = kb / "skills" / "manifest.yaml"
    if not skills_mf.is_file():
        raise ProductError("SKILLS_MANIFEST_MISSING", str(skills_mf))
    skills_raw = skills_mf.read_bytes()
    skills_meta = _yaml().safe_load(skills_raw.decode("utf-8")) or {}
    items.append({
        "id": "skills:manifest", "kind": "skills_manifest",
        "logical_ref": "kb:skills/manifest.yaml", "source_root": "public",
        "payload_relpath": "skills/manifest.yaml",
        "sha256": _sha_bytes(skills_raw), "size_bytes": len(skills_raw),
        "version": f"kb@{kb_commit}",
        "applicable": "可执行技能库清单（sim praxis.skills_manifest.v1）",
        "license": "Apache-2.0", "visibility": "public", "depends_on": [],
    })
    for sk in skills_meta.get("skills") or []:
        rel = str(sk.get("relpath") or "")
        if not rel:
            raise ProductError("SKILL_INVALID", "技能清单缺 relpath")
        sp = kb / rel
        if not sp.is_file():
            raise ProductError("ASSET_MISSING", f"技能源文件缺失：{rel}")
        actual_sha = _sha_file(sp)
        if actual_sha != str(sk.get("sha256")):
            raise ProductError("ASSET_HASH_MISMATCH",
                               f"技能源文件与清单 sha 不符：{rel}")
        req = sk.get("requires") or {}
        deps = []
        if isinstance(req, dict):
            for k in sorted(req):
                if k == "python":
                    deps.append("python")
                elif k in env["pins"]:
                    deps.append(k)
        items.append({
            "id": f"skill:{sk.get('name', rel)}", "kind": "skill",
            "logical_ref": f"kb:{rel}", "source_root": "public",
            "payload_relpath": rel, "sha256": actual_sha,
            "size_bytes": sp.stat().st_size, "version": f"kb@{kb_commit}",
            "applicable": json.dumps(req, ensure_ascii=False, sort_keys=True),
            "license": "Apache-2.0", "visibility": "public",
            "depends_on": sorted(set(deps)),
            "skill_name": str(sk.get("name", "")),
        })

    req_lock = repo / "requirements.lock"
    if not req_lock.is_file():
        raise ProductError("ENV_LOCK_MISSING", str(req_lock))
    lock_raw = req_lock.read_bytes()
    items.append({
        "id": "env:requirements.lock", "kind": "environment",
        "logical_ref": "repo:requirements.lock", "source_root": "public",
        "payload_relpath": "requirements.lock",
        "sha256": _sha_bytes(lock_raw), "size_bytes": len(lock_raw),
        "version": f"python@{env.get('python', '3.10')}",
        "applicable": "宿主依赖锁定清单（不打包 venv 本体）",
        "license": "Apache-2.0", "visibility": "public", "depends_on": [],
    })

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "package_id": "simpraxis-1.0-public",
        "distribution": "public",
        "generated_utc": _now_iso(),
        "sources": {
            "kb_content": {
                "repo": "embodied-ai-sim-knowledge-base",
                "version": kb_commit, "license": "Apache-2.0",
                "visibility": "public"},
            "engine": {
                "repo": "sim-praxis", "version": engine_commit,
                "license": "Apache-2.0", "visibility": "public"},
        },
        "summary": {
            "documents": len(doc_files),
            "solution_manifests": len(sol_dirs),
            "solution_files": sum(1 for it in items
                                  if it["kind"] == "solution_file"),
            "skills": len(skills_meta.get("skills") or []),
            "items_total": len(items),
        },
        "environment": {
            "python": str(env.get("python", "")),
            "python_pin": "3.10",
            "pins": dict(env.get("pins") or {}),
            "venv_payload": False,
            "requirements_lock_ref": "repo:requirements.lock",
        },
        "external_repositories": list(external_repositories or []),
        "index_rebuild": {
            "derived": True,
            "index_files_carried": False,
            "vector_dim": REQUIRED_VECTOR_DIM,
            "embedding_model": EMBEDDING_MODEL,
            "rebuild_command": REBUILD_COMMAND,
            "product_retrieval": {
                "mode": "lexical_bm25", "requires_vector_index": False,
            },
        },
        "restore_policy": {
            "required_checks": ["hash", "version", "dimension",
                                "visibility", "dependencies"],
        },
        "items": items,
    }
    assert_public_manifest_clean(manifest)
    return manifest


def build_private_manifest(*, product_root: "str | Path",
                           env_info: Mapping[str, Any] | None = None,
                           licensed_deliverables:
                           "list[dict[str, Any]] | None" = None
                           ) -> dict[str, Any]:
    """构建授权私有包清单（只含许可说明/获取指引与批准记录引用，不打包本体）。"""
    env = dict(env_info or detect_environment())
    root = Path(product_root)
    cur_path = root / "current.json"
    if not cur_path.is_file():
        raise ProductError("PRODUCT_CURRENT_MISSING", "产品数据层缺 current.json")
    cur = json.loads(cur_path.read_text(encoding="utf-8"))
    version_name = str(cur.get("version_name")
                       or f"v{int(cur.get('version', 0)):04d}")
    receipts = []
    rpath = root / "receipts.jsonl"
    if rpath.is_file():
        receipts = [json.loads(x) for x in
                    rpath.read_text(encoding="utf-8").splitlines() if x.strip()]
    by_key = {(r.get("candidate_id"), r.get("version")): r for r in receipts}
    by_cid: dict[str, dict[str, Any]] = {}
    for r in receipts:
        if r.get("candidate_id"):
            by_cid[str(r["candidate_id"])] = r
    # 撤销优先：清单构建即排除已撤销项（按 candidate_id 或 candidate_digest），
    # 防止恢复时复活已撤销知识；revocations.json 本身作为批准记录随包恢复。
    revoked_ids: set[str] = set()
    revoked_digests: set[str] = set()
    rev_path = root / "revocations.json"
    if rev_path.is_file():
        for r in json.loads(rev_path.read_text(encoding="utf-8")) or []:
            if r.get("candidate_id"):
                revoked_ids.add(str(r["candidate_id"]))
            if r.get("candidate_digest"):
                revoked_digests.add(str(r["candidate_digest"]))
    items: list[dict[str, Any]] = []
    approval_refs: list[dict[str, Any]] = []
    revoked_excluded = 0
    for it in cur.get("items") or []:
        cid = str(it.get("id") or "")
        rel = str(it.get("relpath") or "")
        if not cid or not rel:
            raise ProductError("PRODUCT_ITEM_INVALID", "current item 缺 id/relpath")
        if cid in revoked_ids or str(it.get("candidate_digest", "")) in \
                revoked_digests:
            revoked_excluded += 1
            approval_refs.append({
                "candidate_id": cid, "version": version_name,
                "status": "revoked_excluded",
                "approval_digest": it.get("approval_digest"),
                "candidate_digest": it.get("candidate_digest"),
                "receipt_id": None, "created_at_iso": None,
            })
            continue
        payload_rel = f"product/versions/{version_name}/{rel}"
        src = root / "versions" / version_name / rel
        if not src.is_file():
            raise ProductError("ASSET_MISSING", f"私有资产本体缺失：{rel}")
        actual = _sha_file(src)
        if actual != str(it.get("sha256")):
            raise ProductError("ASSET_HASH_MISMATCH",
                               f"私有资产哈希与 current 不符：{cid}")
        rec = by_key.get((cid, version_name)) or by_cid.get(cid) or {}
        approval_refs.append({
            "candidate_id": cid,
            "version": version_name,
            "approval_digest": it.get("approval_digest"),
            "candidate_digest": it.get("candidate_digest"),
            "receipt_id": rec.get("receipt_id"),
            "created_at_iso": rec.get("created_at_iso"),
        })
        items.append({
            "id": f"private:{cid}", "kind": "private_asset",
            "logical_ref": f"private:product/versions/{version_name}/{rel}",
            "source_root": "private", "payload_relpath": payload_rel,
            "sha256": actual, "size_bytes": src.stat().st_size,
            "version": str(it.get("version", "")),
            "kb_version": version_name,
            "title": str(it.get("title", "")),
            "applicable": str(it.get("applicable", "")),
            "license": "private-signed", "visibility": "private",
            "nondistributable": True,
            "acquisition": {
                "mode": "license_only", "bundled": False,
                "guidance": "仅限已签收许可对象按逻辑引用从授权数据层获取；"
                            "不得公开、再分发或入公开清单。",
            },
            "depends_on": [],
        })
        # 解法包多文件：逐件入清单（私有、不可分发、哈希强制），使新根恢复后
        # 可完整取用并独立回放（AC22 新签收多文件包）。
        for f in (it.get("files") or []):
            frel = str(f.get("relpath") or "")
            if not frel:
                raise ProductError("PRODUCT_ITEM_INVALID",
                                   f"解法包文件缺 relpath：{cid}")
            _assert_rel_targets({"items": [{"logical_ref": frel,
                                            "payload_relpath": frel}]})
            fsrc = root / "versions" / version_name / frel
            if not fsrc.is_file():
                raise ProductError("ASSET_MISSING",
                                   f"私有解法包文件缺失：{cid}/{frel}")
            factual = _sha_file(fsrc)
            if factual != str(f.get("sha256")):
                raise ProductError("ASSET_HASH_MISMATCH",
                                   f"私有解法包文件哈希不符：{cid}/{frel}")
            items.append({
                "id": f"private_file:{cid}:{frel}",
                "kind": "private_package_file",
                "logical_ref":
                    f"private:product/versions/{version_name}/{frel}",
                "source_root": "private",
                "payload_relpath": f"product/versions/{version_name}/{frel}",
                "sha256": factual, "size_bytes": fsrc.stat().st_size,
                "version": str(it.get("version", "")),
                "kb_version": version_name,
                "candidate_id": cid,
                "applicable": f"已签收解法包文件（{cid}）",
                "license": "private-signed", "visibility": "private",
                "nondistributable": True,
                "acquisition": {
                    "mode": "license_only", "bundled": False,
                    "guidance": "仅限已签收许可对象按逻辑引用从授权数据层获取；"
                                "不得公开、再分发或入公开清单。",
                },
                "depends_on": [f"private:{cid}"],
            })
    # 批准记录文件引用（私有）
    for rel_meta, kind in (
            (f"versions/{version_name}/signed_manifest.json",
             "approval_manifest"),
            (f"versions/{version_name}/index.json", "approval_index"),
            ("current.json", "approval_current"),
            ("receipts.jsonl", "approval_receipts"),
            ("revocations.json", "approval_revocations")):
        p = root / rel_meta
        if not p.is_file():
            continue
        items.append({
            "id": f"approval:{p.name}", "kind": kind,
            "logical_ref": f"private:product/{rel_meta}",
            "source_root": "private",
            "payload_relpath": f"product/{rel_meta}",
            "sha256": _sha_file(p), "size_bytes": p.stat().st_size,
            "version": version_name,
            "applicable": "签收入库批准记录（私有引用）",
            "license": "private-signed", "visibility": "private",
            "nondistributable": True,
            "acquisition": {"mode": "license_only", "bundled": False,
                            "guidance": "随授权私有包按许可获取。"},
            "depends_on": [],
        })
    for d in licensed_deliverables or []:
        src = Path(str(d["source_path"]))
        if not src.is_file():
            raise ProductError("ASSET_MISSING", f"授权交付物缺失：{src}")
        actual = _sha_file(src)
        if d.get("sha256") and actual != d["sha256"]:
            raise ProductError("ASSET_HASH_MISMATCH",
                               f"授权交付物哈希不符：{d.get('id')}")
        items.append({
            "id": str(d["id"]), "kind": "licensed_deliverable",
            "logical_ref": f"private:deliverable/{d['relpath']}",
            "source_root": "private",
            "payload_relpath": f"deliverable/{d['relpath']}",
            "sha256": actual, "size_bytes": src.stat().st_size,
            "version": str(d.get("version", version_name)),
            "applicable": str(d.get("applicable", "T5 已验收交付物")),
            "license": "private-signed", "visibility": "private",
            "nondistributable": True,
            "acquisition": {"mode": "license_only", "bundled": False,
                            "guidance": "随授权私有包按许可获取。"},
            "depends_on": list(d.get("depends_on") or []),
        })
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "package_id": "simpraxis-1.0-private-authorized",
        "distribution": "authorized_private",
        "generated_utc": _now_iso(),
        "sources": {
            "product_data": {
                "repo": "embodied-kb/data/product",
                "version": version_name, "visibility": "private",
                "license": "private-signed", "distributable": False},
        },
        "summary": {"private_assets": sum(
            1 for it in items if it["kind"] == "private_asset"),
            "private_package_files": sum(
                1 for it in items if it["kind"] == "private_package_file"),
            "revoked_excluded": revoked_excluded,
            "items_total": len(items)},
        "restrictions": {
            "redistribution": "prohibited",
            "public_listing": False,
            "guidance": "本包不可分发；清单只列许可与获取指引，不携带资产本体。",
        },
        "environment": {
            "python": str(env.get("python", "")),
            "python_pin": "3.10",
            "pins": dict(env.get("pins") or {}),
            "venv_payload": False,
        },
        "index_rebuild": {
            "derived": True,
            "index_files_carried": False,
            "vector_dim": REQUIRED_VECTOR_DIM,
            "embedding_model": EMBEDDING_MODEL,
            "rebuild_command": REBUILD_COMMAND,
        },
        "restore_policy": {
            "required_checks": ["hash", "version", "dimension",
                                "visibility", "dependencies"],
        },
        "approval_references": approval_refs,
        "items": items,
    }
    return manifest


def manifest_digest(manifest: Mapping[str, Any]) -> str:
    return _sha_bytes(_canon(manifest).encode("utf-8"))


def write_manifest_with_digest(manifest: Mapping[str, Any],
                               path: "str | Path") -> "tuple[Path, Path]":
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    body = json.dumps(manifest, ensure_ascii=False, indent=2,
                      sort_keys=True) + "\n"
    p.write_text(body, encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    digest = _sha_bytes(body.encode("utf-8"))
    side = Path(str(p) + ".sha256")
    side.write_text(f"{digest}  {p.name}\n", encoding="utf-8")
    try:
        os.chmod(side, 0o600)
    except OSError:
        pass
    return p, side


def _load_manifest_checked(manifest_path: Path) -> tuple[dict[str, Any], str]:
    side = Path(str(manifest_path) + ".sha256")
    if not side.is_file():
        raise ProductError("MANIFEST_DIGEST_MISSING",
                           f"缺清单摘要旁件：{side.name}")
    raw = manifest_path.read_bytes()
    actual = _sha_bytes(raw)
    parts = side.read_text(encoding="utf-8").strip().split()
    expected = parts[0] if parts else ""
    if not re.fullmatch(r"[0-9a-f]{64}", expected or ""):
        raise ProductError("MANIFEST_DIGEST_INVALID", "清单摘要格式非法")
    if actual != expected:
        raise ProductError("MANIFEST_DIGEST_MISMATCH",
                           "清单内容与摘要旁件不符（被改动）")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise ProductError("MANIFEST_JSON_INVALID", str(exc)) from None
    if not isinstance(obj, dict):
        raise ProductError("MANIFEST_JSON_INVALID", "清单必须是对象")
    return obj, actual


def assert_public_manifest_clean(manifest: Mapping[str, Any]) -> None:
    """AC21 公开清单断言：无私有数据、无凭据、无权分发资产、无绝对路径。"""
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise ProductError("MANIFEST_SCHEMA_INVALID", "清单 schema 不符")
    if manifest.get("distribution") != "public":
        raise ProductError("PUBLIC_MANIFEST_LEAK", "公开清单 distribution 非 public")
    items = manifest.get("items")
    if not isinstance(items, list) or not items:
        raise ProductError("PUBLIC_MANIFEST_LEAK", "公开清单无条目")
    allowed_kinds = {"document", "solution_manifest", "solution_file",
                     "skills_manifest", "skill", "environment"}
    for it in items:
        if not isinstance(it, dict):
            raise ProductError("PUBLIC_MANIFEST_LEAK", "条目非对象")
        if it.get("visibility") != "public":
            raise ProductError("PUBLIC_MANIFEST_LEAK",
                               f"公开清单出现非公开可见条目：{it.get('id')}")
        if it.get("license") not in PUBLIC_LICENSES:
            raise ProductError("PUBLIC_MANIFEST_LEAK",
                               f"公开清单出现无权分发许可：{it.get('license')!r}")
        if it.get("kind") not in allowed_kinds:
            raise ProductError("PUBLIC_MANIFEST_LEAK",
                               f"公开清单出现非公开类别：{it.get('kind')}")
        for key in ("content", "body", "raw_content"):
            if key in it:
                raise ProductError("PUBLIC_MANIFEST_LEAK",
                                   "公开清单不得内嵌私有/资产正文")
        for key in ("logical_ref", "payload_relpath"):
            val = it.get(key)
            if val is None:
                continue
            if not isinstance(val, str) or val.startswith("/") \
                    or "\\" in val:
                raise ProductError("PUBLIC_MANIFEST_LEAK",
                                   f"公开清单路径非法：{val!r}")
    text = _canon(manifest)
    for tok in _FORBIDDEN_PUBLIC_TOKENS:
        if tok in text:
            raise ProductError("PUBLIC_MANIFEST_LEAK",
                               f"公开清单出现禁止内容标记：{tok}")


def _env_version_ok(want: str, got: str) -> bool:
    w, g = str(want).strip(), str(got).strip()
    if w == g:
        return True
    # python 允许 3.10 对 3.10.12
    if re.fullmatch(r"\d+\.\d+", w) and re.fullmatch(r"\d+\.\d+(\.\d+)?", g):
        return g.startswith(w + ".")
    return False


def validate_for_restore(manifest: Mapping[str, Any], *,
                         payload_roots: Mapping[str, Path] | None,
                         authorized_private: bool,
                         env_info: Mapping[str, Any] | None,
                         expected_dim: int = REQUIRED_VECTOR_DIM,
                         forbidden_prefixes: "tuple[str, ...]"
                         = FORBIDDEN_DEV_PREFIXES) -> dict[str, Any]:
    """恢复前五项校验：哈希/版本/维度/可见性/依赖；任一不符即 ProductError。"""
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise ProductError("MANIFEST_SCHEMA_INVALID", "清单 schema 不符")
    dist = manifest.get("distribution")
    if dist not in ("public", "authorized_private"):
        raise ProductError("DISTRIBUTION_INVALID", f"未知分发类型：{dist!r}")
    _assert_rel_targets(manifest)
    # 可见性 + 许可
    if dist == "public":
        allowed_licenses = PUBLIC_LICENSES
        want_visibility = "public"
    else:
        items = manifest.get("items")
        if not isinstance(items, list) or not items:
            raise ProductError("MANIFEST_ITEMS_EMPTY", "私有清单无条目")
        if not authorized_private:
            raise ProductError("VISIBILITY_NOT_AUTHORIZED",
                               "授权私有包恢复需要显式许可确认")
        allowed_licenses = PRIVATE_LICENSES
        want_visibility = "private"
    for it in manifest.get("items") or []:
        lic = it.get("license")
        if lic not in allowed_licenses:
            raise ProductError("LICENSE_NOT_AUTHORIZED",
                               f"条目许可未授权：{it.get('id')} license={lic!r}")
        if it.get("visibility") != want_visibility:
            code = ("VISIBILITY_NOT_AUTHORIZED"
                    if dist == "authorized_private"
                    else "PUBLIC_MANIFEST_LEAK")
            raise ProductError(code, f"条目可见性不符：{it.get('id')}")
        if dist == "authorized_private" and it.get("nondistributable") \
                is not True:
            raise ProductError("LICENSE_NOT_AUTHORIZED",
                               f"私有条目必须标不可分发：{it.get('id')}")
    if dist == "public":
        assert_public_manifest_clean(manifest)
    # 维度
    idx = manifest.get("index_rebuild")
    if not isinstance(idx, Mapping):
        raise ProductError("DIMENSION_MISSING", "清单缺索引重建/维度信息")
    dim = idx.get("vector_dim")
    if isinstance(dim, bool) or not isinstance(dim, int):
        raise ProductError("DIMENSION_MISMATCH", f"向量维度非法：{dim!r}")
    if dim != int(expected_dim):
        raise ProductError("DIMENSION_MISMATCH",
                           f"向量维度 {dim} != 要求 {expected_dim}")
    if idx.get("derived") is not True or idx.get("index_files_carried") is not False:
        raise ProductError("INDEX_POLICY_INVALID",
                           "向量索引须为可重建派生物且不带旧索引本体")
    # 依赖
    _check_pin_matches(env_info)
    env_info = env_info or {}
    env_block = manifest.get("environment")
    if not isinstance(env_block, Mapping):
        raise ProductError("DEPENDENCY_MISSING", "清单缺 environment 依赖声明")
    pin_python = str(env_block.get("python_pin") or "")
    got_python = str(env_info.get("python") or "")
    if not pin_python or not got_python:
        raise ProductError("DEPENDENCY_MISSING", "缺 Python 版本指纹")
    if not _env_version_ok(pin_python, got_python):
        raise ProductError("DEPENDENCY_VERSION_MISMATCH",
                           f"Python {got_python} 不满足 {pin_python}")
    want_pins = env_block.get("pins")
    if not isinstance(want_pins, Mapping) or not want_pins:
        raise ProductError("DEPENDENCY_MISSING", "清单缺依赖 pins")
    got_pins = env_info.get("pins") or {}
    for name, want in sorted(want_pins.items()):
        got = got_pins.get(name)
        if not got:
            raise ProductError("DEPENDENCY_MISSING", f"环境缺依赖：{name}")
        if str(got) != str(want):
            raise ProductError("DEPENDENCY_VERSION_MISMATCH",
                               f"{name} {got} != {want}")
    ids = {str(it.get("id")) for it in manifest.get("items") or []}
    dep_names = set(want_pins) | {"python"}
    for it in manifest.get("items") or []:
        for dep in it.get("depends_on") or []:
            if dep in dep_names:
                continue
            if dep not in ids:
                raise ProductError("DEPENDENCY_MISSING",
                                   f"{it.get('id')} 依赖缺失：{dep}")
    # 版本
    kb_version = None
    prod_version = None
    srcs = manifest.get("sources") or {}
    if dist == "public":
        kb_version = str((srcs.get("kb_content") or {}).get("version") or "")
        if not re.fullmatch(r"[0-9a-f]{7,40}", kb_version):
            raise ProductError("VERSION_MISMATCH", "缺合法 KB 版本")
        for it in manifest.get("items") or []:
            if it.get("kind") in ("document", "solution_manifest",
                                  "solution_file", "skills_manifest", "skill"):
                if it.get("version") != f"kb@{kb_version}":
                    raise ProductError("VERSION_MISMATCH",
                                       f"条目版本与 KB 来源版本不符：{it.get('id')}")
    else:
        prod_version = str((srcs.get("product_data") or {}).get("version")
                           or "")
        if not re.fullmatch(r"v\d{4,}", prod_version):
            raise ProductError("VERSION_MISMATCH", "缺合法产品数据版本")
        for it in manifest.get("items") or []:
            if it.get("kb_version") and it.get("kb_version") != prod_version:
                raise ProductError("VERSION_MISMATCH",
                                   f"条目版本与私有来源版本不符：{it.get('id')}")
    # 哈希（若给 payload_roots 则逐件校验；同时做路径/禁回读守卫）
    checked = 0
    if payload_roots is not None:
        for it in manifest.get("items") or []:
            sr = it.get("source_root")
            rel = it.get("payload_relpath")
            if sr is None or rel is None:
                continue
            root = payload_roots.get(sr)
            if root is None:
                raise ProductError("ASSET_MISSING", f"缺 payload 根：{sr}")
            p = _resolve_payload(Path(root), str(rel),
                                 forbidden=forbidden_prefixes)
            if not p.is_file():
                raise ProductError("ASSET_MISSING",
                                   f"资产缺失：{sr}/{rel}")
            if not os.access(p, os.R_OK):
                raise ProductError("ASSET_UNREADABLE",
                                   f"资产不可读（权限错误）：{sr}/{rel}")
            try:
                actual = _sha_file(p)
            except OSError as exc:
                raise ProductError(
                    "ASSET_UNREADABLE",
                    f"资产不可读（权限/IO 错误）：{sr}/{rel}"
                    f"（{type(exc).__name__}: {exc}）") from None
            if actual != str(it.get("sha256")):
                raise ProductError("ASSET_HASH_MISMATCH",
                                   f"资产哈希不符：{sr}/{rel}")
            sz = it.get("size_bytes")
            if isinstance(sz, int) and p.stat().st_size != sz:
                raise ProductError("ASSET_HASH_MISMATCH",
                                   f"资产大小不符：{sr}/{rel}")
            checked += 1
    return {"items_checked": checked, "distribution": dist,
            "kb_version": kb_version, "product_version": prod_version,
            "dimension": dim}


def restore_package(manifest_path: "str | Path", *,
                    payload_roots: Mapping[str, Path] | None = None,
                    dest_root: "str | Path | None" = None,
                    authorized_private: bool = False,
                    env_info: Mapping[str, Any] | None = None,
                    expected_dim: int = REQUIRED_VECTOR_DIM,
                    forbidden_prefixes: "tuple[str, ...]"
                    = FORBIDDEN_DEV_PREFIXES) -> dict[str, Any]:
    """恢复一份清单：校验摘要 + 五项校验 + 物化到新根并写恢复回执。"""
    mp = Path(manifest_path)
    manifest, digest = _load_manifest_checked(mp)
    roots = {k: Path(v) for k, v in (payload_roots or {}).items()} \
        if payload_roots is not None else None
    summary = validate_for_restore(
        manifest, payload_roots=roots,
        authorized_private=authorized_private, env_info=env_info,
        expected_dim=expected_dim, forbidden_prefixes=forbidden_prefixes)
    if dest_root is None:
        raise ProductError("RESTORE_DEST_REQUIRED", "恢复需要给定目标根")
    dest = Path(dest_root)
    if str(dest.resolve(strict=False)) in forbidden_prefixes or any(
            str(dest.resolve(strict=False)).startswith(p + "/")
            for p in forbidden_prefixes):
        raise ProductError("READBACK_FORBIDDEN", f"目标根落在开发目录：{dest}")
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(dest, 0o700)
    restored: list[dict[str, Any]] = []
    if roots is not None:
        for it in manifest.get("items") or []:
            sr = it.get("source_root")
            rel = it.get("payload_relpath")
            if sr is None or rel is None:
                continue
            root = roots[sr]
            src = _resolve_payload(root, str(rel),
                                   forbidden=forbidden_prefixes)
            # 源再核一次摘要，防校验与复制间被换
            try:
                data = src.read_bytes()
            except OSError as exc:
                raise ProductError(
                    "ASSET_UNREADABLE",
                    f"资产不可读（权限/IO 错误）：{sr}/{rel}"
                    f"（{type(exc).__name__}: {exc}）") from None
            if _sha_bytes(data) != str(it.get("sha256")):
                raise ProductError("ASSET_HASH_MISMATCH",
                                   f"复制时哈希不符：{sr}/{rel}")
            out = dest / sr / str(rel)
            out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            out.write_bytes(data)
            os.chmod(out, 0o600)
            restored.append({"id": it.get("id"), "kind": it.get("kind"),
                             "logical_ref": it.get("logical_ref"),
                             "sha256": it.get("sha256")})
    receipt = {
        "schema": RESTORE_SCHEMA,
        "restored_utc": _now_iso(),
        "manifest_sha256": digest,
        "package_id": manifest.get("package_id"),
        "distribution": manifest.get("distribution"),
        "checks": {"hash": True, "version": True, "dimension": True,
                   "visibility": True, "dependencies": True},
        "dimension": summary["dimension"],
        "kb_version": summary["kb_version"],
        "product_version": summary["product_version"],
        "items_checked": summary["items_checked"],
        "items_restored": len(restored),
        "items": restored,
    }
    rp = dest / "restore_receipt.json"
    rp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2,
                             sort_keys=True) + "\n", encoding="utf-8")
    try:
        os.chmod(rp, 0o600)
    except OSError:
        pass
    return receipt


def copy_payload_tree(src_root: "str | Path", dst_root: "str | Path") -> int:
    """离线演练辅助：复制公开 payload 目录（仅显式新目标根）。"""
    src = Path(src_root)
    dst = Path(dst_root)
    dst.mkdir(parents=True, exist_ok=True, mode=0o700)
    n = 0
    for p in sorted(src.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        rel = p.relative_to(src)
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(p, out)
        os.chmod(out, 0o600)
        n += 1
    return n
