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
import subprocess
import time
import urllib.request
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
    "allow_restricted_licenses", "allowed_mirror_hosts",
    "max_install_seconds",
})

#: A3：包管理器仅允许已授权镜像源（清华 / USTC）；可用配置收窄，不可扩到别家。
PACKAGE_MIRROR_HOSTS = frozenset({
    "pypi.tuna.tsinghua.edu.cn", "mirrors.tuna.tsinghua.edu.cn",
    "mirrors.ustc.edu.cn", "pypi.mirrors.ustc.edu.cn",
})
DEFAULT_ALLOWED_MIRROR_HOSTS = tuple(sorted(PACKAGE_MIRROR_HOSTS))
PROXY_ENV_KEYS = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY",
                  "HTTPS_PROXY", "ALL_PROXY")
#: H3：默认适配器子进程最小显式环境白名单（绝不透传宿主凭据/云凭据）。
SAFE_RUNTIME_ENV_KEYS = frozenset({
    "PATH", "HOME", "LANG", "LC_ALL", "LANGUAGE", "TMPDIR", "PYTHONPATH",
    "MUJOCO_GL", "PYOPENGL_PLATFORM", "NVIDIA_DRIVER_CAPABILITIES",
    "CUDA_VISIBLE_DEVICES"})
_SECRET_PATTERNS = (
    re.compile(r"(?i)(sk-[A-Za-z0-9_-]{8,})"),
    re.compile(r"(?i)(gh[pous]_[A-Za-z0-9]{12,})"),
    re.compile(r"(?i)(AKIA[0-9A-Z]{12,})"),
    re.compile(r"(?i)(bearer\s+[A-Za-z0-9._-]{12,})"),
    re.compile(r"(?i)((?:ANTHROPIC|OPENAI|API|SECRET|TOKEN|PASSWORD|ACCESS|"
               r"PRIVATE)[A-Z0-9_]*\s*[=:]\s*\S{6,})"),
)


def sanitize_runtime_env(extra: "Mapping[str, Any] | None" = None,
                         host_env: "Mapping[str, str] | None" = None,
                         *, trusted: bool = False) -> dict[str, str]:
    """H3：最小显式环境（仅白名单键），剥离全部凭据/代理/云 env。

    H2：recipe env 不得注入 PIP_*/PROVISIONING_* 等镜像/来源重定向键
    （PIP_CONFIG_FILE/PIP_FIND_LINKS/PIP_TRUSTED_HOST 等一律拒绝），只允许
    适配器内部 trusted 注入。
    """
    src = os.environ if host_env is None else host_env
    env: dict[str, str] = {}
    for k in SAFE_RUNTIME_ENV_KEYS:
        if k in src and str(src[k]):
            env[k] = str(src[k])
    for k, v in dict(extra or {}).items():
        ks = str(k)
        if ks.startswith(("PIP_", "PROVISIONING_", "APT_")) and not trusted:
            raise ProductError(
                "PROVISIONING_ENV_FORBIDDEN",
                f"recipe env 不得设置包源/预置重定向键：{ks}")
        if ks in SAFE_RUNTIME_ENV_KEYS or \
                (trusted and (ks in ("SIMPRAXIS_APT_MIRROR",
                                     "SIMPRAXIS_USE_PROXY", "APT_CONFIG")
                              or ks.startswith(("PIP_", "PROVISIONING_")))):
            env[ks] = str(v)
    env["SIMPRAXIS_USE_PROXY"] = "0"
    env["MUJOCO_GL"] = "egl"
    env["PYOPENGL_PLATFORM"] = "egl"
    return env


def _check_batch_budget(envelope: ProvisioningEnvelope,
                        items: "Iterable[Mapping[str, Any]]",
                        free_bytes: "int | None" = None) -> tuple[int, int]:
    total = 0
    for i, a in enumerate(items or ()):
        b = a.get("bytes") if isinstance(a, Mapping) else None
        if isinstance(b, bool) or not isinstance(b, int) or b <= 0:
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"资产 {i} 缺显式正 bytes")
        total += b
    if total > envelope.max_batch_download_bytes:
        raise ProductError("PROVISIONING_BATCH_CAP_EXCEEDED",
                           f"已批准资产声明总量 {total} B 超过单批上限 "
                           f"{envelope.max_batch_download_bytes} B")
    free = envelope._free_bytes(free_bytes)
    if free - total < envelope.min_free_bytes:
        raise ProductError("PROVISIONING_DISK_FLOOR",
                           f"预计剩余 {free - total} B 低于磁盘底线 "
                           f"{envelope.min_free_bytes} B（当前 {free} B）")
    return total, free


def redact_runtime_output(text: str) -> str:
    out = str(text or "")
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[redacted]", out)
    return out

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
    "/home/vipuser/access", "/mnt/artifacts/simpraxis/core/d",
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


def _parse_source_rule(entry: Any) -> dict[str, str]:
    """允许来源：主机或 https://host/path-prefix（主机+路径前缀白名单）。"""
    s = str(entry or "").strip()
    if not s:
        raise ProductError("PROVISIONING_SOURCE_INVALID", "允许来源为空")
    if s.lower() == "hf-mirror":
        return {"host": HF_MIRROR_HOST, "path_prefix": ""}
    if "://" in s:
        u = urlsplit(s)
        if u.scheme.lower() not in ("https", "http"):
            raise ProductError("PROVISIONING_SOURCE_INVALID",
                               f"允许来源协议非法：{s!r}")
        if not u.hostname:
            raise ProductError("PROVISIONING_SOURCE_INVALID",
                               f"允许来源缺主机：{s!r}")
        if u.query or u.fragment:
            raise ProductError("PROVISIONING_SOURCE_INVALID",
                               f"允许来源不得带 query/fragment：{s!r}")
        host = _norm_host(u.hostname)
        path = u.path or ""
        prefix = ("/" + path.strip("/")) if path.strip("/") else ""
        return {"host": host, "path_prefix": prefix}
    if "/" in s:
        host_raw, _, rest = s.partition("/")
        host = _norm_host(host_raw)
        prefix = ("/" + rest.strip("/")) if rest.strip("/") else ""
        return {"host": host, "path_prefix": prefix}
    return {"host": _norm_host(s), "path_prefix": ""}


