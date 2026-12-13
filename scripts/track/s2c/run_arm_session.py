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
from scripts.track.s2c import marker_scan as MS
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


def _terminal_usage(text: str) -> "dict[str, Any]":
    """终局 result 事件的 usage/modelUsage（本供应商唯一非零用量来源，I-09）。"""
    last = None
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            evt = json.loads(line)
        except ValueError:
            continue
        if isinstance(evt, dict) and evt.get("type") == "result":
            last = evt
    if not last:
        return {}
    model_usage = last.get("modelUsage") or {}
    out = {"input_tokens": 0, "output_tokens": 0,
           "cache_read_input_tokens": 0,
           "cache_creation_input_tokens": 0, "total_cost_usd": 0.0}
    if isinstance(model_usage, dict) and model_usage:
        for _model, u in model_usage.items():
            if not isinstance(u, Mapping):
                continue
            out["input_tokens"] += int(u.get("inputTokens") or 0)
            out["output_tokens"] += int(u.get("outputTokens") or 0)
            out["cache_read_input_tokens"] += int(
                u.get("cacheReadInputTokens") or 0)
            out["cache_creation_input_tokens"] += int(
                u.get("cacheCreationInputTokens") or 0)
            out["total_cost_usd"] += float(u.get("costUSD") or 0.0)
        return out
    usage = last.get("usage") or {}
    for key in ("input_tokens", "output_tokens",
                "cache_read_input_tokens", "cache_creation_input_tokens"):
        out[key] = int(usage.get(key) or 0)
    if last.get("total_cost_usd") is not None:
        out["total_cost_usd"] = float(last["total_cost_usd"])
    return out


def _e2_from_sessions(sessions: "list[dict[str, Any]]",
                      max_sessions: int) -> "dict[str, Any]":
    """E2（rev5）：标记前工具调用数；墙钟披露；EARLY_GIVEUP 右删失。"""
    last = sessions[-1]
    marker_session = next((s for s in sessions if s.get("marker_seen")), None)
    tokens_cost = sum(_usage_total(s.get("usage") or {}) for s in sessions)
    wall_total = sum(float(s.get("elapsed_s") or 0.0) for s in sessions)
    if marker_session is None:
        telemetry_any = any(s.get("telemetry_first_seen_iso") for s in sessions)
        last_rc = int(last.get("rc") if last.get("rc") is not None else -99)
        if telemetry_any:
            status, reason = "unmarked", "TELEMETRY_WITHOUT_MARKER"
        elif last_rc == 124 or len(sessions) >= max_sessions:
            status, reason = "censored_wall", "CLOSEDLOOP_NOT_REACHED"
        else:
            status, reason = "censored_early", "EARLY_GIVEUP"
        return {"status": status, "reason": reason,
                "tool_calls": sum(int(s.get("tool_calls") or 0) for s in sessions),
                "wallclock_s": round(wall_total, 2),
                "tokens_cost": tokens_cost, "marker_session": None}
    m_idx = int(marker_session["index"])
    value = (sum(int(s.get("tool_calls") or 0) for s in sessions
                 if s["index"] < m_idx)
             + int(marker_session.get("marker_tool_calls") or 0))
    wall = (sum(float(s.get("elapsed_s") or 0.0) for s in sessions
                if s["index"] < m_idx)
            + float(marker_session.get("marker_wallclock_s") or 0.0))
    tele_seen_iso = marker_session.get("telemetry_first_seen_iso")
    tele_mtime = marker_session.get("telemetry_first_mtime_ns")
    tool_start = marker_session.get("marker_tool_start_epoch")
    marker_epoch = marker_session.get("marker_epoch")
    session_start = marker_session.get("session_start_epoch")
    tele_entry = _telemetry_first_entry(
        str(marker_session.get("closedloop_file") or ""))
    if tele_seen_iso is None or tele_entry is None:
        status, reason = "unmarked", "TELEMETRY_MISSING"
    elif (tele_entry.get("step") != 1
          or not isinstance(tele_entry.get("iso"), str)):
        status, reason = "unmarked", "TELEMETRY_INVALID"
    else:
        # 窗口判据：遥测写入必须落在「标记命令开始（host 轮询观察，含 POLL_S
        # 抖动）之前 10s」到「标记结果被观察到之后 10s」之间。下界防预打印，
        # 上界防「先打印标记、真闭环后补写遥测」。iso 首条也须落在窗口内。
        tol = 10.0
        lower = (float(tool_start) - tol) if tool_start else None
        upper = (float(marker_epoch) + tol) if marker_epoch else None
        m_s = (float(tele_mtime) / 1e9) if tele_mtime is not None else None
        iso_epoch = _parse_iso_epoch(tele_entry.get("iso"))
        if iso_epoch is None:
            return {"status": "unmarked", "reason": "TELEMETRY_INVALID",
                    "tool_calls": value, "wallclock_s": round(wall, 2),
                    "tokens_cost": tokens_cost, "marker_session": m_idx}
        bad_window = False
        if m_s is not None:
            if lower is not None and m_s < lower:
                bad_window = True
            if upper is not None and m_s > upper:
                bad_window = True
        if iso_epoch is not None:
            if session_start and iso_epoch < float(session_start) - tol:
                bad_window = True
            if upper is not None and iso_epoch > upper:
                bad_window = True
        status, reason = (("unmarked", "MARKER_FALSE") if bad_window
                          else ("observed", "OK"))
    return {"status": status, "reason": reason, "tool_calls": value,
            "wallclock_s": round(wall, 2), "tokens_cost": tokens_cost,
            "marker_session": m_idx}


