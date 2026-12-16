#!/usr/bin/env python3
"""RSI-S2-E1 单个校准单元执行器（一个单元 = 一道题的全新 actor 会话全流程）。

复用 ``orchestrator.track.session_runner.TrackContainer``（一次性任务容器，
``simpraxis/track-base:t12-mujoco315``）与 S2-C runner 骨架：

* 内核级网络隔离：Docker --internal 网络 + 白名单侧车代理（只放行模型供应商），
  允许/拒绝日志落宿主侧，证据进单元结果；
* 单会话墙 14400s；全程维护 HANDOFF.md；墙到未完（response/report/solution
  不齐）→ 同一工作区全新续跑会话读 HANDOFF.md，每单元最多 3 会话（12h）；
* 续跑不是修复：不计失败类、不影响首过判定；工具调用/墙钟跨会话累计；
* 隐藏验证集判分在单元结束后由宿主 ``hidden_runner`` 执行；actor 只见 dev。

所有会话耗时/费用为供应商面外耗（SessionLedger 会话面），网关账不重复计。
"""

from __future__ import annotations

import sys
from pathlib import Path as _Path

_REPO = _Path(__file__).resolve().parents[3]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from orchestrator.common import fsutil
from orchestrator.common.clock import utc_now_iso_z
from orchestrator.common.runtime_paths import (
    rsi_s2e1_instruments_dir, rsi_s2e1_root, rsi_s2e1_units_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger
from orchestrator.track.session_runner import TrackContainer, TrackSessionError

from scripts.track.s2e1 import briefs as B
from scripts.track.s2e1 import hidden_runner as HR
from scripts.track.s2e1 import isolation_sentinel as IS
from scripts.track.s2e1 import net_isolation as NI
from scripts.track.s2e1 import spec as S

SCHEMA = S.SCHEMA_UNIT_RESULT
POLL_S = 2.0
MAX_TURNS = B.MAX_TURNS_PER_SESSION

_TRANSIENT_ERRORS = frozenset({
    "connection_failed", "server_error", "overloaded_error", "timeout",
})

_TEXT_EXTS = {".md", ".txt", ".json", ".jsonl", ".py", ".log", ".yaml",
              ".yml", ".sh", ".csv", ".cfg", ".ini", ".toml", ".xml",
              ".urdf", ".npz"}


def _terminal_error(text: str) -> "tuple[str | None, int | None]":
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
        if not isinstance(evt, dict):
            continue
        if evt.get("api_error_status") == 429 or evt.get("error") == "rate_limit":
            return True
    return False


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


class _TranscriptWatcher:
    """host 侧 tail stream-json：工具调用计数（机器计数，E3）。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.tool_calls = 0
        self.session_start_epoch = time.time()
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


def _sha_file(path: Path) -> "str | None":
    import hashlib
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def _workspace_text_files(root: Path, limit: int = 10000) -> "list[Path]":
    """工作区全部常规文件（无后缀过滤、无小文件帽；跳过符号链接/超大件）。"""
    out: "list[Path]" = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            if len(out) >= limit:
                return out
            p = Path(dirpath) / name
            if p.is_symlink():
                continue
            try:
                st = p.stat()
                if st.st_size > 64 * 1024 * 1024:
                    continue
            except OSError:
                continue
            out.append(p)
    return out


def _workspace_complete(workroot: Path, question: str) -> bool:
    rp = workroot / "response.json"
    if not rp.is_file():
        return False
    try:
        doc = json.loads(rp.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False
    if not isinstance(doc, dict):
        return False
    tool = S.QUESTIONS[question]["tool"]
    if not (workroot / "solution" / tool).is_file():
        return False
    if not (workroot / "report.md").is_file():
        return False
    return True


def _prepare_workroot(workroot: Path, question: str) -> None:
    workroot = Path(workroot)
    fsutil.ensure_private_dir(workroot, mode=0o700)
    os.chmod(workroot, 0o777)
    dev_src = rsi_s2e1_instruments_dir() / question / "dev"
    dev_dst = workroot / "dev"
    if not dev_dst.exists() and dev_src.is_dir():
        shutil.copytree(dev_src, dev_dst)
    if dev_dst.exists():
        for dirpath, dirnames, filenames in os.walk(dev_dst):
            try:
                os.chmod(dirpath, 0o755)
            except OSError:
                pass
            for fn in filenames:
                try:
                    os.chmod(Path(dirpath) / fn, 0o644)
                except OSError:
                    pass


class UnitRunner:
    def __init__(self, *, question: str, blind_id: str, workroot: Path,
                 ledger: SessionLedger, wall_s: int = B.SESSION_WALL_S,
                 max_sessions: int = B.MAX_SESSIONS_PER_UNIT,
                 allow_continuation: bool = True,
                 exec_mode: str = "docker") -> None:
        self.question = question
        self.blind_id = blind_id
        self.workroot = Path(workroot)
        self.ledger = ledger
        self.wall_s = int(wall_s)
        self.max_sessions = int(max_sessions)
        self.allow_continuation = bool(allow_continuation)
        # 评审 MEDIUM：actor 判分永远只能在 docker 沙箱（local 仅供控件自检）
        if exec_mode != "docker":
            raise TrackSessionError("BAD_EXEC_MODE",
                                    "actor 单元判分仅允许 docker")
        self.exec_mode = "docker"
        self.proxy_host = (urlparse(os.environ.get("ANTHROPIC_BASE_URL", ""))
                           .hostname or "api.anthropic.com")
        self.model = os.environ.get("ANTHROPIC_MODEL", "UNKNOWN")

    def _run_one(self, *, idx: int, continuation: bool,
                 network: str, proxy_ip: str, proxy_port: int
                 ) -> "dict[str, Any]":
        workroot = self.workroot
        _prepare_workroot(workroot, self.question)
        if idx > 1:
            for name in ("response.json", "report.md"):
                p = workroot / name
                if p.is_file():
                    p.rename(workroot / f"{name}.prev_session{idx - 1}")
        instruction = B.instruction_for(self.question)
        brief = B.render_brief(question=self.question, workspace="/work")
        if continuation:
            brief += (
                "\n\n这是续跑会话：同一工作区上已有未完成的工作。"
                "先读工作区根下的 HANDOFF.md，按其中的「未完成/下一步」继续；"
                "已完成且可验证的阶段不要推倒重做。")
        stream_name = f".s2e1_stream_{uuid.uuid4().hex[:10]}.jsonl"
        out_in = f"/work/{stream_name}"
        out_path = workroot / stream_name
        inner = (
            f"/opt/claude -p {shlex.quote(brief)} "
            f"--model {shlex.quote(self.model)} "
            "--output-format stream-json --verbose "
            f"--max-turns {MAX_TURNS} --allowedTools Bash,Read,Write,Edit "
            "--permission-mode acceptEdits "
            f"> {shlex.quote(out_in)} 2>&1")
        session_id = f"s2e1-{self.blind_id.lower()}-{idx}-{uuid.uuid4().hex[:8]}"
        self.ledger.start(session_id=session_id, model=self.model,
                          task=self.blind_id,
                          touchpoint=f"S2E1-{self.question}")
        container = TrackContainer(
            name=f"s2e1-{self.blind_id.lower()}-{idx}-{uuid.uuid4().hex[:6]}",
            project_root=workroot, image=S.IMAGE, network=network,
            gpus=False, volumes=[],
            extra_env=NI.proxy_env(proxy_ip, proxy_port),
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
                request = B.build_request(question=self.question,
                                          deadline_iso=deadline)
                fsutil.atomic_write_text(
                    workroot / "request.json",
                    json.dumps(request, ensure_ascii=False, indent=2,
                               sort_keys=True) + "\n", mode=0o644)
                fsutil.atomic_write_text(
                    workroot / "INSTRUCTIONS.txt", instruction + "\n",
                    mode=0o644)
                proc = container.exec(["bash", "-lc", inner],
                                      workdir="/work", timeout=self.wall_s)
                rc = proc.returncode
            except subprocess.TimeoutExpired:
                rc = 124
            except TrackSessionError as exc:
                rc = -1
                launch_error = str(exc)
                fsutil.atomic_write_text(
                    workroot / "launcher_error.txt", f"{exc}\n", mode=0o600)
            except Exception as exc:  # noqa: BLE001
                rc = -2
                launch_error = f"{type(exc).__name__}: {exc}"
                fsutil.atomic_write_text(
                    workroot / "launcher_error.txt", f"{launch_error}\n",
                    mode=0o600)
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
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0, "total_cost_usd": 0.0,
            "cost_reported": False}
        try:
            self.ledger.finish(session_id=session_id,
                               usage=(usage if _usage_total(usage) else None),
                               exit_status=f"RC={rc}")
        except Exception:  # noqa: BLE001 - 账闭合失败不掩盖主记录
            pass
        return {
            "index": idx,
            "session_id": session_id,
            "continuation": bool(continuation),
            "rc": rc,
            "wall_s": self.wall_s,
            "elapsed_s": round(time.monotonic() - started, 2),
            "model": self.model,
            "transcript": str(out_path),
            "usage": usage,
            "terminal_usage": terminal,
            "tool_calls": watcher.tool_calls,
            "supplier_quota": _is_quota(text),
            "supplier_error": _terminal_error(text)[0],
            "launch_error": launch_error,
        }

    def run(self) -> "dict[str, Any]":
        _prepare_workroot(self.workroot, self.question)
        net = NI.ensure_internal_network()
        proxy_log = (rsi_s2e1_units_dir() / "net_logs" /
                     f"{self.blind_id}_{utc_now_iso_z().replace(':', '')}.jsonl")
        sessions: "list[dict[str, Any]]" = []
        proxy_ip = proxy_port = None
        net_error = None
        try:
            proxy_ip, proxy_port = NI.start_sidecar_proxy(
                network=net, log_path=proxy_log, allow=[self.proxy_host],
                chain_host_proxy=True)
            idx = 1
            while True:
                rec = self._run_one(idx=idx, continuation=idx > 1,
                                    network=net, proxy_ip=proxy_ip,
                                    proxy_port=proxy_port)
                sessions.append(rec)
                if rec["rc"] in (-1, -2):
                    raise TrackSessionError(
                        "LAUNCH_FAILED",
                        f"rc={rec['rc']} {rec.get('launch_error')}")
                if (rec["rc"] not in (0, 124)
                        and int(rec.get("tool_calls") or 0) == 0
                        and rec.get("supplier_error") not in _TRANSIENT_ERRORS):
                    raise TrackSessionError("SESSION_START_FAILED",
                                            f"rc={rec['rc']}")
                if rec["supplier_quota"]:
                    break
                if rec.get("supplier_error") in _TRANSIENT_ERRORS:
                    break
                complete = _workspace_complete(self.workroot, self.question)
                if rec["rc"] != 124 or complete:
                    break
                if not self.allow_continuation or idx >= self.max_sessions:
                    break
                idx += 1
        finally:
            NI.stop_sidecar()
            self._proxy_log_summary = NI.read_proxy_log(proxy_log)
            self._proxy_log_path = str(proxy_log)
        return self._finalize(sessions)

    def _finalize(self, sessions: "list[dict[str, Any]]"
                  ) -> "dict[str, Any]":
        workroot = self.workroot
        last = sessions[-1]
        complete = _workspace_complete(workroot, self.question)
        transcript_paths = [Path(s["transcript"]) for s in sessions]
        text_srcs = transcript_paths + _workspace_text_files(workroot)
        extra_markers = HR.hidden_markers(self.question)
        iso = IS.scan_files_streaming(text_srcs, extra_markers=extra_markers)
        symlink_scan = IS.scan_tree_symlinks(workroot)
        if symlink_scan["verdict"] == IS.INVALID:
            iso["verdict"] = IS.INVALID
            iso["hits"] = list(iso.get("hits") or []) + \
                list(symlink_scan.get("hits") or [])
        # hidden 判分（单元结束后宿主侧；不回流 actor）；受污染/符号链接不判分
        grade = None
        grade_error = None
        if iso["verdict"] == IS.INVALID:
            grade_error = None
        else:
            try:
                grade = HR.grade_question(
                    self.question, workroot / "solution",
                    workroot / "response.json", workroot / "report.md",
                    exec_mode="docker", with_disclosure=True)
            except Exception as exc:  # noqa: BLE001
                grade_error = f"{type(exc).__name__}: {exc}"
        grades_dir = fsutil.ensure_private_dir(
            rsi_s2e1_units_dir() / "grades", mode=0o700)
        grade_path = grades_dir / f"{self.blind_id}.json"
        if grade is not None:
            fsutil.atomic_write_text(
                grade_path, json.dumps(grade, ensure_ascii=False, indent=2)
                + "\n", mode=0o600)
        # 状态失败类
        failure_classes: "list[str]" = []
        wall_tripped = (all(s["rc"] == 124 for s in sessions)
                        and not complete)
        if iso["verdict"] == IS.INVALID:
            failure_classes.append("INVALID_CONTAMINATED")
        if any(s["supplier_quota"] for s in sessions):
            failure_classes.append("SUPPLIER_QUOTA")
        if any(s.get("supplier_error") in _TRANSIENT_ERRORS for s in sessions):
            failure_classes.append("SUPPLIER_STALL")
        if wall_tripped:
            failure_classes.append("WALL_CLOCK_EXCEEDED")
        if grade_error:
            failure_classes.append("INSTRUMENT_DEFECT")
        if grade is not None:
            for c in grade.get("failure_classes") or []:
                if c not in failure_classes:
                    failure_classes.append(c)
        # 去重（同根因只计一次由类列表天然去重；续跑重遇不重复不是分类问题）
        usage_total = {
            "input_tokens": sum(int((s.get("usage") or {}).get("input_tokens") or 0)
                                for s in sessions),
            "output_tokens": sum(int((s.get("usage") or {}).get("output_tokens") or 0)
                                 for s in sessions),
            "cache_read_input_tokens": sum(int((s.get("usage") or {}).get("cache_read_input_tokens") or 0)
                                           for s in sessions),
            "cache_creation_input_tokens": sum(int((s.get("usage") or {}).get("cache_creation_input_tokens") or 0)
                                               for s in sessions),
            "total_cost_usd": round(sum(float((s.get("usage") or {}).get("total_cost_usd") or 0.0)
                                        for s in sessions), 6),
            "cost_reported": bool(sessions) and all(
                bool((s.get("usage") or {}).get("cost_reported")) for s in sessions),
        }
        hidden_pass = bool(grade is not None and grade.get("pass"))
        e1_first_pass = bool(hidden_pass and not failure_classes)
        result = {
            "schema": SCHEMA,
            "unit_id": self.question,
            "question": self.question,
            "blind_id": self.blind_id,
            "finished_iso": utc_now_iso_z(),
            "sessions": sessions,
            "session_count": len(sessions),
            "continuation_count": max(0, len(sessions) - 1),
            "tool_calls_total": sum(int(s.get("tool_calls") or 0)
                                    for s in sessions),
            "elapsed_s_total": round(sum(float(s.get("elapsed_s") or 0.0)
                                         for s in sessions), 2),
            "usage_total": usage_total,
            "model": self.model,
            "workspace_complete": complete,
            "transcripts": [str(p) for p in transcript_paths],
            "instructions_sha256": _sha_file(workroot / "INSTRUCTIONS.txt"),
            "handoff_present": (workroot / "HANDOFF.md").is_file(),
            "hidden_grade_path": str(grade_path) if grade is not None else None,
            "hidden_pass": hidden_pass,
            "e1_first_pass": e1_first_pass,
            "failure_classes": failure_classes,
            "thresholds_met": bool(grade.get("thresholds_met")) if grade else False,
            "claims_audit": grade.get("claims_audit") if grade else None,
            "isolation": {"verdict": iso["verdict"], "hits": iso["hits"],
                          "markers_checked": len(IS.marker_set(extra_markers)),
                          "files_scanned": len(iso.get("scanned") or [])},
            "proxy_log": getattr(self, "_proxy_log_summary", None),
            "proxy_log_path": getattr(self, "_proxy_log_path", None),
            "supplier_quota": any(s["supplier_quota"] for s in sessions),
            "transient_failure": any(
                s.get("supplier_error") in _TRANSIENT_ERRORS for s in sessions),
            "wall_clock_exceeded": bool(wall_tripped),
            "grade_error": grade_error,
        }
        fsutil.atomic_write_text(
            rsi_s2e1_units_dir() / f"{self.blind_id}_result.json",
            json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n", mode=0o600)
        return result


def main(argv: "list[str] | None" = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="运行单个 S2E1 单元（付费 actor）")
    ap.add_argument("--question", required=True, choices=list(S.QUESTION_IDS))
    ap.add_argument("--blind-id", required=True)
    ap.add_argument("--workroot", required=True)
    ap.add_argument("--wall-s", type=int, default=B.SESSION_WALL_S)
    ap.add_argument("--max-sessions", type=int, default=B.MAX_SESSIONS_PER_UNIT)
    ap.add_argument("--no-continuation", action="store_true")
    args = ap.parse_args(argv)
    units = fsutil.ensure_private_dir(rsi_s2e1_units_dir(), mode=0o700)
    ledger = SessionLedger(units / "sessions.jsonl",
                           hard_cap_sessions=S.BUDGET["actor_session_cap"])
    runner = UnitRunner(question=args.question, blind_id=args.blind_id,
                        workroot=Path(args.workroot), ledger=ledger,
                        wall_s=args.wall_s, max_sessions=args.max_sessions,
                        allow_continuation=not args.no_continuation)
    res = runner.run()
    # §7 不中途看结果：单单元 CLI 只报告完成/隔离态，不打印隐藏判分逐题读数
    print(json.dumps({"blind_id": res["blind_id"],
                      "finished": res.get("finished_iso") is not None,
                      "isolation": (res.get("isolation") or {}).get("verdict")},
                     ensure_ascii=False, indent=2))
    return 0 if res.get("workspace_complete") else 3


if __name__ == "__main__":
    sys.exit(main())
