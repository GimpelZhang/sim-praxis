"""本地命令入口原型（T2.3）：``python -m orchestrator.product.cli --config CFG ...``。

命令：``run``（接单，立即返回任务号并显示理解的题面/轨道/验收目标/预算/
外联/接收人）、``confirm``、``status``、``report``、``resume``、``cancel``、
``worker --once``（演示工作进程跑一件）、``worker-prod [--once]``（生产领取循环，
仅 extra.execution_enabled=true 才执行）、``revision``（重开已交付任务）、
``toy-e2e``（离线演示）。status/report/resume/cancel 共用同一任务号；不维护两套参数与状态。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from orchestrator.product.config import ProductConfig
from orchestrator.product.errors import ProductError
from orchestrator.product.modes import (
    claim_root_mode, normalize_run_mode, real_execution_capability)
from orchestrator.product.question_bank import (
    parse_request, submission_key)
from orchestrator.product.task_store import TaskStore
from orchestrator.product.toy_pipeline import ToyHandler, run_toy_e2e
from orchestrator.product.worker import Worker


def _print(obj: Any) -> None:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def _store(cfg: ProductConfig) -> TaskStore:
    cfg.validate()
    return TaskStore(cfg.root)


def cmd_run(cfg: ProductConfig, text: str) -> int:
    mode = normalize_run_mode(cfg.run_mode)
    decision = parse_request(text, cfg)
    if decision.status == "needs_clarification":
        _print({"status": "needs_clarification",
                "run_mode": mode,
                "clarifications": decision.clarifications})
        return 0
    claim_root_mode(cfg.root, mode)
    store = _store(cfg)
    key = submission_key(decision, mode=cfg.bank_mode)
    task, created = store.create_task(
        submission_key=key, statement=decision.statement,
        track=decision.track, question_no=decision.question_no,
        toolchain=decision.toolchain, title=decision.title,
        bank_path=decision.bank_path, bank_sha256=decision.bank_sha256,
        bank_version=decision.bank_version,
        question_snapshot=decision.question_snapshot,
        budget=cfg.budget_dict,
        environment={"mode": mode, "run_mode": mode,
                     "containers": 1 if mode == "production" else 0},
        external_contact_scope=list(cfg.external_contact_scope),
        media_scope=[])
    _print({
        "status": "accepted",
        "task_id": task["task_id"],
        "created": created,
        "state": task["state"],
        "run_mode": mode,
        "understood": {
            "statement": task["statement"],
            "track": task["track"],
            "question_no": task["question_no"],
            "toolchain": task["toolchain"],
            "bank_sha256": task["bank_sha256"],
            "acceptance_target": "按任务包验收清单 + 宿主独立验证",
            "budget_caps": task["budget"],
            "expected_external_contact": task["external_contact_scope"],
            "results_recipient": cfg.human_approver_id,
            "media_scope": task["media_scope"],
        },
    })
    return 0


def main(argv: "list[str] | None" = None) -> int:
    p = argparse.ArgumentParser(prog="orchestrator.product.cli")
    p.add_argument("--config", required=True,
                   help="产品配置 JSON（显式根路径/题库/预算）")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", aliases=["submit"])
    r.add_argument("text")
    for name in ("confirm", "status", "resume"):
        sp = sub.add_parser(name)
        sp.add_argument("task_id")
    rp = sub.add_parser("report")
    rp.add_argument("task_id")
    rp.add_argument("--json", action="store_true")
    c = sub.add_parser("cancel")
    c.add_argument("task_id")
    c.add_argument("--reason", default="")
    w = sub.add_parser("worker")
    w.add_argument("--once", action="store_true")
    w.add_argument("--kb-root", default=None)
    wp = sub.add_parser("worker-prod")
    wp.add_argument("--once", action="store_true")
    rv = sub.add_parser("revision")
    rv.add_argument("task_id")
    rv.add_argument("--reason", default="")
    rv.add_argument("--evidence-root", default=None)
    rt = sub.add_parser("retry")
    rt.add_argument("task_id")
    rt.add_argument("--reason", default="")
    rt.add_argument("--request-id", "--retry-request-id",
                    dest="request_id", default=None)
    dp = sub.add_parser("deps")
    dp.add_argument("--layer", default=None)
    dp.add_argument("--platform", default=None)
    dp.add_argument("--python-executable", default=None)
    d = sub.add_parser("toy-e2e")
    d.add_argument("--sandbox", required=True)
    d.add_argument("--kb-root", default=None)
    ns = p.parse_args(argv)
    try:
        cfg = ProductConfig.from_file(ns.config)
        if ns.cmd in ("run", "submit"):
            return cmd_run(cfg, ns.text)
        if ns.cmd == "confirm":
            store = _store(cfg)
            _print(store.confirm_task(ns.task_id))
            return 0
        if ns.cmd == "status":
            store = _store(cfg)
            task = store.get_task(ns.task_id)
            _print({"task": task,
                    "events": store.events(ns.task_id)[-20:],
                    "has_result": store.read_result(ns.task_id) is not None})
            return 0
        if ns.cmd == "report":
            store = _store(cfg)
            res = store.read_result(ns.task_id)
            if res is None:
                _print({"task_id": ns.task_id,
                        "state": store.get_task(ns.task_id)["state"],
                        "result": None})
                return 0
            if ns.json:
                _print(res)
                return 0
            from orchestrator.product import report_render as RR
            rpath = store.task_path(ns.task_id, "result", "report.html")
            rerr = None
            if not rpath.is_file():
                # H1：CLI report 不得无 fence 直写；须取得 delivery fence 后
                # 逐文件在 fencing 事务内写；无法取得 fence 时 fail-closed 抛错。
                owner = f"cli-report-{os.getpid()}-{uuid.uuid4().hex[:8]}"
                leased = store.acquire_delivery_fence(ns.task_id, owner, 60)
                if leased is None:
                    raise ProductError(
                        "FENCED_OUT",
                        "无法取得 delivery fence（任务非终态或有活动持有者），"
                        "拒绝写入报告")
                fgen = int(leased["lease_generation"])

                def _fenced_report_writer(path: Path, text: str) -> None:
                    name = Path(path).name
                    if name not in ("report.html", "report_external.html"):
                        raise ProductError("BAD_REPORT_FILE",
                                           f"非法报告文件名：{name}")
                    store.write_task_file_fenced(
                        ns.task_id, owner, fgen, "result", name, text,
                        mode=0o600, fence_kind="delivery")

                try:
                    try:
                        RR.write_report(
                            res, task_dir=store.task_dir(ns.task_id),
                            out_path=rpath, file_writer=_fenced_report_writer)
                    except ProductError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        rerr = f"{type(exc).__name__}: {exc}"
                finally:
                    store.release_delivery_fence(ns.task_id, owner, fgen)
            new_fmt = int(res.get("delivery_format_version") or 0)
            qual = str(res.get("qualification") or "") if new_fmt \
                else "旧版结果，未按新口径核验"
            print(f"任务：{ns.task_id}")
            print(f"结论：{res.get('answer') or res.get('status')}")
            print(f"限定语：{qual}")
            print(f"报告：{rpath if rpath.is_file() else '（未生成）'}")
            if rerr:
                print(f"报告生成失败：{rerr}")
            return 0
        if ns.cmd == "resume":
            store = _store(cfg)
            _print(store.resume_task(ns.task_id))
            return 0
        if ns.cmd == "cancel":
            store = _store(cfg)
            _print(store.cancel_task(ns.task_id, ns.reason))
            return 0
        if ns.cmd == "worker":
            # 演示/离线 worker：仅装配 ToyHandler；生产配置拒绝
            mode = normalize_run_mode(cfg.run_mode)
            if mode == "production":
                raise ProductError("RUN_MODE_MISMATCH",
                                   "生产配置不得走演示 worker（ToyHandler）")
            if mode == "demo":
                claim_root_mode(cfg.root, "demo")
            kb_root = ns.kb_root or os.environ.get(
                "KB_ROOT", "/home/vipuser/embodied-ai-sim-knowledge-base")
            worker = Worker(cfg, ToyHandler(cfg, kb_root=kb_root))
            _print({"run_mode": mode, "demo_handler": "ToyHandler",
                    **worker.run_once()})
            return 0
        if ns.cmd == "revision":
            # P1：停用原地重开（revision）作为恢复路径，一律 fail-closed 拒绝；
            # 只读校验任务存在，不触碰任务态/结果/副作用。替代路径 cli retry。
            store = _store(cfg)
            task = store.get_task(ns.task_id)
            raise ProductError(
                "REVISION_DISABLED_USE_RETRY",
                f"原地重开（revision）已停用（task state={task.get('state')},"
                f" result_status={task.get('result_status')}）；"
                f"请使用 cli retry {ns.task_id} 创建显式关联的新任务")
        if ns.cmd == "retry":
            from orchestrator.product.live_service import open_linked_retry
            out = open_linked_retry(
                cfg, ns.task_id, request_id=ns.request_id,
                reason=ns.reason or "linked-retry")
            _print(out)
            return 0
        if ns.cmd == "worker-prod":
            # 生产 worker：显式生产配置；无真实能力即阻塞，绝不回退 ToyHandler
            mode = normalize_run_mode(cfg.run_mode)
            if mode != "production":
                raise ProductError(
                    "PRODUCTION_CONFIG_REQUIRED",
                    f"worker-prod 需要 run_mode=production，当前 {mode}")
            claim_root_mode(cfg.root, "production")
            ok_cap, why = real_execution_capability(cfg)
            enabled = (cfg.extra or {}).get("execution_enabled") is True
            if not enabled:
                # 兼容门：未显式启用执行时保持旧只读检查行为
                _print({"status": "blocked" if not ok_cap else "ready_check",
                        "run_mode": mode, "code": why if not ok_cap else "ok",
                        "started": 0, "fallback": "none"})
                return 0
            if not ok_cap:
                _print({"status": "blocked", "run_mode": mode,
                        "code": why, "started": 0, "fallback": "none",
                        "execution_enabled": True})
                return 0
            from orchestrator.product.production import ProductionWorker
            worker = ProductionWorker(cfg)
            if ns.once:
                out = worker.run_prod_tick()
                _print({"status": "worker_once", "run_mode": mode,
                        "execution_enabled": True, "fallback": "none",
                        **out})
                return 0
            _print({"status": "worker_running", "run_mode": mode,
                    "owner": worker.owner, "execution_enabled": True,
                    "fallback": "none"})
            try:
                summary = worker.run_prod_loop()
                _print({"status": "worker_stopped", **summary})
            except KeyboardInterrupt:
                _print({"status": "worker_stopped", "owner": worker.owner,
                        "stopped_by": "KeyboardInterrupt"})
            return 0
        if ns.cmd == "deps":
            from orchestrator.product import install_layers as IL
            if ns.platform:
                res = IL.require_platform(
                    ns.platform, python_executable=ns.python_executable)
                _print(res)
                return 0
            if ns.layer:
                res = IL.require_layer(
                    ns.layer, python_executable=ns.python_executable)
                _print(res)
                return 0
            rows = [IL.layer_status(lay,
                                    python_executable=ns.python_executable)
                    for lay in IL.LAYERS]
            _print({"schema": "simpraxis.product.install_layers_report.v1",
                    "python_executable": ns.python_executable or sys.executable,
                    "layers": rows,
                    "lock_partition": IL.lock_partition_report()})
            return 0
        if ns.cmd == "toy-e2e":
            mode = normalize_run_mode(cfg.run_mode)
            if mode == "production":
                raise ProductError("RUN_MODE_MISMATCH",
                                   "生产配置不得运行 toy-e2e 演示")
            claim_root_mode(cfg.root, mode)
            kb_root = ns.kb_root or os.environ.get(
                "KB_ROOT", "/home/vipuser/embodied-ai-sim-knowledge-base")
            out = run_toy_e2e(cfg, ns.sandbox, kb_root=kb_root)
            _print({"run_mode": mode, "demo_only": True, **out})
            return 0
    except ProductError as exc:
        _print({"error": exc.code, "detail": exc.detail})
        return 2
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
