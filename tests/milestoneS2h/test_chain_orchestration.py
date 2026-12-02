"""链式旁路代理编排：docker argv、上游接线、失败路径清理（评审 M1/M2）。

不启动真实容器/中继：monkeypatch subprocess.run/Popen，断言生产 argv 与清理。
"""
from __future__ import annotations

import types
from pathlib import Path

import pytest

import scripts.track.items.push.run_engineering_push as EP


class _FakePopen:
    instances: "list[_FakePopen]" = []

    def __init__(self, cmd, **kw):
        self.cmd = list(cmd)
        self.terminated = False
        self.killed = False
        self._create_socket()
        _FakePopen.instances.append(self)

    def _create_socket(self) -> None:
        if "--unix" in self.cmd:
            sock = Path(self.cmd[self.cmd.index("--unix") + 1])
            sock.parent.mkdir(parents=True, exist_ok=True)
            sock.write_text("")

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


def _fake_run_factory(calls, *, docker_run_rc=0):
    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        if "inspect" in cmd:
            return types.SimpleNamespace(returncode=0,
                                         stdout="172.31.242.9 172.17.0.2 ",
                                         stderr="")
        if cmd[:3] == ["docker", "run", "-d"]:
            return types.SimpleNamespace(returncode=docker_run_rc,
                                         stdout="", stderr="boom")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return fake_run


@pytest.fixture(autouse=True)
def _reset_ep(monkeypatch, tmp_path):
    _FakePopen.instances.clear()
    monkeypatch.setattr(EP, "_HOST_RELAY", None)
    monkeypatch.setattr(EP, "_RELAY_DIR", "")
    monkeypatch.setattr(EP, "_CHAIN_ACTIVE", False)
    monkeypatch.setattr(EP.time, "sleep", lambda _s: None)
    monkeypatch.setattr(EP, "_upstream_proxy", lambda: "127.0.0.1:10900")
    monkeypatch.setattr(EP.subprocess, "Popen", _FakePopen)
    yield
    EP._HOST_RELAY = None
    EP._RELAY_DIR = ""


def test_chain_sidecar_argv_and_upstream_wiring(monkeypatch, tmp_path):
    calls: "list[list[str]]" = []
    monkeypatch.setattr(EP.subprocess, "run", _fake_run_factory(calls))
    log = tmp_path / "net" / "actor_proxy.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    ip, port = EP._start_sidecar_proxy(network="simpraxis-t12-int", log_path=log,
                                       allow=["a.example"], chain_host_proxy=True)
    assert (ip, port) == ("172.31.242.9", 18999)
    run_cmd = next(c for c in calls if c[:3] == ["docker", "run", "-d"])
    assert any(str(x).endswith(":/relay:ro") for x in run_cmd), run_cmd
    proxy_exec = next(c for c in calls
                      if any("net_whitelist_proxy.py" in str(x) for x in c))
    assert "--upstream" in proxy_exec
    assert proxy_exec[proxy_exec.index("--upstream") + 1] == \
        "unix:/relay/relay.sock"
    assert EP.sidecar_egress() == {"chain_host_proxy": True,
                                   "upstream": "unix:/relay/relay.sock"}
    # 中继 stderr 落证据根（可诊断）
    assert (log.parent / "relay.stderr").exists()
    EP._stop_sidecar()
    assert _FakePopen.instances[0].terminated is True
    assert EP._RELAY_DIR == "" and EP._HOST_RELAY is None


def test_chain_docker_run_failure_cleans_up(monkeypatch, tmp_path):
    calls: "list[list[str]]" = []
    monkeypatch.setattr(EP.subprocess, "run",
                        _fake_run_factory(calls, docker_run_rc=1))
    log = tmp_path / "net" / "actor_proxy.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with pytest.raises(RuntimeError, match="sidecar up failed"):
        EP._start_sidecar_proxy(network="n", log_path=log, allow=["a.example"],
                                chain_host_proxy=True)
    assert _FakePopen.instances and _FakePopen.instances[0].terminated is True
    assert EP._RELAY_DIR == "" and EP._HOST_RELAY is None


def test_chain_proxy_exec_failure_cleans_up(monkeypatch, tmp_path):
    calls: "list[list[str]]" = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        if "inspect" in cmd:
            return types.SimpleNamespace(returncode=0, stdout="172.31.242.9 ",
                                         stderr="")
        if any("net_whitelist_proxy.py" in str(x) for x in cmd):
            return types.SimpleNamespace(returncode=1, stdout="", stderr="bad")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(EP.subprocess, "run", fake_run)
    log = tmp_path / "net" / "actor_proxy.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with pytest.raises(RuntimeError, match="sidecar proxy failed"):
        EP._start_sidecar_proxy(network="n", log_path=log, allow=["a.example"],
                                chain_host_proxy=True)
    assert EP._RELAY_DIR == "" and EP._HOST_RELAY is None


def test_relay_early_exit_reports_stderr(monkeypatch, tmp_path):
    calls: "list[list[str]]" = []

    class _DeadPopen(_FakePopen):
        def __init__(self, cmd, **kw):
            super().__init__(cmd, **kw)
            self.cmd = list(cmd)
            # 模拟中继秒退：写 stderr 并把 socket 删掉
            if "--unix" in cmd:
                Path(cmd[cmd.index("--unix") + 1]).unlink(missing_ok=True)
            if "stderr" in kw and hasattr(kw["stderr"], "write"):
                kw["stderr"].write(b"relay exploded")

        def poll(self):
            return 1

    monkeypatch.setattr(EP.subprocess, "Popen", _DeadPopen)
    monkeypatch.setattr(EP.subprocess, "run", _fake_run_factory(calls))
    log = tmp_path / "net" / "actor_proxy.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with pytest.raises(RuntimeError, match="host relay socket did not appear"):
        EP._start_sidecar_proxy(network="n", log_path=log, allow=["a.example"],
                                chain_host_proxy=True)
    assert "relay exploded" in (log.parent / "relay.stderr").read_text()
    assert EP._RELAY_DIR == "" and EP._HOST_RELAY is None


def test_chain_no_internal_ip_cleans_up(monkeypatch, tmp_path):
    """无内部网络 IP 的失败分支也清理中继/临时目录（评审 LOW-6）。"""
    calls: "list[list[str]]" = []

    def fake_run(cmd, **kw):
        calls.append(list(cmd))
        if "inspect" in cmd:
            return types.SimpleNamespace(returncode=0, stdout="172.17.0.2 ",
                                         stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(EP.subprocess, "run", fake_run)
    log = tmp_path / "net" / "actor_proxy.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with pytest.raises(RuntimeError, match="no internal-network IP"):
        EP._start_sidecar_proxy(network="n", log_path=log, allow=["a.example"],
                                chain_host_proxy=True)
    assert EP._RELAY_DIR == "" and EP._HOST_RELAY is None
    assert _FakePopen.instances and _FakePopen.instances[0].terminated is True
