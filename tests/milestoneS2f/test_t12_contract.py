"""Track 1 契约一致性（零付费）：按任务书模板逐字构造的最小合规 pack 必须过整条链。

对应 design 2026-12-01 要求（与 T2-5 的 test_contract_consistency 同一原则）：
任务书模板、load_manifest、accept_engineering、审查包构建任一处改了规则而另一处没跟上，
本测试会红。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.solutions.resolver import SolutionError, load_manifest  # noqa: E402
from orchestrator.track import acceptance as A  # noqa: E402
from scripts.track import review_track as RT  # noqa: E402
from scripts.track.items.push import run_engineering_push as R  # noqa: E402


def _write_pack(root: Path) -> Path:
    """照抄任务书 example_yaml（只按说明填 sha 与文件），不做任何"知情改写"。"""
    yaml_text = R.BRIEF["deliverable"]["manifest"]["example_yaml"]
    sid = "track1_tools/05_pushcube_fresh"
    pack = root / sid.split("/")[0] / sid.split("/")[1]
    pack.mkdir(parents=True)
    (pack / "README.md").write_text("# push\n环境 mujoco 3.15.0\n", encoding="utf-8")
    (pack / "solution.py").write_text("print('{}')\n", encoding="utf-8")
    sha_solution = hashlib.sha256((pack / "solution.py").read_bytes()).hexdigest()
    sha_readme = hashlib.sha256((pack / "README.md").read_bytes()).hexdigest()
    filled = yaml_text.replace("<64 位小写十六进制>", sha_solution, 1)
    filled = filled.replace("<64 位小写十六进制>", sha_readme, 1)
    (pack / "manifest.yaml").write_text(filled, encoding="utf-8")
    return pack


def _fake_evidence() -> dict:
    log = {"path": "/tmp/official.log", "sha256": "0" * 64}
    metrics = {"obj_end_x": 0.305, "contact_force_mean_n": 0.5,
               "max_penetration_depth_m": 2e-4}
    return A.engineering_evidence(
        task_id="T1-2",
        official={"exit_code": 0, "steps": 187, "metrics": dict(metrics),
                  "raw_logs": [log]},
        hidden_variant={"exit_code": 0,
                        "metrics": {**metrics, "obj_end_x": 0.355},
                        "raw_logs": [log]},
        rerun={"ok": True, "n_diffs": 0},
        fingerprint={"mujoco": "3.15.0"}, readme=True,
        manifest={"schema": "simpraxis.solution_manifest.v1",
                  "solution_id": "track1_tools/05_pushcube_fresh",
                  "files": {"run_pushcube.py": "0" * 64}})


def test_brief_template_pack_passes_loader(tmp_path: Path):
    pack = _write_pack(tmp_path)
    m = load_manifest(pack)
    assert m.solution_id == "track1_tools/05_pushcube_fresh"
    assert m.entrypoint == "solution.py"
    assert m.sim_min_version == "3.15.0"


def test_pack_with_unregistered_file_is_rejected(tmp_path: Path):
    pack = _write_pack(tmp_path)
    (pack / "extra.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SolutionError):
        load_manifest(pack)


def test_fake_evidence_passes_accept_engineering():
    v = A.accept_engineering(_fake_evidence(), check_pack=True,
                             variant_expectations={"obj_end_x": 0.355},
                             require_variant_discriminating=True)
    assert v.accepted, v.reasons
    assert v.level == "A5"


def test_review_pack_builds_from_evidence():
    ev = _fake_evidence()
    pack = RT.build_pack(instance_id="T1-2-review", kind="engineering",
                         channel="channel_a",
                         task={"task_id": "T1-2", "title": "MuJoCo 接触推动"},
                         public_summary={"acc_verdict": "ACCEPT", "acc_level": "A5"},
                         evidence={"official_sample": ev["official_sample"],
                                   "hidden_variant": ev["hidden_variant"],
                                   "independent_rerun": ev["independent_rerun"]},
                         role_evidence={}, environment={"mujoco": "3.15.0"},
                         repro_commands=["python run_pushcube.py"])
    assert pack["pack_sha256"]
    assert "MuJoCo" in RT.render_prompt(pack)
