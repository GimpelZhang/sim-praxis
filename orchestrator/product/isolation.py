"""执行隔离策略与校验（T3.1，AC09）。

默认：工作区为新目录；只读投递已校验资料；不挂整仓/密钥目录/宿主控制套接字/
旧证据/判分程序；网络 ``none``（默认禁外部下载，按已批清单开放）；长期凭据
不进入任务脚本环境；私有经验送模型与本地存储分别授权。隔离条件不满足即
阻塞（``IsolationError``），**绝不切宿主直跑**。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError

CREDENTIAL_ENV_NAMES = (
    "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
    "FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_RECEIVE_ID",
    "HF_TOKEN", "GITHUB_TOKEN", "NGC_API_KEY", "ARK_API_KEY",
    "OPENAI_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
)

FORBIDDEN_MOUNT_PREFIXES = (
    "/home/vipuser/sim-praxis",
    "/home/vipuser/embodied-ai-sim-knowledge-base",
    "/home/vipuser/access",
    "/home/vipuser/.ssh",
    "/home/vipuser/.claude",
    "/mnt/artifacts/embodied-kb/data",
    "/mnt/artifacts/simpraxis/rsi_",
    "/mnt/artifacts/simpraxis/phase1",
    "/mnt/artifacts/simpraxis/phase2",
    "/var/run/docker.sock",
    "/run/user/1000",
)
FORBIDDEN_MOUNT_NAMES = ("docker.sock", "hidden", "grading", "grader",
                         "solution_ref", "reference_solution")


class IsolationError(ProductError):
    def __init__(self, problems: list[str], detail: str = ""):
        self.problems = list(problems)
        super().__init__("ISOLATION_BLOCKED",
                         detail or "; ".join(self.problems))


@dataclass
class Material:
    """只读投递资料（已校验哈希）。"""

    src_path: str
    dest_name: str
    sha256: str


@dataclass
class IsolationPlan:
    workspace: Path
    materials: list[Material] = field(default_factory=list)
    mounts: list[str] = field(default_factory=list)
    network_mode: str = "none"           # none | allowlist
    network_allowlist: list[str] = field(default_factory=list)
    network_approved: bool = False
    env_passthrough: dict[str, str] = field(default_factory=dict)
    private_experience_to_model_authorized: bool = False
    private_experience_local_store_authorized: bool = False
    hidden_inputs: list[str] = field(default_factory=list)


def _is_forbidden_path(path: str) -> bool:
    p = str(Path(path))
    for pref in FORBIDDEN_MOUNT_PREFIXES:
        if p == pref or p.startswith(pref):
            return True
    name = Path(p).name
    return any(bad in name.lower() for bad in FORBIDDEN_MOUNT_NAMES)


def validate_isolation(plan: IsolationPlan) -> None:
    problems: list[str] = []
    ws = Path(plan.workspace)
    if not ws.is_absolute():
        problems.append(f"workspace 必须为绝对新目录：{ws}")
    if ws.exists() and ws.is_symlink():
        problems.append(f"workspace 不得为符号链接：{ws}")
    if ws.exists() and ws.is_dir():
        for child in ws.iterdir():
            if child.is_symlink() or _is_forbidden_path(str(child)):
                problems.append(f"workspace 含符号链接/禁区项：{child}")
    if _is_forbidden_path(str(ws)):
        problems.append(f"workspace 落在禁区：{ws}")
    # 挂载面
    for m in plan.mounts:
        if _is_forbidden_path(m):
            problems.append(f"越界挂载：{m}")
    # 只读资料：必须落在已批准材料根之外不可为隐藏/判分/参考解；逐件校验 hash
    for mat in plan.materials:
        src = Path(mat.src_path)
        if _is_forbidden_path(str(src)):
            problems.append(f"资料来自禁区/隐藏输入：{mat.src_path}")
        if not src.is_file():
            problems.append(f"资料不在场：{mat.src_path}")
            continue
        actual = hashlib.sha256(src.read_bytes()).hexdigest()
        if actual != mat.sha256:
            problems.append(f"资料摘要不符（错摘要方案）：{mat.src_path}")
        if Path(mat.dest_name).name != mat.dest_name or mat.dest_name in (
                "", ".", ".."):
            problems.append(f"资料落点名非法：{mat.dest_name!r}")
    # 网络：默认禁；只有显式批准且名单非空才允许 allowlist
    if plan.network_mode not in ("none", "allowlist"):
        problems.append(f"未知网络模式：{plan.network_mode}")
    if plan.network_mode == "allowlist":
        if not plan.network_approved:
            problems.append("非许可外联：allowlist 未经批准")
        if not plan.network_allowlist:
            problems.append("非许可外联：allowlist 为空")
        for host in plan.network_allowlist:
            if not isinstance(host, str) or not host or "/" in host \
                    or " " in host:
                problems.append(f"allowlist 主机名非法：{host!r}")
    # 环境/凭据：长期凭据不得进入任务脚本
    for k, v in plan.env_passthrough.items():
        if k.upper() in CREDENTIAL_ENV_NAMES or any(
                tok in k.upper() for tok in ("TOKEN", "SECRET", "KEY",
                                             "PASSWORD", "ANTHROPIC",
                                             "FEISHU")):
            problems.append(f"凭据环境变量不得透传：{k}")
        if not isinstance(v, str):
            problems.append(f"环境变量值必须为字符串：{k}")
    # 隐藏输入不可见
    for hid in plan.hidden_inputs:
        if str(ws) in str(hid) or any(
                str(ws / m.dest_name) == str(hid) for m in plan.materials):
            problems.append(f"隐藏输入可见：{hid}")
    if problems:
        raise IsolationError(problems)


def sanitized_env(plan: IsolationPlan, base: "Mapping[str, str] | None" = None
                  ) -> dict[str, str]:
    """任务环境只保留白名单 env；不透传任何长期凭据。"""
    env = dict(plan.env_passthrough)
    for k in list(env):
        if k.upper() in CREDENTIAL_ENV_NAMES:
            raise IsolationError([f"凭据环境变量不得透传：{k}"])
    return env


def stage_materials(plan: IsolationPlan, materials_root: "str | Path") -> list[Path]:
    """把已校验的只读资料复制到任务专用只读目录（0700/0400）。"""
    import shutil
    validate_isolation(plan)
    root = Path(materials_root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    out: list[Path] = []
    for mat in plan.materials:
        dst = root / mat.dest_name
        shutil.copyfile(mat.src_path, dst)
        dst.chmod(0o400)
        out.append(dst)
    return out