def _parse_source_host(entry: Any) -> str:
    return _parse_source_rule(entry)["host"]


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
                 allow_restricted_licenses: bool = False,
                 allowed_mirror_hosts: Iterable[Any] = DEFAULT_ALLOWED_MIRROR_HOSTS,
                 max_install_seconds: int = 1800):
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
        rules = [_parse_source_rule(x) for x in (allowed_sources or ())]
        if not rules:
            raise ProductError("PROVISIONING_SOURCE_INVALID",
                               "allowed_sources 不能为空")
        # 去重（host,prefix）
        seen_rules: set[tuple[str, str]] = set()
        self.source_rules: list[dict[str, str]] = []
        for r in rules:
            key = (r["host"], r["path_prefix"])
            if key not in seen_rules:
                seen_rules.add(key)
                self.source_rules.append(r)
        self.allowed_hosts: tuple[str, ...] = tuple(dict.fromkeys(
            r["host"] for r in self.source_rules))
        if isinstance(max_install_seconds, bool) or \
                not isinstance(max_install_seconds, int) or \
                max_install_seconds <= 0:
            raise ProductError("PROVISIONING_CONFIG_INVALID",
                               "max_install_seconds 必须为正整数")
        self.max_install_seconds = int(max_install_seconds)
        mirrors: list[str] = []
        for raw_m in (allowed_mirror_hosts or ()):
            m = _parse_source_host(raw_m)
            if m not in PACKAGE_MIRROR_HOSTS:
                raise ProductError(
                    "PROVISIONING_MIRROR_DENIED",
                    f"包镜像源仅允许清华/USTC：{raw_m!r}（允许："
                    f"{sorted(PACKAGE_MIRROR_HOSTS)}）")
            if m not in mirrors:
                mirrors.append(m)
        if not mirrors:
            raise ProductError("PROVISIONING_MIRROR_DENIED",
                               "allowed_mirror_hosts 不能为空")
        self.allowed_mirror_hosts: tuple[str, ...] = tuple(mirrors)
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
            "allowed_source_rules": [dict(r) for r in self.source_rules],
            "allowed_mirror_hosts": list(self.allowed_mirror_hosts),
            "max_install_seconds": self.max_install_seconds,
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
        url_path = ""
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
            url_path = u.path or "/"
        else:
            host = s.lower().rstrip(".")
        if host not in self.allowed_hosts:
            raise ProductError(
                "PROVISIONING_SOURCE_DENIED",
                f"来源 {host or s!r} 不在预置包络白名单（允许：{list(self.allowed_hosts)}）；"
                "需用户另行批准")
        host_rules = [r for r in self.source_rules if r["host"] == host]
        if "://" in s:
            matched = False
            for r in host_rules:
                pfx = r["path_prefix"]
                if not pfx or url_path == pfx or \
                        url_path.startswith(pfx + "/"):
                    matched = True
                    break
            if not matched:
                raise ProductError(
                    "PROVISIONING_SOURCE_DENIED",
                    f"来源路径 {url_path!r} 不在主机 {host} 的路径前缀白名单"
                    f"（允许：{[r['path_prefix'] for r in host_rules]}）")
        return host

    def check_package_mirror(self, url_or_host: str) -> str:
        """A3：pip/apt 包源只允许配置白名单内的清华/USTC 主机。"""
        s = str(url_or_host or "").strip()
        if not s:
            raise ProductError("PROVISIONING_MIRROR_DENIED", "镜像源为空")
        if "://" in s:
            u = urlsplit(s)
            if u.scheme.lower() != "https":
                raise ProductError("PROVISIONING_MIRROR_DENIED",
                                   f"包镜像源须为 https：{s!r}")
            host = str(u.hostname or "").lower().rstrip(".")
        else:
            host = s.lower().rstrip(".")
        if host not in self.allowed_mirror_hosts:
            raise ProductError(
                "PROVISIONING_MIRROR_DENIED",
                f"包镜像源 {host!r} 不在授权清单（{list(self.allowed_mirror_hosts)}）；"
                "仅允许已授权清华/USTC 镜像")
        return host

    @staticmethod
    def direct_build_env(base_env: "Mapping[str, str] | None" = None
                         ) -> dict[str, str]:
        """A3：容器构建直连——剥离全部代理变量并显式 SIMPRAXIS_USE_PROXY=0。"""
        env = {str(k): str(v) for k, v in dict(base_env or {}).items()
               if str(k) not in PROXY_ENV_KEYS
               and str(k).lower() not in ("http_proxy", "https_proxy",
                                          "all_proxy")}
        env["SIMPRAXIS_USE_PROXY"] = "0"
        return env

    @staticmethod
    def guard_build_argv(argv: Iterable[Any],
                         base_env: "Mapping[str, str] | None" = None
                         ) -> dict[str, str]:
        if any("proxy" in str(a).lower() for a in (argv or ())):
            raise ProductError("PROVISIONING_BUILD_PROXY_FORBIDDEN",
                               "容器构建 argv 不得携带代理参数")
        return ProvisioningEnvelope.direct_build_env(base_env)

    def check_disk_floor(self, free_bytes: "int | None" = None) -> int:
        free = self._free_bytes(free_bytes)
        if free < self.min_free_bytes:
            raise ProductError(
                "PROVISIONING_DISK_FLOOR",
                f"可用磁盘 {free} B 低于底线 {self.min_free_bytes} B；停止新获取")
        return free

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


def _license_allowed(license_raw: Any,
                     approval: "Mapping[str, Any] | None") -> tuple[str, bool]:
    """返回 (normalized_license, allowed)；受限/未知许可须显式用户逐次批准记录。"""
    lic = _norm_license(license_raw)
    if lic in OPEN_LICENSES:
        return lic, True
    if isinstance(approval, Mapping):
        approver = str(approval.get("approver_id") or "").strip()
        ref = str(approval.get("approval_ref") or "").strip()
        appr_lic = _norm_license(approval.get("license"))
        approved = approval.get("approved") is True
        if approved and approver and ref and appr_lic == lic:
            return lic, True
    return lic, False


def normalization_license(value: Any) -> str:
    return _norm_license(value)


def _default_image_inspect(name: str) -> "str | None":
    try:
        r = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", name],
            capture_output=True, text=True, timeout=10,
            env=sanitize_runtime_env())
    except Exception:  # noqa: BLE001
        return None
    if r.returncode != 0:
        return None
    return redact_runtime_output((r.stdout or "").strip()) or None


def _default_image_pull(image: str, item: Mapping[str, Any]) -> Any:
    env = sanitize_runtime_env()
    r = subprocess.run(["docker", "pull", image], capture_output=True,
                       text=True, timeout=1800, env=env)
    if r.returncode != 0:
        raise ProductError("PROVISIONING_IMAGE_PULL_FAILED",
                           f"docker pull {image} rc={r.returncode}: "
                           f"{redact_runtime_output((r.stderr or '')[-400:])}")
    return {"digest": _default_image_inspect(image)}


