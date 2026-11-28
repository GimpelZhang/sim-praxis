"""S2d/Track：proposer 成本信号不得含仪器失败重跑（防"把返工当机制成本"）。

事故（2026-11-28 R2 version-1）：proposer request 的 `sessions_per_brief_hint` 按 label
**全量**计数，把仪器崩溃后的重跑也算成"设计返工成本"，导致候选机制瞄准了错误的成本源。
本测钉死：hint 必须与 select 口径一致（本 attempt），并在有归档 attempt 时**变小**。
"""
from __future__ import annotations

import json

import pytest

import scripts.s2d.propose_s2d as P
import scripts.s2d.select_s2d as S


@pytest.fixture()
def fake_state(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "rsi_s2d_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(P, "rsi_s2d_evidence_root", lambda: tmp_path)
    monkeypatch.setattr(S, "rsi_s2d_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(S, "rsi_s2d_evidence_root", lambda: tmp_path)
    d = tmp_path / "sessions"
    d.mkdir()
    rows = [
        # 旧 attempt（1 小时前，仪器崩溃）
        {"kind": "session_start", "task": "H_x-v3",
         "ts_iso": "2026-11-28T07:00:00Z"},
        # 本 attempt（3 个）
        {"kind": "session_start", "task": "H_x-v3", "ts_iso": "2026-11-28T08:00:30Z"},
        {"kind": "session_start", "task": "H_x-v3", "ts_iso": "2026-11-28T08:01:00Z"},
        {"kind": "session_start", "task": "H_x-v3", "ts_iso": "2026-11-28T08:02:00Z"},
    ]
    (d / "sessions.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    root = tmp_path / "confirm" / "trial" / "H_x-v3"
    root.mkdir(parents=True)
    (root / "runs").mkdir()
    arch = tmp_path / "confirm" / "trial" / "H_x-v3.attempt-20261128T075900Z"
    arch.mkdir()
    return tmp_path


def test_hint_counts_only_current_attempt(fake_state):
    hint = P._sessions_per_brief()
    # label 全量是 4；本 attempt 口径必须恰为 3
    assert hint.get("H_x-v3") == 3, f"hint 计入旧 attempt（事故复现）：{hint}"
