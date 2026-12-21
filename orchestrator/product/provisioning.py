"""T7 资源预置包络（SimPraxis 1.1 E 批 Track-3；ProductConfig 常设授权）。

把「下载 / 安装 / 清理」的常规情形纳入常设授权边界，越界才停下请示：

- **允许来源**：默认仅 ``hf-mirror``（主机 ``hf-mirror.com``）+ 配置显式白名单
  （``provisioning.allowed_sources``）。不在范围的来源一律拒绝（不静默放行）。
- **单批下载上限**：``max_batch_download_bytes``（默认 10 GiB）；批次总声明字节超限拒绝。
- **磁盘底线**：``min_free_bytes`` 不得低于 20 GiB（硬下限）；预置后预计剩余低于底线拒绝。
- **许可过滤**：仅开放许可清单（``OPEN_LICENSES``）可自动预置；受限/未知许可
  **仍须用户逐次批准**（配置不得静默打开 ``allow_restricted_licenses``）。
- **任务自有临时/缓存清理**：只允许清理配置的 task-owned 根（``cleanup_roots``）
  之下的**字面绝对路径**（禁通配符、禁符号链接、禁根自身、禁他方目录/旧封存/数据层）；
  **任何删除前先 ls 枚举并写审计日志**（``provisioning_audit.jsonl``）。
  **硬规则 6 删除守卫不放宽**，他方目录绝对禁止。

平台就绪检查（``ensure_platform_ready``）在包络内自动预置并报告回执；越界抛
``ProductError`` 停下请示。本批只做离线开发与 fixture 测试，不执行真实下载。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import urlsplit

from orchestrator.product.errors import ProductError

ENVELOPE_SCHEMA = "simpraxis.product.provisioning_envelope.v1"
RECEIPT_SCHEMA = "simpraxis.product.provisioning_receipt.v1"
CLEANUP_SCHEMA = "simpraxis.product.provisioning_cleanup.v1"
AUDIT_SCHEMA = "simpraxis.product.provisioning_audit.v1"

GIB = 1024 ** 3
HARD_DISK_FLOOR_BYTES = 20 * GIB
DEFAULT_MAX_BATCH_DOWNLOAD_BYTES = 10 * GIB
HF_MIRROR_HOST = "hf-mirror.com"
DEFAULT_ALLOWED_SOURCES = ("hf-mirror",)

#: 开放许可（SPDX 归一化小写）；其余（含 unknown/未声明/受限权重许可）一律请示。
OPEN_LICENSES = frozenset({
    "apache-2.0", "mit", "bsd-2-clause", "bsd-3-clause", "isc",
    "mpl-2.0", "cc0-1.0", "cc-by-4.0", "unlicense",
})

ALLOWED_CONFIG_KEYS = frozenset({
    "allowed_sources", "max_batch_download_bytes", "min_free_bytes",
    "cleanup_roots", "download_root", "audit_log", "task_owned_roots",
    "allow_restricted_licenses",
})

#: 绝不允许作为任务自有根/清理根的绝对路径：系统/家目录/挂载点本身（仅精确匹配）。
FORBIDDEN_EXACT_ROOTS = frozenset({
    "/", "/home", "/root", "/mnt", "/mnt/artifacts", "/tmp", "/var", "/etc",
    "/usr", "/opt", "/home/vipuser", "/mnt/artifacts/embodied-kb",
    "/home/vipuser/sim-praxis", "/home/vipuser/embodied-ai-sim-knowledge-base",
    "/home/vipuser/access",
})
#: 绝不允许碰的他方/受保护目录前缀（数据层、旧封存、他方产物/venv）。
FORBIDDEN_TASK_PREFIXES = (
    "/mnt/artifacts/embodied-kb/data",
    "/mnt/artifacts/run_a15_batch30_20261001",
    "/mnt/artifacts/smoke_20261003", "/mnt/artifacts/stage2",
    "/mnt/venvs/alpamayo", "/mnt/venvs/alpasim", "/mnt/venvs/flashdreams",
    "/mnt/artifacts/simpraxis/phase1", "/mnt/artifacts/simpraxis/phase2",
    "/mnt/artifacts/simpraxis/phase25", "/mnt/artifacts/simpraxis/phase26",
    "/mnt/artifacts/simpraxis/phase27", "/mnt/artifacts/simpraxis/phase281",
    "/home/vipuser/sim-praxis", "/home/vipuser/embodied-ai-sim-knowledge-base",
    "/home/vipuser/access",
)
_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _norm_license(value: Any) -> str:
    return re.sub(r"[\s_]+", "-", str(value or "").strip().lower())


def _norm_host(host: str) -> str:
    h = str(host).strip().lower().rstrip(".")
    if not h or "*" in h or "/" in h or not _HOST_RE.match(h) or "." not in h:
        raise ProductError("PROVISIONING_SOURCE_INVALID",
                           f"允许来源主机名非法：{host!r}")
    return h


def _parse_source_host(entry: Any) -> str:
    s = str(entry or "").strip()
    if not s:
        raise ProductError("PROVISIONING_SOURCE_INVALID", "允许来源为空")
    if s.lower() == "hf-mirror":
        return HF_MIRROR_HOST
    if "://" in s:
        u = urlsplit(s)
        if u.scheme.lower() not in ("https", "http"):
            raise ProductError("PROVISIONING_SOURCE_INVALID",
                               f"允许来源协议非法：{s!r}")
        if not u.hostname:
            raise ProductError("PROVISIONING_SOURCE_INVALID",
                               f"允许来源缺主机：{s!r}")
        return _norm_host(u.hostname)
    return _norm_host(s)


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _check_not_forbidden(path: Path, what: str) -> None:
    s = str(path)
    if s in FORBIDDEN_EXACT_ROOTS:
        raise ProductError(
            "PROVISIONING_PATH_FORBIDDEN",
            f"{what} 不得指向系统/家/挂载根：{s}")
    for pref in FORBIDDEN_TASK_PREFIXES:
        if s == pref or s.startswith(pref.rstrip("/") + "/"):
            raise ProductError(
                "PROVISIONING_PATH_FORBIDDEN",
                f"{what} 不得指向他方/受保护目录：{s}")


def _literal_abs(raw: Any, what: str) -> Path:
    if isinstance(raw, Path):
        s = str(raw)
    elif isinstance(raw, str):
        s = raw
    else:
        raise ProductError("PROVISIONING_PATH_INVALID", f"{what} 非路径")
    if not s or not s.startswith("/") or "\\" in s:
        raise ProductError("PROVISIONING_PATH_INVALID",
                           f"{what} 必须是绝对字面路径：{raw!r}")
    if any(ch in s for ch in "*?[]{}"):
        raise ProductError("PROVISIONING_PATH_INVALID",
                           f"{what} 禁止通配符：{raw!r}")
    if any(seg in (".", "..") for seg in s.split("/")):
        raise ProductError("PROVISIONING_PATH_INVALID",
                           f"{what} 禁止相对段：{raw!r}")
    p = Path(s)
    if p.exists() and p.is_symlink():
        raise ProductError("PROVISIONING_PATH_SYMLINK",
                           f"{what} 不得是符号链接：{s}")
    return p


def _resolve_inside(p: Path, root: Path, what: str) -> Path:
    rp = p.resolve(strict=False)
    rootr = root.resolve(strict=False)
    if not _is_under(rp, rootr) or rp == rootr:
        raise ProductError(
            "PROVISIONING_PATH_OUTSIDE_ROOT",
            f"{what} 必须在允许根 {rootr} 之下且不能是根自身：{p}")
    _check_not_forbidden(rp, what)
    return rp


class ProvisioningEnvelope:
    """常设预置授权边界（由 ProductConfig.provisioning 解析而来）。"""

    def __init__(self, root: "str | Path", *,
                 allowed_sources: Iterable[Any] = DEFAULT_ALLOWED_SOURCES,
                 max_batch_download_bytes: int = DEFAULT_MAX_BATCH_DOWNLOAD_BYTES,
                 min_free_bytes: int = HARD_DISK_FLOOR_BYTES,
                 cleanup_roots: Iterable[str] = ("cache", "tmp"),
                 download_root: str = "downloads",
                 audit_log: str = "state/provisioning_audit.jsonl",
                 task_owned_roots: Iterable[str] = (),
                 allow_restricted_licenses: bool = False):
        rootp = Path(root).resolve(strict=False)
        self.root = rootp
        if allow_restricted_licenses:
            raise ProductError(
                "PROVISIONING_RESTRICTED_NEEDS_APPROVAL",
                "受限/非开放许可权重不能由预置包络自动放行，仍须用户逐次批准")
        if not isinstance(max_batch_download_bytes, int) or \
                isinstance(max_batch_download_bytes, bool) or \
                max_batch_download_bytes <= 0:
            raise ProductError("PROVISIONING_CONFIG_INVALID",
                               "max_batch_download_bytes 必须为正整数")
        if not isinstance(min_free_bytes, int) or isinstance(min_free_bytes, bool) \
                or min_free_bytes < HARD_DISK_FLOOR_BYTES:
            raise ProductError(
                "PROVISIONING_DISK_FLOOR_INVALID",
                f"min_free_bytes 不得低于硬下限 20 GiB"
                f"（{HARD_DISK_FLOOR_BYTES}），收到 {min_free_bytes!r}")
        self.allowed_hosts: tuple[str, ...] = tuple(dict.fromkeys(
            _parse_source_host(x) for x in (allowed_sources or ())))
        if not self.allowed_hosts:
            raise ProductError("PROVISIONING_SOURCE_INVALID",
                               "allowed_sources 不能为空")
        self.max_batch_download_bytes = int(max_batch_download_bytes)
        self.min_free_bytes = int(min_free_bytes)

        owned: list[Path] = [rootp]
        for raw in task_owned_roots or ():
            p = _literal_abs(raw, "task_owned_roots")
            pr = p.resolve(strict=False)
            _check_not_forbidden(pr, "task_owned_roots")
            if pr not in owned:
                owned.append(pr)
        self.task_owned_roots = tuple(owned)

        croot_raw = cleanup_roots if cleanup_roots is not None else ()
        if isinstance(croot_raw, (str, Path)):
            raise ProductError("PROVISIONING_CONFIG_INVALID",
                               "cleanup_roots 必须是列表")
        cleanup: list[Path] = []
        for raw in croot_raw:
            p = Path(str(raw))
            p = p if p.is_absolute() else (rootp / p)
            p = _literal_abs(p, "cleanup_roots")
            pr = p.resolve(strict=False)
            _check_not_forbidden(pr, "cleanup_roots")
            ok_owner = next((o for o in owned
                             if _is_under(pr, o) and pr != o), None)
            if ok_owner is None:
                raise ProductError(
                    "PROVISIONING_PATH_OUTSIDE_ROOT",
                    f"cleanup_roots 必须位于 task-owned 根之下且不能是根自身：{raw!r}")
            if pr not in cleanup:
                cleanup.append(pr)
        self.cleanup_roots = tuple(cleanup)

        dl = Path(str(download_root))
        dl = dl if dl.is_absolute() else (rootp / dl)
        dl = _literal_abs(dl, "download_root")
        dlr = dl.resolve(strict=False)
        _check_not_forbidden(dlr, "download_root")
        if not any(_is_under(dlr, o) and dlr != o for o in owned):
            raise ProductError(
                "PROVISIONING_PATH_OUTSIDE_ROOT",
                f"download_root 必须在 task-owned 根之下：{download_root!r}")
        self.download_root = dlr
        al = Path(str(audit_log))
        al = al if al.is_absolute() else (rootp / al)
        al = _literal_abs(al, "audit_log")
        alr = al.resolve(strict=False)
        _check_not_forbidden(alr, "audit_log")
        if not any(_is_under(alr, o) and alr != o for o in owned):
            raise ProductError(
                "PROVISIONING_PATH_OUTSIDE_ROOT",
                f"audit_log 必须在 task-owned 根之下：{audit_log!r}")
        self.audit_log = alr

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": ENVELOPE_SCHEMA,
            "root": str(self.root),
            "allowed_hosts": list(self.allowed_hosts),
            "max_batch_download_bytes": self.max_batch_download_bytes,
            "min_free_bytes": self.min_free_bytes,
            "cleanup_roots": [str(p) for p in self.cleanup_roots],
            "download_root": str(self.download_root),
            "audit_log": str(self.audit_log),
            "task_owned_roots": [str(p) for p in self.task_owned_roots],
            "open_licenses": sorted(OPEN_LICENSES),
            "restricted_licenses_require_user_approval": True,
        }

    # -- audit --------------------------------------------------------------
    def _audit(self, record: Mapping[str, Any]) -> None:
        self.audit_log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        rec = {"schema": AUDIT_SCHEMA, "ts_iso": _now_iso(),
               "receipt_id": "prv-" + uuid.uuid4().hex[:12], **dict(record)}
        with self.audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        try:
            self.audit_log.chmod(0o600)
        except OSError:
            pass

    # -- sources / downloads -------------------------------------------------
    def check_source(self, url_or_host: str) -> str:
        s = str(url_or_host or "").strip()
        if not s:
            raise ProductError("PROVISIONING_SOURCE_DENIED", "来源为空")
        if "://" in s:
            u = urlsplit(s)
            if u.scheme.lower() not in ("https", "http"):
                raise ProductError("PROVISIONING_SOURCE_DENIED",
                                   f"来源协议不允许：{s!r}")
            host = str(u.hostname or "").lower()
            if u.scheme.lower() == "http":
                raise ProductError(
                    "PROVISIONING_SOURCE_DENIED",
                    f"仅允许 https 来源：{s!r}")
        else:
            host = s.lower().rstrip(".")
        if host not in self.allowed_hosts:
            raise ProductError(
                "PROVISIONING_SOURCE_DENIED",
                f"来源 {host or s!r} 不在预置包络白名单（允许：{list(self.allowed_hosts)}）；"
                "需用户另行批准")
        return host

    def _free_bytes(self, free_bytes: "int | None") -> int:
        if free_bytes is not None:
            if not isinstance(free_bytes, int) or isinstance(free_bytes, bool) \
                    or free_bytes < 0:
                raise ProductError("PROVISIONING_CONFIG_INVALID",
                                   "free_bytes 必须为非负整数")
            return free_bytes
        probe = self.root if self.root.exists() else self.root.parent
        return int(shutil.disk_usage(probe).free)

    def evaluate_download_batch(self, items: Iterable[Mapping[str, Any]], *,
                                free_bytes: "int | None" = None
                                ) -> dict[str, Any]:
        """评估一批下载是否在常设授权包络内（不执行任何网络/写盘）。"""
        norm_items: list[dict[str, Any]] = []
        total = 0
        for i, raw in enumerate(items or ()):
            if not isinstance(raw, Mapping):
                raise ProductError("PROVISIONING_PLAN_INVALID",
                                   f"第 {i} 项非对象")
            name = str(raw.get("name") or "").strip()
            if not name:
                raise ProductError("PROVISIONING_PLAN_INVALID",
                                   f"第 {i} 项缺 name")
            url = str(raw.get("url") or "").strip()
            host = self.check_source(url)
            nbytes = raw.get("bytes")
            if isinstance(nbytes, bool) or not isinstance(nbytes, int) \
                    or nbytes <= 0:
                raise ProductError(
                    "PROVISIONING_PLAN_INVALID",
                    f"项 {name!r} 的 bytes 必须为正整数（实际声明大小）")
            lic = _norm_license(raw.get("license"))
            if lic not in OPEN_LICENSES:
                raise ProductError(
                    "PROVISIONING_LICENSE_RESTRICTED",
                    f"项 {name!r} 许可 {raw.get('license')!r} 非开放许可"
                    f"（开放清单：{sorted(OPEN_LICENSES)}）；受限权重仍须用户逐次批准")
            dest_rel = str(raw.get("dest_rel") or name)
            dp = Path(dest_rel)
            if dp.is_absolute() or any(seg in ("", ".", "..") for seg in
                                       dest_rel.split("/")):
                raise ProductError("PROVISIONING_PATH_INVALID",
                                   f"项 {name!r} dest_rel 非法：{dest_rel!r}")
            dest = (self.download_root / dp).resolve(strict=False)
            if not _is_under(dest, self.download_root) or dest == self.download_root:
                raise ProductError("PROVISIONING_PATH_OUTSIDE_ROOT",
                                   f"项 {name!r} 下载目标越界：{dest}")
            _check_not_forbidden(dest, f"下载目标 {name}")
            total += nbytes
            norm_items.append({
                "name": name, "url": url, "host": host, "bytes": nbytes,
                "license": lic, "dest": str(dest), "dest_rel": dest_rel,
                "sha256": str(raw.get("sha256") or ""),
            })
        if total > self.max_batch_download_bytes:
            raise ProductError(
                "PROVISIONING_BATCH_CAP_EXCEEDED",
                f"单批下载声明总量 {total} B 超过上限 "
                f"{self.max_batch_download_bytes} B；需拆批或用户另行批准")
        free = self._free_bytes(free_bytes)
        if free - total < self.min_free_bytes:
            raise ProductError(
                "PROVISIONING_DISK_FLOOR",
                f"预计剩余 {free - total} B 低于磁盘底线 {self.min_free_bytes} B"
                f"（当前可用 {free} B）；停下请示")
        return {
            "schema": ENVELOPE_SCHEMA,
            "status": "within_envelope", "auto_approved": True,
            "items": norm_items, "total_bytes": total,
            "free_bytes_before": free,
            "free_bytes_after_estimate": free - total,
            "limits": {"allowed_hosts": list(self.allowed_hosts),
                       "max_batch_download_bytes": self.max_batch_download_bytes,
                       "min_free_bytes": self.min_free_bytes,
                       "open_licenses": sorted(OPEN_LICENSES)},
        }

    def apply_download_batch(self, items: Iterable[Mapping[str, Any]],
                             fetcher: Callable[[Mapping[str, Any], Path], Any],
                             *, free_bytes: "int | None" = None
                             ) -> dict[str, Any]:
        """在包络内执行一批下载（fetcher 注入；越界在调用 fetcher 前即拒绝）。

        fetcher(item, dest_path) 可返回写入字节数或 None；写入文件后按真实文件
        字节复核上限/声明大小/可选 sha256，并写审计记录。
        """
        plan = self.evaluate_download_batch(items, free_bytes=free_bytes)
        receipt_items: list[dict[str, Any]] = []
        actual_total = 0
        try:
            for it in plan["items"]:
                dest = Path(it["dest"])
                dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if dest.exists() and dest.is_symlink():
                    raise ProductError("PROVISIONING_PATH_SYMLINK",
                                       f"下载目标不得为符号链接：{dest}")
                ret = fetcher(it, dest)
                if dest.is_file():
                    actual = dest.stat().st_size
                    sha = hashlib.sha256(dest.read_bytes()).hexdigest()
                elif isinstance(ret, int) and not isinstance(ret, bool):
                    actual = int(ret)
                    sha = ""
                else:
                    raise ProductError(
                        "PROVISIONING_FETCH_FAILED",
                        f"项 {it['name']!r} 未产生文件且未报告字节数")
                if actual > it["bytes"]:
                    raise ProductError(
                        "PROVISIONING_DOWNLOAD_SIZE_MISMATCH",
                        f"项 {it['name']!r} 实际 {actual} B 超过声明 {it['bytes']} B")
                if it["sha256"] and sha and sha != it["sha256"]:
                    raise ProductError(
                        "PROVISIONING_DOWNLOAD_SHA_MISMATCH",
                        f"项 {it['name']!r} sha256 不符")
                actual_total += actual
                if actual_total > self.max_batch_download_bytes:
                    raise ProductError(
                        "PROVISIONING_BATCH_CAP_EXCEEDED",
                        f"实际下载累计 {actual_total} B 超过上限 "
                        f"{self.max_batch_download_bytes} B")
                receipt_items.append({"name": it["name"], "url": it["url"],
                                      "host": it["host"], "license": it["license"],
                                      "bytes_declared": it["bytes"],
                                      "bytes_actual": actual,
                                      "sha256": sha, "dest": str(dest)})
        except Exception as exc:
            self._audit({"action": "download_batch", "status": "failed",
                         "error": f"{type(exc).__name__}: {exc}",
                         "items_requested": [it["name"] for it in plan["items"]],
                         "items_completed": [x["name"] for x in receipt_items]})
            raise
        receipt = {
            "schema": RECEIPT_SCHEMA, "status": "applied",
            "auto_approved": True, "items": receipt_items,
            "total_bytes_declared": plan["total_bytes"],
            "total_bytes_actual": actual_total,
            "free_bytes_before": plan["free_bytes_before"],
            "limits": plan["limits"],
        }
        self._audit({"action": "download_batch", "status": "applied",
                     "items": receipt_items, "total_bytes": actual_total,
                     "limits": plan["limits"]})
        return receipt

    # -- task-owned cleanup ---------------------------------------------------
    def cleanup_task_paths(self, paths: Iterable[Any], *, apply: bool = False
                           ) -> dict[str, Any]:
        """ls-before-rm 清理任务自有临时/缓存；任何越界/通配/符号链接/根自身即拒。"""
        if not self.cleanup_roots:
            raise ProductError("PROVISIONING_PATH_FORBIDDEN",
                               "未配置 cleanup_roots，禁止清理")
        checked: list[Path] = []
        for raw in paths:
            p = _literal_abs(raw, "cleanup 路径")
            pr = p.resolve(strict=False)
            in_root = any(_is_under(pr, c) and pr != c
                          for c in self.cleanup_roots)
            if not in_root:
                raise ProductError(
                    "PROVISIONING_PATH_FORBIDDEN",
                    f"清理路径必须位于 cleanup_roots 之下且不能是根自身："
                    f"{raw!r}（允许根：{[str(c) for c in self.cleanup_roots]}）")
            _check_not_forbidden(pr, "cleanup 路径")
            if pr not in checked:
                checked.append(pr)
        entries_out: list[dict[str, Any]] = []
        total_bytes = 0
        missing: list[str] = []
        for pr in checked:
            if not pr.exists():
                missing.append(str(pr))
                continue
            if pr.is_symlink():
                raise ProductError("PROVISIONING_PATH_SYMLINK",
                                   f"清理路径不得为符号链接：{pr}")
            listing: list[dict[str, Any]] = []
            files = [pr] if pr.is_file() else sorted(pr.rglob("*"))
            for q in files:
                try:
                    if q.is_symlink():
                        listing.append({"path": str(q),
                                        "kind": "symlink"})
                    elif q.is_dir():
                        listing.append({"path": str(q), "kind": "dir"})
                    elif q.is_file():
                        sz = q.stat().st_size
                        total_bytes += sz
                        listing.append({"path": str(q), "kind": "file",
                                        "bytes": sz})
                except OSError:
                    continue
            entries_out.append({"path": str(pr), "entries_count": len(listing),
                                "listing": listing[:500],
                                "listing_truncated": len(listing) > 500})
        summary = {"schema": CLEANUP_SCHEMA, "applied": bool(apply),
                   "root": str(self.root),
                   "targets": entries_out, "missing": missing,
                   "total_bytes": total_bytes,
                   "cleanup_roots": [str(c) for c in self.cleanup_roots]}
        # ls-before-rm：先落审计（含枚举清单），再删除
        self._audit({"action": "cleanup" if apply else "cleanup_plan",
                     "status": "listed", "targets": entries_out,
                     "missing": missing, "total_bytes": total_bytes})
        if apply:
            for pr in checked:
                if not pr.exists():
                    continue
                if pr.is_symlink():
                    raise ProductError("PROVISIONING_PATH_SYMLINK",
                                       f"清理路径变为符号链接：{pr}")
                if pr.is_dir():
                    shutil.rmtree(pr)
                else:
                    pr.unlink()
                if pr.exists():
                    raise ProductError("PROVISIONING_CLEANUP_FAILED",
                                       f"清理后仍存在：{pr}")
            self._audit({"action": "cleanup", "status": "applied",
                         "targets": [str(p) for p in checked],
                         "total_bytes": total_bytes})
        return summary


def validate_provisioning_config(root: "str | Path",
                                 raw: Mapping[str, Any] | None) -> None:
    """ProductConfig.validate 调用：配置期即校验包络（非法即 CONFIG 拒绝）。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ProductError("PROVISIONING_CONFIG_INVALID",
                           "provisioning 必须是对象")
    unknown = sorted(set(raw) - ALLOWED_CONFIG_KEYS)
    if unknown:
        raise ProductError("PROVISIONING_CONFIG_INVALID",
                           f"provisioning 含未知键：{unknown}")
    ProvisioningEnvelope(
        root,
        allowed_sources=raw.get("allowed_sources", DEFAULT_ALLOWED_SOURCES),
        max_batch_download_bytes=raw.get(
            "max_batch_download_bytes", DEFAULT_MAX_BATCH_DOWNLOAD_BYTES),
        min_free_bytes=raw.get("min_free_bytes", HARD_DISK_FLOOR_BYTES),
        cleanup_roots=raw.get("cleanup_roots", ("cache", "tmp")),
        download_root=raw.get("download_root", "downloads"),
        audit_log=raw.get("audit_log", "state/provisioning_audit.jsonl"),
        task_owned_roots=raw.get("task_owned_roots", ()),
        allow_restricted_licenses=bool(
            raw.get("allow_restricted_licenses", False)))


