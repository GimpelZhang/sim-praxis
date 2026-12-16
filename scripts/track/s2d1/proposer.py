#!/usr/bin/env python3
"""RSI-S2D1 阶段 2 proposer 会话执行器（fresh headless claude -p，容器内）。

每轮：
  1. 准备隔离工作区（父代 harness 可变面 + dev 证据 + dev C 清单 + 历史；
     绝不含 validation/report_only 数据或 S2B1 证据/KB）；
  2. 内核级网络隔离（s2d1 internal 网络 + 白名单侧车代理只放行模型供应商）；
  3. `/opt/claude -p ...`（wall 14400s，max-turns 2000，SessionLedger 记账）；
     墙到未完且无有效交付可续跑 1 次（每轮最多 2 会话 / 8h 总帽）；
  4. 收尾：隔离哨兵（工作区+transcript+符号链接）、变异面 diff 校验、
     PROPOSAL.json 校验、candidate harness 归档。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common import fsutil  # noqa: E402
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import (  # noqa: E402
    rsi_s2d1_rounds_dir, rsi_s2d1_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger  # noqa: E402
from orchestrator.track.session_runner import TrackContainer, TrackSessionError  # noqa: E402

from scripts.track.s2d1 import harness_api as HA  # noqa: E402
from scripts.track.s2d1 import isolation_sentinel as IS  # noqa: E402
from scripts.track.s2d1 import net_isolation as NI  # noqa: E402
from scripts.track.s2d1 import spec as S  # noqa: E402

IMAGE = "simpraxis/track-base:t12-mujoco315"
POLL_S = 2.0
_TRANSIENT_ERRORS = frozenset({
    "connection_failed", "server_error", "overloaded_error", "timeout",
})


def _sha_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def harness_tree_sha(d: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(Path(d).rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(d))
            h.update(rel.encode("utf-8") + b"\0")
            h.update(hashlib.sha256(p.read_bytes()).hexdigest().encode("ascii"))
            h.update(b"\n")
    return h.hexdigest()


def _usage_total(usage: Mapping[str, Any]) -> int:
    return sum(int(usage.get(k) or 0) for k in
               ("input_tokens", "output_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens"))


def _terminal_usage(text: str) -> "dict[str, Any]":
    last = None
    for line in (text or "").splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            evt = json.loads(s)
        except ValueError:
            continue
        if isinstance(evt, dict) and evt.get("type") == "result":
            last = evt
    if not last:
        return {"input_tokens": 0, "output_tokens": 0,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0, "total_cost_usd": 0.0,
                "cost_reported": False}
    out = {"input_tokens": 0, "output_tokens": 0,
           "cache_read_input_tokens": 0,
           "cache_creation_input_tokens": 0, "total_cost_usd": 0.0,
           "cost_reported": False}
    mu = last.get("modelUsage") or {}
    if isinstance(mu, dict) and mu:
        all_reported = True
        any_tokens = False
        any_cost_field = False
        for _model, u in mu.items():
            if not isinstance(u, Mapping):
                continue
            ti = int(u.get("inputTokens") or 0)
            to = int(u.get("outputTokens") or 0)
            tc = int(u.get("cacheReadInputTokens") or 0)
            tcc = int(u.get("cacheCreationInputTokens") or 0)
            out["input_tokens"] += ti
            out["output_tokens"] += to
            out["cache_read_input_tokens"] += tc
            out["cache_creation_input_tokens"] += tcc
            if ti + to + tc + tcc > 0:
                any_tokens = True
            if u.get("costUSD") is not None:
                out["total_cost_usd"] += float(u.get("costUSD") or 0.0)
                any_cost_field = True
            elif ti + to + tc + tcc > 0:
                all_reported = False
        out["cost_reported"] = bool(any_tokens and any_cost_field and all_reported)
        return out
    usage = last.get("usage") or {}
    for key in ("input_tokens", "output_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens"):
        out[key] = int(usage.get(key) or 0)
    if last.get("total_cost_usd") is not None:
        out["total_cost_usd"] = float(last["total_cost_usd"])
        out["cost_reported"] = True
    return out


def _terminal_error(text: str):
    for line in (text or "").splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            evt = json.loads(s)
        except ValueError:
            continue
        if isinstance(evt, dict) and evt.get("type") == "result":
            err = evt.get("api_error")
            status = evt.get("api_error_status")
            if err or status:
                return (str(err) if err else None,
                        int(status) if isinstance(status, int) else None)
    return (None, None)


def _is_quota(text: str) -> bool:
    for line in (text or "").splitlines():
        if "usage limit reached" in line.lower():
            return True
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            evt = json.loads(s)
        except ValueError:
            continue
        if isinstance(evt, dict) and (evt.get("api_error_status") == 429
                                      or evt.get("error") == "rate_limit"):
            return True
    return False


class _TranscriptWatcher:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.tool_calls = 0
        self._offset = 0
        self._carry = b""
        self._stop = __import__("threading").Event()
        self._thread = __import__("threading").Thread(target=self._loop, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=10)

    @staticmethod
    def _count_uses(evt: Mapping[str, Any]) -> int:
        n = 0
        if evt.get("type") == "assistant":
            msg = evt.get("message") or {}
            for block in (msg.get("content") or []):
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    n += 1
        return n

    def _consume(self, final: bool = False) -> None:
        if not self.path.is_file():
            return
        with self.path.open("rb") as fh:
            fh.seek(self._offset)
            data = self._carry + fh.read()
            self._offset = fh.tell()
        if not data:
            return
        if final:
            self._carry = b""
            text = data.decode("utf-8", errors="replace")
        else:
            last_nl = data.rfind(b"\n")
            if last_nl < 0:
                self._carry = data
                return
            self._carry = data[last_nl + 1:]
            text = data[:last_nl].decode("utf-8", errors="replace")
        for raw in text.splitlines():
            s = raw.strip()
            if not s.startswith("{"):
                continue
            try:
                evt = json.loads(s)
            except ValueError:
                continue
            if isinstance(evt, dict):
                self.tool_calls += self._count_uses(evt)

    def _loop(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                self._consume()
            except OSError:
                continue
        try:
            self._consume(final=True)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 工作区准备
# ---------------------------------------------------------------------------

def _write_docs(work: Path, round_id: str, parent_info: dict) -> None:
    interface = f"""# Harness 接口（冻结；详见 scripts/track/s2d1/harness_api.py）