def _default_fetch(item: Mapping[str, Any], dest: Path) -> int:
    url = str(item.get("url") or "")
    if not url.startswith("https://"):
        raise ProductError("PROVISIONING_SOURCE_DENIED",
                           f"仅允许 https 下载：{url!r}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    limit = int(item.get("bytes") or 0)
    total = 0
    try:
        with opener.open(url, timeout=120) as resp, dest.open("wb") as fh:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if limit and total > limit:
                    raise ProductError(
                        "PROVISIONING_DOWNLOAD_SIZE_MISMATCH",
                        f"下载 {url} 超过声明 {limit} B")
                fh.write(chunk)
    except ProductError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ProductError("PROVISIONING_FETCH_FAILED",
                           f"下载失败：{type(exc).__name__}: {exc}") from None
    return total


def _validate_command_urls(commands: Any, envelope: "ProvisioningEnvelope | None"
                           ) -> None:
    if envelope is None:
        return
    SHELL_META = set("$;|&><`\n\r()\\")
    for cmd in (commands or []):
        text = str(cmd)
        if any(ch in text for ch in SHELL_META):
            raise ProductError(
                "PROVISIONING_COMMAND_DENIED",
                "默认适配器不接受 shell 元字符/变量拼接命令（仅受控 argv）")
        words = [w.strip("'\"") for w in text.split()]
        if not words:
            continue
        low = text.lower()
        base = words[0].split("/")[-1]
        is_pkg = base in ("pip", "pip3", "apt", "apt-get", "uv", "conda") or \
            any(x in low for x in ("pip ", "apt ", "apt-get "))
        checks: list[str] = []

        def _from_url_like(w: str) -> None:
            if w.startswith(("http://", "https://")):
                checks.append(w)
            elif w.startswith("git@"):
                rest = w.split("@", 1)[1]
                host, _, path = rest.partition(":")
                checks.append(f"https://{host}/{path.lstrip('/')}")

        for i, w in enumerate(words):
            _from_url_like(w)
            if base in ("echo", "python", "python3", "bash", "sh"):
                # 参数里若含 URL/裸 host 仍需按信封校验
                if "://" in w or w.startswith("git@"):
                    checks.append(w if "://" in w else
                                  "https://" + w.split("@", 1)[1].replace(":", "/"))
        if base in ("curl", "wget"):
            # 解析选项及其参数，定位 URL；无 scheme 的 host/path 也校验
            opt_with_arg = {"-o", "-O", "--output", "-H", "--header", "-d",
                            "--data", "-X", "--request", "--url", "-u",
                            "--user", "-A", "--user-agent", "--connect-timeout",
                            "-m", "--max-time", "--retry", "--proxy", "-x"}
            urls: list[str] = []
            j = 1
            while j < len(words):
                w = words[j]
                if w in opt_with_arg and j + 1 < len(words):
                    j += 2
                    continue
                if w.startswith("--url="):
                    urls.append(w.split("=", 1)[1])
                    j += 1
                    continue
                if w == "--url" and j + 1 < len(words):
                    urls.append(words[j + 1])
                    j += 2
                    continue
                if w.startswith("-"):
                    j += 1
                    continue
                urls.append(w)
                j += 1
            if not urls:
                raise ProductError("PROVISIONING_SOURCE_DENIED",
                                   "curl/wget 命令未提供可校验 URL")
            for u in urls:
                if "://" in u:
                    checks.append(u)
                elif "." in u or u == "localhost":
                    checks.append("https://" + u.lstrip("/"))
                else:
                    # 裸 token 可能是变量/路径，保守拒绝无法校验目标
                    raise ProductError(
                        "PROVISIONING_SOURCE_DENIED",
                        f"curl/wget 目标不可静态校验：{u!r}")
        if base == "git" and "clone" in words:
            idx = words.index("clone")
            for w in words[idx + 1:]:
                if str(w).startswith("-"):
                    continue
                if "://" in str(w) or str(w).startswith("git@"):
                    checks.append(str(w) if "://" in str(w) else
                                  "https://" + str(w).split("@", 1)[1].replace(":", "/"))
                else:
                    checks.append("https://" + str(w).lstrip("/"))
                break
        if is_pkg:
            for i, w in enumerate(words):
                if w in ("--index-url", "--extra-index-url", "--find-links",
                         "-i", "-f", "--trusted-host", "-o", "--option") and \
                        i + 1 < len(words):
                    val = words[i + 1]
                    if "://" in val:
                        checks.append(val)
                    elif "." in val:
                        checks.append("https://" + val)
            for tok in words:
                for pat in re.findall(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}", tok):
                    if "://" not in tok and pat.lower() != "pypi.org":
                        checks.append("https://" + pat)
        for item in checks:
            if "://" not in item:
                continue
            host = (urlsplit(item).hostname or "").lower()
            if is_pkg and base in ("pip", "pip3", "uv", "conda", "apt",
                                   "apt-get"):
                if host not in envelope.allowed_mirror_hosts:
                    raise ProductError(
                        "PROVISIONING_MIRROR_DENIED",
                        f"包管理器命令使用未授权镜像源 {host!r}"
                        f"（仅允许 {list(envelope.allowed_mirror_hosts)}）")
                continue
            # 全信封校验：含 path_prefix 规则（前缀外/无路径拒绝）
            envelope.check_source(item)



def _asset_env_key(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]+", "_", str(name)).upper().strip("_")
    return f"PROVISIONING_ASSET_{clean or 'ITEM'}"


def _verify_fetched_asset(envelope: ProvisioningEnvelope,
                          asset: Mapping[str, Any],
                          fetcher: "Callable[[Mapping[str, Any], Path], Any] | None"
                          ) -> dict[str, Any]:
    """H2：默认适配器按信封校验并 fetch 资产，复核 bytes/sha256/版本/许可。"""
    source = str(asset.get("source") or asset.get("url") or "")
    host = envelope.check_source(source)
    name = str(asset.get("name") or "asset")
    sha_want = str(asset.get("sha256") or "").strip().lower()
    version = str(asset.get("version") or "").strip()
    lic_raw = asset.get("license")
    lic = _norm_license(lic_raw)
    approval = None
    if isinstance(envelope.__dict__.get("_approvals"), Mapping):
        approval = envelope.__dict__["_approvals"].get(name)
    if lic not in OPEN_LICENSES:
        ok_appr = isinstance(approval, Mapping) and \
            approval.get("approved") is True and \
            str(approval.get("approver_id") or "").strip() and \
            str(approval.get("approval_ref") or "").strip() and \
            _norm_license(approval.get("license")) == lic and \
            ((asset.get("license_approved_by_user") is True) or
             (asset.get("_approved") is True))
        if not ok_appr and not asset.get("license_approved_by_user"):
            raise ProductError("PROVISIONING_LICENSE_RESTRICTED",
                               f"资产 {name!r} 许可非开放且无用户批准")
    if not sha_want or len(sha_want) != 64:
        raise ProductError("PROVISIONING_PLAN_INVALID",
                           f"资产 {name!r} 缺 64 位 sha256")
    dest_rel = str(asset.get("dest_rel") or name).strip()
    dp = Path(dest_rel)
    if dp.is_absolute() or any(seg in ("", ".", "..")
                               for seg in dest_rel.split("/")):
        raise ProductError("PROVISIONING_PATH_INVALID",
                           f"资产 {name!r} dest_rel 非法")
    dest = (envelope.download_root / dp).resolve(strict=False)
    if not _is_under(dest, envelope.download_root) or dest == envelope.download_root:
        raise ProductError("PROVISIONING_PATH_OUTSIDE_ROOT",
                           f"资产 {name!r} 下载目标越界")
    item = {"name": name, "url": source, "host": host,
            "bytes": int(asset.get("bytes") or 0),
            "license": lic, "dest_rel": dest_rel, "dest": str(dest),
            "sha256": sha_want, "version": version}
    if not dest.is_file():
        if fetcher is None:
            raise ProductError("PROVISIONING_ADAPTER_MISSING",
                               f"资产 {name!r} 缺件且无 fetcher 适配器")
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fetcher(item, dest)
    if not dest.is_file():
        raise ProductError("PROVISIONING_FETCH_FAILED",
                           f"资产 {name!r} 获取后文件缺失")
    actual = dest.stat().st_size
    got = hashlib.sha256(dest.read_bytes()).hexdigest()
    if item["bytes"] and actual > item["bytes"]:
        raise ProductError("PROVISIONING_DOWNLOAD_SIZE_MISMATCH",
                           f"资产 {name!r} 实际 {actual} B 超过声明 {item['bytes']} B")
    if got.lower() != sha_want:
        raise ProductError("PROVISIONING_DOWNLOAD_SHA_MISMATCH",
                           f"资产 {name!r} sha256 不符（期望 {sha_want[:12]}… "
                           f"实际 {got[:12]}…）")
    return {"name": name, "source": source, "host": host,
            "version": version, "sha256": got, "license": lic,
            "bytes_actual": actual, "dest": str(dest),
            "fetched": True, "verified": True}


def _run_recipe_commands(commands: Any, *, kind: str,
                         extra_env: "Mapping[str, str] | None" = None,
                         envelope: "ProvisioningEnvelope | None" = None,
                         trusted_env: bool = False
                         ) -> Any:
    if not isinstance(commands, list) or not commands:
        raise ProductError("PROVISIONING_ADAPTER_MISSING",
                           f"{kind} 适配器缺可执行命令配置")
    _validate_command_urls(commands, envelope)
    env = sanitize_runtime_env(extra_env, trusted=trusted_env)
    allowed_bins = {"pip", "pip3", "python", "python3", "apt", "apt-get",
                    "echo", "true"}
    out_lines: list[str] = []
    for cmd in commands:
        text = str(cmd)
        words = [w.strip("'\"") for w in text.split()]
        if not words:
            continue
        base = words[0].split("/")[-1]
        if base not in allowed_bins:
            raise ProductError(
                "PROVISIONING_COMMAND_DENIED",
                f"默认适配器仅允许受控 argv 白名单命令，拒绝 {base!r}")
        r = subprocess.run(words, capture_output=True, text=True,
                           timeout=1800, env=env)
        out_lines.append(redact_runtime_output(r.stdout or ""))
        if r.returncode != 0:
            raise ProductError(
                "PROVISIONING_PROBE_FAILED" if kind == "probe"
                else "PROVISIONING_INSTALL_FAILED",
                f"{kind} 命令失败 rc={r.returncode}: "
                f"{redact_runtime_output((r.stderr or '')[-400:])}")
    return {"commands": [redact_runtime_output(str(c)) for c in commands],
            "stdout_tail": ("\n".join(out_lines))[-2000:]}


def default_provisioning_hooks() -> dict[str, Any]:
    """生产默认预置适配器（真实执行、最小环境白名单、验证资产/选择项）。

    - 有 assets/selection 时：先按信封校验来源/许可/摘要，fetch 资产到授权
      下载根并复核 bytes/sha256，再把路径/选择项经受限 env 传给受控命令；
    - selection 无 `artifact_url/bytes/sha256` 时 fail-closed（不接受任意选择）；
    - 命令用非 login shell + 最小显式 env；pip/apt 镜像只允许清华/USTC。
    """
    def _install(info: Mapping[str, Any]) -> Any:
        env_rt = info.get("envelope") if hasattr(info, "get") else None
        envelope = env_rt if isinstance(env_rt, ProvisioningEnvelope) else None
        if envelope is None:
            raise ProductError("PROVISIONING_ADAPTER_MISSING",
                               "默认安装适配器需要 envelope 上下文")
        fetcher = info.get("fetcher") or _default_fetch
        extra_env = sanitize_runtime_env(
            info.get("env") if isinstance(info.get("env"), Mapping) else None)
        mirrors = list(info.get("mirrors") or envelope.allowed_mirror_hosts)
        for m in mirrors:
            envelope.check_package_mirror(str(m))
        mirror_host = _parse_source_host(mirrors[0]) if mirrors else \
            envelope.allowed_mirror_hosts[0]
        _validate_command_urls(info.get("install_commands"), envelope)
        # H1：在任何 fetch/命令前做已批准资产总量 cap + 磁盘底线核算
        all_declared: list[dict[str, Any]] = []
        sel = info.get("selection") if isinstance(info.get("selection"), Mapping) else None
        if sel is not None:
            url = str(sel.get("artifact_url") or sel.get("url") or "").strip()
            sha = str(sel.get("sha256") or "").strip().lower()
            if not url or len(sha) != 64:
                raise ProductError(
                    "PROVISIONING_SELECTION_UNVERIFIABLE",
                    "默认适配器不支持无可校验 artifact_url/bytes/sha256 的选定栈；"
                    "fail-closed，需显式 install_fn 或补充可校验制品字段")
            all_declared.append({
                "name": sel.get("name"), "source": url,
                "bytes": sel.get("bytes"), "sha256": sha,
                "license": sel.get("license"),
                "version": sel.get("version"),
                "dest_rel": sel.get("dest_rel") or str(sel.get("name")),
                "license_approved_by_user":
                    sel.get("license_approved_by_user")})
        for a in info.get("assets") or []:
            if isinstance(a, Mapping):
                ar = dict(a)
                if "url" not in ar and "source" in ar:
                    ar["url"] = ar["source"]
                all_declared.append(ar)
        if all_declared:
            _check_batch_budget(envelope, all_declared,
                                info.get("free_bytes"))
        # 受控 pip/apt 配置：只指向已授权清华/USTC 镜像
        conf_dir = envelope.download_root / ".provisioning_conf"
        conf_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        pip_conf = conf_dir / "pip.conf"
        apt_conf = conf_dir / "apt.conf"
        pip_conf.write_text(
            "[global]\nindex-url = https://%s/simple\n" % mirror_host,
            encoding="utf-8")
        apt_conf.write_text(
            'Dir::Etc::sourcelist "%s/apt.sources.list";\n'
            'Dir::Etc::sourceparts "-";\n' % conf_dir,
            encoding="utf-8")
        (conf_dir / "apt.sources.list").write_text(
            f"deb https://{mirror_host}/ubuntu noble main\n",
            encoding="utf-8")
        for p in (pip_conf, apt_conf, conf_dir / "apt.sources.list"):
            try:
                p.chmod(0o600)
            except OSError:
                pass
        extra_env["PIP_INDEX_URL"] = f"https://{mirror_host}/simple"
        extra_env["PIP_EXTRA_INDEX_URL"] = f"https://{mirror_host}/simple"
        extra_env["PIP_CONFIG_FILE"] = str(pip_conf)
        extra_env["APT_CONFIG"] = str(apt_conf)
        extra_env["SIMPRAXIS_APT_MIRROR"] = f"https://{mirror_host}"
        assets_out: list[dict[str, Any]] = []
        if sel is not None:
            asset = all_declared[0]
            assets_out.append(_verify_fetched_asset(envelope, asset, fetcher))
            for k, ev in (("PROVISIONING_SELECTION_NAME", sel.get("name")),
                          ("PROVISIONING_SELECTION_SOURCE", sel.get("source")),
                          ("PROVISIONING_SELECTION_COMMIT", sel.get("commit")),
                          ("PROVISIONING_SELECTION_VERSION", sel.get("version")),
                          ("PROVISIONING_SELECTION_LICENSE", sel.get("license")),
                          ("PROVISIONING_SELECTION_ASSET",
                           assets_out[-1]["dest"])):
                if ev is not None:
                    extra_env[k] = str(ev)
        for ar in all_declared[1 if sel is not None else 0:]:
            assets_out.append(_verify_fetched_asset(envelope, ar, fetcher))
            extra_env[_asset_env_key(str(ar.get("name") or "asset"))] = \
                assets_out[-1]["dest"]
        cmds = info.get("install_commands")
        if cmds:
            res = _run_recipe_commands(cmds, kind="install",
                                       extra_env=extra_env, envelope=envelope,
                                       trusted_env=True)
            res["assets"] = assets_out
            return res
        return {"commands": [], "stdout_tail": "", "assets": assets_out}

    def _probe(info: Mapping[str, Any]) -> Any:
        envelope = info.get("envelope") if isinstance(info.get("envelope"),
                                                      ProvisioningEnvelope) else None
        if envelope is None:
            raise ProductError("PROVISIONING_ADAPTER_MISSING",
                               "默认探针适配器需要 envelope 上下文")
        extra_env = sanitize_runtime_env(
            info.get("env") if isinstance(info.get("env"), Mapping) else None)
        mirrors = list(info.get("mirrors") or envelope.allowed_mirror_hosts)
        mirror_host = _parse_source_host(mirrors[0]) if mirrors else \
            envelope.allowed_mirror_hosts[0]
        extra_env["PIP_INDEX_URL"] = f"https://{mirror_host}/simple"
        extra_env["PIP_CONFIG_FILE"] = str(
            envelope.download_root / ".provisioning_conf" / "pip.conf")
        extra_env["APT_CONFIG"] = str(
            envelope.download_root / ".provisioning_conf" / "apt.conf")
        extra_env["SIMPRAXIS_APT_MIRROR"] = f"https://{mirror_host}"
        sel = info.get("selection") if isinstance(info.get("selection"), Mapping) else None
        if sel is not None:
            for k, ev in (("PROVISIONING_SELECTION_NAME", sel.get("name")),
                          ("PROVISIONING_SELECTION_SOURCE", sel.get("source")),
                          ("PROVISIONING_SELECTION_COMMIT", sel.get("commit")),
                          ("PROVISIONING_SELECTION_VERSION", sel.get("version")),
                          ("PROVISIONING_SELECTION_LICENSE", sel.get("license"))):
                if ev is not None:
                    extra_env[k] = str(ev)
            if sel.get("artifact_url"):
                dr = str(sel.get("dest_rel") or sel.get("name"))
                extra_env["PROVISIONING_SELECTION_ASSET"] = str(
                    (envelope.download_root / dr).resolve(strict=False))
        for a in info.get("assets") or []:
            if isinstance(a, Mapping):
                dr = str(a.get("dest_rel") or a.get("name") or "asset")
                extra_env[_asset_env_key(str(a.get("name") or "asset"))] = \
                    str((envelope.download_root / dr).resolve(strict=False))
        _validate_command_urls(info.get("probe_commands"), envelope)
        cmds = info.get("probe_commands")
        if not cmds:
            raise ProductError("PROVISIONING_ADAPTER_MISSING",
                               "默认探针适配器需 probe_commands 或显式 probe_fn")
        res = _run_recipe_commands(cmds, kind="probe", extra_env=extra_env,
                                   envelope=envelope, trusted_env=True)
        tail = str(res.get("stdout_tail") or "").strip().splitlines()
        out: dict[str, Any] = {}
        if tail:
            try:
                out = json.loads(tail[-1])
            except ValueError:
                raise ProductError(
                    "PROVISIONING_PROBE_FAILED",
                    "探针输出最后一行不是合法 JSON：" +
                    redact_runtime_output(tail[-1][:200])) from None
        if not isinstance(out, dict):
            raise ProductError("PROVISIONING_PROBE_FAILED",
                               "探针 JSON 输出不是对象")
        out.setdefault("_probe_output", res)
        return out

    return {"fetcher": _default_fetch, "inspect_fn": _default_image_inspect,
            "pull_fn": _default_image_pull, "install_fn": _install,
            "probe_fn": _probe}


def build_authorization_envelope(cfg: Any,
                                 platform_entry: Mapping[str, Any]
                                 ) -> dict[str, Any]:
    """A2：由配置/平台静态字段构造 Gate1 授权信封（不含动态探测结果）。"""
    env = envelope_from_config(cfg)
    raw_assets = platform_entry.get("provisioning_assets")
    if raw_assets is None:
        raw_assets = platform_entry.get("assets") or []
    if not isinstance(raw_assets, list):
        raise ProductError("PROVISIONING_PLAN_INVALID",
                           "provisioning_assets 必须是列表")
    assets: list[dict[str, Any]] = []
    total = 0
    for i, raw in enumerate(raw_assets):
        if not isinstance(raw, Mapping):
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"资产 {i} 非对象")
        name = str(raw.get("name") or raw.get("id") or "").strip()
        if not name:
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"资产 {i} 缺 name")
        url = str(raw.get("url") or raw.get("source") or "").strip()
        if not url:
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"资产 {name!r} 缺 url/source")
        host = env.check_source(url)
        nbytes = raw.get("bytes")
        if isinstance(nbytes, bool) or not isinstance(nbytes, int) or nbytes <= 0:
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"资产 {name!r} bytes 必须为正整数（实际声明大小）")
        lic = _norm_license(raw.get("license"))
        sha_val = str(raw.get("sha256") or raw.get("digest") or "").strip().lower()
        if len(sha_val) != 64:
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"资产 {name!r} 须给出 64 位 sha256 摘要")
        item = {
            "name": name, "url": url, "host": host, "bytes": nbytes,
            "license": lic, "sha256": sha_val,
            "version": str(raw.get("version") or ""),
        }
        total += nbytes
        assets.append(item)
    plan_items: list[dict[str, Any]] = []
    for a in assets:
        dest_rel = str(a.get("dest_rel") or a["name"]).strip()
        dp = Path(dest_rel)
        if dp.is_absolute() or any(seg in ("", ".", "..")
                                   for seg in dest_rel.split("/")):
            raise ProductError("PROVISIONING_PATH_INVALID",
                               f"资产 {a['name']!r} dest_rel 非法")
        if not a["sha256"] and not a["version"]:
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"资产 {a['name']!r} 缺摘要/版本")
        plan_items.append({
            "name": a["name"], "url": a["url"], "bytes": a["bytes"],
            "license": a["license"], "sha256": a["sha256"],
            "version": a["version"], "dest_rel": dest_rel})
    image = str(platform_entry.get("image") or "")
    image_digest = str(platform_entry.get("image_digest")
                       or platform_entry.get("provisioning_image_digest") or "")
    raw_img_plan = platform_entry.get("image_plan")
    image_plan = None
    if isinstance(raw_img_plan, Mapping):
        ip = dict(raw_img_plan)
        iurl = str(ip.get("url") or "").strip()
        if not iurl:
            raise ProductError("PROVISIONING_PLAN_INVALID", "image_plan 缺 url")
        env.check_source(iurl)
        ib = ip.get("bytes")
        if isinstance(ib, bool) or not isinstance(ib, int) or ib <= 0:
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               "image_plan bytes 必须为正整数")
        image_plan = {
            "name": str(ip.get("name") or Path(image).name or "image"),
            "url": iurl, "bytes": ib,
            "license": _norm_license(ip.get("license")),
            "sha256": str(ip.get("sha256") or image_digest or "").lower(),
            "dest_rel": str(ip.get("dest_rel") or Path(image).name or "image")}
        total += ib

    def _norm_recipe(rec: Mapping[str, Any], label: str) -> dict[str, Any]:
        out = dict(rec)
        raw_a = rec.get("assets") or []
        if not isinstance(raw_a, list):
            raise ProductError("PROVISIONING_RECIPE_INVALID",
                               f"{label}.assets 必须是列表")
        norm_a = []
        for j, raw in enumerate(raw_a):
            if not isinstance(raw, Mapping):
                raise ProductError("PROVISIONING_RECIPE_INVALID",
                                   f"{label} 资产 {j} 非对象")
            nm = str(raw.get("name") or "").strip()
            src = str(raw.get("source") or raw.get("url") or "").strip()
            if not nm or not src:
                raise ProductError("PROVISIONING_RECIPE_INVALID",
                                   f"{label} 资产 {j} 缺 name/source")
            h = env.check_source(src)
            b = raw.get("bytes")
            if isinstance(b, bool) or not isinstance(b, int) or b <= 0:
                raise ProductError("PROVISIONING_PLAN_INVALID",
                                   f"{label} 资产 {nm!r} 缺显式正 bytes")
            sh = str(raw.get("sha256") or raw.get("digest") or "").strip().lower()
            if len(sh) != 64:
                raise ProductError("PROVISIONING_PLAN_INVALID",
                                   f"{label} 资产 {nm!r} 缺 64 位 sha256")
            norm_a.append({
                "name": nm, "source": src, "url": src, "host": h,
                "bytes": b, "license": _norm_license(raw.get("license")),
                "sha256": sh, "version": str(raw.get("version") or ""),
                "dest_rel": str(raw.get("dest_rel") or nm)})
        out["assets"] = norm_a
        for key in ("install_commands", "probe_commands"):
            if key in out and out[key] is not None and not isinstance(out[key], list):
                raise ProductError("PROVISIONING_RECIPE_INVALID",
                                   f"{label}.{key} 必须是列表")
        return out

    install_probe = platform_entry.get("install_probe")
    if install_probe is not None and not isinstance(install_probe, Mapping):
        raise ProductError("PROVISIONING_RECIPE_INVALID",
                           "install_probe 必须是对象")
    if isinstance(install_probe, Mapping):
        install_probe = _norm_recipe(install_probe, "install_probe")
        total += sum(int(a["bytes"]) for a in install_probe.get("assets") or [])
    license_approvals = platform_entry.get("license_approvals") or {}
    if not isinstance(license_approvals, Mapping):
        raise ProductError("PROVISIONING_CONFIG_INVALID",
                           "license_approvals 必须是对象")
    cleanup_paths = platform_entry.get("cleanup_paths") or []
    if not isinstance(cleanup_paths, list):
        raise ProductError("PROVISIONING_CONFIG_INVALID",
                           "cleanup_paths 必须是列表")
    stack_probe = platform_entry.get("stack_probe")
    if isinstance(stack_probe, Mapping):
        stack_probe = _norm_recipe(stack_probe, "stack_probe")
        total += sum(int(a["bytes"]) for a in stack_probe.get("assets") or [])
    if total > env.max_batch_download_bytes:
        raise ProductError(
            "PROVISIONING_BATCH_CAP_EXCEEDED",
            f"授权信封全部资产声明总量 {total} B 超过单批上限 "
            f"{env.max_batch_download_bytes} B")
    if image and not image_digest and isinstance(image_plan, Mapping):
        image_digest = str(image_plan.get("sha256") or "")
    image_tag_policy = "digest_pinned" if image_digest else (
        "tag_only" if image else "none")
    return {
        "schema": "simpraxis.product.provisioning_authorization.v1",
        "allowed_sources": [dict(r) for r in env.source_rules],
        "estimated_download_bytes": total,
        "disk_budget": {
            "max_batch_download_bytes": env.max_batch_download_bytes,
            "min_free_bytes": env.min_free_bytes},
        "install_root": str(env.download_root),
        "max_install_seconds": env.max_install_seconds,
        "assets": assets,
        "download_plan": plan_items,
        "image": image,
        "image_digest": image_digest,
        "image_tag_policy": image_tag_policy,
        "image_plan": image_plan,
        "install_probe": dict(install_probe) if isinstance(install_probe, Mapping) else None,
        "stack_probe": dict(stack_probe) if isinstance(stack_probe, Mapping) else None,
        "license_approvals": dict(license_approvals),
        "cleanup_paths": [str(x) for x in cleanup_paths],
        "cleanup_roots": [str(x) for x in env.cleanup_roots],
        # 额外 task-owned 根（root 本身由重建时 cfg.root 隐式拥有，不重复列入，
        # 否则 D 根路径会在运行时触发 FORBIDDEN 自拒）；与 audit_log 一并进入 Gate1 绑定。
        "task_owned_roots": [str(p) for p in env.task_owned_roots
                             if p != env.root],
        "audit_log": str(env.audit_log),
        "open_licenses": sorted(OPEN_LICENSES),
        "restricted_licenses_require_user_approval": True,
        "allowed_mirror_hosts": list(env.allowed_mirror_hosts),
    }


