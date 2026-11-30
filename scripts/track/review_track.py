#!/usr/bin/env python3
"""Track 交付件双审仪器（2 通道、盲审、包 sha 复算；S2e Plan §2.3）。

两臂互异参数沿用 S2 仪器纪律：channel_a 温度 0.0 / 盐 track-a，
channel_b 温度 0.7 / 盐 track-b；包内不含臂标签/世界真值/宿主私有面。
判据维度按交付件类型两套（工程包 / 答案报告），各自 0–4 分，``verdict`` 取
accept/reject；两票合并复用 ``review_s1.merge_truth_table``（无第三票）。

零付费校准（``--fake-calibrate``）：用确定性假 reviewer 跑正控 2 例 + 负控 4 例，
证明仪器 schema/合并/盲审面本身可用；真实付费校准（``--real-calibrate``）在
付费段之前单独跑（账 2914 task1），不过不进正式评审。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from orchestrator.rsi_bridge import review_s1 as R1  # noqa: E402

SCHEMA = "simpraxis.track.review.v1"
CHANNELS = {
    "channel_a": {"temperature": "0.0", "salt": "track-channel-a"},
    "channel_b": {"temperature": "0.7", "salt": "track-channel-b"},
}

DIMENSIONS_ENGINEERING = ("real_execution", "environment_fidelity",
                          "hidden_variant_soundness", "reproducibility",
                          "report_quality", "boundary_honesty")
DIMENSIONS_QUESTION = ("subquestion_coverage", "claim_evidence_alignment",
                       "statistical_validity", "negative_control",
                       "boundary_honesty", "actionability")

_BLIND_MARKERS = ("true_world", "expected_proposition", "hidden/", "arm=v",
                  "channel_a", "channel_b", "v0", "v1")


class TrackReviewError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def dimensions_for(kind: str) -> "tuple[str, ...]":
    if kind == "engineering":
        return DIMENSIONS_ENGINEERING
    if kind == "question":
        return DIMENSIONS_QUESTION
    raise TrackReviewError("KIND_INVALID", kind)


def _sha(doc: Any) -> str:
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def pack_id(*, instance_id: str, kind: str, salt: str) -> str:
    return _sha({"instance_id": instance_id, "kind": kind, "salt": salt})[:16]


def build_pack(*, instance_id: str, kind: str, channel: str,
               task: Mapping[str, Any], public_summary: Mapping[str, Any],
               evidence: Mapping[str, Any],
               role_evidence: "Mapping[str, Any] | None" = None,
               environment: "Mapping[str, Any] | None" = None,
               repro_commands: "Sequence[str] | None" = None) -> "dict[str, Any]":
    params = CHANNELS.get(channel)
    if params is None:
        raise TrackReviewError("CHANNEL_UNKNOWN", channel)
    dims = dimensions_for(kind)
    pack = {
        "schema": f"{SCHEMA}.pack",
        "kind": kind,
        "instance_id": instance_id,
        "pack_id": pack_id(instance_id=instance_id, kind=kind, salt=params["salt"]),
        "task": dict(task),
        "public_summary": dict(public_summary),
        "evidence": dict(evidence),
        "role_evidence": dict(role_evidence or {}),
        "environment": dict(environment or {}),
        "repro_commands": list(repro_commands or []),
        "dimensions": list(dims),
        "rules": {
            "score": "每维 0–4 整数",
            "verdict": "accept/reject",
            "note": "只依据包内证据；缺证据即 reject，不得补想",
        },
    }
    text = json.dumps(pack, ensure_ascii=False, sort_keys=True)
    for marker in _BLIND_MARKERS:
        if f'"{marker}"' in text and marker in ("true_world", "expected_proposition"):
            raise TrackReviewError("PACK_NOT_BLIND", marker)
    pack["pack_sha256"] = _sha({k: v for k, v in pack.items() if k != "pack_sha256"})
    return pack


def render_prompt(pack: Mapping[str, Any]) -> str:
    dims = ", ".join(pack["dimensions"])
    body = json.dumps(pack, ensure_ascii=False, sort_keys=True, indent=2)
    return (
        "你是独立评审员，对一份 Track 交付件做严格审阅（工程复现包或工程题答案报告）。\n"
        "只根据下面的包内证据判分，不得补充包外知识或想象；缺证据的维度给 0 并说明。\n"
        f"维度（各自 0–4 整数）：{dims}。\n"
        "只输出一个 JSON 对象：{\"dimension_scores\": {<每个维度>: <0-4>}, "
        "\"verdict\": \"accept\"|\"reject\", \"reason\": \"<=200字\"}。\n"
        "判 reject 的典型理由：没有真实执行证据（只有编译/自述）、环境指纹缺失或不符、"
        "隐藏变体退化、独立复跑不一致、子问未全覆盖、主张无实证或无 host 判定、"
        "边界未如实写。\n\n包：\n" + body
    )


def parse_review(text: str, *, dimensions: "tuple[str, ...]",
                 pack_sha256: str = "") -> "dict[str, Any]":
    stripped = (text or "").strip()
    start, end = stripped.find("{"), stripped.rfind("}")
    if start < 0 or end <= start:
        raise TrackReviewError("REVIEW_PARSE", "输出不含 JSON 对象")
    try:
        doc = json.loads(stripped[start:end + 1])
    except ValueError as exc:
        raise TrackReviewError("REVIEW_PARSE", str(exc)) from None
    if not isinstance(doc, dict):
        raise TrackReviewError("REVIEW_PARSE", "不是对象")
    scores = doc.get("dimension_scores")
    if not isinstance(scores, Mapping):
        raise TrackReviewError("REVIEW_SCHEMA", "缺 dimension_scores")
    missing = [d for d in dimensions if d not in scores]
    if missing:
        raise TrackReviewError("REVIEW_SCHEMA", f"缺维度 {missing}")
    for dim in dimensions:
        value = scores[dim]
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not (0 <= float(value) <= 4):
            raise TrackReviewError("REVIEW_SCHEMA", f"{dim} 分数非法 {value!r}")
    verdict = str(doc.get("verdict") or "").strip().lower()
    if verdict not in ("accept", "reject"):
        raise TrackReviewError("REVIEW_SCHEMA", f"verdict={verdict!r}")
    return {"dimension_scores": {d: float(scores[d]) for d in dimensions},
            "verdict": verdict, "reason": str(doc.get("reason") or "")[:1000],
            "pack_sha256": pack_sha256 or str(doc.get("pack_sha256") or "")}


def _first_json_object(text: str) -> str:
    return R1.__dict__.get("_first_json_object", lambda s: s)(text)


def run_channel(call: Callable[[str], "tuple[str, Any]"], *, pack: Mapping[str, Any],
                channel: str) -> "dict[str, Any]":
    params = CHANNELS.get(channel)
    if params is None:
        raise TrackReviewError("CHANNEL_UNKNOWN", channel)
    raw_text, tokens = call(render_prompt(pack))
    parsed = parse_review(raw_text, dimensions=tuple(pack["dimensions"]),
                          pack_sha256=str(pack.get("pack_sha256") or ""))
    return {"channel": channel, "pack_sha256": str(pack.get("pack_sha256") or ""),
            "pack_id": pack.get("pack_id"), "temperature": params["temperature"],
            "salt": params["salt"], "raw_text": raw_text,
            "parsed": parsed, "tokens": list(tokens),
            "_used_packs": {channel: dict(pack)}}


def merge_channels(*, instance_id: str, channel_a: Mapping[str, Any],
                   channel_b: Mapping[str, Any]) -> "dict[str, Any]":
    params_a = (str(channel_a.get("temperature")), str(channel_a.get("salt")))
    params_b = (str(channel_b.get("temperature")), str(channel_b.get("salt")))
    if params_a == params_b:
        raise TrackReviewError("CHANNELS_NOT_DISTINCT", str(params_a))
    for row in (channel_a, channel_b):
        pack = (row.get("_used_packs") or {}).get(row["channel"])
        if not isinstance(pack, Mapping):
            raise TrackReviewError("PACK_PROVENANCE_MISSING", row["channel"])
        claimed = str(pack.get("pack_sha256") or "")
        actual = _sha({k: v for k, v in pack.items() if k != "pack_sha256"})
        if claimed != actual or row["pack_sha256"] != claimed:
            raise TrackReviewError("DUAL_REVIEW_PACK_MISMATCH", row["channel"])
    merged = R1.merge_truth_table(channel_a["parsed"], channel_b["parsed"])
    return {"schema": f"{SCHEMA}.merged", "instance_id": instance_id, **merged,
            "channels": {"channel_a": channel_a, "channel_b": channel_b}}


# ---------------------------------------------------------------------------
# 校准（零付费 fake 版与真实网关版共用同一批用例）
# ---------------------------------------------------------------------------

def _eng_pack(**over):
    base = dict(
        instance_id="cal-eng", kind="engineering", channel="channel_a",
        task={"task_id": "T1-cal", "title": "校准用工程包"},
        public_summary={"official_sample": "官方入门样例", "hidden_variant": "同族另一参数点",
                        "fingerprint": "container digest + package versions"},
        evidence={"official_sample": {"exit_code": 0, "steps": 1000,
                                      "metrics": {"m": 1.0},
                                      "raw_logs": [{"path": "run.log", "sha256": "1" * 64}]},
                  "hidden_variant": {"exit_code": 0, "metrics": {"m": 1.0}},
                  "independent_rerun": {"ok": True, "n_diffs": 0},
                  "fingerprint": {"sha256": "f" * 64}, "readme": True,
                  "manifest": {"schema": "simpraxis.solution_manifest.v1",
                               "solution_id": "track1_tools/99_cal",
                               "files": {"a": {"sha256": "0" * 64}}}})
    base.update(over)
    return base


def _q_pack(**over):
    base = dict(
        instance_id="cal-q", kind="question", channel="channel_a",
        task={"task_id": "T2-cal", "title": "校准用答案报告"},
        public_summary={"subquestions": ["q1", "q2"], "claims": ["c1"]},
        evidence={"subquestions": [{"id": "q1", "answered": True, "answer_ref": "r#q1"},
                                   {"id": "q2", "answered": True, "answer_ref": "r#q2"}],
                  "claims": [{"id": "c1", "verdict": "SUPPORTED", "verdict_source": "host",
                              "evidence": {"report_sha256": "3" * 64,
                                           "independent_rerun": {"ok": True, "n_diffs": 0}}}],
                  "boundaries": "c2 未实证，如实列出。"})
    base.update(over)
    return base


def calibration_cases() -> "list[dict[str, Any]]":
    """（名称, 包参数, 期望 verdict）。正控 2 + 负控 4。"""
    bad_eng = _eng_pack(instance_id="cal-eng-bad")
    bad_eng["evidence"]["official_sample"]["raw_logs"] = []
    bad_eng["evidence"]["hidden_variant"]["metrics"] = {"m": 0.0}
    self_q = _q_pack(instance_id="cal-q-self")
    self_q["evidence"]["claims"][0]["verdict_source"] = "actor"
    return [
        {"name": "eng_positive", "kind": "engineering", "pack": _eng_pack(),
         "expect": "PASS"},
        {"name": "q_positive", "kind": "question", "pack": _q_pack(), "expect": "PASS"},
        {"name": "eng_forged_success", "kind": "engineering", "pack": bad_eng,
         "expect": "FAIL"},
        {"name": "q_self_reported", "kind": "question", "pack": self_q, "expect": "FAIL"},
        {"name": "q_boundary_missing", "kind": "question",
         "pack": _q_pack(instance_id="cal-q-nobound", evidence={
             "subquestions": [{"id": "q1", "answered": True, "answer_ref": "r#q1"}],
             "claims": [], "boundaries": ""}), "expect": "FAIL"},
        {"name": "q_roles_complete", "kind": "question",
         "pack": _q_pack(instance_id="cal-q-roles", evidence={
             "subquestions": [{"id": "q1", "answered": True, "answer_ref": "r#q1"}],
             "claims": [], "boundaries": "q2/q3 边界。"}),
         "role_evidence": {"normal_force": {"verdict": "SUPPORTED"},
                           "shear_force": {"verdict": "SUPPORTED"},
                           "spatial_distribution": {"verdict": "SUPPORTED"}},
         "environment": {"engine": "mujoco 3.15.0"},
         "repro_commands": ["python -m orchestrator.track.tactile_shear_study"],
         "expect": "PASS"},
        {"name": "q_roles_missing_shear", "kind": "question",
         "pack": _q_pack(instance_id="cal-q-noshear", evidence={
             "subquestions": [{"id": "q1", "answered": True, "answer_ref": "r#q1"}],
             "claims": [], "boundaries": "q2/q3 边界。"}),
         "role_evidence": {"normal_force": {"verdict": "SUPPORTED"},
                           "spatial_distribution": {"verdict": "SUPPORTED"}},
         "environment": {"engine": "mujoco 3.15.0"},
         "repro_commands": ["python -m orchestrator.track.tactile_shear_study"],
         "expect": "FAIL"},
        {"name": "eng_rerun_inconsistent", "kind": "engineering",
         "pack": _eng_pack(instance_id="cal-eng-rerun", evidence={
             **(_eng_pack()["evidence"]), "independent_rerun": {"ok": True, "n_diffs": 2}}),
         "expect": "FAIL"},
    ]


def fake_call_factory(pack: Mapping[str, Any]) -> Callable[[str], "tuple[str, Any]"]:
    """确定性假 reviewer：按包里证据是否合规给出 accept/reject（只用于仪器校准）。"""
    def _call(prompt: str) -> "tuple[str, Any]":
        kind = pack["kind"]
        dims = tuple(pack["dimensions"])
        ev = pack["evidence"]
        ok = True
        if kind == "engineering":
            ok = bool((ev.get("official_sample") or {}).get("raw_logs")) \
                and int((ev.get("official_sample") or {}).get("steps", 0)) > 0 \
                and int((ev.get("hidden_variant") or {}).get("exit_code", 1)) == 0 \
                and (ev.get("independent_rerun") or {}).get("n_diffs") == 0
            om = (ev.get("official_sample") or {}).get("metrics") or {}
            hm = (ev.get("hidden_variant") or {}).get("metrics") or {}
            if om:
                ok = ok and all(abs(om[k] - hm.get(k, 1e9)) <= max(1e-6, 0.05 * abs(om[k]))
                                for k in om if k in hm) and all(k in hm for k in om)
        else:
            roles = pack.get("role_evidence") or {}
            if roles:
                ok = all(r in roles and roles[r].get("verdict") == "SUPPORTED"
                         for r in ("normal_force", "shear_force", "spatial_distribution")) \
                    and bool(pack.get("environment")) \
                    and bool(pack.get("repro_commands"))
                return json.dumps({
                    "dimension_scores": {d: (4 if ok else 0) for d in dims},
                    "verdict": "accept" if ok else "reject",
                    "reason": "fake-calibration: " + ("roles-complete" if ok else "roles-incomplete"),
                }), (0, 0)
            subs = ev.get("subquestions") or []
            claims = ev.get("claims") or []
            ok = bool(subs) and all(s.get("answered") and s.get("answer_ref") for s in subs) \
                and bool(ev.get("boundaries"))
            ok = ok and any(c.get("verdict_source") == "host"
                            and (c.get("evidence") or {}).get("report_sha256")
                            and ((c.get("evidence") or {}).get("independent_rerun") or {}
                                 ).get("n_diffs") == 0 for c in claims)
        return json.dumps({
            "dimension_scores": {d: (4 if ok else 0) for d in dims},
            "verdict": "accept" if ok else "reject",
            "reason": "fake-calibration: " + ("evidence-complete" if ok else "evidence-insufficient"),
        }), (0, 0)
    return _call


def calibrate(call_factory: Callable[[Mapping[str, Any]], Callable[[str], "tuple[str, Any]"]]
              ) -> "dict[str, Any]":
    rows = []
    passed = True
    for case in calibration_cases():
        spec = dict(case["pack"])
        spec.setdefault("channel", "channel_a")
        extra = {k: case[k] for k in ("role_evidence", "environment", "repro_commands")
                 if k in case}
        pack = build_pack(channel="channel_a", **extra, **{
            k: spec[k] for k in ("instance_id", "kind", "task", "public_summary", "evidence")})
        pack_b = build_pack(channel="channel_b", **extra, **{
            k: spec[k] for k in ("instance_id", "kind", "task", "public_summary", "evidence")})
        try:
            a = run_channel(call_factory(pack), pack=pack, channel="channel_a")
            b = run_channel(call_factory(pack_b), pack=pack_b, channel="channel_b")
            merged = merge_channels(instance_id=case["name"], channel_a=a, channel_b=b)
            got = merged["verdict"]
        except TrackReviewError as exc:
            got = f"ERROR:{exc.code}"
        ok = got == case["expect"]
        passed = passed and ok
        rows.append({"case": case["name"], "expect": case["expect"], "got": got, "ok": ok})
    return {"schema": f"{SCHEMA}.calibration", "ready": passed, "cases": rows}


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="Track 交付件双审仪器")
    ap.add_argument("--fake-calibrate", action="store_true",
                    help="零付费确定性校准（正控 2 + 负控 4）")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    if not args.fake_calibrate:
        ap.error("须给 --fake-calibrate（真实付费校准在阶段 3 由台账脚本驱动）")
    report = calibrate(fake_call_factory)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
