"""B4 T8.3/T8.4 集成断言：b3_session 使用隔离启动层；AC22 新题面零账套改动。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from orchestrator.product import session_launch as SL
from orchestrator.product.cli import main as cli_main
from orchestrator.product.config import ProductConfig
from orchestrator.product.task_store import TaskStore

REPO = Path(__file__).resolve().parents[2]
BANK1 = Path("/home/vipuser/文档/track_1_samples.txt")
BANK2 = Path("/home/vipuser/文档/track_2_samples.txt")


def _load_b3_session():
    path = REPO / "scripts" / "product" / "b3_session.py"
    spec = importlib.util.spec_from_file_location("b3_session_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod, path


def test_b3_session_uses_credential_isolated_launch_layer():
    mod, path = _load_b3_session()
    src = path.read_text(encoding="utf-8")
    assert "TrackContainer" not in src
    assert "session_launch" in src
    assert "assert_launch_spec_clean" in src
    secret = "REAL-PROVIDER-SECRET-7c6b5a"
    plan = mod.build_runtime_plan("pt-test", label="s1", host="opencode.ai",
                                  proxy_url="http://172.31.244.2:18999",
                                  real_token=secret)
    txt = json.dumps(plan)
    assert secret not in txt
    create_env = SL._parse_env_args(plan["container_create"])
    assert all(not k.upper().startswith("ANTHROPIC") for k in create_env)
    claude_env = SL._parse_env_args(plan["claude_exec"])
    assert claude_env["ANTHROPIC_BASE_URL"] == "http://172.31.244.2:18999"
    assert claude_env["ANTHROPIC_AUTH_TOKEN"] == SL.PLACEHOLDER_TOKEN
    assert claude_env["ANTHROPIC_AUTH_TOKEN"] != secret
    assert SL._parse_env_args(plan["actor_shell"]) == {}


def _write_cfg(tmp_path: Path) -> Path:
    cfg = ProductConfig(root=tmp_path / "product", track1_bank=BANK1,
                        track2_bank=BANK2)
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(cfg.to_dict(), ensure_ascii=False),
                 encoding="utf-8")
    return p


def test_ac22_new_track2_free_text_needs_no_new_ledger_function(
        tmp_path, capsys):
    cfgp = _write_cfg(tmp_path)
    # 一条不在题库里的 track_2 新题面：自由文本，不带题号、不带历史任务号
    text = ("请用纸浅回答 track_2：在真实地形上训练四足机器人步态时，"
            "如何判断策略已经学会地形适应而不是记住固定轨迹？")
    assert cli_main(["--config", str(cfgp), "run", text,"--clause", "条款一：可测", "--clause", "条款二：真实证据", "--clause", "条款三：可复跑"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "accepted"
    u = out["understood"]
    assert u["track"] == 2 and u["question_no"] is None
    assert "四足机器人" in u["statement"]
    tid = out["task_id"]
    # 同一句重试返回同一任务号
    assert cli_main(["--config", str(cfgp), "run", text,"--clause", "条款一：可测", "--clause", "条款二：真实证据", "--clause", "条款三：可复跑"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["task_id"] == tid and out2["created"] is False
    # 与题库题走同一任务账本（无新账套函数/新目录）
    store = TaskStore(tmp_path / "product")
    task = store.get_task(tid)
    assert task["track"] == 2 and task["question_no"] is None
    assert str(task["bank_path"]).endswith("track_2_samples.txt")
    # 只看报告：尚未执行 → 显式 result=None，不伪造结果
    assert cli_main(["--config", str(cfgp), "report", tid]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["result"] is None
    # 没有额外账套文件落盘
    names = sorted(p.name for p in (tmp_path / "product").rglob("*")
                   if p.is_file())
    assert all("ledger" not in n for n in names)


def test_readme_first_screen_and_boundaries_present():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    for needle in ("5 分钟上手", "预览第一份报告", "一句话接单",
                   "查看状态", "逐项签收", "两条工单真实演示记录",
                   "题面识别成功 ≠ 具备解题能力", "不能独立判定的目标"):
        assert needle in readme, needle
    # README 不冒称跨机器已验证 / 不把迁移当已全量
    assert "真正跨机器交付尚未验证" in readme