{S.HARNESS_INTERFACE_NOTE}

## 观测（obs 属性）
- `obs.step`: int（本控制步序号，1..300）
- `obs.eef_pos`: np.ndarray(3,) 末端执行器位置（robot0_eef_pos）
- `obs.eef_quat`: np.ndarray(4,) 末端四元数（robot0_eef_quat）
- `obs.gripper_qpos`: np.ndarray(2,) 夹爪关节位置（robot0_gripper_qpos）
- `obs.image`: np.ndarray(256,256,3) uint8 正向（upright）agentview RGB
- `obs.wrist_image`: np.ndarray(256,256,3) uint8 正向 eye-in-hand RGB
- `obs.instruction`: str 官方任务语言
- `obs.max_steps`: 300

## query(obs=None)
调用一次真实冻结 VLA 前向并返回已适配 env action（7 维：3 平移 + 3 旋转 +
夹爪 [-1,1]，+1 闭合）。每控制步最多 2 次、每回合最多 300 次；返回动作每维被
裁剪到 [-1,1]；非有限/异常=候选失败。H_0 基线=每步恰好一次 query() 且原样返回。
注意：每回合最多 300 步环境步进；env 在 `env.check_success()` 或 done 时提前结束。

## 可变面（只允许改这些文件）
{S.MUTABLE_FILES} 以及可选新建 `extra/*.py`（相对导入 `from .extra import ...`
或在 `stage_router.py` 内 `from . import guards`）。
禁止改动/新增其它路径；禁止符号链接；禁止 import 白名单外模块（只允许
numpy / numpy.linalg / math / __future__ 与包内相对导入）；numpy 仅限纯数值白名单属性；
禁止 open/eval/exec/getattr、双下划线属性、非 self 的 _ 开头私有属性、str.format、
任何 I/O/RNG/网络/动态执行（AST 扫描 fail-closed）。**属性赋值仅允许在
ClassDef.__init__ 内的单层 self.<public>**（不得 self.a.b 链式、不得在 act/其它方法或
模块级函数里做 self.x = ...、不得 del 属性）；状态请用 __init__ 里建好的 dict/list
原地下标或 append/update 修改（例：self.state["phase"] += 1）。
"""
    evo = f"""# EvolutionSpec（冻结）