def envelope_from_authorized(approved: Mapping[str, Any], cfg: Any
                             ) -> ProvisioningEnvelope:
    """按 Gate1 绑定快照重建运行时包络（不读运行期配置）。"""
    if not isinstance(approved, Mapping) or \
            approved.get("schema") != "simpraxis.product.provisioning_authorization.v1":
        raise ProductError("PROVISIONING_ENVELOPE_MISSING",
                           "contract.environment 缺合法 provisioning_envelope")
    rules = approved.get("allowed_sources") or []
    allowed_sources: list[str] = []
    for r in rules:
        if not isinstance(r, Mapping) or not r.get("host"):
            raise ProductError("PROVISIONING_ENVELOPE_MISSING",
                               "授权信封 allowed_sources 非法")
        pfx = str(r.get("path_prefix") or "")
        allowed_sources.append(f"https://{r['host']}{pfx}" if pfx else str(r["host"]))
    disk = approved.get("disk_budget") or {}
    raw_owned = approved.get("task_owned_roots")
    if raw_owned is None:
        owned_extra: tuple[str, ...] = ()
    elif not isinstance(raw_owned, list) or any(
            not isinstance(x, str) for x in raw_owned):
        raise ProductError("PROVISIONING_ENVELOPE_MISSING",
                           "授权信封 task_owned_roots 必须为绝对路径字符串列表")
    else:
        owned_extra = tuple(raw_owned)
    raw_audit = approved.get("audit_log")
    if raw_audit is None:
        audit_log = "state/provisioning_audit.jsonl"
    elif not isinstance(raw_audit, str) or not raw_audit.strip():
        raise ProductError("PROVISIONING_ENVELOPE_MISSING",
                           "授权信封 audit_log 必须为绝对路径字符串")
    else:
        audit_log = raw_audit
    env = ProvisioningEnvelope(
        cfg.root, allowed_sources=allowed_sources,
        max_batch_download_bytes=int(disk.get("max_batch_download_bytes", 10 * GIB)),
        min_free_bytes=int(disk.get("min_free_bytes", HARD_DISK_FLOOR_BYTES)),
        cleanup_roots=tuple(approved.get("cleanup_roots") or ("cache", "tmp")),
        download_root=str(approved.get("install_root") or "downloads"),
        audit_log=audit_log,
        task_owned_roots=owned_extra,
        allowed_mirror_hosts=approved.get("allowed_mirror_hosts",
                                          DEFAULT_ALLOWED_MIRROR_HOSTS),
        max_install_seconds=int(approved.get("max_install_seconds", 1800)))
    return env


