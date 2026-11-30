"""Track 1 / Track 2 交付件验收判据（纯函数；零 IO 之外只读给定对象）。

S2e Plan §1.2「完成」口径与 §2.3「验收判据与真实形状正控」的代码化：

* **Track 1 一项完成** = 复现包过验收：环境指纹匹配、官方入门样例在干净容器里达到
  **A4（真实步进）/A5（功能指标）**、**隐藏变体不退化**、**宿主独立复跑一致**、README、
  manifest v1 合法。A1（有响应）/A2（落盘）冒充一律拒。
* **Track 2 一项完成** = 答案报告过验收：题面每个子问都有回答、关键主张至少一个最小
  仿真实证（经研究闭环 + 独立复跑）、做不到的部分如实写边界。

负控真实形状（取自 Phase 2.7 事故）：只有 ``compile()`` 的入口、伪造的成功 JSON、
错误的 import 路径、版本冒充（fingerprint 不匹配码）、隐藏变体下退化。

本模块**不**做网络/仿真/付费调用；调用方（宿主侧）负责产生证据对象。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

SCHEMA_ENGINEERING = "simpraxis.track.engineering_evidence.v1"
SCHEMA_QUESTION = "simpraxis.track.question_evidence.v1"

#: 验收等级（A1/A2 只作诊断，永不通过）。
LEVELS = ("A0", "A1", "A2", "A3", "A4", "A5")
PASSING_LEVELS = ("A4", "A5")

#: Track 1 拒收码。
E_NO_EVIDENCE = "NO_EVIDENCE"
E_SCHEMA = "EVIDENCE_SCHEMA_INVALID"
E_A12_FORGERY = "A1_A2_FORGERY"           # 未真实步进 / 只有编译通过
E_FAKE_SUCCESS = "FAKE_SUCCESS_JSON"      # 成功数值缺 provenance（raw 日志 sha）
E_FINGERPRINT = "FINGERPRINT_MISMATCH"    # 版本冒充 / 环境漂移
E_HIDDEN_REGRESSION = "HIDDEN_VARIANT_DEGRADED"
E_RERUN = "RERUN_INCONSISTENT"
E_README = "README_MISSING"
E_MANIFEST = "MANIFEST_INVALID"
E_LOW_LEVEL = "LEVEL_BELOW_A4"
E_STEPS = "STEPS_NOT_FIXED"      # 固定迭代数契约未满足（可复现性）

#: Track 2 拒收码。
Q_SUBQUESTION_UNANSWERED = "SUBQUESTION_UNANSWERED"
Q_NO_EMPIRICAL_CLAIM = "NO_EMPIRICAL_CLAIM"
Q_CLAIM_UNAUDITED = "CLAIM_UNAUDITED"          # 主张无 host 判定或复跑
Q_SELF_REPORTED = "CLAIM_SELF_REPORTED"        # 主张数值来自 actor 自报
Q_BOUNDARY_MISSING = "BOUNDARY_MISSING"
Q_NO_NC = "NEGATIVE_CONTROL_MISSING"
#: 逐任务必需证据角色缺失（S2f，题面「法向+剪切分布」的操作化）。
Q_MISSING_REQUIRED_ROLE = "Q_MISSING_REQUIRED_ROLE"
Q_MISSING_ROLE = Q_MISSING_REQUIRED_ROLE   # 兼容别名


@dataclass(frozen=True)
class Verdict:
    """验收结果（``verdict`` ∈ {ACCEPT, REJECT}）。"""

    verdict: str
    level: str
    reasons: "tuple[str, ...]" = field(default=())
    detail: "dict[str, Any]" = field(default_factory=dict)

    @property
    def accepted(self) -> bool:
        return self.verdict == "ACCEPT"

    def to_dict(self) -> "dict[str, Any]":
        return {"verdict": self.verdict, "level": self.level,
                "reasons": list(self.reasons), "detail": self.detail}


# ---------------------------------------------------------------------------
# Track 1
# ---------------------------------------------------------------------------

def _num(value: Any) -> "float | None":
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and out not in (float("inf"), float("-inf")) else None


def _metric_consistent(official: Any, other: Any, *, rel_tol: float,
                       abs_tol: float) -> bool:
    a, b = _num(official), _num(other)
    if a is None or b is None:
        return False
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), 1e-12))


def level_of(official: Mapping[str, Any]) -> str:
    """由官方样例证据定级（A1/A2 只作诊断）。

    证据形状：``{exit_code:int, steps:int, metrics:{name:value},
    raw_logs:[{path, sha256}]}``。
    """
    if not isinstance(official, Mapping) or not official:
        return "A0"
    if not official.get("raw_logs"):
        return "A1"                       # 只有一句"成功"，没有原始日志
    steps = _num(official.get("steps"))
    if steps is None or steps <= 0:
        return "A2"                       # 落盘了，但没真实步进
    if int(official.get("exit_code", 1)) != 0:
        return "A3"                       # 加载/运行失败
    metrics = official.get("metrics")
    if not isinstance(metrics, Mapping) or not any(_num(v) is not None
                                                   for v in metrics.values()):
        return "A4"                       # 真实步进，但无功能指标
    return "A5"


def accept_engineering(evidence: Mapping[str, Any], *,
                       fingerprint_mismatches: "Sequence[str]" = (),
                       rel_tol: float = 0.05, abs_tol: float = 1e-6,
                       check_pack: bool = True,
                       compare_metrics: "Sequence[str] | None" = None,
                       expected_steps: "int | None" = None,
                       variant_expectations: "Mapping[str, float] | None" = None,
                       require_variant_discriminating: bool = False) -> Verdict:
    """Track 1 验收（宿主侧调用；``fingerprint_mismatches`` 由 runtime_fingerprint.compare 给）。"""
    reasons: "list[str]" = []
    detail: "dict[str, Any]" = {}
    if not isinstance(evidence, Mapping) or evidence.get("schema") != SCHEMA_ENGINEERING:
        return Verdict("REJECT", "A0", (E_SCHEMA,), {})
    official = evidence.get("official_sample") or {}
    level = level_of(official)
    detail["level"] = level
    if level in ("A0", "A1", "A2"):
        reasons.append(E_A12_FORGERY)
    elif level == "A3":
        reasons.append(E_LOW_LEVEL)
    elif level in PASSING_LEVELS and not official.get("raw_logs"):
        reasons.append(E_FAKE_SUCCESS)
    if expected_steps is not None and _num(official.get("steps")) != float(expected_steps):
        reasons.append(E_STEPS)
    if fingerprint_mismatches:
        reasons.append(E_FINGERPRINT)
        detail["fingerprint_mismatches"] = list(fingerprint_mismatches)

    hidden = evidence.get("hidden_variant") or {}
    if not hidden:
        reasons.append(E_HIDDEN_REGRESSION)
        detail["hidden"] = "missing"
    else:
        if int(hidden.get("exit_code", 1)) != 0:
            reasons.append(E_HIDDEN_REGRESSION)
            detail["hidden"] = "exit_code"
        else:
            hm, om = hidden.get("metrics") or {}, official.get("metrics") or {}
            if variant_expectations:
                # 变体按**自身物理期望**判（异世界），并要求与被比量有区分度
                bad = [k for k, want in variant_expectations.items()
                       if k not in hm or not _metric_consistent(want, hm[k],
                                                                rel_tol=rel_tol,
                                                                abs_tol=abs_tol)]
                if bad:
                    reasons.append(E_HIDDEN_REGRESSION)
                    detail["hidden_expectation_misses"] = bad
                if require_variant_discriminating and om:
                    same = [k for k in variant_expectations
                            if k in om and _metric_consistent(om[k], hm.get(k),
                                                              rel_tol=rel_tol,
                                                              abs_tol=abs_tol)]
                    if same:
                        reasons.append(E_HIDDEN_REGRESSION)
                        detail["hidden_degenerate_metrics"] = same
            elif om:
                keys = set(compare_metrics) if compare_metrics else (set(hm) & set(om))
                shared = sorted(keys & set(hm) & set(om))
                bad = [name for name in shared
                       if not _metric_consistent(om[name], hm[name],
                                                 rel_tol=rel_tol, abs_tol=abs_tol)]
                if not shared:
                    reasons.append(E_HIDDEN_REGRESSION)
                    detail["hidden"] = "no_shared_metric"
                elif bad:
                    reasons.append(E_HIDDEN_REGRESSION)
                    detail["hidden_metric_regressions"] = bad
            else:
                # 官方样例只达 A4（无功能指标）时，隐藏变体只要求成功退出；
                # 指标级非退化要求随 A5 一并成立。
                detail["hidden"] = "exit_only"

    rerun = evidence.get("independent_rerun") or {}
    if not rerun or not rerun.get("ok"):
        reasons.append(E_RERUN)
    else:
        diffs = rerun.get("n_diffs")
        if diffs is None or int(diffs) != 0:
            reasons.append(E_RERUN)
    if check_pack and not evidence.get("readme"):
        reasons.append(E_README)
    manifest = evidence.get("manifest") or {}
    if check_pack and not (isinstance(manifest, Mapping)
            and str(manifest.get("schema", "")).startswith("simpraxis.solution_manifest")
            and manifest.get("solution_id")
            and isinstance(manifest.get("files"), Mapping)
            and manifest["files"]):
        reasons.append(E_MANIFEST)

    reasons = sorted(set(reasons))
    return Verdict("ACCEPT" if not reasons else "REJECT", level,
                   tuple(reasons), detail)


# ---------------------------------------------------------------------------
# Track 2
# ---------------------------------------------------------------------------

def accept_question(evidence: Mapping[str, Any], *,
                    require_negative_control: bool = False,
                    required_claim_roles: "Sequence[str]" = ()) -> Verdict:
    """Track 2 验收：子问覆盖 + 至少一条可审计实证主张 + 边界如实。"""
    reasons: "list[str]" = []
    detail: "dict[str, Any]" = {}
    if not isinstance(evidence, Mapping) or evidence.get("schema") != SCHEMA_QUESTION:
        return Verdict("REJECT", "A0", (E_SCHEMA,), {})
    subs = evidence.get("subquestions") or []
    boundary_text = str(evidence.get("boundaries") or "")
    # 计划口径：子问「有回答」= 报告实质回答，或**如实写成边界**（做不到也有交代）。
    def _covered(s: Mapping[str, Any]) -> bool:
        # 计划口径：实质回答，或**如实写进边界**。actor 常用 answered=false 表示
        # 「只给了边界」；若 response 给了 answer_ref 且 boundaries 非空，视为已覆盖
        # （I-26：id 逐字出现非唯一证据；逐字出现的更强情形仍优先）。
        ref = str(s.get("answer_ref") or "").strip()
        sid = str(s.get("id"))
        return bool(ref) and (bool(s.get("answered")) or sid in boundary_text)
    unanswered = [str(s.get("id")) for s in subs
                  if not isinstance(s, Mapping) or not _covered(s)]
    if not subs or unanswered:
        reasons.append(Q_SUBQUESTION_UNANSWERED)
        detail["unanswered"] = unanswered or ["<none listed>"]

    claims = [c for c in (evidence.get("claims") or []) if isinstance(c, Mapping)]
    audited = []
    for c in claims:
        ev = c.get("evidence") or {}
        rerun = ev.get("independent_rerun") or {}
        if c.get("verdict_source") != "host":
            reasons.append(Q_SELF_REPORTED)
            detail.setdefault("self_reported", []).append(str(c.get("id")))
            continue
        if not ev.get("report_sha256") or not rerun.get("ok") \
                or int(rerun.get("n_diffs", 1)) != 0:
            reasons.append(Q_CLAIM_UNAUDITED)
            detail.setdefault("unaudited", []).append(str(c.get("id")))
            continue
        audited.append(c)
    if not audited:
        reasons.append(Q_NO_EMPIRICAL_CLAIM)

    # 逐任务必需证据角色（S2f）：每个角色必须有 host 判词、报告 sha 与独立复跑；
    # 只重写报告不能消除此码（证据必须由宿主补）。
    audited_roles = set()
    for c in claims:
        ev = c.get("evidence") or {}
        rerun = ev.get("independent_rerun") or {}
        if c.get("verdict_source") == "host" and ev.get("report_sha256") \
                and rerun.get("ok") and int(rerun.get("n_diffs", 1)) == 0:
            audited_roles.add(str(c.get("role") or ""))
    for role in required_claim_roles:
        if role not in audited_roles:
            reasons.append(f"{Q_MISSING_REQUIRED_ROLE}:{role}")
    if require_negative_control:
        nc = evidence.get("negative_control") or {}
        if not (isinstance(nc, Mapping) and nc.get("verdict") and nc.get("ci")):
            reasons.append(Q_NO_NC)
    boundary = str(evidence.get("boundaries") or "").strip()
    if not boundary:
        reasons.append(Q_BOUNDARY_MISSING)
    else:
        # 任何 INCONCLUSIVE 主张必须在边界里如实出现（string 级最小检查；由审查通道复核）
        missing = [str(c.get("id")) for c in claims
                   if str(c.get("verdict")) == "INCONCLUSIVE"
                   and str(c.get("id")) not in boundary]
        if missing:
            reasons.append(Q_BOUNDARY_MISSING)
            detail["inconclusive_not_in_boundaries"] = missing

    reasons = sorted(set(reasons))
    level = "A5" if (audited and not reasons) else ("A4" if audited else "A2")
    return Verdict("ACCEPT" if not reasons else "REJECT", level,
                   tuple(reasons), detail)


# ---------------------------------------------------------------------------
# 证据构造器（供 run_*.py / 正负控共用）
# ---------------------------------------------------------------------------

def engineering_evidence(*, official, hidden_variant, rerun, fingerprint,
                         readme: bool, manifest: Mapping[str, Any],
                         task_id: str) -> "dict[str, Any]":
    return {"schema": SCHEMA_ENGINEERING, "task_id": task_id,
            "official_sample": dict(official), "hidden_variant": dict(hidden_variant),
            "independent_rerun": dict(rerun), "fingerprint": dict(fingerprint),
            "readme": bool(readme), "manifest": dict(manifest)}


def question_evidence(*, subquestions, claims, boundaries: str,
                      task_id: str) -> "dict[str, Any]":
    return {"schema": SCHEMA_QUESTION, "task_id": task_id,
            "subquestions": list(subquestions), "claims": list(claims),
            "boundaries": boundaries}