## 五类可变模块（进化机制类别）
- `staged_routing`：分阶段拆解与路由（approach/align/insert 式）
- `guards`：条件守卫与断言（attached 检查、接触前复检）
- `recovery`：失败局部恢复（滑脱重抓、脱位回退）
- `pose_feedback`：位姿反馈纠偏
- `sparse_memory`：稀疏记忆 m_t（回合内生效、回合末清空；遗传代码逻辑，不遗传绝对坐标）

## 不可变面（禁止触碰）
{chr(10).join('- ' + x for x in S.IMMUTABLE_SURFACE)}

任务：LIBERO-Spatial 变体（medium 随机化），抓取黑碗放到盘子上。物理执行
20Hz OSC_POSE；成功判据=env_success ∧ 位移≥0.05 ∧ 到目标≤0.05 ∧ 穿透≤0.005 ∧
步数≥20（300 步帽）。H_0 透传基线在 dev 集上的失败证据已在 dev_evidence/。
"""
    instructions = f"""你在一次性隔离容器中担任 RSI-S2-D1 的 proposer（轮次 {round_id}）。

目标：基于 dev 集失败证据与 dev C 类清单，对当前父代 harness 的可变面做**最小、
可解释、有物理依据**的改进；不要重写整个框架，不要试图访问 dev 之外的任何数据。
你不能运行仿真（无 GPU）；请依据接口、父代代码与证据推理。宿主会在你结束后：
  1) 校验 diff 只触及可变面（越界=拒绝）；
  2) 在固定 dev 冒烟集上跑 shadow gate（不得崩溃/非有限；固定成功单元不得回归）；
  3) 若通过，在隐藏验证集上做配对评测与统计门（结果不回流给你）；
  4) 若继承，再做哨兵非回归复测。