def ensure_image_ready(envelope: ProvisioningEnvelope, image: str, *,
                       expected_digest: "str | None" = None,
                       tag_only_allowed: bool = False,
                       inspect_fn: "Callable[[str], Any] | None" = None,
                       pull_fn: "Callable[[str, Mapping[str, Any]], Any] | None" = None,
                       plan_item: "Mapping[str, Any] | None" = None,
                       free_bytes: "int | None" = None) -> dict[str, Any]:
    """A1：镜像缺件检测先于下载；已存在且摘要匹配直接复用并留回执；不符阻塞。"""
    if not image or not str(image).strip():
        raise ProductError("PROVISIONING_IMAGE_INVALID", "镜像名不能为空")
    image = str(image)

    def _inspect(name: str) -> "str | None":
        if inspect_fn is not None:
            res = inspect_fn(name)
            if isinstance(res, Mapping):
                if res.get("present") is False:
                    return None
                dig = res.get("digest") or res.get("id")
                return str(dig) if dig else None
            return str(res) if res else None
        return _default_image_inspect(name)

    def _norm_digest(d: str) -> str:
        return str(d or "").strip().lower().removeprefix("sha256:")

    got = _inspect(image)
    plan_sha = ""
    if isinstance(plan_item, Mapping):
        plan_sha = str(plan_item.get("sha256") or "").strip()
    want_digest = expected_digest or plan_sha or None
    if got is not None:
        if not want_digest and not tag_only_allowed:
            envelope._audit({"action": "image_ensure", "image": image,
                             "status": "digest_required", "actual": got})
            raise ProductError(
                "PROVISIONING_IMAGE_DIGEST_REQUIRED",
                f"镜像 {image!r} 缺批准摘要（image_digest/image_plan.sha256）"
                "且未授权仅 tag 复用；fail-closed")
        if want_digest and _norm_digest(got) != _norm_digest(want_digest):
            envelope._audit({"action": "image_ensure", "image": image,
                             "status": "digest_mismatch",
                             "expected": want_digest, "actual": got})
            raise ProductError(
                "PROVISIONING_IMAGE_DIGEST_MISMATCH",
                f"已存在镜像 {image!r} 摘要 {got!r} 与要求 "
                f"{want_digest!r} 不符；拒绝复用/不继续下载")
        receipt = {"schema": RECEIPT_SCHEMA, "status": "reused",
                   "auto_approved": True, "downloaded": False,
                   "image": image, "digest": got,
                   "digest_policy": ("digest_pinned" if want_digest
                                     else "tag_only"),
                   "items": [{"name": image, "digest": got,
                              "reused": True}]}
        envelope._audit({"action": "image_ensure", "image": image,
                         "status": "reused", "digest": got,
                         "digest_policy": receipt["digest_policy"]})
        return {"status": "reused", "downloaded": False, "image": image,
                "digest": got, "receipt": receipt}
    # 缺件：先做磁盘/授权检查，再允许下载
    if plan_item is None:
        envelope._audit({"action": "image_ensure", "image": image,
                         "status": "missing_blocked"})
        raise ProductError(
            "PROVISIONING_IMAGE_MISSING",
            f"镜像 {image!r} 不存在且授权信封无下载计划；阻塞")
    if pull_fn is None:
        envelope._audit({"action": "image_ensure", "image": image,
                         "status": "adapter_missing"})
        raise ProductError(
            "PROVISIONING_ADAPTER_MISSING",
            f"镜像 {image!r} 不存在且未配置 pull 适配器")
    envelope.check_disk_floor(free_bytes)
    envelope.evaluate_download_batch([plan_item], free_bytes=free_bytes)
    try:
        pull_res = pull_fn(image, plan_item)
    except Exception as exc:
        envelope._audit({"action": "image_ensure", "image": image,
                         "status": "failed",
                         "error": f"{type(exc).__name__}: {exc}"})
        raise
    new_dig = None
    if isinstance(pull_res, Mapping):
        new_dig = pull_res.get("digest") or pull_res.get("id")
    if not new_dig:
        new_dig = _inspect(image)
    if not new_dig:
        raise ProductError("PROVISIONING_IMAGE_MISSING",
                           f"下载后镜像 {image!r} 仍不可见")
    want = expected_digest or str(plan_item.get("sha256") or "")
    if want and _norm_digest(new_dig) != _norm_digest(want):
        envelope._audit({"action": "image_ensure", "image": image,
                         "status": "digest_mismatch", "expected": want,
                         "actual": new_dig})
        raise ProductError(
            "PROVISIONING_IMAGE_DIGEST_MISMATCH",
            f"下载后镜像摘要 {new_dig!r} 与要求 {want!r} 不符")
    receipt = {"schema": RECEIPT_SCHEMA, "status": "downloaded",
               "auto_approved": True, "downloaded": True,
               "image": image, "digest": str(new_dig),
               "items": [{"name": image, "digest": str(new_dig),
                          "url": str(plan_item.get("url") or ""),
                          "bytes": plan_item.get("bytes"),
                          "license": _norm_license(plan_item.get("license"))}]}
    envelope._audit({"action": "image_ensure", "image": image,
                     "status": "downloaded", "digest": str(new_dig),
                     "source": str(plan_item.get("url") or "")})
    return {"status": "downloaded", "downloaded": True, "image": image,
            "digest": str(new_dig), "receipt": receipt}


