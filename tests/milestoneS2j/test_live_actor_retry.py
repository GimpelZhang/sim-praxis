"""rev5 供应商停滞重试语义（S2h/S2i 继承）：连 3 次才上抛。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.track.s2j import live_actor as LA


class _FakeError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class _FakeRecord:
    def __init__(self, ws: Path, attempt: int):
        ws.mkdir(parents=True, exist_ok=True)
        self.response_path = ws / "response.json"
        self.response_path.write_text(json.dumps({"ok": True, "n": attempt}))
        self.usage = {"input_tokens": 1, "output_tokens": 1}
        self.claude_session_id = f"fake-{attempt}"
        self.model = "fake"
        self.elapsed_s = 0.0


class _FakeRunner:
    def __init__(self, *, fail_times: int, code: str = "SESSION_TIMEOUT",
                 fail_response: bool = False):
        self.fail_times = fail_times
        self.code = code
        self.fail_response = fail_response
        self.calls = 0

    def run(self, *, touchpoint, workspace, request, host_label=""):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise _FakeError(self.code)
        return _FakeRecord(Path(workspace), self.calls)


def _patched(monkeypatch, runner, tmp_path):
    class _RunnerFactory:
        def __init__(self, **kwargs):
            self._r = runner

        def run(self, **kwargs):
            return self._r.run(**kwargs)

    monkeypatch.setattr(LA, "HeadlessSessionRunner", _RunnerFactory)
    monkeypatch.setattr(LA, "SessionLedger", lambda *a, **k: object())
    return LA.make_session_fn(sessions_root=tmp_path / "calls", timeout_s=1500)


def test_retries_stall_twice_then_succeeds(monkeypatch, tmp_path):
    runner = _FakeRunner(fail_times=2)
    fn = _patched(monkeypatch, runner, tmp_path)
    resp = fn("write_analysis", {"ping": 1})
    assert resp["ok"] is True and resp["_session"]["attempt"] == 3
    assert runner.calls == 3


def test_three_consecutive_stalls_raise_supplier_code(monkeypatch, tmp_path):
    runner = _FakeRunner(fail_times=3)
    fn = _patched(monkeypatch, runner, tmp_path)
    with pytest.raises(LA.LiveActorError) as exc:
        fn("write_analysis", {"ping": 1})
    assert exc.value.code == "SESSION_TIMEOUT"
    assert runner.calls == 3


def test_non_stall_error_is_not_retried(monkeypatch, tmp_path):
    runner = _FakeRunner(fail_times=1, code="RESPONSE_MISSING")
    fn = _patched(monkeypatch, runner, tmp_path)
    with pytest.raises(LA.LiveActorError) as exc:
        fn("write_analysis", {"ping": 1})
    assert exc.value.code == "RESPONSE_MISSING"
    assert runner.calls == 1
