#!/usr/bin/env python3
"""T2-4 孪生问答闭环：宿主实证（desk） + 一次 actor 报告 + 验收。

角色：scaling_performance / state_consistency（+ NC 协议）。证据落
rsi_s2f/evidence/T2-4/，会话账落 2915 会话面；不写 KB、不 push。
"""
from __future__ import annotations
import argparse, hashlib, json, shutil, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from orchestrator.common.runtime_paths import (ensure_private_dir, rsi_s2f_evidence_root,
                                               rsi_s2f_sessions_dir)
from orchestrator.rsi_bridge.session_ledger import SessionLedger
from orchestrator.track import acceptance as A
from orchestrator.track import digital_twin_study as D
from orchestrator.track.session_runner import TrackContainer, TrackSessionRunner

ROLES = ("scaling_performance", "state_consistency")
CAP = 12

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    root = ensure_private_dir(rsi_s2f_evidence_root() / "T2-4", mode=0o700)
    if (root / "loop_result.json").is_file() and not args.force:
        print(json.dumps({"skip": "exists"})); return 0
    out = D.judge(D.run_once())
    hp = root / "host" / "digital_twin_study.json"; hp.parent.mkdir(parents=True, exist_ok=True)
    hp.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sha = hashlib.sha256(hp.read_bytes()).hexdigest()
    claims = []
    for role in ROLES:
        blk = out[role]
        claims.append({"id": role, "role": role, "verdict": blk["verdict"],
                       "verdict_source": "host", "research_ok": True,
                       "evidence": {"report_sha256": sha, "study_key": f"study:{role}",
                                    "independent_rerun": {"ok": out["state_consistency"]["n_diffs"] == 0,
                                                          "n_diffs": out["state_consistency"]["n_diffs"]}}})
    c = TrackContainer(name="simpraxis-s2f-T2-4", project_root=root).up()
    try:
        led = SessionLedger(rsi_s2f_sessions_dir() / "sessions.jsonl", hard_cap_sessions=CAP)
        runner = TrackSessionRunner(container=c, ledger=led)
        req = {"task": {"task_id": "T2-4", "title": "千台数字孪生（小规模实证 + 架构）"},
               "phase": "closeout", "host_role_evidence": claims,
               "host_sync_protocol_nc": out["sync_protocol_nc"],
               "host_environment": out["environment"],
               "instruction": ("回答：分布式仿真架构、状态同步机制、算力估算；引用宿主吞吐与"
                               "一致性数据；明确本机几十实例实证 ≠ 千台帧率，写清集群需求与未验证边界。"),
               "required_roles": list(ROLES)}
        res = runner.run(touchpoint="write_answer",
                         session_dir=root / "sessions" / "write_answer-01", request=req)
        resp = res.get("response") or {}
        pack = root / "pack"; pack.mkdir(exist_ok=True)
        for n in ("report.md", "response.json"):
            s = root / "sessions" / "write_answer-01" / n
            if s.is_file(): shutil.copy2(s, pack / n)
        ev = A.question_evidence(task_id="T2-4",
                                 subquestions=resp.get("subquestions") or [],
                                 claims=claims, boundaries=str(resp.get("boundaries") or ""))
        v = A.accept_question(ev, required_claim_roles=ROLES)
        loop = {"task_id": "T2-4", "state": "DONE" if v.accepted else "FAILED",
                "sessions": 1, "repairs": 0, "assisted": False,
                "first_failure": None if v.accepted else v.reasons[0],
                "claims": claims, "acceptance": v.to_dict()}
        (root / "loop_result.json").write_text(json.dumps(loop, ensure_ascii=False, indent=2) + "\n")
        (root / "review_evidence.json").write_text(json.dumps({
            "role_evidence": [{k: cl[k] for k in ("role", "verdict", "evidence")} for cl in claims],
            "environment": out["environment"],
            "repro_commands": ["python -m orchestrator.track.digital_twin_study"],
            "note": "宿主实证证据（T2-4）；无私有真值面"}, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"state": loop["state"], "reasons": list(v.reasons)}, ensure_ascii=False))
        return 0 if v.accepted else 2
    finally:
        c.down()

if __name__ == "__main__":
    raise SystemExit(main())