def validate_stack_selection(envelope: ProvisioningEnvelope,
                             selection: Mapping[str, Any], *,
                             user_license_approvals: "Mapping[str, Any] | None" = None
                             ) -> dict[str, Any]:
    """A5：无候选清单；校验来源白名单/开放许可（或用户逐次批准）/commit 等。"""
    if not isinstance(selection, Mapping):
        raise ProductError("STACK_SELECTION_INVALID", "选择必须是对象")
    name = str(selection.get("name") or "").strip()
    source = str(selection.get("source") or selection.get("url")
                 or selection.get("repo") or "").strip()
    commit = str(selection.get("commit") or "").strip()
    version = str(selection.get("version") or "").strip()
    reason = str(selection.get("reason") or "").strip()
    if not name or not source or not commit or not version or not reason:
        raise ProductError("STACK_SELECTION_INVALID",
                           "选择须含 name/source/commit/version/reason")
    if not re.match(r"^[0-9a-fA-F]{7,64}$", commit):
        raise ProductError("STACK_SELECTION_INVALID",
                           f"commit 须为 7..64 位十六进制哈希：{commit!r}")
    host = envelope.check_source(source)
    approvals = user_license_approvals if isinstance(user_license_approvals, Mapping) else {}
    approval = approvals.get(name) if isinstance(approvals.get(name), Mapping) else None
    lic, ok = _license_allowed(selection.get("license"), approval)
    if not ok:
        raise ProductError(
            "PROVISIONING_LICENSE_RESTRICTED",
            f"许可 {selection.get('license')!r} 不在 OPEN_LICENSES 且无用户逐次批准记录；"
            "fail-closed 停止请示")
    record = {
        "schema": "simpraxis.product.stack_selection.v1",
        "name": name, "source": source, "host": host, "commit": commit,
        "version": version, "license": lic,
        "license_approved_by_user": lic not in OPEN_LICENSES,
        "reason": reason,
    }
    # 可选可校验制品字段（默认适配器 fetch 所需；缺失时默认适配器 fail-closed）
    if selection.get("artifact_url") is not None:
        aurl = str(selection.get("artifact_url") or "").strip()
        envelope.check_source(aurl)
        ab = selection.get("bytes")
        if isinstance(ab, bool) or not isinstance(ab, int) or ab <= 0:
            raise ProductError("STACK_SELECTION_INVALID",
                               "artifact_url 需要正 bytes 声明")
        ash = str(selection.get("sha256") or "").strip().lower()
        if len(ash) != 64:
            raise ProductError("STACK_SELECTION_INVALID",
                               "artifact_url 需要 64 位 sha256")
        record.update({"artifact_url": aurl, "bytes": ab, "sha256": ash,
                       "dest_rel": str(selection.get("dest_rel") or name)})
    envelope._audit({"action": "stack_selection", "status": "accepted",
                     "name": name, "source": source, "commit": commit,
                     "version": version, "license": lic,
                     "license_approved_by_user": record["license_approved_by_user"]})
    return record