def envelope_from_config(cfg: Any) -> ProvisioningEnvelope:
    raw = dict(getattr(cfg, "provisioning", {}) or {})
    return ProvisioningEnvelope(cfg.root, **{
        "allowed_sources": raw.get("allowed_sources", DEFAULT_ALLOWED_SOURCES),
        "max_batch_download_bytes": raw.get(
            "max_batch_download_bytes", DEFAULT_MAX_BATCH_DOWNLOAD_BYTES),
        "min_free_bytes": raw.get("min_free_bytes", HARD_DISK_FLOOR_BYTES),
        "cleanup_roots": raw.get("cleanup_roots", ("cache", "tmp")),
        "download_root": raw.get("download_root", "downloads"),
        "audit_log": raw.get("audit_log", "state/provisioning_audit.jsonl"),
        "task_owned_roots": raw.get("task_owned_roots", ()),
        "allow_restricted_licenses": bool(
            raw.get("allow_restricted_licenses", False)),
    })


def ensure_platform_ready(envelope: ProvisioningEnvelope,
                          profile_path: "str | Path", *,
                          plan_items: "Iterable[Mapping[str, Any]] | None" = None,
                          fetcher: "Callable[[Mapping[str, Any], Path], Any] | None" = None,
                          writable_root: "str | Path | None" = None,
                          expected_image: "str | None" = None,
                          free_bytes: "int | None" = None
                          ) -> dict[str, Any]:
    """平台就绪检查：就绪→报告；缺缓存且计划在包络内→自动预置并报告；越界→抛错请示。"""
    from orchestrator.product.platform_profile import prepare_platform_runtime
    try:
        rt = prepare_platform_runtime(
            profile_path, writable_root=writable_root,
            expected_image=expected_image)
        return {"status": "ready", "provisioned": False,
                "runtime": rt.to_dict()}
    except ProductError as exc:
        if exc.code not in ("PLATFORM_CACHE_MISSING",
                            "PLATFORM_PROFILE_INVALID") or \
                plan_items is None or fetcher is None:
            raise
        if exc.code == "PLATFORM_PROFILE_INVALID":
            raise
        receipt = envelope.apply_download_batch(
            plan_items, fetcher, free_bytes=free_bytes)
        rt = prepare_platform_runtime(
            profile_path, writable_root=writable_root,
            expected_image=expected_image)
        return {"status": "auto_provisioned", "provisioned": True,
                "receipt": receipt, "runtime": rt.to_dict()}
