#!/usr/bin/env python3
"""在用户签收后把 playbook md 写入 KB knowledge/ 并登记 kb_pins（跑 check_solutions + 自检）。"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2r1_closeout_dir  # noqa: E402

KB = Path("/home/vipuser/embodied-ai-sim-knowledge-base")
REL = "knowledge/real2worlds2real_repro_playbook.md"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--draft", default=str(Path(rsi_s2r1_closeout_dir()) / "kb_playbook_draft.md"))
    ap.add_argument("--repo-url", default="")
    ap.add_argument("--user-signoff", action="store_true")
    ap.add_argument("--commit", action="store_true")
    args = ap.parse_args(argv)
    if not args.user_signoff:
        raise SystemExit("USER_SIGNOFF_REQUIRED: 新增 knowledge md 必须用户签收")
    txt = Path(args.draft).read_text(encoding="utf-8")
    if args.repo_url:
        txt += f"\n## 附：复现代码仓指针\n\n- 新 GitHub 仓：{args.repo_url}\n"
    target = KB / REL
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(txt, encoding="utf-8")
    sha = hashlib.sha256(target.read_bytes()).hexdigest()
    pins = REPO / "memory_flywheel/kb_pins.py"
    src = pins.read_text(encoding="utf-8")
    if REL not in src:
        # append entry before closing brace of KNOWLEDGE_ADDITIONS
        m = re.search(r"KNOWLEDGE_ADDITIONS: dict\[str, str\] = \{(.*?)\n\}", src, re.S)
        if not m:
            raise SystemExit("KNOWLEDGE_ADDITIONS block not found")
        block = m.group(0)
        new_block = block[:-1] + f'    # 2026-12-18 用户书面签收（RSI-S2-R1 复现 playbook；新仓指针）：\n    "{REL}": "{sha}",\n}}'
        src = src.replace(block, new_block)
        pins.write_text(src, encoding="utf-8")
    cp = subprocess.run(["/mnt/venvs/simpraxis/bin/python", "scripts/kb/check_solutions.py"],
                        cwd=str(REPO), capture_output=True, text=True)
    check_ok = cp.returncode == 0
    if args.commit:
        subprocess.run(["git", "-C", str(KB), "add", REL], check=True)
        subprocess.run(["git", "-C", str(KB), "-c", "user.name=Junchuan Zhang",
                        "-c", "user.email=zjunchuan@gmail.com", "commit", "-q", "-m",
                        "knowledge: add Real2Worlds2Real reproduction playbook (RSI-S2-R1, user-signed)\n\nCo-Authored-By: Claude Code <noreply@anthropic.com>"], check=True)
        subprocess.run(["git", "-C", str(REPO), "add", "memory_flywheel/kb_pins.py"], check=True)
    selfcheck_p = Path(rsi_s2r1_closeout_dir()) / "kb_playbook_selfcheck.json"
    selfcheck_ok = selfcheck_p.is_file() and json.loads(selfcheck_p.read_text()).get("ok") is True
    doc = {"schema": "simpraxis.s2r1.kb_deposition.v1", "created_at_iso": utc_now_iso_z(),
           "kb_relpath": REL, "kb_sha256": sha, "kb_pins_registered": True,
           "check_solutions_ok": check_ok, "check_stdout": cp.stdout[-800:], "check_stderr": cp.stderr[-400:],
           "self_check_ok": selfcheck_ok, "user_signoff": True, "repo_url": args.repo_url}
    (Path(rsi_s2r1_closeout_dir()) / "kb_deposition.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(doc, ensure_ascii=False))
    return 0 if check_ok and selfcheck_ok else 2


if __name__ == "__main__":
    sys.exit(main())