def run_install_and_probe(envelope: ProvisioningEnvelope,
                          recipe: Mapping[str, Any], *,
                          install_fn: Callable[[Mapping[str, Any]], Any],
                          probe_fn: Callable[[Mapping[str, Any]], Any],
                          free_bytes: "int | None" = None,
                          user_license_approvals: "Mapping[str, Any] | None" = None,
                          fetcher: "Callable[[Mapping[str, Any], Path], Any] | None" = None
                          ) -> dict[str, Any]:
    """A3：授权源安装 + 真实导入/最小步进探针（传感器须无头 EGL）；失败即阻塞。"""
    if not isinstance(recipe, Mapping):
        raise ProductError("PROVISIONING_RECIPE_INVALID", "recipe 非对象")
    raw_assets = recipe.get("assets") or []
    if not isinstance(raw_assets, list) or not raw_assets:
        raise ProductError("PROVISIONING_RECIPE_INVALID", "recipe 缺 assets")
    approvals = user_license_approvals if isinstance(user_license_approvals, Mapping) else {}
    assets: list[dict[str, Any]] = []
    for i, raw in enumerate(raw_assets):
        if not isinstance(raw, Mapping):
            raise ProductError("PROVISIONING_RECIPE_INVALID", f"资产 {i} 非对象")
        name = str(raw.get("name") or "").strip()
        source = str(raw.get("source") or raw.get("url") or "").strip()
        version = str(raw.get("version") or "").strip()
        sha = str(raw.get("sha256") or raw.get("digest") or "").strip()
        if not name or not source or not version or not sha:
            raise ProductError("PROVISIONING_RECIPE_INVALID",
                               f"资产 {i} 须含 name/source/version/sha256")
        host = envelope.check_source(source)
        approval = approvals.get(name) if isinstance(approvals.get(name), Mapping) else None
        lic, ok = _license_allowed(raw.get("license"), approval)
        if not ok:
            raise ProductError("PROVISIONING_LICENSE_RESTRICTED",
                               f"资产 {name!r} 许可 {raw.get('license')!r} 非开放且无用户批准")
        ab = raw.get("bytes")
        if ab is not None and (isinstance(ab, bool)
                               or not isinstance(ab, int) or ab <= 0):
            raise ProductError("PROVISIONING_RECIPE_INVALID",
                               f"资产 {name!r} bytes 非法")
        assets.append({"name": name, "source": source, "url": source,
                       "host": host, "version": version, "sha256": sha,
                       "license": lic, "bytes": int(ab) if ab else 0,
                       "dest_rel": str(raw.get("dest_rel") or name),
                       "license_approved_by_user": lic not in OPEN_LICENSES})
    mirrors = recipe.get("mirrors") or []
    for m in mirrors:
        envelope.check_package_mirror(str(m))
    for argv_key in ("build_argv", "install_argv"):
        if recipe.get(argv_key):
            ProvisioningEnvelope.guard_build_argv(recipe.get(argv_key))
    req0 = recipe.get("minimal_step") if isinstance(recipe.get("minimal_step"), Mapping) else {}
    _check_batch_budget(envelope, assets, free_bytes)
    flow_env = sanitize_runtime_env(
        recipe.get("env") if isinstance(recipe.get("env"), Mapping) else None)
    try:
        install_res = install_fn({
            "assets": assets, "mirrors": list(mirrors), "env": flow_env,
            "install_commands": recipe.get("install_commands"),
            "envelope": envelope, "fetcher": fetcher,
            "free_bytes": free_bytes})
        probe_res = probe_fn({
            "assets": assets, "env": flow_env, "mirrors": list(mirrors),
            "imports": list(recipe.get("imports") or []),
            "probe_commands": recipe.get("probe_commands"),
            "minimal_step": dict(req0) if isinstance(req0, Mapping) else {},
            "envelope": envelope})
    except Exception as exc:
        envelope._audit({"action": "install_probe", "status": "failed",
                         "error": f"{type(exc).__name__}: {exc}",
                         "assets": assets})
        raise
    if not isinstance(probe_res, Mapping):
        raise ProductError("PROVISIONING_PROBE_FAILED", "探针结果非对象")
    req = recipe.get("minimal_step") or {}
    req = req if isinstance(req, Mapping) else {}
    want_steps = int(req.get("steps", 1) or 1)
    sensor = bool(req.get("sensor") or recipe.get("sensor"))
    headless_egl = bool(req.get("headless_egl") or recipe.get("headless_egl") or sensor)
    import_ok = probe_res.get("import_ok") is True
    step_ok = probe_res.get("minimal_step_ok") is True and         int(probe_res.get("steps_run") or 0) >= max(1, want_steps)
    egl_ok = (probe_res.get("egl_headless") is True) if headless_egl else True
    sensor_ok = (probe_res.get("sensor_probe_ok") is True) if sensor else True
    if not (import_ok and step_ok and egl_ok and sensor_ok):
        envelope._audit({"action": "install_probe", "status": "probe_failed",
                         "probe": dict(probe_res), "assets": assets})
        raise ProductError(
            "PROVISIONING_PROBE_FAILED",
            f"探针未通过（import_ok={import_ok} minimal_step_ok={step_ok} "
            f"egl_headless={egl_ok} sensor_probe_ok={sensor_ok}）；阻塞不进入设计")
    def _red(obj: Any) -> Any:
        if isinstance(obj, str):
            return redact_runtime_output(obj)
        if isinstance(obj, Mapping):
            return {str(k): _red(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_red(x) for x in obj]
        return obj
    receipt = {
        "schema": RECEIPT_SCHEMA, "status": "installed_and_probed",
        "auto_approved": True, "assets": assets,
        "install": _red(install_res if isinstance(install_res, Mapping) else {}),
        "probe": _red(dict(probe_res)),
        "mirrors": list(mirrors),
    }
    envelope._audit({"action": "install_probe", "status": "ok",
                     "assets": assets, "probe": _red(dict(probe_res)),
                     "install": receipt["install"]})
    return receipt


def install_selected_stack(envelope: ProvisioningEnvelope,
                           selection: Mapping[str, Any], *,
                           install_fn: "Callable[[Mapping[str, Any]], Any] | None",
                           probe_fn: "Callable[[Mapping[str, Any]], Any] | None",
                           requirements: "Mapping[str, Any] | None" = None,
                           free_bytes: "int | None" = None,
                           fetcher: "Callable[[Mapping[str, Any], Path], Any] | None" = None
                           ) -> dict[str, Any]:
    """A5：设计选定栈校验通过后实际安装+探针并出回执（供 freeze/solve 使用）。"""
    if install_fn is None or probe_fn is None:
        raise ProductError(
            "PROVISIONING_ADAPTER_MISSING",
            "选定开源栈需要安装/探针但未配置适配器；阻塞")
    envelope.check_source(str(selection.get("source") or ""))
    req = requirements if isinstance(requirements, Mapping) else {}
    stack_assets = [dict(a) for a in (req.get("assets") or [])
                    if isinstance(a, Mapping)]
    for sa in stack_assets:
        envelope.check_source(str(sa.get("source") or sa.get("url") or ""))
    declared: list[dict[str, Any]] = []
    if selection.get("artifact_url"):
        declared.append({"bytes": selection.get("bytes")})
    declared.extend(stack_assets)
    if declared:
        _check_batch_budget(envelope, declared, free_bytes)
    else:
        envelope.check_disk_floor(free_bytes)
    flow_env = sanitize_runtime_env(
        req.get("env") if isinstance(req.get("env"), Mapping) else None)
    try:
        install_res = install_fn({
            "selection": dict(selection), "envelope": envelope,
            "fetcher": fetcher, "env": flow_env,
            "assets": stack_assets,
            "install_commands": req.get("install_commands"),
            "free_bytes": free_bytes})
        probe_res = probe_fn({
            "selection": dict(selection), "requirements": dict(req),
            "assets": stack_assets, "env": flow_env,
            "probe_commands": req.get("probe_commands"),
            "envelope": envelope})
    except ProductError:
        envelope._audit({"action": "stack_install_probe",
                         "status": "failed", "selection": dict(selection)})
        raise
    except Exception as exc:
        envelope._audit({"action": "stack_install_probe",
                         "status": "failed",
                         "error": f"{type(exc).__name__}: {exc}",
                         "selection": dict(selection)})
        raise
    if not isinstance(probe_res, Mapping):
        raise ProductError("PROVISIONING_PROBE_FAILED", "栈探针结果非对象")
    want_steps = int(req.get("steps", 1) or 1)
    sensor = bool(req.get("sensor"))
    egl = bool(req.get("headless_egl") or sensor)
    import_ok = probe_res.get("import_ok") is True
    step_ok = probe_res.get("minimal_step_ok") is True and \
        int(probe_res.get("steps_run") or 0) >= max(1, want_steps)
    egl_ok = probe_res.get("egl_headless") is True if egl else True
    sensor_ok = probe_res.get("sensor_probe_ok") is True if sensor else True
    if not (import_ok and step_ok and egl_ok and sensor_ok):
        envelope._audit({"action": "stack_install_probe",
                         "status": "probe_failed",
                         "probe": dict(probe_res),
                         "selection": dict(selection)})
        raise ProductError(
            "PROVISIONING_PROBE_FAILED",
            "选定栈探针未通过（import/最小步进/EGL/传感器）；阻塞不进入求解")
    def _red(obj: Any) -> Any:
        if isinstance(obj, str):
            return redact_runtime_output(obj)
        if isinstance(obj, Mapping):
            return {str(k): _red(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_red(x) for x in obj]
        return obj
    receipt = {
        "schema": RECEIPT_SCHEMA, "status": "stack_installed_and_probed",
        "auto_approved": True, "selection": dict(selection),
        "install": _red(install_res if isinstance(install_res, Mapping) else {}),
        "probe": _red(dict(probe_res)),
    }
    envelope._audit({"action": "stack_install_probe", "status": "ok",
                     "selection": dict(selection),
                     "probe": _red(dict(probe_res))})
    return receipt


def execute_approved_download_plan(envelope: ProvisioningEnvelope,
                                   approved: Mapping[str, Any], *,
                                   fetcher: "Callable[[Mapping[str, Any], Path], Any] | None",
                                   free_bytes: "int | None" = None
                                   ) -> dict[str, Any]:
    """H1：明确执行 Gate1 绑定的 download_plan（先全量校验，再 fetch 一次）。"""
    items = approved.get("download_plan") or []
    if not isinstance(items, list):
        raise ProductError("PROVISIONING_PLAN_INVALID", "download_plan 非列表")
    if not items:
        return {"schema": RECEIPT_SCHEMA, "status": "empty",
                "auto_approved": True, "items": [], "downloaded": False,
                "reused": 0}
    approvals = approved.get("license_approvals")
    approvals = approvals if isinstance(approvals, Mapping) else {}
    validated: list[dict[str, Any]] = []
    total = 0
    for i, raw in enumerate(items):
        if not isinstance(raw, Mapping):
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"download_plan[{i}] 非对象")
        name = str(raw.get("name") or "").strip()
        url = str(raw.get("url") or "").strip()
        host = envelope.check_source(url)
        nb = raw.get("bytes")
        if isinstance(nb, bool) or not isinstance(nb, int) or nb <= 0:
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"download_plan[{i}] bytes 必须正")
        lic = _norm_license(raw.get("license"))
        approval = approvals.get(name) if isinstance(approvals.get(name), Mapping) else None
        lic_ok = lic in OPEN_LICENSES
        if not lic_ok:
            if isinstance(approval, Mapping) and approval.get("approved") is True \
                    and str(approval.get("approver_id") or "").strip() \
                    and str(approval.get("approval_ref") or "").strip() \
                    and _norm_license(approval.get("license")) == lic:
                lic_ok = True
            else:
                raise ProductError("PROVISIONING_LICENSE_RESTRICTED",
                                   f"download_plan[{i}] 许可非开放且无用户批准")
        sha = str(raw.get("sha256") or "").strip().lower()
        if len(sha) != 64:
            raise ProductError("PROVISIONING_PLAN_INVALID",
                               f"download_plan[{i}] 缺 64 位 sha256")
        dest_rel = str(raw.get("dest_rel") or name).strip()
        dp = Path(dest_rel)
        if dp.is_absolute() or any(seg in ("", ".", "..")
                                   for seg in dest_rel.split("/")):
            raise ProductError("PROVISIONING_PATH_INVALID",
                               f"download_plan[{i}] dest_rel 非法")
        dest = (envelope.download_root / dp).resolve(strict=False)
        if not _is_under(dest, envelope.download_root) or dest == envelope.download_root:
            raise ProductError("PROVISIONING_PATH_OUTSIDE_ROOT",
                               f"download_plan[{i}] 目标越界")
        total += nb
        validated.append({"name": name, "url": url, "host": host,
                          "bytes": nb, "license": lic, "sha256": sha,
                          "dest_rel": dest_rel, "dest": str(dest)})
    if total > envelope.max_batch_download_bytes:
        raise ProductError("PROVISIONING_BATCH_CAP_EXCEEDED",
                           f"download_plan 声明总量 {total} B 超上限")
    free = envelope.check_disk_floor(free_bytes)
    if free - total < envelope.min_free_bytes:
        raise ProductError("PROVISIONING_DISK_FLOOR",
                           f"预计剩余 {free - total} B 低于磁盘底线")
    reused: list[dict[str, Any]] = []
    to_fetch: list[dict[str, Any]] = []
    for it in validated:
        dest = Path(it["dest"])
        if dest.exists():
            if dest.is_symlink():
                raise ProductError("PROVISIONING_PATH_SYMLINK",
                                   f"已有目标为符号链接：{dest}")
            got = hashlib.sha256(dest.read_bytes()).hexdigest()
            if got.lower() != it["sha256"]:
                raise ProductError(
                    "PROVISIONING_DOWNLOAD_SHA_MISMATCH",
                    f"已有资产 {it['name']} 摘要不符；不覆盖不继续 fetch")
            reused.append({"name": it["name"], "url": it["url"],
                           "host": it["host"], "license": it["license"],
                           "bytes_declared": it["bytes"],
                           "bytes_actual": dest.stat().st_size,
                           "sha256": got, "dest": it["dest"],
                           "reused": True})
        else:
            to_fetch.append(it)
    if to_fetch and fetcher is None:
        raise ProductError("PROVISIONING_ADAPTER_MISSING",
                           "download_plan 有缺件且未配置 fetcher 适配器；阻塞")
    fetched_items: list[dict[str, Any]] = []
    if to_fetch:
        rec = envelope.apply_download_batch(to_fetch, fetcher,
                                            free_bytes=free_bytes)
        fetched_items = rec["items"]
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "status": "applied" if fetched_items else "reused",
        "auto_approved": True,
        "downloaded": bool(fetched_items),
        "items": reused + fetched_items,
        "reused": len(reused),
        "fetched": len(fetched_items),
        "total_bytes_declared": total,
        "free_bytes_after_estimate": free - total,
    }
    envelope._audit({"action": "download_plan", "status": receipt["status"],
                     "reused": len(reused),
                     "fetched": len(fetched_items),
                     "items": receipt["items"]})
    return receipt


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
            raw.get("allow_restricted_licenses", False)),
        allowed_mirror_hosts=raw.get(
            "allowed_mirror_hosts", DEFAULT_ALLOWED_MIRROR_HOSTS),
        max_install_seconds=raw.get("max_install_seconds", 1800))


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
        "allowed_mirror_hosts": raw.get(
            "allowed_mirror_hosts", DEFAULT_ALLOWED_MIRROR_HOSTS),
        "max_install_seconds": raw.get("max_install_seconds", 1800),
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
        rtd = rt.to_dict()
        reused_items = []
        for ro in rtd.get("readonly_verified") or []:
            for f in ro.get("files") or []:
                reused_items.append({
                    "name": str(f.get("relpath") or ""),
                    "sha256": str(f.get("sha256") or ""),
                    "bytes": f.get("bytes"),
                    "reused": True})
        receipt = {"schema": RECEIPT_SCHEMA, "status": "reused",
                   "auto_approved": True, "downloaded": False,
                   "items": reused_items} if profile_path else None
        return {"status": "ready", "provisioned": False,
                "receipt": receipt, "runtime": rtd}
    except ProductError as exc:
        if exc.code == "PLATFORM_CACHE_MISSING" and \
                plan_items is not None and fetcher is None:
            raise ProductError(
                "PROVISIONING_ADAPTER_MISSING",
                "平台缓存缺件且未配置 fetcher 适配器；阻塞") from None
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
