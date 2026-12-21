"""平台配置驱动的容器卷挂载（SimPraxis 1.1 C 批 pre-execution）。

平台差异（镜像、只读资产/缓存、可写 HOME/XDG）只由显式平台清单 JSON 提供，
引擎不含任何平台/任务名硬编码。清单声明：
- ``readonly_mounts``：宿主平台缓存目录 → 容器目标（只读挂载）；每项必须带
  sha256 清单（``simpraxis.product.platform_cache_manifest.v1``），启动前逐件
  校验存在、常规文件、字节数与 sha256；任何缺失/不符 fail-closed 阻塞。
- ``writable_mounts``：每会话/每验证器在宿主证据目录下新建独立可写目录并
  以 rw 挂到容器目标（如 ``/home/runner``），避免共享写与宿主 HOME 权限问题。
- ``env``：平台固定环境变量（如 HOME/XDG_CACHE_HOME/MPLCONFIGDIR）；拒绝
  凭据类变量名。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from orchestrator.product import session_launch as SL
from orchestrator.product.errors import ProductError

PROFILE_SCHEMA = "simpraxis.product.platform_profile.v1"
CACHE_MANIFEST_SCHEMA = "simpraxis.product.platform_cache_manifest.v1"
_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_FORBIDDEN_TARGETS = frozenset(("/", "/work", "/verify", "/workspace",
                                "/opt/claude", "/tmp"))


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _abs_target(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.startswith("/"):
        raise ProductError("PLATFORM_PROFILE_INVALID",
                           f"{what} 必须是绝对容器路径")
    t = value.rstrip("/") or "/"
    if t == "/" or t in _FORBIDDEN_TARGETS or ".." in t.split("/"):
        raise ProductError("PLATFORM_PROFILE_INVALID",
                           f"{what} 目标路径禁止：{value!r}")
    return t


def _safe_relpath(rel: Any) -> str:
    if not isinstance(rel, str) or not rel or rel.startswith("/"):
        raise ProductError("PLATFORM_CACHE_MANIFEST_INVALID",
                           f"缓存清单 relpath 非法：{rel!r}")
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ProductError("PLATFORM_CACHE_MANIFEST_INVALID",
                           f"缓存清单 relpath 非法：{rel!r}")
    return rel


def _load_and_verify_manifest(source: Path, manifest_path: Path) -> list[dict]:
    mp = Path(manifest_path)
    if mp.is_symlink() or not mp.is_file():
        raise ProductError("PLATFORM_CACHE_MISSING",
                           f"平台缓存清单缺失：{mp}")
    try:
        man = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProductError("PLATFORM_CACHE_MANIFEST_INVALID",
                           f"平台缓存清单不可解析：{exc}") from None
    if not isinstance(man, dict) or man.get("schema") != CACHE_MANIFEST_SCHEMA:
        raise ProductError("PLATFORM_CACHE_MANIFEST_INVALID",
                           "平台缓存清单 schema 不符")
    files = man.get("files")
    if not isinstance(files, list) or not files:
        raise ProductError("PLATFORM_CACHE_MANIFEST_EMPTY",
                           "平台缓存清单 files 为空（缺缓存=阻塞）")
    verified: list[dict] = []
    src_root = source.resolve()
    for ent in files:
        if not isinstance(ent, dict):
            raise ProductError("PLATFORM_CACHE_MANIFEST_INVALID",
                               "缓存清单项非对象")
        rel = _safe_relpath(ent.get("relpath"))
        fp = src_root / rel
        try:
            fp.resolve().relative_to(src_root)
        except (OSError, ValueError):
            raise ProductError("PLATFORM_CACHE_MANIFEST_INVALID",
                               f"缓存清单路径越界：{rel}") from None
        if fp.is_symlink() or not fp.is_file():
            raise ProductError("PLATFORM_CACHE_MISSING",
                               f"平台缓存文件缺失：{fp}")
        size = fp.stat().st_size
        if isinstance(ent.get("bytes"), int) and ent["bytes"] != size:
            raise ProductError("PLATFORM_CACHE_SHA_MISMATCH",
                               f"平台缓存字节数不符：{rel}")
        want = str(ent.get("sha256", ""))
        got = _sha256_file(fp)
        if len(want) != 64 or got != want:
            raise ProductError("PLATFORM_CACHE_SHA_MISMATCH",
                               f"平台缓存 sha256 不符：{rel}")
        verified.append({"relpath": rel, "bytes": size, "sha256": got})
    return verified


def load_platform_profile(path: "str | Path") -> dict[str, Any]:
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        raise ProductError("PLATFORM_PROFILE_MISSING",
                           f"平台清单缺失：{p}")
    try:
        prof = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProductError("PLATFORM_PROFILE_INVALID",
                           f"平台清单不可解析：{exc}") from None
    if not isinstance(prof, dict) or prof.get("schema") != PROFILE_SCHEMA:
        raise ProductError("PLATFORM_PROFILE_INVALID",
                           "平台清单 schema 不符")
    for key in ("profile_id", "image"):
        if not isinstance(prof.get(key), str) or not prof[key].strip():
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               f"平台清单缺 {key}")
    ro = prof.get("readonly_mounts") or []
    rw = prof.get("writable_mounts") or []
    mirrors = prof.get("symlink_mirrors") or []
    env = prof.get("env") or {}
    if not isinstance(ro, list) or not isinstance(rw, list) or \
            not isinstance(mirrors, list) or not isinstance(env, dict):
        raise ProductError("PLATFORM_PROFILE_INVALID",
                           "readonly_mounts/writable_mounts/symlink_mirrors/env 类型不符")
    targets: set[str] = set()
    verified_ro: list[dict] = []
    ro_targets: list[str] = []
    for m in ro:
        if not isinstance(m, dict):
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               "readonly_mounts 项非对象")
        src = Path(str(m.get("source", "")))
        if not src.is_absolute():
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               "readonly_mounts.source 必须是绝对路径")
        if src.is_symlink() or not src.is_dir():
            raise ProductError("PLATFORM_CACHE_MISSING",
                               f"平台只读缓存目录缺失：{src}")
        tgt = _abs_target(m.get("target"), "readonly_mounts.target")
        if tgt in targets:
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               f"挂载目标重复：{tgt}")
        targets.add(tgt)
        all_verified: list[dict] = []
        if m.get("manifest"):
            mf = Path(str(m["manifest"]))
            if not mf.is_absolute():
                raise ProductError("PLATFORM_PROFILE_INVALID",
                                   "manifest 必须是绝对路径")
            all_verified = _load_and_verify_manifest(src, mf)
        ro_targets.append(tgt)
        verified_ro.append({"source": str(src.resolve()), "target": tgt,
                            "manifest": str(Path(str(m["manifest"])).resolve())
                            if m.get("manifest") else None,
                            "files": all_verified})
    verified_mirrors: list[dict] = []
    mirror_keys: set[str] = set()
    for m in mirrors:
        if not isinstance(m, dict):
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               "symlink_mirrors 项非对象")
        key = str(m.get("key", ""))
        if not _KEY_RE.match(key) or key in mirror_keys:
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               f"symlink_mirrors.key 非法/重复：{key!r}")
        src = Path(str(m.get("source_host", "")))
        if not src.is_absolute() or src.is_symlink() or not src.is_dir():
            raise ProductError("PLATFORM_CACHE_MISSING",
                               f"symlink_mirrors.source_host 缺失：{src}")
        csrc = _abs_target(m.get("container_source"),
                           "symlink_mirrors.container_source")
        tgt = _abs_target(m.get("target"), "symlink_mirrors.target")
        if tgt in targets:
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               f"挂载目标重复：{tgt}")
        if not any(csrc == rt or csrc.startswith(rt.rstrip("/") + "/")
                   for rt in ro_targets):
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               "symlink_mirrors.container_source 必须位于某 "
                               "readonly_mounts 目标之下")
        mirror_keys.add(key)
        targets.add(tgt)
        verified_mirrors.append({"key": key,
                                 "source_host": str(src.resolve()),
                                 "container_source": csrc,
                                 "target": tgt})
    verified_rw: list[dict] = []
    keys: set[str] = set()
    for m in rw:
        if not isinstance(m, dict):
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               "writable_mounts 项非对象")
        key = str(m.get("key", ""))
        if not _KEY_RE.match(key) or key in keys:
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               f"writable_mounts.key 非法/重复：{key!r}")
        tgt = _abs_target(m.get("target"), "writable_mounts.target")
        if tgt in targets:
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               f"挂载目标重复：{tgt}")
        keys.add(key)
        targets.add(tgt)
        verified_rw.append({"key": key, "target": tgt})
    env_out: dict[str, str] = {}
    for k, v in env.items():
        ks = str(k)
        if SL._is_credential_key(ks):
            raise ProductError("PLATFORM_PROFILE_CREDENTIAL_ENV",
                               f"平台清单 env 禁止凭据类变量：{ks}")
        if not isinstance(v, str):
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               f"平台清单 env 值必须为字符串：{ks}")
        env_out[ks] = v
    env_desc = prof.get("environment_description", "")
    if not isinstance(env_desc, str):
        raise ProductError("PLATFORM_PROFILE_INVALID",
                           "environment_description 必须为字符串")
    return {"schema": PROFILE_SCHEMA,
            "profile_id": str(prof["profile_id"]),
            "image": str(prof["image"]),
            "environment_description": env_desc,
            "readonly_mounts": verified_ro,
            "symlink_mirrors": verified_mirrors,
            "writable_mounts": verified_rw,
            "env": env_out,
            "source": str(p.resolve())}


@dataclass
class PlatformRuntime:
    profile_id: str | None = None
    image: str | None = None
    volumes: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    writable_dirs: list[str] = field(default_factory=list)
    readonly_verified: list[dict] = field(default_factory=list)
    mirrors: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"schema": "simpraxis.product.platform_runtime.v1",
                "profile_id": self.profile_id, "image": self.image,
                "volumes": list(self.volumes), "env": dict(self.env),
                "writable_dirs": list(self.writable_dirs),
                "readonly_verified": list(self.readonly_verified),
                "mirrors": list(self.mirrors)}


def prepare_platform_runtime(
        profile_path: "str | Path | None", *,
        writable_root: "str | Path | None",
        expected_image: "str | None" = None) -> PlatformRuntime:
    """加载并校验平台清单、准备只读/可写卷；缺缓存或校验失败即阻塞。"""
    if not profile_path:
        return PlatformRuntime()
    prof = load_platform_profile(profile_path)
    if expected_image and prof["image"] != expected_image:
        raise ProductError(
            "PLATFORM_PROFILE_IMAGE_MISMATCH",
            f"平台清单 image={prof['image']!r} != 任务环境 image={expected_image!r}")
    vols: list[str] = []
    wdirs: list[str] = []
    wenv = prof["writable_mounts"]
    if wenv and not writable_root:
        raise ProductError("PLATFORM_PROFILE_INVALID",
                           "有 writable_mounts 但未提供可写根")
    if wenv:
        wr = Path(writable_root)
        if wr.is_symlink():
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               "可写根不得为符号链接")
        wr.mkdir(parents=True, exist_ok=True, mode=0o700)
        wr.chmod(0o700)
        for m in wenv:
            d = wr / m["key"]
            if d.is_symlink():
                raise ProductError("PLATFORM_PROFILE_INVALID",
                                   f"可写卷不得为符号链接：{d}")
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
            d.chmod(0o700)
            vols.append(f"{d.resolve()}:{m['target']}:rw")
            wdirs.append(str(d))
    for m in prof["readonly_mounts"]:
        vols.append(f"{m['source']}:{m['target']}:ro")
    mirrors = prof.get("symlink_mirrors") or []
    mirror_records: list[dict] = []
    if mirrors:
        if not writable_root:
            raise ProductError("PLATFORM_PROFILE_INVALID",
                               "有 symlink_mirrors 但未提供可写根")
        wr = Path(writable_root)
        for m in mirrors:
            mdir = wr / f"mirror_{m['key']}"
            if mdir.is_symlink():
                raise ProductError("PLATFORM_PROFILE_INVALID",
                                   f"镜像目录不得为符号链接：{mdir}")
            if mdir.exists():
                raise ProductError("PLATFORM_PROFILE_INVALID",
                                   f"镜像目录已存在（应为每会话新建）：{mdir}")
            mdir.mkdir(parents=True, mode=0o700)
            src = Path(m["source_host"])
            csrc = m["container_source"]
            nfiles = 0
            ndirs = 0
            for dirpath, dirnames, filenames in os.walk(src):
                rel_dir = Path(dirpath).relative_to(src)
                dst_dir = mdir / rel_dir
                dst_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                ndirs += 1
                for fn in filenames:
                    sp = Path(dirpath) / fn
                    if sp.is_symlink() or not sp.is_file():
                        continue
                    lp = dst_dir / fn
                    lp.symlink_to(f"{csrc}/{rel_dir.as_posix()}/{fn}"
                                  if str(rel_dir) != "." else f"{csrc}/{fn}")
                    nfiles += 1
            vols.append(f"{mdir.resolve()}:{m['target']}:rw")
            mirror_records.append({"key": m["key"],
                                   "source_host": m["source_host"],
                                   "container_source": csrc,
                                   "target": m["target"],
                                   "host_dir": str(mdir.resolve()),
                                   "files": nfiles, "dirs": ndirs})
    return PlatformRuntime(
        profile_id=prof["profile_id"], image=prof["image"],
        volumes=vols, env=dict(prof["env"]), writable_dirs=wdirs,
        readonly_verified=[{"source": m["source"], "target": m["target"],
                            "manifest": m["manifest"],
                            "files": m["files"]}
                           for m in prof["readonly_mounts"]],
        mirrors=mirror_records)
