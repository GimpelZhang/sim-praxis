"""评审 2026-11-28 lane A 修复回归（L1-01/02/03/04/05、L4-05、L5-02）。

每个用例断言的是「被修复的行为本身」，不是修复前的空过语义。
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# L1-01：gate_static.sh 第 1 步必须在 .sh 语法损坏时非零退出
# ---------------------------------------------------------------------------

def _run(cmd, *, cwd):
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)


def test_gate_static_rejects_broken_shell(tmp_path: Path):
    repo = tmp_path / "temp_repo"
    repo.mkdir()
    assert _run(["git", "init", "-q"], cwd=repo).returncode == 0
    # 未跟踪的新 .sh 也须被门禁覆盖（ls-files -co）；故意写坏语法。
    (repo / "broken.sh").write_text('#!/usr/bin/env bash\necho "unterminated\n',
                                    encoding="utf-8")
    script = _REPO / "scripts/verification/gate_static.sh"
    proc = _run(["bash", str(script)], cwd=repo)
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "[gate FAIL]" in (proc.stdout + proc.stderr)
    assert "broken.sh" in (proc.stdout + proc.stderr)


def test_gate_static_passes_shell_syntax_for_good_file_isolated(tmp_path: Path):
    # 直接验证 gate 1 的命令语义：好文件 bash -n 通过、坏文件失败（与门禁同式）。
    good = tmp_path / "good.sh"
    good.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    bad = tmp_path / "bad.sh"
    bad.write_text("#!/usr/bin/env bash\nif then\nfi\n", encoding="utf-8")
    assert _run(["bash", "-n", str(good)], cwd=tmp_path).returncode == 0
    assert _run(["bash", "-n", str(bad)], cwd=tmp_path).returncode != 0


# ---------------------------------------------------------------------------
# L1-02 / L1-04：R2 结案机判必须比较复算↔落盘；判件 0600/目录 0700
# ---------------------------------------------------------------------------

_BASE_RD = {
    "schema": "simpraxis.s2d.r2_design.v1",
    "conditions": {"cost_win": False, "all_done": True, "review_pass_all": False},
    "n_done": 12, "review_pass": 0, "rerun_zero": True, "cost_win": False,
    "p_value": 1.0, "n_v3_cheaper": 0, "pairs": [], "non_inferiority": {},
    "prediction_signature": {}, "prediction_notes": [],
    "both_arms_at_floor": True, "session_floor": 3,
    "exploratory_token_cost": {}, "reason": "饱和", "r2": "R2_NOT_ESTABLISHED",
}


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_R2_CMP_KEYS = ("r2", "conditions", "n_done", "review_pass", "p_value",
                "reason", "pairs", "both_arms_at_floor")


def _r2_disk_doc(**overrides):
    doc = {k: _BASE_RD[k] for k in _R2_CMP_KEYS}
    doc.update(overrides)
    return json.dumps(doc)


def test_r2_closure_judge_compares_recompute_to_disk(tmp_path: Path, monkeypatch):
    mod = _load_module(_REPO / "scripts/verification/check_s2d_r2_closure.py",
                       "check_s2d_r2_closure_under_test")
    monkeypatch.setattr(mod, "EV", tmp_path)
    monkeypatch.setattr(mod, "recompute", lambda: dict(_BASE_RD))
    monkeypatch.setattr(sys, "argv", ["prog"])
    co = tmp_path / "closeout"
    co.mkdir(parents=True, exist_ok=True)

    # 判件缺失 → 不得恒 pass，rc=1。
    assert mod.main() == 1

    # 落盘与复算全字段一致 → rc=0。
    (co / "r2_s2d.json").write_text(_r2_disk_doc(), encoding="utf-8")
    assert mod.main() == 0
    judge = json.loads((co / "closure_judge_r2_s2d.json").read_text())
    assert judge["problems"] == [] and judge["pass"] is True
    # L1-04：判件 0600、closeout 目录 0700。
    assert (co / "closure_judge_r2_s2d.json").stat().st_mode & 0o777 == 0o600
    assert co.stat().st_mode & 0o777 == 0o700

    # 篡改 r2 判词 → rc=1。
    (co / "r2_s2d.json").write_text(_r2_disk_doc(r2="R2_ESTABLISHED"), encoding="utf-8")
    assert mod.main() == 1
    judge = json.loads((co / "closure_judge_r2_s2d.json").read_text())
    assert judge["pass"] is False and any("判件字段 r2" in p for p in judge["problems"])

    # 篡改六条件 → rc=1。
    (co / "r2_s2d.json").write_text(_r2_disk_doc(conditions={"cost_win": True}),
                                    encoding="utf-8")
    assert mod.main() == 1

    # 评审 R2 #2：任一判决相关字段被改都须判红（以 n_done 为例）。
    (co / "r2_s2d.json").write_text(_r2_disk_doc(n_done=99), encoding="utf-8")
    assert mod.main() == 1
    judge = json.loads((co / "closure_judge_r2_s2d.json").read_text())
    assert judge["pass"] is False and any("判件字段 n_done" in p for p in judge["problems"])

    # 缺键同样视为不一致（删掉 pairs）。
    partial = json.loads(_r2_disk_doc())
    del partial["pairs"]
    (co / "r2_s2d.json").write_text(json.dumps(partial), encoding="utf-8")
    assert mod.main() == 1

    # --finalize 从复算重写落盘件（0600）并与复算自洽 → rc=0。
    monkeypatch.setattr(sys, "argv", ["prog", "--finalize"])
    assert mod.main() == 0
    assert (co / "r2_s2d.json").stat().st_mode & 0o777 == 0o600


def test_s2d_closure_writes_private_artifacts(tmp_path: Path, monkeypatch):
    mod = _load_module(_REPO / "scripts/verification/check_s2d_closure.py",
                       "check_s2d_closure_under_test")
    rd = {"n_briefs": 6, "completed": [], "dual_pass": [], "first_pass_gate": [],
          "threshold": "x", "r1_design": "NOT_ESTABLISHED"}
    gng = {"branch": "有余量", "raw": {}}
    monkeypatch.setattr(mod, "EV", tmp_path)
    monkeypatch.setattr(mod, "recompute_r1_design", lambda: dict(rd))
    monkeypatch.setattr(mod, "go_no_go", lambda _rd: dict(gng))
    monkeypatch.setattr(sys, "argv", ["prog"])
    co = tmp_path / "closeout"
    co.mkdir(parents=True, exist_ok=True)
    (co / "go_no_go_s2d.json").write_text(json.dumps({"branch": gng["branch"]}),
                                          encoding="utf-8")

    # 评审 R2 #1：只缺 R1-DESIGN 判件（go/no-go 齐全）→ 判红 rc=1，不得静默 pass。
    assert mod.main() == 1
    judge = json.loads((co / "closure_judge_s2d.json").read_text())
    assert judge["pass"] is False and any("R1-DESIGN 判件缺" in p for p in judge["problems"])

    # 两件齐全且一致 → rc=0（真实证据路径行为不变）。
    (co / "r1_design_s2d.json").write_text(json.dumps({"r1_design": rd["r1_design"]}),
                                           encoding="utf-8")
    assert mod.main() == 0
    assert (co / "closure_judge_s2d.json").stat().st_mode & 0o777 == 0o600
    assert co.stat().st_mode & 0o777 == 0o700


# ---------------------------------------------------------------------------
# L1-03：record 在锁内复检硬帽，并发不越帽（顺序两次即可断言第二次被拒）
# ---------------------------------------------------------------------------

def test_record_refuses_when_hard_cap_already_reached(tmp_path: Path, monkeypatch):
    import orchestrator.gateway.quota_ledger as ql

    root = tmp_path / "ns"
    quota = root / "quota"
    quota.mkdir(parents=True)
    ledger_file = quota / "ledger.jsonl"

    ns = ql._LedgerNamespace(
        phase=ql.LEDGER_PHASE,
        quota_dir_fn=lambda: quota,
        ledger_path_fn=lambda: ledger_file,
        counters_path_fn=lambda: quota / "counters.json",
        approvals_dir_fn=lambda: quota / "approvals",
        pause_dir_fn=lambda: root / "state",
        pause_path_fn=lambda: root / "state" / "quota_pause.json",
        task_caps={},  # 本用例只压全局硬帽
        hard_cap=2,
        normal_budget=2,
    )

    # phase 2 的 _append 走模块级 _append_line（写 phase2 真路径）；重定向到本测试账。
    def _append(row):
        with open(ledger_file, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    monkeypatch.setattr(ql, "_append_line", _append)

    # 预置：已用 1 次（cap-1），seq=1。
    ledger_file.write_text(
        json.dumps({"event": "call", "seq": 1, "global_used_after": 1,
                    "task": 999, "batch_id": "B1"}) + "\n", encoding="utf-8")

    led = ql.QuotaLedger(ns)
    # 第一次 record：1→2 恰好达帽，允许，seq 连续。
    row = led.record("coding_debug", task=999, batch_id="B1", ok=True, model="m")
    assert row["seq"] == 2 and row["global_used_after"] == 2

    # 第二次 record：2→3 越帽，锁内复检拒绝，不落呼行（不写 seq=3）。
    with pytest.raises(ql.GatewayPausedError):
        led.record("coding_debug", task=999, batch_id="B1", ok=True, model="m")
    rows = [json.loads(line) for line in ledger_file.read_text().splitlines() if line.strip()]
    # 实呼行仍只有 seq=1,2（不越帽、不记出 cap+1）。
    assert [r["seq"] for r in rows if isinstance(r.get("seq"), int)] == [1, 2]
    # 评审 R2 #3：拒绝时用既有 blocked 行（seq=null）留痕，不新增 schema。
    blocked = [r for r in rows if r.get("seq") is None]
    assert len(blocked) == 1 and "record_blocked" in blocked[0]["err"]
    # 拒绝时写了预算暂停态（global_hard_cap）。
    state = json.loads((root / "state" / "quota_pause.json").read_text())
    assert state["reason"] == "global_hard_cap"


def test_record_refuses_when_task_cap_reached(tmp_path: Path, monkeypatch):
    import orchestrator.gateway.quota_ledger as ql

    root = tmp_path / "ns2"
    quota = root / "quota"
    quota.mkdir(parents=True)
    ledger_file = quota / "ledger.jsonl"
    ns = ql._LedgerNamespace(
        phase=ql.LEDGER_PHASE,
        quota_dir_fn=lambda: quota,
        ledger_path_fn=lambda: ledger_file,
        counters_path_fn=lambda: quota / "counters.json",
        approvals_dir_fn=lambda: quota / "approvals",
        pause_dir_fn=lambda: root / "state",
        pause_path_fn=lambda: root / "state" / "quota_pause.json",
        task_caps={7: 1},
        hard_cap=100,
        normal_budget=100,
    )

    def _append(row):
        with open(ledger_file, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    monkeypatch.setattr(ql, "_append_line", _append)
    ledger_file.write_text(
        json.dumps({"event": "call", "seq": 1, "global_used_after": 1,
                    "task": 7, "batch_id": "B1"}) + "\n", encoding="utf-8")

    led = ql.QuotaLedger(ns)
    with pytest.raises(ql.GatewayPausedError):
        led.record("coding_debug", task=7, batch_id="B1", ok=True, model="m")
    rows = [json.loads(line) for line in ledger_file.read_text().splitlines() if line.strip()]
    assert [r["seq"] for r in rows if isinstance(r.get("seq"), int)] == [1]
    assert len([r for r in rows if r.get("seq") is None]) == 1
    state = json.loads((root / "state" / "quota_pause.json").read_text())
    assert state["reason"] == "task_hard_cap"


# ---------------------------------------------------------------------------
# L1-05：未分类异常的唯一一次重试必须写入 retry 审计
# ---------------------------------------------------------------------------

def test_unclassified_retry_is_recorded(tmp_path: Path, monkeypatch):
    import orchestrator.gateway.router as R

    monkeypatch.setenv("SIMPRAXIS_LLM_TOKEN", "smoke-test-key-redacted-0001")
    monkeypatch.setenv("SIMPRAXIS_LLM_BASE_URL", "https://example.invalid/api")
    (tmp_path / "state").mkdir()
    (tmp_path / "runs").mkdir()
    monkeypatch.setenv("SIMPRAXIS_GATEWAY_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("SIMPRAXIS_RUN_DIR", str(tmp_path / "runs"))
    oq = tmp_path / "oq.md"
    oq.write_text("# Open Questions\n\n- anchor\n", encoding="utf-8")
    monkeypatch.setenv("SIMPRAXIS_OPEN_QUESTIONS", str(oq))

    sm = {s: {"model_id": "glm-5.3-flash",
              "capabilities": (["text", "vision"] if s == R.VISION_STAGE else ["text"]),
              "purpose": "t"} for s in R.STAGES}
    map_path = tmp_path / "stage_models.yaml"
    map_path.write_text(yaml.safe_dump({
        "meta": {"schema_version": "1.0", "endpoint": "anthropic-messages",
                 "base_url_env": "ANTHROPIC_BASE_URL"},
        "stage_models": sm,
    }, allow_unicode=True, width=4096), encoding="utf-8")

    calls = {"n": 0}

    def boom(**kwargs):
        calls["n"] += 1
        raise RuntimeError("kaboom")

    retry_log = tmp_path / "retries.jsonl"
    gw = R.ModelGateway(unguarded=True, stage_models_path=map_path,
                        sleep=lambda s: None, transport=boom,
                        retry_log_path=retry_log)
    with pytest.raises(R.GatewayError) as exc:
        gw.call("coding_debug", [{"role": "user", "content": "hi"}])
    assert "未分类错误连续出现" in str(exc.value)
    assert calls["n"] == 2  # 首发 + 唯一一次重试
    lines = [json.loads(l) for l in retry_log.read_text().splitlines() if l.strip()]
    assert len(lines) == 1
    assert lines[0]["cause"] == "RuntimeError"
    assert lines[0]["stage"] == "coding_debug"


# ---------------------------------------------------------------------------
# L4-05：controls 空集不得「未执行即通过」
# ---------------------------------------------------------------------------

def test_controls_empty_sets_are_not_a_pass(tmp_path: Path):
    from orchestrator.benchmark import controls

    report = controls.run_controls(out_root=tmp_path / "controls",
                                   tasks=["no_such_task_xyz"])
    assert report.golden["rows"] == []
    assert report.golden["all_passed"] is None
    assert report.golden["partial_skip"] == "golden"
    assert report.negatives["rows"] == []
    assert report.negatives["all_passed"] is None
    assert report.negatives["partial_skip"] == "negatives"
    assert report.mutations["all_passed"] is None
    assert report.mutations["partial_skip"] == "mutation"
    assert report.all_passed is False


# ---------------------------------------------------------------------------
# L5-02：check_git_author.sh 遍历范围、校验 trailer
# ---------------------------------------------------------------------------

_AUTHOR = "Junchuan Zhang <zjunchuan@gmail.com>"
_TRAILER = "Co-Authored-By: Claude Code <noreply@anthropic.com>"


def _git(repo: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True)


def test_check_git_author_range_hermetic(tmp_path: Path):
    repo = tmp_path / "gitrepo"
    repo.mkdir()
    assert _git(repo, "init", "-q").returncode == 0
    ident = ["-c", "user.name=Junchuan Zhang", "-c", "user.email=zjunchuan@gmail.com",
             "-c", "commit.gpgsign=false"]
    # commit1：合规（作者 + trailer）
    assert _git(repo, *ident, "commit", "--allow-empty", "-m",
                f"feat: ok\n\n{_TRAILER}").returncode == 0
    # commit2：缺 trailer
    assert _git(repo, *ident, "commit", "--allow-empty", "-m",
                "feat: no trailer").returncode == 0
    script = _REPO / "scripts/verification/check_git_author.sh"

    good = subprocess.run(["bash", str(script), "HEAD~2..HEAD~1"],
                          cwd=str(repo), capture_output=True, text=True)
    assert good.returncode == 0, good.stdout + good.stderr

    bad = subprocess.run(["bash", str(script), "HEAD~1..HEAD"],
                         cwd=str(repo), capture_output=True, text=True)
    assert bad.returncode != 0
    assert "缺 trailer" in (bad.stdout + bad.stderr)


def test_check_git_author_default_checks_tip_only(tmp_path: Path):
    # 评审 R2 #4：无 upstream/origin/main 时末级兜底只查 tip，不得扫全历史把旧漂移算进来。
    repo = tmp_path / "gitrepo2"
    repo.mkdir()
    assert _git(repo, "init", "-q").returncode == 0
    ident = ["-c", "user.name=Junchuan Zhang", "-c", "user.email=zjunchuan@gmail.com",
             "-c", "commit.gpgsign=false"]
    # commit1：缺 trailer（旧漂移），commit2：合规 tip。
    assert _git(repo, *ident, "commit", "--allow-empty", "-m",
                "feat: old no trailer").returncode == 0
    assert _git(repo, *ident, "commit", "--allow-empty", "-m",
                f"feat: tip ok\n\n{_TRAILER}").returncode == 0
    script = _REPO / "scripts/verification/check_git_author.sh"
    # 无参调用（无 upstream/origin/main，>1 commit）→ 仅查 tip（合规）→ rc=0，
    # 且打印实际使用的范围。
    proc = subprocess.run(["bash", str(script)], cwd=str(repo),
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "未指定范围" in proc.stdout and "HEAD~1..HEAD" in proc.stdout


def test_check_git_author_flags_known_drift_commit():
    # 实测已漂移 commit aa16f96（无 trailer）：单条范围必须判红。
    exist = subprocess.run(["git", "-C", str(_REPO), "cat-file", "-e", "aa16f96"],
                           capture_output=True, text=True)
    if exist.returncode != 0:
        # 历史不含该提交（非本仓/浅克隆）时退化为不触发，避免误伤其它环境。
        return
    proc = subprocess.run(
        ["bash", str(_REPO / "scripts/verification/check_git_author.sh"),
         "aa16f96~1..aa16f96"], cwd=str(_REPO), capture_output=True, text=True)
    assert proc.returncode != 0
    assert "aa16f96" in (proc.stdout + proc.stderr)
