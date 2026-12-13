#!/usr/bin/env python3
"""S2-C 付费 actor 单元执行器（一个单元 = 全新 actor 单会话 pattern-1）。

复用 ``orchestrator.track.session_runner.TrackContainer``（长驻任务容器、GPU 透传、
宿主 venv/资产只读挂载）与 S2-B1 的宿主验证器（``scripts.track.s2b.run_closedloop``
的 ``verify_sel/verify_adapt/verify_run``）。与 S2-B1 的差别：

* 单会话走完 SEL→ADAPT→RUN（不再每触点一个 fresh 会话）；
* 带包臂（P）与负控臂（NC）把只读经验包挂到 ``/opt/experience/experience_pack.md``；
* E2 截点：host 侧 tail stream-json，机器累计到首次闭环标记所在行；
  遥测文件 ``telemetry/closedloop.jsonl`` 首次可见时间作旁证；
* 续跑（design 2026-12-13）：单会话墙 14400s，墙到仍无首次闭环标记时，
  同一工作区开全新续跑会话读 ``HANDOFF.md``，每单元最多 3 个会话。

所有会话耗时/费用为供应商面外耗（SessionLedger 会话面），网关账不重复计。
"""

from __future__ import annotations

import sys
import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in _sys.path:
    _sys.path.insert(0, str(_REPO))

import json
import os
import re
import shlex
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2c_accum_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger
from orchestrator.track.session_runner import TrackContainer, TrackSessionError

from scripts.track.s2b.acceptance_state import StateThresholds
from scripts.track.s2c import isolation_sentinel as IS
from scripts.track.s2b.run_closedloop import (
    verify_adapt, verify_run, verify_sel)
from scripts.track.s2c import briefs as B

SCHEMA = "simpraxis.rsi_s2c.unit_result.v1"
MAX_TURNS = B.MAX_TURNS_PER_SESSION
POLL_S = 5.0
QUOTA_PATTERNS = ("usage limit reached", "429", "rate limit")


def _is_quota(text: str) -> bool:
    low = (text or "").lower()
    return ("usage limit reached" in low
            or ("api error" in low and "429" in low))


def _usage_add(total: "dict[str, int]", usage: Mapping[str, Any]) -> None:
    for key in ("input_tokens", "output_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens"):
        try:
            total[key] += int(usage.get(key) or 0)
        except (TypeError, ValueError):
            continue


def _usage_total(usage: Mapping[str, Any]) -> int:
    return sum(int(usage.get(k) or 0) for k in
               ("input_tokens", "output_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens"))


class _TranscriptWatcher:
    """host 侧 tail stream-json：E2 截点 + 标记观察时刻。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.marker_seen = False
        self.marker_iso: "str | None" = None
        self.marker_tokens: "int | None" = None
        self.usage = {"input_tokens": 0, "output_tokens": 0,
                      "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0}
        self._offset = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "_TranscriptWatcher":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _consume(self) -> None:
        if not self.path.is_file():
            return
        with self.path.open("rb") as fh:
            fh.seek(self._offset)
            data = fh.read()
            self._offset = fh.tell()
        if not data:
            return
        for raw in data.decode("utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line.startswith("{"):
                if B.MARKER in line and not self.marker_seen:
                    self._mark()
                continue
            try:
                evt = json.loads(line)
            except ValueError:
                continue
            if not isinstance(evt, dict):
                continue
            if evt.get("type") == "assistant":
                msg = evt.get("message") or {}
                _usage_add(self.usage, msg.get("usage") or {})
                # 助手消息里的标记（例如计划/pré-print）不算：标记必须出现在
                # 工具结果（真实执行的 stdout）里。
                continue
            if B.MARKER in line and not self.marker_seen:
                self._mark()

    def _mark(self) -> None:
        self.marker_seen = True
        self.marker_iso = utc_now_iso_z()
        self.marker_tokens = _usage_total(self.usage)

    def _loop(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                self._consume()
            except OSError:
                continue
        try:
            self._consume()
        except OSError:
            pass


class _TelemetryWatcher:
    """遥测文件首次可见时刻（E2 旁证）。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.first_seen_iso: "str | None" = None
        self.first_mtime_ns: "int | None" = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "_TelemetryWatcher":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _loop(self) -> None:
        while not self._stop.wait(POLL_S):
            self._check()
        self._check()

    def _check(self) -> None:
        if self.first_seen_iso is not None or not self.path.is_file():
            return
        try:
            st = self.path.stat()
        except OSError:
            return
        self.first_seen_iso = utc_now_iso_z()
        self.first_mtime_ns = st.st_mtime_ns