class _TranscriptWatcher:
    """host 侧 tail stream-json：E2 工具调用截点 + 标记观察时刻 + 费用用量。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.marker_seen = False
        self.marker_iso: "str | None" = None
        self.marker_epoch: "float | None" = None
        self.marker_tool_calls: "int | None" = None
        self.marker_tool_start_epoch: "float | None" = None
        self.marker_wallclock_s: "float | None" = None
        self.session_start_epoch = time.time()
        self.tool_calls = 0
        self.usage = {"input_tokens": 0, "output_tokens": 0,
                      "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0}
        self._tools: "dict[str, str]" = {}
        self._bash_start: "dict[str, float]" = {}
        self._offset = 0
        self._carry = b""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "_TranscriptWatcher":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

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
            line = raw.strip()
            if not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except ValueError:
                continue
            if not isinstance(evt, dict):
                continue
            uses = MS.tool_uses(evt)
            if uses:
                self.tool_calls += len(uses)
                now = time.time()
                for tid, name in uses.items():
                    if name == "Bash":
                        self._bash_start[tid] = now
                self._tools.update(uses)
            if evt.get("type") == "assistant":
                msg = evt.get("message") or {}
                _usage_add(self.usage, msg.get("usage") or {})
                continue
            # 事件感知：只有 Bash 工具结果里的标记才算（Read INSTRUCTIONS.txt
            # 或助手预打印都不算）。
            if not self.marker_seen:
                tid = MS.bash_marker_tool_id(evt, self._tools)
                if tid is not None:
                    self._mark(tid)

    def _mark(self, tool_id: str) -> None:
        self.marker_seen = True
        self.marker_iso = utc_now_iso_z()
        self.marker_epoch = time.time()
        self.marker_tool_calls = self.tool_calls
        self.marker_tool_start_epoch = self._bash_start.get(tool_id)
        self.marker_wallclock_s = self.marker_epoch - self.session_start_epoch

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


class _TelemetryWatcher:
    """遥测文件首次可见时刻（E2 旁证）。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.first_seen_iso: "str | None" = None
        self.first_seen_epoch: "float | None" = None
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
        self.first_seen_epoch = time.time()
        self.first_mtime_ns = st.st_mtime_ns


_TEXT_EXTS = {".md", ".txt", ".json", ".jsonl", ".py", ".log", ".yaml",
              ".yml", ".sh", ".csv", ".cfg", ".ini", ".toml"}


def _workspace_text_files(root: Path, limit: int = 3000) -> "list[Path]":
    out: "list[Path]" = []
    for p in Path(root).rglob("*"):
        if len(out) >= limit:
            break
        if not p.is_file() or p.suffix.lower() not in _TEXT_EXTS:
            continue
        try:
            if p.stat().st_size > 64 * 1024 * 1024:
                continue
        except OSError:
            continue
        out.append(p)
    return out


def _parse_iso_epoch(value: Any) -> "float | None":
    if not isinstance(value, str):
        return None
    try:
        from datetime import datetime as _dt, timezone as _tz
        dt = _dt.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_tz.utc)  # 无时区按 UTC，不按宿主本地时区
        return dt.timestamp()
    except ValueError:
        return None


def _telemetry_first_entry(path: str) -> "dict[str, Any] | None":
    p = Path(path)
    if not p.is_file():
        return None
    try:
        line = p.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        entry = json.loads(line)
    except (OSError, IndexError, ValueError):
        return None
    return entry if isinstance(entry, dict) else None


