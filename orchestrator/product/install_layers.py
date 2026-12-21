"""T7 轻量安装分层（SimPraxis 1.1 E 批 Track-1a）。

按 ``requirements.lock`` 与实际导入图划分七层：
    core           命令行 + 任务系统 + Claude Code 对接 + 配置 + 基础验证（运行时纯标准库；
                   requirements/layers/core.txt 为 pytest 基础验证闭包）
    knowledge      检索 + 生产索引 + 向量模型（numpy / PyYAML / fastembed 闭包）
    feishu         通知 / 审批 / 媒体（lark-oapi / requests 闭包）
    mujoco         宿主 MuJoCo 独立验收（mujoco==3.15.0 闭包）
    maniskill      平台层（容器镜像 sim-praxis/sandbox:phase0）
    isaac          平台层（RoboCasa / Isaac 系独立 venv + 平台清单）
    research-legacy 历史 RSI / 旧图 / 旧向量栈（产品路径不需要）

纪律：不松任何 pinned 版本；不把所有平台强装进 core；选某平台才检查其依赖，
缺环境给出**准确缺件信息**并阻塞（``PLATFORM_DEPENDENCY_MISSING``）。
"""
from __future__ import annotations

import importlib.metadata as im
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError

LAYERS = ("core", "knowledge", "feishu", "mujoco", "maniskill", "isaac",
          "research-legacy")
HOST_LAYERS = ("core", "knowledge", "feishu", "mujoco", "research-legacy")
PLATFORM_LAYERS = ("maniskill", "isaac")
REPO_ROOT = Path(__file__).resolve().parents[2]
LAYERS_DIR = REPO_ROOT / "requirements" / "layers"

LAYER_DESCRIPTIONS = {
    "core": "命令行+任务系统+Claude Code 对接+配置+基础验证（运行时纯标准库）",
    "knowledge": "检索+生产索引+向量模型",
    "feishu": "通知/审批/媒体",
    "mujoco": "MuJoCo 平台适配/宿主独立验收",
    "maniskill": "ManiSkill/SAPIEN 平台层（容器镜像）",
    "isaac": "RoboCasa/Isaac 系平台层（独立 venv + 平台清单）",
    "research-legacy": "历史 RSI / 旧图 / 旧向量栈（产品路径不需要）",
}

#: 平台名 -> 需检查的层（core 恒定；选平台才检查额外平台层）
PLATFORM_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "core": ("core",),
    "preview": ("core",),
    "feishu": ("core", "feishu"),
    "mujoco": ("core", "knowledge", "mujoco"),
    "maniskill": ("core", "knowledge", "maniskill"),
    "sapien": ("core", "knowledge", "maniskill"),
    "isaac": ("core", "knowledge", "isaac"),
    "robocasa": ("core", "knowledge", "isaac"),
    "groot": ("core", "knowledge", "isaac"),
}
PLATFORM_ALIASES = {
    "maniskill_sapien_3.0.1": "maniskill",
    "robocasa_groot_n15_3b": "isaac",
    "mujoco_3.15.0": "mujoco",
}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name)).lower()


def layer_requirements(layer: str) -> "list[tuple[str, str]]":
    """读取某层的钉版需求 [(name, version)]（文件即单一真值）。"""
    if layer not in LAYERS:
        raise ProductError("UNKNOWN_LAYER",
                           f"未知安装层 {layer!r}；已知：{list(LAYERS)}")
    p = LAYERS_DIR / f"{layer}.txt"
    if not p.is_file():
        raise ProductError("LAYER_REQUIREMENTS_MISSING", str(p))
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.count("==") != 1:
            raise ProductError("LAYER_REQUIREMENTS_INVALID",
                               f"{p.name} 行未钉版：{line!r}")
        name, ver = (x.strip() for x in line.split("==", 1))
        key = _norm(name)
        if key in seen:
            raise ProductError("LAYER_REQUIREMENTS_INVALID",
                               f"{p.name} 重复包：{name}")
        seen.add(key)
        out.append((name, ver))
    return out


def _installed_versions(python_executable: "str | None" = None
                        ) -> dict[str, str]:
    """查询目标解释器的已装发行版 {规范名: 版本}。"""
    if python_executable and str(python_executable) != sys.executable:
        code = (
            "import importlib.metadata as im, json, re\n"
            "out={}\n"
            "for d in im.distributions():\n"
            "    n=d.metadata.get('Name') if hasattr(d.metadata,'get') else d.metadata['Name']\n"
            "    if not n: continue\n"
            "    out[re.sub(r'[-_.]+','-',n).lower()]=d.version\n"
            "print(json.dumps(out))\n")
        try:
            r = subprocess.run([str(python_executable), "-c", code],
                               capture_output=True, text=True, timeout=60)
        except Exception as exc:  # noqa: BLE001
            raise ProductError(
                "LAYER_PYTHON_UNREACHABLE",
                f"无法查询解释器 {python_executable}：{type(exc).__name__}: {exc}") \
                from None
        if r.returncode != 0:
            raise ProductError("LAYER_PYTHON_UNREACHABLE",
                               f"查询解释器失败（rc={r.returncode}）：{r.stderr[-300:]}")
        try:
            return {str(k): str(v) for k, v in json.loads(r.stdout).items()}
        except Exception as exc:  # noqa: BLE001
            raise ProductError("LAYER_PYTHON_UNREACHABLE",
                               f"解释器返回不可解析：{exc}") from None
    out: dict[str, str] = {}
    for d in im.distributions():
        name = d.metadata["Name"]
        if name:
            out[_norm(name)] = str(d.version)
    return out


