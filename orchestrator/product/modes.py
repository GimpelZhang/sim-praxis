"""运行方式与物理分根（SimPraxis 1.1 A 批 T1）。

* 三种显式运行方式：``production``（真实生产）、``demo``（离线演示/玩具）、
  ``preview``（旧配置缺省：只读查看/预览，不可升级为生产执行）。
* 物理分根：产品根下写 ``.product_root_mode.json`` 标记；同一根不能既作生产
  又作演示（``ROOT_MODE_CONFLICT``）。生产配置拒绝样例题库与演示根。
* 生产队列准入红线：拒绝 toy 标识任务、fixture 批准与 mock 会话；没有真实
  执行能力时**阻塞**（``NO_REAL_EXECUTION_CAPABILITY``），绝不回退 ToyHandler。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError

RUN_MODES = ("production", "demo", "preview")
ROOT_MARKER_NAME = ".product_root_mode.json"

_TOY_MARKERS = ("toy", "offline_toy", "fixture_toy", "mock", "mock-session",
                "toy_handler")


def normalize_run_mode(value: Any) -> str:
    if value is None or str(value).strip() == "":
        return "preview"
    mode = str(value).strip().lower()
    if mode not in RUN_MODES:
        raise ProductError("BAD_RUN_MODE",
                           f"run_mode 必须为 {RUN_MODES}，收到 {value!r}")
    return mode


def marker_path(root: "str | Path") -> Path:
    return Path(root) / ROOT_MARKER_NAME


def read_root_mode(root: "str | Path") -> "str | None":
    p = marker_path(root)
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ProductError("ROOT_MARKER_CORRUPT",
                           f"根标记不可解析：{p}（{type(exc).__name__}）") \
            from None
    mode = doc.get("run_mode")
    if mode not in RUN_MODES:
        raise ProductError("ROOT_MARKER_CORRUPT",
                           f"根标记 run_mode 非法：{mode!r}")
    return str(mode)


def claim_root_mode(root: "str | Path", mode: str) -> str:
    """声明/核对产品根运行方式；冲突即拒（不覆盖既有标记）。"""
    mode = normalize_run_mode(mode)
    rootp = Path(root)
    rootp.mkdir(parents=True, exist_ok=True, mode=0o700)
    existing = read_root_mode(rootp)
    if existing is not None and existing != mode:
        raise ProductError(
            "ROOT_MODE_CONFLICT",
            f"产品根 {rootp} 已标记为 {existing}，拒绝以 {mode} 使用（物理分根）")
    if existing is None:
        p = marker_path(rootp)
        tmp = rootp / f".{ROOT_MARKER_NAME}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps({"run_mode": mode,
                                   "schema": "simpraxis.product.root_mode.v1"},
                                  ensure_ascii=False, sort_keys=True) + "\n",
                       encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        os.replace(tmp, p)
    return mode


def is_toy_task(task: Mapping[str, Any]) -> "tuple[bool, str]":
    """任务是否带 toy/fixture/mock 标识（生产队列拒绝）。"""
    env = task.get("environment")
    if isinstance(env, str):
        try:
            env = json.loads(env)
        except Exception:  # noqa: BLE001
            env = {"raw": env}
    env = dict(env or {})
    mode = str(env.get("mode", "")).lower()
    for m in _TOY_MARKERS:
        if m in mode:
            return True, f"environment.mode={env.get('mode')!r}"
    if env.get("toy") is True:
        return True, "environment.toy=true"
    for key in ("session_model", "model", "runner"):
        val = str(env.get(key, "")).lower()
        if val and any(m in val for m in ("toy", "mock", "fixture")):
            return True, f"environment.{key}={env.get(key)!r}"
    title = str(task.get("title", "")).lower()
    if "toy task" in title or title.strip() == "toy":
        return True, f"title={task.get('title')!r}"
    statement = str(task.get("statement", "")).lower()
    if "toy" in statement and ("平方和" in statement or "toy task" in statement):
        return True, "statement 为 toy 题"
    if str(task.get("submission_key", "")).startswith("toy:"):
        return True, "submission_key toy 前缀"
    return False, ""


def assert_production_task(task: Mapping[str, Any]) -> None:
    """生产队列任务准入：拒绝 toy/mock 标识与演示环境根。"""
    toy, why = is_toy_task(task)
    if toy:
        raise ProductError("PRODUCTION_REJECTS_TOY",
                           f"生产队列拒绝 toy/mock 任务：{why}")
    env = task.get("environment") or {}
    if isinstance(env, str):
        try:
            env = json.loads(env)
        except Exception:  # noqa: BLE001
            env = {}
    env_mode = str(dict(env).get("run_mode", "")).lower()
    if env_mode in ("demo", "preview"):
        raise ProductError("PRODUCTION_REJECTS_DEMO_TASK",
                           f"生产队列拒绝 {env_mode} 配置任务")
    if dict(env).get("rehearsal") is True and env_mode != "production":
        raise ProductError("PRODUCTION_REJECTS_DEMO_TASK",
                           "非生产环境任务")


def assert_production_config(cfg: Any) -> None:
    mode = normalize_run_mode(getattr(cfg, "run_mode", "preview"))
    if mode != "production":
        raise ProductError("PRODUCTION_CONFIG_REQUIRED",
                           f"需要 run_mode=production 配置，当前 {mode}")
    if getattr(cfg, "bank_mode", "private") == "sample":
        raise ProductError("PRODUCTION_REJECTS_SAMPLE_BANK",
                           "生产配置不得使用样例题库（bank_mode=sample）")


def real_execution_capability(cfg: Any) -> "tuple[bool, str]":
    """是否有真实会话执行能力配置（A 批离线环境恒返回阻塞原因）。"""
    extra = dict(getattr(cfg, "extra", {}) or {})
    executor = extra.get("executor")
    if not isinstance(executor, dict) or not executor:
        return False, "NO_REAL_EXECUTION_CAPABILITY: 未配置真实执行器（executor）"
    if executor.get("kind") in (None, "", "toy", "mock", "rehearsal"):
        return False, "NO_REAL_EXECUTION_CAPABILITY: executor.kind 非真实执行器"
    image = str(executor.get("image", "")).strip()
    if not image:
        return False, "NO_REAL_EXECUTION_CAPABILITY: 缺 executor.image"
    platform = str(extra.get("platform", "") or "").strip()
    if platform:
        from orchestrator.product.install_layers import require_platform
        try:
            require_platform(platform)
        except ProductError as exc:
            return False, f"{exc.code}: {exc.detail}"
    return True, "ok"