必须交付（都在 /work）：
- 修改后的 `harness/` 可变面文件（5 个模块 + params.json，可加 extra/*.py）；
- `PROPOSAL.json`：
  {{"round": "{round_id}", "mechanism_classes": ["staged_routing"|"guards"|"recovery"|"pose_feedback"|"sparse_memory", ...],
    "summary": "改了什么、为什么、依据哪条 dev 失败证据",
    "changed_files": ["harness/..."],
    "expected_effect": "预期修复哪些失败模式（C 类）"}}
- 更新 `HANDOFF.md`（记录本轮工作、未完成项/下一步；若墙到时写清可续跑点）。
只允许修改 `/work/harness/**`、`/work/PROPOSAL.json`、`/work/HANDOFF.md`。
不得访问宿主路径/凭据/其它战役数据；不得 push。
输入文件：`request.json`、`INTERFACE.md`、`EVOLUTION_SPEC.md`、
`dev_evidence/`、`dev_c_failures.json`、`history.json`、`harness/`（父代）。
"""
    parents = parent_info or {}
    (work / "INTERFACE.md").write_text(interface, encoding="utf-8")
    (work / "EVOLUTION_SPEC.md").write_text(evo, encoding="utf-8")
    (work / "INSTRUCTIONS.txt").write_text(instructions, encoding="utf-8")
    fsutil.atomic_write_text(work / ".parent_info.json",
                             json.dumps(parents, ensure_ascii=False, indent=2) + "\n",
                             mode=0o600)


def prepare_workspace(*, round_id: str, parent_harness: Path,
                      dev_evidence_dir: Path, dev_c_failures: list[dict],
                      history: list[dict], round_dir: "Path | None" = None
                      ) -> "dict[str, Any]":
    rd = Path(round_dir) if round_dir else (rsi_s2d1_rounds_dir() / round_id)
    work = rd / "proposer" / "work"
    if work.exists():
        raise RuntimeError(f"workspace already exists: {work}")
    fsutil.ensure_private_dir(work, mode=0o700)
    # 父代 harness 可变面
    hdst = work / "harness"
    hdst.mkdir()
    scan = HA.scan_harness_tree(parent_harness)
    if not scan["ok"]:
        raise ValueError("PARENT_HARNESS_INVALID: " + "; ".join(scan["problems"]))
    for name in S.MUTABLE_FILES:
        shutil.copy2(Path(parent_harness) / name, hdst / name)
    extra_src = Path(parent_harness) / "extra"
    if extra_src.is_dir():
        (hdst / "extra").mkdir()
        for p in sorted(extra_src.glob("*.py")):
            shutil.copy2(p, hdst / "extra" / p.name)
    # dev 证据（仅 dev）
    if dev_evidence_dir and Path(dev_evidence_dir).is_dir():
        shutil.copytree(dev_evidence_dir, work / "dev_evidence")
    else:
        (work / "dev_evidence").mkdir()
    fsutil.atomic_write_text(
        work / "dev_c_failures.json",
        json.dumps(dev_c_failures, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    fsutil.atomic_write_text(
        work / "history.json",
        json.dumps(history, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    parent_info = {
        "round_id": round_id,
        "parent_harness_tree_sha256": harness_tree_sha(parent_harness),
        "created_iso": utc_now_iso_z(),
    }
    _write_docs(work, round_id, parent_info)
    fsutil.atomic_write_text(
        work / "HANDOFF.md",
        f"# HANDOFF — {round_id}\n\n（proposer 会话开始；尚未修改）\n", mode=0o600)
    fsutil.atomic_write_text(
        work / "request.json",
        json.dumps({
            "schema": "simpraxis.rsi_s2d1.proposer_request.v1",
            "round_id": round_id,
            "role": "proposer",
            "parent": parent_info,
            "mutable_surface": list(S.MUTABLE_FILES),
            "evolution_classes": list(S.EVOLUTION_CLASSES),
            "dev_c_failures_file": "dev_c_failures.json",
            "dev_evidence_dir": "dev_evidence",
            "history_file": "history.json",
            "deliverables": ["harness/", "PROPOSAL.json", "HANDOFF.md"],
            "proposal_schema": {
                "round": "string", "mechanism_classes": ["..."] ,
                "summary": "string", "changed_files": ["harness/..."],
                "expected_effect": "string",
            },
        }, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    # 工作区预检：不得含隐藏标记
    hidden_markers = list(_hidden_extra_markers())
    scan_res = IS.scan_files(
        [p for p in work.rglob("*") if p.is_file()], extra_markers=hidden_markers)
    if scan_res["verdict"] != IS.CLEAN:
        raise RuntimeError(f"WORKSPACE_PRE_CONTAMINATED: {scan_res['hits'][:3]}")
    return {"round_dir": str(rd), "work": str(work),
            "parent_tree_sha256": parent_info["parent_harness_tree_sha256"]}


def _hidden_extra_markers() -> "list[str]":
    """隐藏标记：validation/report_only 单元 ID 与 split 种子（从 instruments 读）。"""
    markers: "list[str]" = []
    try:
        from orchestrator.common.runtime_paths import rsi_s2d1_instruments_dir
        iroot = rsi_s2d1_instruments_dir()
        for split in ("validation", "report_only"):
            p = iroot / "splits" / f"{split}.json"
            if p.is_file():
                doc = json.loads(p.read_text(encoding="utf-8"))
                for u in doc.get("units", []):
                    if u.get("unit_id"):
                        markers.append(str(u["unit_id"]))
                if doc.get("seed") is not None:
                    markers.append(str(doc["seed"]))
    except Exception:  # noqa: BLE001
        pass
    return markers


def _workspace_complete(work: Path) -> bool:
    prop = work / "PROPOSAL.json"
    if not prop.is_file():
        return False
    try:
        doc = json.loads(prop.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    return isinstance(doc, dict) and bool(doc.get("mechanism_classes"))


def validate_proposal(work: Path, parent_harness: Path,
                      round_id: "str | None" = None) -> "dict[str, Any]":
    problems: "list[str]" = []
    harness = work / "harness"
    diff = HA.validate_diff(parent_harness, harness)
    if not diff["ok"]:
        problems.extend(diff["problems"])
    prop_path = work / "PROPOSAL.json"
    prop: "dict[str, Any] | None" = None
    if not prop_path.is_file():
        problems.append("PROPOSAL_MISSING")
    else:
        try:
            prop = json.loads(prop_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"PROPOSAL_JSON_INVALID: {exc}")
            prop = None
    if isinstance(prop, dict):
        classes = prop.get("mechanism_classes")
        if (not isinstance(classes, list) or not classes
                or any(c not in S.EVOLUTION_CLASSES for c in classes)):
            problems.append("PROPOSAL_MECHANISM_CLASSES_INVALID")
        if not str(prop.get("summary") or "").strip():
            problems.append("PROPOSAL_SUMMARY_MISSING")
        if not str(prop.get("expected_effect") or "").strip():
            problems.append("PROPOSAL_EXPECTED_EFFECT_MISSING")
        if round_id is not None and str(prop.get("round") or "") != str(round_id):
            problems.append(f"PROPOSAL_ROUND_MISMATCH:{prop.get('round')}")
        cf = prop.get("changed_files")
        if not isinstance(cf, list):
            problems.append("PROPOSAL_CHANGED_FILES_INVALID")
        else:
            actual = set(diff["changed"]) | set(diff["added"]) | set(diff["removed"])
            declared = set()
            for x in cf:
                rel = str(x)
                if rel.startswith("harness/"):
                    rel = rel[len("harness/"):]
                declared.add(rel)
                if rel not in actual:
                    problems.append(f"PROPOSAL_CHANGED_FILE_NOT_IN_DIFF:{x}")
            missing = sorted(actual - declared)
            if missing:
                problems.append(f"PROPOSAL_UNDECLARED_CHANGE:{missing}")
            if not actual:
                problems.append("PROPOSAL_EMPTY_DIFF")
    elif prop_path.is_file() and "PROPOSAL_JSON_INVALID" not in " ".join(problems):
        problems.append("PROPOSAL_NOT_OBJECT")
    return {"ok": not problems, "problems": problems, "diff": diff,
            "proposal": prop}


# ---------------------------------------------------------------------------
# 会话执行
# ---------------------------------------------------------------------------

class ProposerRunner:
    def __init__(self, *, round_id: str, workroot: Path, round_dir: Path,
                 ledger: SessionLedger, wall_s: int = S.BUDGET["wall_seconds_per_session"],
                 max_sessions: int = S.BUDGET["max_sessions_per_round"],
                 max_turns: int = S.BUDGET["max_turns_per_session"]) -> None:
        self.round_id = round_id
        self.workroot = Path(workroot)
        self.round_dir = Path(round_dir)
        self.ledger = ledger
        self.wall_s = int(wall_s)
        self.max_sessions = int(max_sessions)
        self.max_turns = int(max_turns)
        self.proxy_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", ""))
                           .hostname or "api.anthropic.com")
        self.model = os.environ.get("ANTHROPIC_MODEL", "")
        if not self.model or self.model == "UNKNOWN":
            raise ValueError("ANTHROPIC_MODEL missing for proposer session")

    def _run_one(self, *, idx: int, continuation: bool,
                 network: str, proxy_ip: str, proxy_port: int
                 ) -> "dict[str, Any]":
        brief = (self.workroot / "INSTRUCTIONS.txt").read_text(encoding="utf-8")
        brief = ("你在一个**一次性隔离任务容器**里工作（工作区=/work）。"
                 "先读 request.json、INTERFACE.md、EVOLUTION_SPEC.md、INSTRUCTIONS.txt。\n\n"
                 + brief + "\n\n完成后必须写好 PROPOSAL.json 并更新 HANDOFF.md。"
                 "不得访问宿主路径/凭据；不得 push。")
        if continuation:
            brief += ("\n\n这是续跑会话：先读 /work/HANDOFF.md，按未完成/下一步继续；"
                      "已完成且可验证的修改不要推倒重做。")
        stream_name = f".s2d1_stream_{uuid.uuid4().hex[:10]}.jsonl"
        out_path = self.workroot / stream_name
        out_in = f"/work/{stream_name}"
        inner = (
            f"/opt/claude -p {shlex.quote(brief)} "
            f"--model {shlex.quote(self.model)} "
            "--output-format stream-json --verbose "
            f"--max-turns {self.max_turns} --allowedTools Bash,Read,Write,Edit "
            "--permission-mode acceptEdits "
            f"> {shlex.quote(out_in)} 2>&1")
        session_id = f"s2d1-{self.round_id}-{idx}-{uuid.uuid4().hex[:8]}"
        self.ledger.start(session_id=session_id, model=self.model,
                          task=self.round_id, touchpoint="S2D1-PROPOSER")
        container = TrackContainer(
            name=f"s2d1-{self.round_id.lower()}-{idx}-{uuid.uuid4().hex[:6]}",
            project_root=self.workroot, image=IMAGE, network=network,
            gpus=False, volumes=[], extra_env=NI.proxy_env(proxy_ip, proxy_port),
            install_apt_proxy=False)
        watcher = _TranscriptWatcher(out_path).start()
        started = time.monotonic()
        rc: "int | None" = None
        launch_error = None
        try:
            try:
                container.up()
                deadline = (datetime.now(timezone.utc)
                            + timedelta(seconds=self.wall_s)).strftime(
                                "%Y-%m-%dT%H:%M:%SZ")
                reqp = self.workroot / "request.json"
                req = json.loads(reqp.read_text(encoding="utf-8"))
                req["deadline_iso"] = deadline
                fsutil.atomic_write_text(
                    reqp, json.dumps(req, ensure_ascii=False, indent=2) + "\n",
                    mode=0o600)
                proc = container.exec(["bash", "-lc", inner],
                                      workdir="/work", timeout=self.wall_s)
                rc = proc.returncode
            except subprocess.TimeoutExpired:
                rc = 124
            except TrackSessionError as exc:
                rc = -1
                launch_error = str(exc)
                fsutil.atomic_write_text(
                    self.workroot / "launcher_error.txt", f"{exc}\n", mode=0o600)
            except Exception as exc:  # noqa: BLE001
                rc = -2
                launch_error = f"{type(exc).__name__}: {exc}"
                fsutil.atomic_write_text(
                    self.workroot / "launcher_error.txt", f"{launch_error}\n", mode=0o600)
        finally:
            watcher.stop()
            try:
                container.down()
            except Exception:  # noqa: BLE001
                pass
        text = out_path.read_text(encoding="utf-8", errors="replace") \
            if out_path.is_file() else ""
        terminal = _terminal_usage(text)
        usage = terminal if _usage_total(terminal) else {
            "input_tokens": 0, "output_tokens": 0,
            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
            "total_cost_usd": 0.0, "cost_reported": False}
        try:
            self.ledger.finish(session_id=session_id,
                               usage=(usage if _usage_total(usage) else None),
                               exit_status=f"RC={rc}")
        except Exception:  # noqa: BLE001
            pass
        assert rc is not None
        return {
            "index": idx, "session_id": session_id, "continuation": bool(continuation),
            "rc": rc, "wall_s": self.wall_s,
            "elapsed_s": round(time.monotonic() - started, 2),
            "model": self.model, "transcript": str(out_path),
            "usage": usage, "terminal_usage": terminal,
            "tool_calls": watcher.tool_calls,
            "supplier_quota": _is_quota(text),
            "supplier_error": _terminal_error(text)[0],
            "launch_error": launch_error,
        }

    def run(self) -> "dict[str, Any]":
        net = NI.ensure_internal_network()
        proxy_log = (Path(rsi_s2d1_rounds_dir()) / "net_logs" /
                     f"{self.round_id}_{utc_now_iso_z().replace(':', '')}.jsonl")
        proxy_log.parent.mkdir(parents=True, exist_ok=True)
        sessions: "list[dict[str, Any]]" = []
        started = time.monotonic()
        proxy_ip = proxy_port = None
        try:
            proxy_ip, proxy_port = NI.start_sidecar_proxy(
                network=net, log_path=proxy_log, allow=[self.proxy_host],
                chain_host_proxy=True)
            idx = 1
            while True:
                rec = self._run_one(idx=idx, continuation=idx > 1, network=net,
                                    proxy_ip=proxy_ip, proxy_port=proxy_port)
                sessions.append(rec)
                if rec["rc"] in (-1, -2):
                    raise TrackSessionError("LAUNCH_FAILED",
                                            f"rc={rec['rc']} {rec.get('launch_error')}")
                if rec["supplier_quota"] or rec.get("supplier_error") in _TRANSIENT_ERRORS:
                    break
                if rec["rc"] != 124 or _workspace_complete(self.workroot):
                    break
                if idx >= self.max_sessions:
                    break
                if time.monotonic() - started > 8 * 3600:
                    break
                idx += 1
        finally:
            NI.stop_sidecar()
            proxy_summary = NI.read_proxy_log(proxy_log)
        # 收尾检查
        transcripts = [Path(s["transcript"]) for s in sessions]
        text_srcs = transcripts + [p for p in self.workroot.rglob("*")
                                   if p.is_file() and not p.is_symlink()
                                   and p.stat().st_size <= 64 * 1024 * 1024]
        extra = _hidden_extra_markers()
        iso = IS.scan_files_streaming(text_srcs, extra_markers=extra)
        # 凭据泄漏扫描：供应商令牌值不得出现在 transcript/工作区（不回显值）
        secret_vals = [os.environ.get(k) for k in
                       ("ANTHROPIC_AUTH_TOKEN", "SIMPRAXIS_LLM_TOKEN")]
        for sv in [x for x in secret_vals if x and len(x) >= 16]:
            for pth in text_srcs:
                try:
                    if pth.is_file() and sv in pth.read_text(
                            encoding="utf-8", errors="ignore"):
                        iso["verdict"] = IS.INVALID
                        iso.setdefault("hits", []).append(
                            {"label": "credential_leak", "path": str(pth)})
                        break
                except OSError:
                    continue
        sym = IS.scan_tree_symlinks(self.workroot)
        if sym["verdict"] == IS.INVALID:
            iso["verdict"] = IS.INVALID
            iso["hits"] = list(iso.get("hits") or []) + list(sym.get("hits") or [])
        parent_dir = Path(rsi_s2d1_rounds_dir()) / self.round_id / "parent" / "harness"
        # parent copy placed by orchestrator; if absent use work/.parent_info unable
        val = validate_proposal(self.workroot, parent_dir, round_id=self.round_id) if parent_dir.is_dir() else {
            "ok": False, "problems": ["PARENT_SNAPSHOT_MISSING"], "diff": None,
            "proposal": None}
        result = {
            "schema": "simpraxis.rsi_s2d1.proposer_run.v1",
            "round_id": self.round_id,
            "started_iso": utc_now_iso_z(),
            "sessions": sessions,
            "session_count": len(sessions),
            "elapsed_s": round(time.monotonic() - started, 2),
            "isolation": iso,
            "proxy": proxy_summary,
            "validation": val,
            "complete": bool(_workspace_complete(self.workroot)),
        }
        return result


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="S2D1 proposer 会话执行器")
    ap.add_argument("--round", required=True)
    ap.add_argument("--wall-s", type=int, default=S.BUDGET["wall_seconds_per_session"])
    args = ap.parse_args(argv)
    rd = rsi_s2d1_rounds_dir() / args.round / "proposer"
    work = rd / "work"
    if not work.is_dir():
        raise SystemExit(f"workspace missing: {work}")
    ledger = SessionLedger(Path(rsi_s2d1_sessions_dir()) / "sessions.jsonl",
                           hard_cap_sessions=int(S.BUDGET["actor_session_cap"]))
    runner = ProposerRunner(round_id=args.round, workroot=work,
                            round_dir=rd, ledger=ledger, wall_s=args.wall_s)
    res = runner.run()
    fsutil.atomic_write_text(
        Path(rsi_s2d1_rounds_dir()) / args.round / "proposer_run.json",
        json.dumps(res, ensure_ascii=False, indent=2) + "\n", mode=0o600)
    print(json.dumps({k: res[k] for k in (
        "round_id", "session_count", "elapsed_s", "complete")}, ensure_ascii=False,
        indent=2))
    print(json.dumps({"isolation": res["isolation"]["verdict"],
                      "validation_ok": (res.get("validation") or {}).get("ok"),
                      "problems": (res.get("validation") or {}).get("problems")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