_OOM_RE = re.compile(r"CUDA out of memory|OutOfMemoryError|OOM-kill", re.I)
_TOOLCHAIN_RE = re.compile(r"Segmentation fault|exit code 139|exit code 13[4-9]")
_ADAPT_RE = re.compile(r"ModuleNotFoundError|ImportError|OSError \[Errno 30\]|"
                       r"undefined symbol|flash[-_]attn.*(?:fail|error)", re.I)


def _candidate_signals(texts: "list[str]",
                       marker_session: "Mapping[str, Any] | None") -> "dict[str, int]":
    """规则候选（供盲评参考，不是 E1 最终归类）。只统计标记之前的文本。"""
    upto = texts if marker_session is None else texts[:int(marker_session["index"])]
    joined = "\n".join(upto)
    return {
        "VRAM_OOM": len(_OOM_RE.findall(joined)),
        "TOOLCHAIN_BUG": len(_TOOLCHAIN_RE.findall(joined)),
        "ADAPT_CRASH": len(_ADAPT_RE.findall(joined)),
        # 选型错误无法规则化：留 0 由盲评填（selection 改选/证据不可循）。
        "SEL_WRONG_MODEL": 0,
    }


def _sub(resp: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    """优先取嵌套子对象；兼容 actor 把阶段字段平铺在顶层。"""
    value = resp.get(key)
    return value if isinstance(value, Mapping) else resp


def _extract_backend(*texts: str) -> str:
    joined = "\n".join(t or "" for t in texts)
    if "NEWTON_WARP" in joined:
        return "NEWTON_WARP"
    if "isaac_rtx" in joined:
        return "isaac_rtx"
    if re.search(r"renderer\s*[:=]\s*([A-Za-z0-9_]+)", joined):
        return re.search(r"renderer\s*[:=]\s*([A-Za-z0-9_]+)", joined).group(1)
    return "UNKNOWN"


class UnitRunner:
    def __init__(self, *, chain: str, chain_spec: Mapping[str, Any],
                 task: Mapping[str, Any], workroot: Path,
                 ledger: SessionLedger, arm_file: "Path | None",
                 wall_s: int = B.SESSION_WALL_S,
                 max_sessions: int = B.MAX_SESSIONS_PER_UNIT) -> None:
        self.chain = chain
        self.spec = dict(chain_spec)
        self.task = dict(task)
        self.workroot = fsutil.ensure_private_dir(Path(workroot), mode=0o700)
        os.chmod(self.workroot, 0o777)
        self.ledger = ledger
        self.arm_file = Path(arm_file) if arm_file else None
        self.wall_s = int(wall_s)
        self.max_sessions = int(max_sessions)

    def _container(self, unit_id: str, idx: int) -> TrackContainer:
        volumes = list(self.spec["volumes"])
        if self.arm_file is not None:
            volumes.append(f"{self.arm_file}:/opt/experience/experience_pack.md:ro")
        return TrackContainer(
            name=f"s2c-{unit_id.lower()}-{idx}-{uuid.uuid4().hex[:6]}",
            project_root=self.workroot,
            image=self.spec["container_image"],
            network=self.spec.get("network", "host"),
            gpus=bool(self.spec.get("gpus")),
            volumes=volumes,
            extra_env=dict(self.spec.get("extra_env") or {}))

    def _run_one(self, *, unit_id: str, idx: int,
                 continuation: bool) -> "dict[str, Any]":
        container = self._container(unit_id, idx)
        # design 2026-12-13：同一单元的全部会话共用**同一工作区**（/work），
        # 续跑会话才能读到上一会话的 HANDOFF.md/产物。会话间靠 unique 的
        # request/INSTRUCTIONS/transcript 文件名区分，response.json 由最后
        # 一个会话覆盖。
        session_dir = self.workroot
        session_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(session_dir, 0o777)
        if idx > 1:
            # 续跑：上一会话的 response.json 只作历史，不能当成最终交付。
            prev = session_dir / "response.json"
            if prev.is_file():
                prev.rename(session_dir / f"response.prev_session{idx - 1}.json")
        deadline = (datetime.now(timezone.utc)
                    + timedelta(seconds=self.wall_s)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ")
        request = B.build_request(
            chain=self.chain, chain_spec=self.spec, task=self.task,
            experience_mount=self.arm_file is not None,
            thresholds=StateThresholds(
                **dict(self.task.get("state_thresholds") or {})),
            deadline_iso=deadline)
        fsutil.atomic_write_text(
            session_dir / "request.json",
            json.dumps(request, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n", mode=0o644)
        instruction = B.instruction_for(self.chain)
        fsutil.atomic_write_text(session_dir / "INSTRUCTIONS.txt",
                                 instruction + "\n", mode=0o644)
        container_ws = "/work"
        brief = B.render_brief(chain=self.chain, workspace=container_ws)
        if continuation:
            brief += (
                "\n\n这是续跑会话：同一工作区上已有未完成的工作。"
                "先读工作区根下的 HANDOFF.md，按其中的「未完成/下一步」继续；"
                "已完成且可验证的阶段不要推倒重做。")
        out_name = f".s2c_stream_{uuid.uuid4().hex[:10]}.jsonl"
        out_in = f"{container_ws}/{out_name}"
        out_path = session_dir / out_name
        model = os.environ.get("ANTHROPIC_MODEL", "UNKNOWN")
        inner = (
            f"/opt/claude -p {shlex.quote(brief)} --model {shlex.quote(model)} "
            "--output-format stream-json --verbose "
            f"--max-turns {MAX_TURNS} --allowedTools Bash,Read,Write,Edit "
            "--permission-mode acceptEdits "
            f"> {shlex.quote(out_in)} 2>&1")
        session_id = f"s2c-{unit_id}-{idx}-{uuid.uuid4().hex[:8]}"
        self.ledger.start(session_id=session_id, model=model, task=unit_id,
                          touchpoint=f"S2C-{self.chain}")
        watcher = _TranscriptWatcher(out_path).start()
        tele = _TelemetryWatcher(session_dir / B.TELEMETRY_RELPATH).start()
        started = time.monotonic()
        rc = None
        try:
            try:
                container.up()
                proc = container.exec(["bash", "-lc", inner],
                                      workdir=container_ws, timeout=self.wall_s)
                rc = proc.returncode
            except subprocess.TimeoutExpired:
                rc = 124
            except TrackSessionError as exc:
                rc = -1
                fsutil.atomic_write_text(
                    session_dir / "launcher_error.txt", f"{exc}\n", mode=0o600)
            except Exception as exc:  # noqa: BLE001 - 启动失败也要闭合会话账
                rc = -2
                fsutil.atomic_write_text(
                    session_dir / "launcher_error.txt",
                    f"{type(exc).__name__}: {exc}\n", mode=0o600)
        finally:
            watcher.stop()
            tele.stop()
            try:
                container.down()
            except Exception:  # noqa: BLE001 - 收尾失败不掩盖主结果
                pass
        text = out_path.read_text(encoding="utf-8", errors="replace") \
            if out_path.is_file() else ""
        response: "dict[str, Any]" = {}
        rp = session_dir / "response.json"
        if rp.is_file():
            try:
                response = json.loads(rp.read_text(encoding="utf-8"))
            except ValueError:
                response = {}
        self.ledger.finish(
            session_id=session_id,
            usage=(watcher.usage if watcher.usage.get("output_tokens") else None),
            exit_status=f"RC={rc}")
        return {
            "index": idx,
            "session_id": session_id,
            "container_ws": container_ws,
            "rc": rc,
            "wall_s": self.wall_s,
            "elapsed_s": round(time.monotonic() - started, 2),
            "model": model,
            "response": response,
            "transcript": str(out_path),
            "usage": dict(watcher.usage),
            "marker_seen": watcher.marker_seen,
            "marker_iso": watcher.marker_iso,
            "marker_tokens": watcher.marker_tokens,
            "telemetry_first_seen_iso": tele.first_seen_iso,
            "telemetry_first_mtime_ns": tele.first_mtime_ns,
            "supplier_quota": _is_quota(text),
            "closedloop_file": str(session_dir / B.TELEMETRY_RELPATH),
        }

    def run(self, *, unit_id: str, blind_id: str, arm: str) -> "dict[str, Any]":
        sessions: "list[dict[str, Any]]" = []
        idx = 1
        while True:
            rec = self._run_one(unit_id=unit_id, idx=idx,
                                 continuation=idx > 1)
            sessions.append(rec)
            if rec["rc"] in (-1, -2):
                # 容器/启动失败属仪器类：不自欺记成「难度失败」，停下修。
                raise TrackSessionError("LAUNCH_FAILED",
                                        f"rc={rec['rc']} unit={unit_id}")
            if rec["supplier_quota"]:
                break
            if rec["marker_seen"] or idx >= self.max_sessions:
                break
            if rec["rc"] != 124:
                # actor 自己结束但未达闭环：难度本体，不续跑（不救）。
                break
            idx += 1
        return self._finalize(unit_id=unit_id, blind_id=blind_id, arm=arm,
                              sessions=sessions)

    def _finalize(self, *, unit_id: str, blind_id: str, arm: str,
                  sessions: "list[dict[str, Any]]") -> "dict[str, Any]":
        last = sessions[-1]
        response = last.get("response") or {}
        workspace = Path(last["transcript"]).parent
        thresholds = StateThresholds(
            **dict(self.task.get("state_thresholds") or {}))
        try:
            sel = verify_sel(_sub(response, "selection"), workspace,
                             container_root=self.workroot)
            adapt = verify_adapt(_sub(response, "adaptation"), workspace,
                                 container_root=self.workroot, task=self.task)
            run = verify_run(_sub(response, "run"), workspace, thresholds,
                             container_root=self.workroot, task=self.task)
        except Exception as exc:  # noqa: BLE001 - 验证器缺陷=仪器类
            sel = adapt = run = {"ok": False, "reasons": ["HARNESS_BUG"],
                                 "failure_class": "HARNESS_BUG",
                                 "detail": f"{type(exc).__name__}: {exc}"}
        delivered = bool(sel["ok"] and adapt["ok"] and run["ok"])
        # 首次闭环标记与旁证（跨会话：取第一个出现标记的会话）。
        marker_session = next((s for s in sessions if s["marker_seen"]), None)
        telemetry_seen = next((s["telemetry_first_seen_iso"] for s in sessions
                               if s.get("telemetry_first_seen_iso")), None)
        if marker_session is None:
            e2_status = "censored"
            e2_tokens = sum(_usage_total(s["usage"]) for s in sessions)
            e2_reason = "CLOSEDLOOP_NOT_REACHED"
        else:
            marker_iso = marker_session.get("marker_iso")
            if telemetry_seen is None:
                e2_status = "unmarked"
                e2_reason = "TELEMETRY_MISSING"
            elif marker_iso and telemetry_seen < marker_iso:
                e2_status = "unmarked"
                e2_reason = "MARKER_FALSE"
            else:
                e2_status = "observed"
                e2_reason = "OK"
            e2_tokens = (sum(_usage_total(s["usage"]) for s in sessions
                             if s["index"] < marker_session["index"])
                         + int(marker_session.get("marker_tokens") or 0))
        usage_total = sum(_usage_total(s["usage"]) for s in sessions)
        selection = _sub(response, "selection")
        adaptation = _sub(response, "adaptation")
        model = str(selection.get("selected_model") or "UNKNOWN")
        backend = _extract_backend(json.dumps(response, ensure_ascii=False),
                                   *(Path(s["transcript"]).read_text(
                                       encoding="utf-8", errors="replace")[:200000]
                                     if Path(s["transcript"]).is_file() else ""
                                     for s in sessions))
        signals = _candidate_signals(
            [Path(s["transcript"]).read_text(encoding="utf-8", errors="replace")
             if Path(s["transcript"]).is_file() else ""
             for s in sessions], marker_session)
        result = {
            "schema": SCHEMA,
            "e1_candidates": signals,
            "unit_id": unit_id,
            "blind_id": blind_id,
            "arm": arm,
            "chain": self.chain,
            "finished_iso": utc_now_iso_z(),
            "sessions": [{k: v for k, v in s.items() if k != "response"}
                         for s in sessions],
            "session_count": len(sessions),
            "response_path": str(workspace / "response.json"),
            "transcripts": [s["transcript"] for s in sessions],
            "usage_total": usage_total,
            "model": model,
            "backend": backend,
            "verify": {"selection": sel, "adaptation": adapt, "run": run},
            "delivered": delivered,
            "e3_first_pass": bool(delivered and len(sessions) == 1),
            "e4_success": bool((run.get("evaluation") or {}).get("success")),
            "e2": {"status": e2_status, "tokens": e2_tokens,
                   "reason": e2_reason,
                   "marker_session": (marker_session or {}).get("index"),
                   "telemetry_first_seen_iso": telemetry_seen},
            "isolation": IS.scan_files_streaming(
                [Path(s["transcript"]) for s in sessions], arm=arm),
            "supplier_quota": any(s["supplier_quota"] for s in sessions),
            # design 2026-12-13：墙到时 HANDOFF.md 是否存在，逐单元披露；
            # 只作披露项，不进检验。
            "handoff_present": (workspace / "HANDOFF.md").is_file(),
            "handoff_disclosure": {
                "at_finalize": (workspace / "HANDOFF.md").is_file(),
                "session_count": len(sessions),
            },
        }
        fsutil.atomic_write_text(
            Path(self.workroot).parent / f"{unit_id}_result.json",
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            mode=0o600)
        return result