_OOM_RE = re.compile(r"CUDA out of memory|OutOfMemoryError|OOM-kill", re.I)
_TOOLCHAIN_RE = re.compile(r"Segmentation fault|exit code 139|exit code 13[4-9]")
_ADAPT_RE = re.compile(r"ModuleNotFoundError|ImportError|OSError \[Errno 30\]|"
                       r"undefined symbol|flash[-_]attn.*(?:fail|error)", re.I)


def _candidate_signals(paths: "list[Path]",
                       marker_index: "int | None") -> "dict[str, int]":
    """规则候选（供盲评参考，不是 E1 最终归类）。只统计标记之前的文本。"""
    chunks: "list[str]" = []
    for i, path in enumerate(paths, start=1):
        if not Path(path).is_file():
            continue
        if marker_index is not None and i > marker_index:
            continue
        if marker_index is not None and i == marker_index:
            chunks.extend(MS.pre_marker_lines(Path(path)))
        else:
            chunks.append(Path(path).read_text(encoding="utf-8",
                                               errors="replace"))
    joined = "\n".join(chunks)
    return {
        "VRAM_OOM": len(_OOM_RE.findall(joined)),
        "TOOLCHAIN_BUG": len(_TOOLCHAIN_RE.findall(joined)),
        "ADAPT_CRASH": len(_ADAPT_RE.findall(joined)),
        # 选型错误无法规则化：留 0 由盲评填（selection 改选/证据不可循）。
        "SEL_WRONG_MODEL": 0,
    }


def _backend_from_files(paths: "list[Path]") -> str:
    """流式扫描 transcript，找 backend 线索（不截断；命中即停）。"""
    for path in paths:
        if not Path(path).is_file():
            continue
        tail = ""
        with Path(path).open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                text = tail + line
                found = _extract_backend(text)
                if found != "UNKNOWN":
                    return found
                tail = text[-256:]
    return "UNKNOWN"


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
            # 续跑：上一会话的 response.json 只作历史，不能当成最终交付；
            # 旧遥测同样改名，避免污染后一会话的 E2 旁证。
            prev = session_dir / "response.json"
            if prev.is_file():
                prev.rename(session_dir / f"response.prev_session{idx - 1}.json")
            tele = session_dir / B.TELEMETRY_RELPATH
            if tele.is_file():
                tele.rename(tele.with_name(
                    f"closedloop.prev_session{idx - 1}.jsonl"))
        instruction = B.instruction_for(self.chain)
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
                # deadline 在容器就绪后计算，actor 看到的截止时刻与 exec 墙帽一致。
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
                    json.dumps(request, ensure_ascii=False, indent=2,
                               sort_keys=True) + "\n", mode=0o644)
                fsutil.atomic_write_text(
                    session_dir / "INSTRUCTIONS.txt",
                    instruction + "\n", mode=0o644)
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
        terminal = _terminal_usage(text)
        record_usage = terminal if _usage_total(terminal) else dict(watcher.usage)
        self.ledger.finish(
            session_id=session_id,
            usage=(record_usage if _usage_total(record_usage) else None),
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
            "usage": record_usage,
            "terminal_usage": terminal,
            "tool_calls": watcher.tool_calls,
            "marker_seen": watcher.marker_seen,
            "marker_iso": watcher.marker_iso,
            "marker_tool_calls": watcher.marker_tool_calls,
            "marker_tool_start_epoch": watcher.marker_tool_start_epoch,
            "marker_wallclock_s": watcher.marker_wallclock_s,
            "marker_epoch": watcher.marker_epoch,
            "session_start_epoch": watcher.session_start_epoch,
            "telemetry_first_seen_iso": tele.first_seen_iso,
            "telemetry_first_seen_epoch": tele.first_seen_epoch,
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
            if (rec["rc"] not in (0, 124) and not rec["marker_seen"]
                    and int(rec.get("tool_calls") or 0) == 0):
                # 0 工具调用且非墙退出：CLI/凭据/启动类系统故障，不是难度本体。
                raise TrackSessionError("SESSION_START_FAILED",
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
        e2 = _e2_from_sessions(sessions, self.max_sessions)
        usage_total = e2["tokens_cost"]
        selection = _sub(response, "selection")
        adaptation = _sub(response, "adaptation")
        model = str(selection.get("selected_model") or "UNKNOWN")
        backend = _backend_from_files([Path(s["transcript"]) for s in sessions])
        marker_session = next((s for s in sessions if s.get("marker_seen")),
                              None)
        signals = _candidate_signals(
            [Path(s["transcript"]) for s in sessions],
            int(marker_session["index"]) if marker_session else None)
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
            "e2": e2,
            "isolation": IS.scan_files_streaming(
                [Path(s["transcript"]) for s in sessions]
                + _workspace_text_files(self.workroot), arm=arm),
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
