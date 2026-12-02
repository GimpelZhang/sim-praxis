"""TrackContainer.exec 超时清理：容器内孤儿进程（S2h 诊断轮仪器修复）。

``subprocess.run(timeout=)`` 只杀 docker exec 客户端；容器内进程须按**本次 exec**
的 PID 精确清理（不得按同名全域击杀——容器内可能有其它 bash/python 进程）。
"""
from __future__ import annotations

import subprocess

import pytest

from orchestrator.track import session_runner as SR


@pytest.fixture()
def container(tmp_path):
    return SR.TrackContainer(name="t-probe", project_root=tmp_path)


def _record(monkeypatch, *, kill_error: bool = False):
    calls: "list[list[str]]" = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        is_kill = "pkill" in cmd or any("pkill -9 -P" in str(x) for x in cmd)
        if is_kill:
            if kill_error:
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 0))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 0),
                                        output="partial")

    monkeypatch.setattr(SR.subprocess, "run", fake_run)
    return calls


def _pidfile(cmd: "list[str]") -> str:
    return next(c for c in cmd
                if isinstance(c, str) and c.startswith("/tmp/.exec-"))


def test_timeout_kills_only_this_exec_pid(container, monkeypatch):
    calls = _record(monkeypatch)
    with pytest.raises(subprocess.TimeoutExpired):
        container.exec(["/opt/claude", "-p", "x"], workdir="/work/w", timeout=600)
    first = calls[0]
    assert first[:2] == ["docker", "exec"]
    assert "sh" in first and "/opt/claude" in first
    pidfile = _pidfile(first)
    assert pidfile.endswith(".pid")
    # 清理命令只按 pidfile 杀本次进程，且 kill 前校验 /proc/<pid>/cmdline（N1）
    kill_cmd = calls[1]
    assert kill_cmd[:3] == ["docker", "exec", "t-probe"]
    script = kill_cmd[5]
    assert pidfile in script and "pkill -9 -P" in script
    assert "/proc/$pid/cmdline" in script
    assert kill_cmd[-3:] == ["sh", pidfile, "/opt/claude"]
    assert "-x" not in " ".join(kill_cmd)
    # 绝对 argv[0] 才用锚定正则兜底
    fallback = calls[2]
    assert fallback[:6] == ["docker", "exec", "t-probe", "pkill", "-9", "-f"]
    assert fallback[6] == r"^/opt/claude( |$)"


def test_relative_argv0_has_no_name_based_fallback(container, monkeypatch):
    calls = _record(monkeypatch)
    with pytest.raises(subprocess.TimeoutExpired):
        container.exec(["bash", "-lc", "sleep 999"], timeout=600)
    joined = [" ".join(c) for c in calls]
    assert not any("pkill -9 -f" in j for j in joined), joined
    assert any("pkill -9 -P" in j for j in joined), joined


def test_timeout_not_masked_when_kill_fails(container, monkeypatch):
    calls = _record(monkeypatch, kill_error=True)
    with pytest.raises(subprocess.TimeoutExpired):
        container.exec(["/opt/claude", "-p", "x"], timeout=600)
    assert len(calls) >= 2


def test_non_timeout_result_untouched(container, monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "out", "")

    monkeypatch.setattr(SR.subprocess, "run", fake_run)
    proc = container.exec(["/opt/claude", "--version"], timeout=10)
    assert proc.returncode == 0 and proc.stdout == "out"
    # 正常返回后清理 pidfile（不积累残留）
    assert len(calls) == 2 and calls[1][:5] == ["docker", "exec", "t-probe",
                                                "rm", "-f"]
    assert calls[1][-1] == _pidfile(calls[0])


def test_runner_timeout_returns_rc124_and_closes_ledger(tmp_path):
    """TrackSessionRunner 捕获 TimeoutExpired → rc=124 且写 session_end（评审 M1）。"""
    import json

    from orchestrator.rsi_bridge.session_ledger import SessionLedger
    from orchestrator.track.session_runner import TrackSessionRunner

    class _C:
        project_root = tmp_path

        def exec(self, argv, *, workdir=None, timeout=3600):
            raise subprocess.TimeoutExpired(argv, timeout, output="partial")

    led = SessionLedger(tmp_path / "ledger.jsonl", hard_cap_sessions=10)
    runner = TrackSessionRunner(container=_C(), ledger=led, timeout_s=5)
    res = runner.run(touchpoint="write_answer",
                     session_dir=tmp_path / "sessions" / "w",
                     request={"x": 1})
    assert res["rc"] == 124
    rows = [json.loads(x) for x in
            (tmp_path / "ledger.jsonl").read_text().splitlines()]
    ends = [r for r in rows if r.get("kind") == "session_end"]
    assert ends and ends[-1]["exit_status"] == "RC=124"
