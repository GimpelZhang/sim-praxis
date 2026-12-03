"""Track actor 会话执行器：**在任务容器内**跑 fresh ``claude -p``（不是宿主 bwrap）。

与 ``hk.touchpoints.HeadlessSessionRunner`` 的差别只有沙箱：claude 二进制只读挂进
``sim-praxis/track-base:1`` 容器、项目根 rw 挂到 ``/work``、网络走 host（供应商端点 +
包源），容器 ``runner`` 用户有免密 sudo —— 对应 S2e Plan §2.1「actor 跑在任务容器里，
不是宿主的 bwrap；宿主 venv 不动」。

**容器生命周期**：一个 Track 条目一个长驻容器（``docker run -d ... sleep infinity``），
E2 的安装与 E3 的样例在**同一容器**里累计，会话用 ``docker exec`` 进入；收尾
``track_container_down()``。每个会话在项目根下的独立子目录里工作（``/work/<sess>``）。

记账：每次会话在 ``SessionLedger`` 起止各写一行（session 面）。**2026-12-02 重开
修复起** output-format=text（stream-json/json 长任务静默无产物），无 result 事件
usage → 记 UNKNOWN 不补零；token 成本以 review 网关侧调用为准。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import uuid
from pathlib import Path
from typing import Any, Mapping

from orchestrator.common.fsutil import atomic_write_text, ensure_private_dir
from orchestrator.rsi_bridge.session_ledger import SessionLedger
from orchestrator.track.touchpoints import TOUCHPOINT_INSTRUCTIONS_TRACK

CLAUDE_BIN = Path.home() / ".local" / "bin" / "claude"
IMAGE = "sim-praxis/track-base:1"
_ENV_KEEP = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_MODEL",
             "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
             "ANTHROPIC_DEFAULT_HAIKU_MODEL")


class TrackSessionError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _brief(touchpoint: str, workspace: str, instructions: str) -> str:
    return (
        "你在一个**一次性任务容器**里工作（工作区 = 当前目录）。\n"
        f"工作区绝对路径：{workspace}\n"
        "先读 request.json（输入）与 INSTRUCTIONS.txt（本指令全文）。\n"
        f"触点：{touchpoint}\n\n{instructions}\n\n"
        "完成后必须写 response.json（JSON 对象）。不得访问宿主路径/凭据；不得 push。"
    )


class TrackContainer:
    """长驻任务容器（一个 Track 条目一个）。"""

    def __init__(self, *, name: str, project_root: Path, image: str = IMAGE,
                 claude_bin: Path | None = None, network: str = "host",
                 extra_env: "Mapping[str, str] | None" = None,
                 install_apt_proxy: bool = True, gpus: bool = False,
                 volumes: "list[str] | None" = None) -> None:
        self.name = name
        self.project_root = ensure_private_dir(Path(project_root), mode=0o700)
        os.chmod(self.project_root, 0o777)   # 容器 runner(1000) 需可写
        self.image = image
        self.network = network               # 隔离轮次用 "none"（依赖宿主预装）
        self.extra_env = dict(extra_env or {})   # 如白名单代理的 HTTPS_PROXY
        self.install_apt_proxy = bool(install_apt_proxy)
        self.gpus = bool(gpus)               # R2 D1：ManiSkill/SAPIEN 需 Vulkan ← --gpus all
        # S2h T1-5：把宿主等价环境（隔离 venv / 上游仓库）只读挂进容器，
        # 避免每轮重建 GB 级镜像；条目形如 "/host/path:/container/path:ro"。
        self.volumes = list(volumes or [])
        self.claude_bin = Path(claude_bin or CLAUDE_BIN)
        self.started = False

    def up(self) -> "TrackContainer":
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)
        cmd = ["docker", "run", "-d", "--name", self.name, "--network", self.network]
        if self.gpus:
            cmd.extend(["--gpus", "all"])
        cmd.extend([
               "--entrypoint", "sleep", "--user", "1000:1000",
               "-v", f"{self.claude_bin.resolve()}:/opt/claude:ro",
               "-v", f"{self.project_root}:/work", "-w", "/work",
               "-e", "HOME=/home/runner", "-e", "LANG=C.UTF-8"])
        for vol in self.volumes:
            cmd.extend(["-v", vol])
        for name in _ENV_KEEP:
            if os.environ.get(name):
                cmd.extend(["-e", name])
        for k, v in self.extra_env.items():
            cmd.extend(["-e", f"{k}={v}"])
        cmd.extend([self.image, "infinity"])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            raise TrackSessionError("CONTAINER_UP", (proc.stderr or "")[-800:])
        if self.install_apt_proxy:
            self._install_apt_proxy()
        self.started = True
        return self

    def _install_apt_proxy(self) -> None:
        """宿主有代理时把 apt 代理写进容器（经 stdin，不进 argv/日志；无凭据时直接用）。"""
        proxy = os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY") or ""
        if not proxy.startswith(("http://", "https://")):
            return
        conf = f'Acquire::http::Proxy "{proxy}";\nAcquire::https::Proxy "{proxy}";\n'
        subprocess.run(["docker", "exec", "-i", self.name, "bash", "-lc",
                        "sudo tee /etc/apt/apt.conf.d/99proxy >/dev/null"],
                       input=conf, text=True, capture_output=True, timeout=60)

    def down(self) -> None:
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)
        self.started = False

    def _kill_exec(self, pidfile: str, argv0: str) -> None:
        """timeout 后只杀**本次 exec** 的本进程与直接子进程（pidfile 定位）。

        仪器缺陷（S2h 诊断轮，2026-12-02）：``subprocess.run(timeout=)`` 超时只杀
        宿主侧 docker exec 客户端，容器内进程成孤儿继续存活。清理必须以本次
        exec 的 PID 为锚；``pkill -x bash/python3`` 会陪杀容器内其它进程。
        防 PID 复用误杀：kill 前校验 ``/proc/<pid>/cmdline`` 含 argv[0]（评审 N1）。
        仅当 argv[0] 是绝对路径时用锚定正则兜底（``^<escape(argv0)>(\s|$)``），
        且该兜底只对原生二进制有效（解释器/shebang 进程 cmdline 以解释器开头，
        且它是容器级匹配——仅当容器内没有并发同 argv0 会话时才用（本仪器每次尝试
        全新容器，满足；共享容器多会话并发时以 pidfile 路径为准），
        评审 N5）；相对名不做名称匹配——宁可少杀，不可错杀。孙进程不在直接
        子进程之列，随容器销毁回收（评审 N6；依赖基础镜像自带 procps，已实测）。
        """
        script = (
            'pid=$(cat {f} 2>/dev/null); rm -f {f}; '
            '[ -n "$pid" ] || exit 0; '
            '[ -r /proc/$pid/cmdline ] || exit 0; '
            'grep -aqF -- "$2" /proc/$pid/cmdline || exit 0; '
            'pkill -9 -P "$pid" 2>/dev/null; kill -9 "$pid" 2>/dev/null'
        ).format(f=shlex.quote(pidfile))
        try:
            subprocess.run(["docker", "exec", self.name, "sh", "-c", script,
                            "sh", pidfile, argv0],
                           capture_output=True, timeout=30)
        except (subprocess.SubprocessError, OSError):
            pass
        if argv0.startswith("/"):
            try:
                subprocess.run(["docker", "exec", self.name, "pkill", "-9", "-f",
                                f"^{re.escape(argv0)}( |$)"],
                               capture_output=True, timeout=30)
            except (subprocess.SubprocessError, OSError):
                pass

    def exec(self, argv: "list[str]", *, workdir: str | None = None,
             timeout: int = 3600) -> subprocess.CompletedProcess:
        cmd = ["docker", "exec"]
        if workdir:
            cmd.extend(["-w", workdir])
        # 包裹一层 sh：先把本次 exec 的 PID 写进独特 pidfile，再 exec 目标
        # （同 PID），使超时清理可精确锚定本次会话的进程树。
        pidfile = f"/tmp/.exec-{uuid.uuid4().hex[:12]}.pid"
        cmd.extend([self.name, "sh", "-c",
                    'echo $$ > "$1"; shift; exec "$@"', "sh", pidfile, *argv])
        try:
            return subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            self._kill_exec(pidfile, argv[0] if argv else "")
            raise
        finally:
            # 成功与非超时异常路径都清 pidfile（timeout 路径 _kill_exec 已清，
            # 这里是幂等的第二保险；best-effort 不掩盖原异常）。
            self._cleanup_pidfile(pidfile)

    def _cleanup_pidfile(self, pidfile: str) -> None:
        """正常返回后清掉本次 exec 的 pidfile（长驻容器不积累残留）。"""
        try:
            subprocess.run(["docker", "exec", self.name, "rm", "-f", pidfile],
                           capture_output=True, timeout=10)
        except (subprocess.SubprocessError, OSError):
            pass


class TrackSessionRunner:
    def __init__(self, *, container: TrackContainer, ledger: SessionLedger,
                 timeout_s: int = 3600, max_turns: int = 60,
                 instructions: "Mapping[str, str] | None" = None,
                 output_format: str = "text") -> None:
        if output_format not in ("text", "stream-json"):
            raise TrackSessionError("BAD_OUTPUT_FORMAT", output_format)
        self.container = container
        self.ledger = ledger
        self.timeout_s = int(timeout_s)
        self.max_turns = int(max_turns)
        self.instructions = dict(instructions or TOUCHPOINT_INSTRUCTIONS_TRACK)
        # S2i 成本计量（A2）：``stream-json`` 让 result 事件携带 usage，SessionLedger
        # 可记真实 tokens（text 模式无 usage → UNKNOWN）。默认 text 保持旧行为不变。
        self.output_format = output_format

    @staticmethod
    def _parse_stream(stdout: str) -> "tuple[str, dict[str, Any]]":
        text, usage = "", {}
        for line in (stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except ValueError:
                continue
            if not isinstance(evt, dict):
                continue
            if evt.get("type") == "result":
                text = str(evt.get("result") or text)
                u = evt.get("usage") or {}
                usage = {k: u.get(k) for k in
                         ("input_tokens", "output_tokens", "cache_read_input_tokens",
                          "cache_creation_input_tokens") if k in u}
                if "total_cost_usd" in evt:
                    usage["total_cost_usd"] = evt["total_cost_usd"]
            elif evt.get("type") == "assistant" and not text:
                msg = evt.get("message") or {}
                parts = [c.get("text", "") for c in (msg.get("content") or [])
                         if isinstance(c, dict) and c.get("type") == "text"]
                if parts:
                    text = "\n".join(parts)
        return text, usage

    def run(self, *, touchpoint: str, session_dir: Path,
            request: Mapping[str, Any]) -> dict[str, Any]:
        if touchpoint not in self.instructions:
            raise TrackSessionError("UNKNOWN_TOUCHPOINT", touchpoint)
        ws = Path(session_dir)
        ensure_private_dir(ws.parent, mode=0o700)
        ws.mkdir(parents=True, exist_ok=True)
        os.chmod(ws, 0o777)
        atomic_write_text(ws / "request.json",
                          json.dumps(dict(request), ensure_ascii=False, indent=2,
                                     sort_keys=True) + "\n", mode=0o644)
        atomic_write_text(ws / "INSTRUCTIONS.txt",
                          self.instructions[touchpoint] + "\n", mode=0o644)
        rel = ws.resolve().relative_to(self.container.project_root.resolve())
        container_ws = f"/work/{rel.as_posix()}"
        brief = _brief(touchpoint, container_ws, self.instructions[touchpoint])
        session_id = f"track-{touchpoint}-{uuid.uuid4().hex[:12]}"
        model = os.environ.get("ANTHROPIC_MODEL", "UNKNOWN")
        self.ledger.start(session_id=session_id, model=model, task=touchpoint,
                          touchpoint=touchpoint)
        # 重开修复（2026-12-02）：stream-json/json 在当前 CLI+供应商组合下对
        # 长任务静默无产物（text 模式同一任务稳定成功）→ 改 text；此时无 usage
        # result 事件，SessionLedger 记 UNKNOWN（不补零），成本以 review 网关侧为准。
        # S2i（A2，2026-12-03 design 裁）：内置 ``output_format`` 可切回 stream-json
        # 以便 result 事件带 usage；`--verbose` 是 stream-json 的强制伴随旗标。
        if self.output_format == "stream-json":
            fmt_flags = ["--output-format", "stream-json", "--verbose"]
        else:
            fmt_flags = ["--output-format", "text"]
        argv = ["/opt/claude", "-p", brief,
                "--model", os.environ.get("ANTHROPIC_MODEL", "deepseek-v4.1-flash"),
                *fmt_flags, "--max-turns", str(self.max_turns),
                "--allowedTools", "Bash,Read,Write,Edit",
                "--permission-mode", "acceptEdits"]
        try:
            proc = self.container.exec(argv, workdir=container_ws,
                                       timeout=self.timeout_s)
            stdout, stderr, rc = proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout
            stdout = out.decode() if isinstance(out, bytes) else (out or "")
            stderr = f"TIMEOUT after {self.timeout_s}s"
            rc = 124
        text, usage = self._parse_stream(stdout)
        atomic_write_text(ws / "transcript.jsonl",
                          (stdout or "") + (stderr or ""), mode=0o644)
        self.ledger.finish(session_id=session_id, usage=usage or None,
                           exit_status="OK" if rc == 0 else f"RC={rc}")
        response: dict[str, Any] = {}
        rp = ws / "response.json"
        if rp.is_file():
            try:
                response = json.loads(rp.read_text(encoding="utf-8"))
            except ValueError:
                response = {}
        return {"ok": bool(response.get("ok")) and rc == 0, "rc": rc,
                "response": response, "text": text, "usage": usage,
                "workspace": str(ws), "session_id": session_id,
                "transcript": str(ws / "transcript.jsonl")}
