"""S2d R2：runner 把候选 kit 注入 propose_design 工作区（零付费，monkeypatch subprocess）。

若注入失效（文件不在工作区），v3 臂的"机制"静默不生效 → 战役白烧。
本测断言：v3（有 toolkit）注入 design_toolkit.py；v2（无 toolkit）不注入。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from orchestrator.hk.touchpoints import HeadlessSessionRunner
from orchestrator.rsi_bridge.session_ledger import SessionLedger

_KIT = '"""kit"""\n\ndef f():\n    return 1\n'


class _Proc:
    def __init__(self) -> None:
        self.returncode = 0
        self.stdout = json.dumps({"type": "system", "session_id": "s-1",
                                  "model": "m"}) + "\n"
        self.stderr = ""


def _run(monkeypatch, tmp_path: Path, *, with_kit: bool) -> Path:
    kit = tmp_path / "kit.py"
    kit.write_text(_KIT, encoding="utf-8")
    ws = tmp_path / "ws"

    def fake_run(command, **kwargs):  # noqa: ANN001
        # 模拟沙箱内 actor：只写 response.json
        (ws / "response.json").write_text('{"ok": true}', encoding="utf-8")
        return _Proc()

    monkeypatch.setattr(subprocess, "run", fake_run)
    ledger = SessionLedger(tmp_path / "sessions.jsonl", hard_cap_sessions=10)
    runner = HeadlessSessionRunner(
        sessions_root=tmp_path / "sessions", ledger=ledger,
        toolkit_path=(kit if with_kit else None))
    runner.run(touchpoint="propose_design", workspace=ws,
               request={"domain_brief": {"brief_id": "x"}}, host_label="t")
    return ws


def test_v3_arm_injects_design_toolkit(monkeypatch, tmp_path):
    ws = _run(monkeypatch, tmp_path, with_kit=True)
    assert (ws / "design_toolkit.py").read_text(encoding="utf-8") == _KIT
    assert (ws / "request.json").is_file()


def test_v2_arm_does_not_inject(monkeypatch, tmp_path):
    ws = _run(monkeypatch, tmp_path, with_kit=False)
    assert not (ws / "design_toolkit.py").exists()
