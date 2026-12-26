"""B4 补项：项目 Skill 薄转接（主计划 §2.1）的契约与 CLI 调用链离线测试。

只验证：① 项目 Skill 落点/内容为薄转接且参数单一真值在 CLI config；
② 主计划 §2.1 用户话术经 CLI 同一入口被正确接单（题号/自由文本/歧义）；
③ 既有 toy 任务经 CLI 入口跑通（0 付费 0 外发）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / ".claude" / "skills" / "simpraxis" / "SKILL.md"
BANK1 = Path("/home/vipuser/文档/track_1_samples.txt")
BANK2 = Path("/home/vipuser/文档/track_2_samples.txt")


def test_project_skill_is_thin_adapter_to_cli_single_truth():
    assert SKILL.is_file(), SKILL
    text = SKILL.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    fm = text.split("---\n", 2)[1]
    assert "name: simpraxis" in fm
    assert "description:" in fm and "薄转接" in fm
    assert "使用纸浅" in fm and "用纸浅回答" in fm and "track_2" in fm
    # 入口与单一真值
    assert "orchestrator.product.cli" in text
    assert "--config" in text and "run" in text
    assert "ProductConfig" in text or "配置 JSON" in text
    assert "参数单一真值" in text and "不维护第二套" in text
    # 覆盖 §2.1 话术/题号/track_2
    for needle in ("使用纸浅，帮我做一个根据位置反馈自动刹停的 MuJoCo 滑台 demo",
                   "用纸浅回答：滑台制动晚到 20 毫秒，会多滑多少？",
                   "用纸浅回答 track_2 题号 24", "needs_clarification",
                   "toy-e2e"):
        assert needle in text, needle
    # 不维护第二套状态/不代批
    assert "TaskStore" not in text and "product_queue.sqlite" not in text
    assert "不代批" in text


def _write_cfg(tmp_path: Path) -> Path:
    cfg = {
        "root": str(tmp_path / "product_root"),
        "bank_mode": "private",
        "track1_bank": str(BANK1),
        "track2_bank": str(BANK2),
        "external_contact_scope": [],
        "authorized_link_hosts": [],
        "human_approver_id": "human:owner",
    }
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    return p


def _env() -> dict:
    return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
            "PYTHONPATH": str(REPO)}


def _cli(args: list[str], *, timeout: int = 120):
    if "run" in args and "--clause" not in args:
        args = args + ["--clause", "条款一：可测", "--clause", "条款二：真实证据", "--clause", "条款三：可复跑"]
    r = subprocess.run(
        [sys.executable, "-m", "orchestrator.product.cli", *args],
        cwd=str(REPO), env=_env(), capture_output=True, text=True,
        timeout=timeout)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


def test_skill_phrases_via_cli_entry_accept_and_parse(tmp_path):
    cfgp = _write_cfg(tmp_path)
    # §2.1 句 1：使用纸浅，帮我做…（track_1 MuJoCo 滑台）
    out1 = _cli(["--config", str(cfgp), "run",
                 "使用纸浅，帮我做一个根据位置反馈自动刹停的 MuJoCo 滑台 demo"])
    assert out1["status"] == "accepted"
    u1 = out1["understood"]
    assert u1["track"] == 1 and u1["toolchain"] == "mujoco"
    assert u1["question_no"] == 2
    assert u1["budget_caps"]["max_sessions"] == 6
    assert "expected_external_contact" in u1
    # §2.1 句 2：用纸浅回答…（track_2 自由文本）
    out2 = _cli(["--config", str(cfgp), "run",
                 "用纸浅回答：滑台制动晚到 20 毫秒，会多滑多少？"])
    assert out2["status"] == "accepted"
    u2 = out2["understood"]
    assert u2["track"] == 2 and u2["question_no"] is None
    assert "制动晚到" in u2["statement"]
    # track_2 题号指定
    out3 = _cli(["--config", str(cfgp), "run",
                 "用纸浅回答 track_2 题号 24"])
    assert out3["status"] == "accepted"
    u3 = out3["understood"]
    assert u3["track"] == 2 and u3["question_no"] == 24
    assert u3["acceptance_target"] == "按任务包验收清单 + 宿主独立验证"
    # 同一句话重试幂等返回同一任务号；所有状态只在配置指定的产品根内
    out3b = _cli(["--config", str(cfgp), "run", "用纸浅回答 track_2 题号 24"])
    assert out3b["task_id"] == out3["task_id"] and out3b["created"] is False
    root = Path(json.loads(cfgp.read_text())["root"])
    assert (root / "state" / "product_queue.sqlite").is_file()
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")
                  if p.name.endswith("ledger.jsonl")) == []


def test_skill_to_cli_toy_chain_zero_paid_zero_external(tmp_path):
    cfgp = _write_cfg(tmp_path)
    sb = tmp_path / "sandbox"
    out = _cli(["--config", str(cfgp), "toy-e2e", "--sandbox", str(sb),
                "--kb-root", "/home/vipuser/embodied-ai-sim-knowledge-base"],
               timeout=180)
    assert out["final_state"] == "delivered"
    assert out["result_status"] == "success"
    assert out["zero_paid"] is True
    assert out["zero_external_calls"] is True
    tid = out["task_id"]
    rep = _cli(["--config", str(cfgp), "report", tid, "--json"])
    assert rep.get("schema") == "simpraxis.product.toy_result.v1"
    assert rep.get("result_status") == "success"
    assert (sb / "toy_e2e_report.json").is_file()