def layer_status(layer: str, *, python_executable: "str | None" = None,
                 installed: "Mapping[str, str] | None" = None) -> dict[str, Any]:
    """检查单层依赖是否满足（缺件/版本不符逐项列出，不联网）。"""
    req = layer_requirements(layer)
    have = ({_norm(k): str(v) for k, v in installed.items()}
            if installed is not None else
            _installed_versions(python_executable))
    missing: list[dict[str, str]] = []
    mismatched: list[dict[str, str]] = []
    for name, want in req:
        got = have.get(_norm(name))
        if got is None:
            missing.append({"name": name, "expected": want, "found": None})
        elif got != want:
            mismatched.append({"name": name, "expected": want, "found": got})
    ok = not missing and not mismatched
    kind = "platform" if layer in PLATFORM_LAYERS else "host"
    if layer == "maniskill":
        hint = ("平台层由容器镜像 sim-praxis/sandbox:phase0 + 平台清单提供；"
                "请选择 maniskill 平台并使用对应镜像/清单")
    elif layer == "isaac":
        hint = ("平台层由独立 venv（platform_caches/robocasa_vla/venv）与平台清单提供；"
                "请选择 robocasa/isaac 平台并配置 platform_profile")
    else:
        hint = f"python -m pip install -r requirements/layers/{layer}.txt"
    return {
        "schema": "simpraxis.product.install_layer_status.v1",
        "layer": layer, "kind": kind,
        "description": LAYER_DESCRIPTIONS[layer],
        "requirements_file": str(LAYERS_DIR / f"{layer}.txt"),
        "required_count": len(req), "missing": missing,
        "mismatched": mismatched, "ok": ok,
        "install_hint": hint if not ok else "",
        "python_executable": str(python_executable or sys.executable),
    }


def require_layer(layer: str, *, python_executable: "str | None" = None,
                  installed: "Mapping[str, str] | None" = None) -> dict[str, Any]:
    st = layer_status(layer, python_executable=python_executable,
                      installed=installed)
    if not st["ok"]:
        parts = []
        if st["missing"]:
            parts.append("缺：" + ", ".join(
                f"{x['name']}=={x['expected']}" for x in st["missing"]))
        if st["mismatched"]:
            parts.append("版本不符：" + ", ".join(
                f"{x['name']} {x['found']}≠{x['expected']}"
                for x in st["mismatched"]))
        raise ProductError(
            "PLATFORM_DEPENDENCY_MISSING",
            f"安装层 {layer}（{LAYER_DESCRIPTIONS[layer]}）依赖不满足："
            + "；".join(parts) + f"。安装指引：{st['install_hint']}")
    return st


def normalize_platform(platform: str) -> str:
    p = str(platform or "").strip().lower()
    p = PLATFORM_ALIASES.get(p, p)
    if p not in PLATFORM_REQUIREMENTS:
        raise ProductError(
            "UNKNOWN_PLATFORM",
            f"未知平台 {platform!r}；已知：{sorted(PLATFORM_REQUIREMENTS)}")
    return p


def check_platform(platform: str, *,
                   python_executable: "str | None" = None,
                   installed: "Mapping[str, str] | None" = None) -> dict[str, Any]:
    """选某平台才检查其依赖（core 恒定 + 该平台层）；返回逐层状态。"""
    p = normalize_platform(platform)
    layers = PLATFORM_REQUIREMENTS[p]
    statuses = [layer_status(lay, python_executable=python_executable,
                             installed=installed) for lay in layers]
    return {
        "schema": "simpraxis.product.platform_deps_status.v1",
        "platform": p, "layers": statuses,
        "ok": all(s["ok"] for s in statuses),
    }


def require_platform(platform: str, *,
                     python_executable: "str | None" = None,
                     installed: "Mapping[str, str] | None" = None) -> dict[str, Any]:
    res = check_platform(platform, python_executable=python_executable,
                         installed=installed)
    if not res["ok"]:
        bad = [s for s in res["layers"] if not s["ok"]]
        details = []
        for s in bad:
            miss = [f"{x['name']}=={x['expected']}" for x in s["missing"]]
            mism = [f"{x['name']} {x['found']}≠{x['expected']}"
                    for x in s["mismatched"]]
            details.append(f"层 {s['layer']}：" + "；".join(
                (["缺 " + ", ".join(miss)] if miss else []) +
                (["版本不符 " + ", ".join(mism)] if mism else [])) +
                f"（{s['install_hint']}）")
        raise ProductError(
            "PLATFORM_DEPENDENCY_MISSING",
            f"平台 {res['platform']} 依赖不满足：" + " | ".join(details))
    return res


def lock_partition_report() -> dict[str, Any]:
    """核对 requirements.lock 每一条目至少归入一个层（不漏、不重复冲突不报错）。"""
    lock: dict[str, str] = {}
    lp = REPO_ROOT / "requirements.lock"
    for line in lp.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, ver = line.split("==", 1)
        lock[_norm(name)] = ver
    host_union: set[str] = set()
    by_layer: dict[str, list[str]] = {}
    for lay in ("core", "knowledge", "feishu", "mujoco",
                "research-legacy"):
        names = [n for n, _v in layer_requirements(lay)]
        by_layer[lay] = names
        host_union |= {_norm(n) for n in names}
    missing = sorted(k for k in lock if k not in host_union)
    extra_not_in_lock = sorted(
        k for k in host_union if k not in lock)
    return {"lock_total": len(lock), "host_layers_union": len(host_union),
            "missing_from_layers": missing,
            "layer_extra_not_in_lock": extra_not_in_lock,
            "by_layer_counts": {k: len(v) for k, v in by_layer.items()}}
