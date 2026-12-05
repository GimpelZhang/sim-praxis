#!/usr/bin/env python3
"""H_k 战役化执行面（计划 §3.0.2 / AC-02/AC-03/AC-09/AC-10/AC-11）。

把 H_k 的 K0–K8 技能链（`orchestrator.hk.skills.build_skills`）接到战役执行面：

* **每 K 触点 = 1 个 fresh 会话**（design R-01 裁定）；阶段间唯一传递物 = 落盘产物；
* **阶段级宿主验证点**：K1 计划 / K3 批量 / K4 分析程序 / K5 分析结果 /
  freeze Gate（H_k K6；计划写 K5 freeze，见 D-01）/ confirm Gate（H_k K7）/
  K8 提交；每点产出 `stage_acceptance` 裁决，Gate 可 REJECT 并回传预注册理由码；
* **Gate 打回**：每 Gate 帽 2（计划 §6.3）；actor 收到理由码后修复重上；
  超帽即战役失败并记录**阶段级首败点**；
* **投影审计**：每次触点发请求前，`stage_projection_audit` 逐字段核对任务书/
  登记规格；缺字段 = 投递缺陷（BLOCKED_INSTRUMENT，不占 actor 首败）；
* **归因**：仪器类理由码不占 actor 首败；供应商停滞由执行器按 rc 归因。

``--dry-run``（零付费）：用 `SyntheticActor`/`SyntheticEngine` 跑通全链正控
（全首过）与四类负控（计划缺条件 / 冻结非有限 / 确认复跑不一致 / claim 判词
不符），证明验收逻辑对每个理由码都真的会拒。``--live`` 需 LOCK 双签后接线
真实会话/平台引擎（本文件给出结构，真跑由阶段 3 执行轮接线）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from orchestrator.hk import skills as HK  # noqa: E402
from scripts.track.s2j import campaigns as C  # noqa: E402
from scripts.track.s2j import stage_acceptance as A  # noqa: E402
from scripts.track.s2j.stage_projection_audit import (audit_stage_request,  # noqa: E402
                                                      expected_stage_request,
                                                      project_fields)

GATE_REJECT_CAP = 2

STALL_RC = {124, 137, 143}


class DeliveryError(RuntimeError):
    """阶段任务书投递不全（投影审计拒绝）——仪器侧，前置拦截。"""

    def __init__(self, stage: str, problems: "list[dict[str, Any]]"):
        self.stage = stage
        self.problems = problems
        super().__init__(f"DELIVERY_INCOMPLETE:{stage}:{problems[:3]}")


# ---------------------------------------------------------------------------
# actor 适配：投递审计 + 会话计数
# ---------------------------------------------------------------------------

class ActorAdapter:
    """把 H_k 触点调用投影成「阶段任务书 + _ctx」并做投递审计。"""

    def __init__(self, campaign: Mapping[str, Any],
                 session_fn: Callable[[str, Mapping[str, Any]], Mapping[str, Any]]):
        self.campaign = campaign
        self.session_fn = session_fn
        self.calls = 0
        self.sessions = 0
        self.tokens = 0
        self.cost_usd = 0.0
        self.cost_known = False
        self.attribution: "list[dict[str, Any]]" = []

    def _record_usage(self, response: Mapping[str, Any]) -> None:
        usage = response.get("usage") or {}
        self.tokens += int((usage.get("input_tokens") or 0)
                           + (usage.get("output_tokens") or 0))
        if usage.get("total_cost_usd") is not None:
            try:
                self.cost_usd += float(usage["total_cost_usd"])
                self.cost_known = True
            except (TypeError, ValueError):
                pass

    def _deliver(self, stage: str, expected: Mapping[str, Any],
                 actual: Mapping[str, Any]) -> None:
        res = audit_stage_request(stage, expected, actual)
        if not res["approved"]:
            raise DeliveryError(stage, res["problems"])

    def __call__(self, name: str, contract: str,
                 value: Mapping[str, Any]) -> Mapping[str, Any]:
        v = dict(value)
        ctx = v.pop("_ctx", {}) if isinstance(v.get("_ctx"), Mapping) else {}
        brief = C.stage_brief(self.campaign, _stage_for_touchpoint(name))
        if name == "propose_plan":
            body = {"experiment_spec": v, "stage_brief": brief}
            self._deliver("K1", expected_stage_request(self.campaign, "K1"), body)
        elif name == "write_analysis":
            # H_k k4 传入 {run_manifest_summary, run_manifest, _ctx}；投递面取本体，
            # 摘要作为附加上下文（审计忽略额外键，但本体必须逐值一致）。
            manifest = (v.get("run_manifest")
                        if isinstance(v.get("run_manifest"), Mapping) else v)
            body = {"run_manifest": manifest,
                    "run_manifest_summary": v.get("run_manifest_summary"),
                    "stage_brief": brief}
            self._deliver("K4", expected_stage_request(self.campaign, "K4",
                                                       manifest=manifest), body)
        elif name == "submit_claim":
            cf = {k: val for k, val in v.items()
                  if k not in ("results", "nc_evidence")}
            body = {"confirm_result": cf, "results": v.get("results"),
                    "nc_evidence": v.get("nc_evidence"), "stage_brief": brief}
            self._deliver("K8", expected_stage_request(self.campaign, "K8",
                                                       confirm_result=cf), body)
        else:
            raise KeyError(f"未知 H_k 触点：{name}")
        body["_ctx"] = ctx
        self.calls += 1
        self.sessions += 1
        response = dict(self.session_fn(name, body) or {})
        self._record_usage(response)
        return response


def _stage_for_touchpoint(name: str) -> str:
    return {"propose_plan": "K1", "write_analysis": "K4",
            "submit_claim": "K8"}[name]


# ---------------------------------------------------------------------------
# 合成 actor / engine（零付费干跑；正控 + 负控注入）
# ---------------------------------------------------------------------------

_REPORT = {
    "question_hypothesis": "本战役检验预注册假设：批量轴对指标的方向/等效性。",
    "methods": "条件矩阵 × block 配对；宿主独立重算对比值与区间。",
    "main_results": "逐对比 estimate/CI/claim 已由宿主复算并写入结果。",
    "heterogeneity_scope": "结论仅覆盖本战役登记的场景与批量轴范围。",
    "limitations_next_steps": "边界外的外推不在本轮主张内；下一步换域重验。",
    "negative_control_handling": "本原型未注册阴性对照；按协议如实标注未注册。",
}


def _pseudo_noise(*parts: Any, amp: float = 0.004) -> float:
    h = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    u = int(h[:8], 16) / 0xFFFFFFFF
    return (u - 0.5) * 2 * amp


def _base_value(campaign: Mapping[str, Any], params: Mapping[str, Any],
                block: int) -> float:
    cid = campaign["id"]
    axis = campaign["batch_axis"]["name"]
    value = float(params.get(axis))
    scene = str(params.get("scenario"))
    scene_rank = campaign["scenarios"].index(scene)
    if cid == "MS1":
        base = 1.42 + 0.2 * scene_rank + 0.001 * value
    elif cid == "MS2":
        base = 2.0 * value + 0.1 * scene_rank
    elif cid == "MS3":
        base = 0.5 * value + 0.2 * scene_rank
    elif cid == "MS4":
        base = 50.0 + 0.1 * value + 0.2 * scene_rank
    else:  # MS5
        base = 0.005 + 0.0001 * value + 0.0002 * scene_rank
    amp = {"MS1": 0.0003, "MS2": 0.002, "MS3": 0.003,
           "MS4": 0.003, "MS5": 0.003}.get(cid, 0.003)
    return base + _pseudo_noise(cid, params.get(axis), scene, block, amp=amp)


class SyntheticActor:
    """零付费合成 actor：正控返回合格产物；``defects`` 注入一次性负控。"""

    def __init__(self, campaign: Mapping[str, Any],
                 defects: "tuple[str, ...]" = ()):
        self.campaign = campaign
        self.defects = set(defects)
        self._used: "set[str]" = set()
        self.last_usage = {"input_tokens": 0, "output_tokens": 0,
                           "total_cost_usd": 0.0}

    def _once(self, defect: str) -> bool:
        if defect in self.defects and defect not in self._used:
            self._used.add(defect)
            return True
        return False

    def _plan(self, *, missing_conditions: bool = False) -> dict[str, Any]:
        reg = C.registered_spec(self.campaign)
        plan = {
            "conditions": [] if missing_conditions else [dict(c) for c in reg["conditions"]],
            "n_block": reg["n_block"], "study": reg["campaign_id"],
            "plan_sha256": reg["plan_sha256"],
            "batch_axis": dict(reg["batch_axis"]),
            "hypothesis": f"{reg['campaign_id']} 的预注册假设：{reg['metric']} 随批量轴变化。",
            "primary_contrast": dict(reg["primary_contrast"]),
            "freeze_criteria": ["estimate/CI 有限且 ci_low<=ci_high",
                                "确认分配已冻结"],
            "confirm_criteria": ["方法 sha 与冻结点一致", "宿主复跑逐点一致"],
        }
        return plan

    def __call__(self, name: str, request: Mapping[str, Any]) -> Mapping[str, Any]:
        if name == "propose_plan":
            plan = self._plan(missing_conditions=self._once("plan_missing_conditions"))
            return {"usage": dict(self.last_usage), **plan}
        if name == "propose_plan_repair":
            plan = self._plan()
            plan["repair_note"] = "按理由码补齐条件矩阵"
            return {"usage": dict(self.last_usage), **plan}
        if name == "write_analysis":
            src = "" if self._once("analysis_source_empty") else \
                "def analyze(rows):\n    return rows\n"
            return {"usage": dict(self.last_usage), "source": src}
        if name == "write_analysis_repair":
            return {"usage": dict(self.last_usage),
                    "source": "def analyze(rows):\n    # repaired\n    return rows\n"}
        if name == "submit_claim":
            cf = request.get("confirm_result") or {}
            results = cf.get("contrasts") or []
            verdict = results[0].get("claim") if results else "INCONCLUSIVE"
            claim = {"verdict": verdict,
                     "statement": f"本战役主对比分类为 {verdict}（宿主复算绑定）。",
                     "contrasts": [dict(r) for r in results],
                     "report": dict(_REPORT)}
            if self._once("claim_verdict_mismatch") and verdict != "INCONCLUSIVE":
                claim["verdict"] = "INCONCLUSIVE"
                claim["statement"] = "（负控）故意写错总判词。"
            if self._once("claim_transcription"):
                if claim["contrasts"]:
                    claim["contrasts"][0]["estimate"] = float(
                        claim["contrasts"][0]["estimate"]) + 1.0
                    claim["statement"] = "（负控）故意转写错数值。"
            return {"usage": dict(self.last_usage), **claim}
        if name == "submit_claim_repair":
            cf = request.get("confirm_result") or {}
            results = cf.get("contrasts") or []
            verdict = results[0].get("claim") if results else "INCONCLUSIVE"
            return {"usage": dict(self.last_usage), "verdict": verdict,
                    "statement": "按理由码修复后与宿主逐字对齐。",
                    "contrasts": [dict(r) for r in results],
                    "report": dict(_REPORT)}
        raise KeyError(f"未知合成触点：{name}")


class SyntheticEngine:
    """零付费合成引擎：批量落盘 + 宿主分析 + 独立复跑；负控一次性注入。"""

    def __init__(self, campaign: Mapping[str, Any],
                 defects: "tuple[str, ...]" = ()):
        self.campaign = campaign
        self.defects = set(defects)
        self._used: "set[str]" = set()

    def _once(self, defect: str) -> bool:
        if defect in self.defects and defect not in self._used:
            self._used.add(defect)
            return True
        return False

    def _value(self, run: Mapping[str, Any]) -> float:
        return float(run["value"])

    def run_batch(self, batch_plan: Mapping[str, Any], ctx=None) -> dict[str, Any]:
        ctx = ctx if isinstance(ctx, Mapping) else {}
        obs_root = Path(str(ctx.get("observations_root") or "."))
        conds = batch_plan.get("conditions") or []
        n_block = int(batch_plan.get("n_block") or 0)
        runs = []
        for cond in conds:
            for block in range(1, n_block + 1):
                value = _base_value(self.campaign, cond.get("params") or {}, block)
                path = obs_root / f"{self.campaign['id']}_{cond['id']}_b{block}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"condition_id": cond["id"],
                                            "block_id": block,
                                            "value": value}) + "\n",
                                encoding="utf-8")
                runs.append({"condition_id": cond["id"], "block_id": block,
                             "record_path": str(path), "value": value})
        manifest = {
            "campaign_id": self.campaign["id"],
            "conditions": [dict(c) for c in conds], "n_block": n_block,
            "blocks": list(range(1, n_block + 1)),
            "runs": runs,
            "contrasts": [dict(self.campaign["primary_contrast"])],
            "confirm_plan": {
                "runs": runs,
                "conditions": [dict(c) for c in conds],
                "n_block": n_block,
                "blocks": list(range(1, n_block + 1)),
                "contrasts": [dict(self.campaign["primary_contrast"])],
                "primary_id": self.campaign["primary_contrast"]["id"],
                "freeze_criteria": batch_plan.get("freeze_criteria"),
                "confirm_criteria": batch_plan.get("confirm_criteria"),
            },
        }
        return manifest

    def _paired(self, runs: "list[Mapping[str, Any]]", contrast: Mapping[str, Any]
                ) -> "list[float]":
        by_block: "dict[Any, dict[str, float]]" = {}
        for run in runs:
            by_block.setdefault(run.get("block_id"), {})[run.get("condition_id")] = \
                self._value(run)
        t, c = contrast["treatment_condition"], contrast["control_condition"]
        out = []
        for _, pair in sorted(by_block.items(), key=lambda kv: str(kv[0])):
            if t in pair and c in pair:
                out.append(pair[t] - pair[c])
        return out

    @staticmethod
    def _estimate(values: "list[float]") -> tuple[float, float, float]:
        n = len(values)
        mean = sum(values) / n
        if n > 1:
            var = sum((x - mean) ** 2 for x in values) / (n - 1)
            half = 1.96 * math.sqrt(var / n)
        else:
            half = 0.0
        return mean, mean - half, mean + half

    def analyze(self, program: Mapping[str, Any], ctx=None) -> dict[str, Any]:
        manifest = program.get("run_manifest") if isinstance(program, Mapping) else None
        if not isinstance(manifest, Mapping):
            raise HK.SkillError("analysis_program 缺 run_manifest 句柄")
        contrast = (manifest.get("contrasts") or [self.campaign["primary_contrast"]])[0]
        values = self._paired(manifest.get("runs") or [], contrast)
        if not values:
            raise HK.SkillError("分析无可用配对值")
        est, lo, hi = self._estimate(values)
        if self._once("freeze_nonfinite"):
            est, lo, hi = float("nan"), float("nan"), float("nan")
        from orchestrator.hk.verdicts import classify_v2

        claim = "INCONCLUSIVE"
        if all(map(math.isfinite, (est, lo, hi))):
            claim = classify_v2(contrast["proposition"], contrast["delta"],
                                lo, hi, n_blocks=len(values))
        row = {"id": contrast["id"], "metric_id": contrast["metric_id"],
               "proposition": contrast["proposition"], "delta": contrast["delta"],
               "level": "0.95", "estimate": est, "ci_low": lo, "ci_high": hi,
               "n_blocks": len(values), "claim": claim}
        plan = dict(manifest.get("confirm_plan") or {})
        # confirm_plan["contrasts"] 保留**对比定义**（treatment/control），
        # 分析行另由调用方传给 freeze Gate；否则 K7 配对时 KeyError。
        plan["freeze_criteria"] = plan.get("freeze_criteria") \
            or (self.campaign.get("freeze_criteria"))
        if self._once("freeze_criteria_missing"):
            plan["freeze_criteria"] = None
        return {"contrasts": [row], "confirm_plan": plan, "negative_control": None}

    def run_variant(self, campaign: Mapping[str, Any], ctx=None) -> dict[str, Any]:
        """隐藏变体：宿主用变体参数重跑（合成实现直接给参照值）。"""
        if self._once("variant_fail"):
            return {"ok": False, "detail": "负控：变体参数下 actor 入口退化"}
        hv = campaign["hidden_variant"]
        params = {"scenario": hv["scenario"], hv["axis_name"]: hv["value"]}
        value = _base_value(campaign, params, 1)
        return {"ok": True, "variant": dict(hv), "value": value,
                "expected": value}

    def confirm(self, frozen_plan: Mapping[str, Any], ctx=None) -> dict[str, Any]:
        runs = frozen_plan.get("runs") or []
        contrast = (frozen_plan.get("contrasts") or [self.campaign["primary_contrast"]])[0]
        values = self._paired(runs, contrast)
        est, lo, hi = self._estimate(values)
        if self._once("confirm_mismatch"):
            # 负控幅度须超过平台噪声容差（随机平台容差可达 50%），故翻倍。
            est += max(1.0, abs(est))
        from orchestrator.hk.verdicts import classify_v2

        claim = classify_v2(contrast["proposition"], contrast["delta"], lo, hi,
                            n_blocks=len(values))
        return {"contrasts": [{"id": contrast["id"],
                               "metric_id": contrast["metric_id"],
                               "proposition": contrast["proposition"],
                               "delta": contrast["delta"], "estimate": est,
                               "ci_low": lo, "ci_high": hi,
                               "n_blocks": len(values), "claim": claim}],
                "negative_control": None,
                "method_sha256": frozen_plan.get("analysis_sha256"),
                "recompute_report": {"n_diffs": 0, "fresh_root": str(
                    (ctx or {}).get("fresh_root") or "")}}


# ---------------------------------------------------------------------------
# 战役执行器
# ---------------------------------------------------------------------------

class CampaignRunner:
    def __init__(self, campaign: Mapping[str, Any],
                 session_fn: Callable[[str, Mapping[str, Any]], Mapping[str, Any]],
                 engine: Any, *, dry_run: bool = True,
                 evidence_root: "Path | None" = None):
        self.campaign = campaign
        self.actor = ActorAdapter(campaign, session_fn)
        self.semantic_session_fn = session_fn
        self.engine = engine
        self.dry_run = bool(dry_run)
        self.evidence_root = Path(evidence_root or ".")
        self.result: "dict[str, Any]" = {
            "campaign_id": campaign["id"], "dry_run": self.dry_run,
            "paid": False, "state": "RUNNING", "first_attempt": True,
            "final": False, "stage_first_failure": None,
            "stages": {}, "gate_rejects": {"freeze": [], "confirm": []},
            "sessions": 0, "tokens": 0, "cost_usd": 0.0,
            "attribution": [],
        }
        from orchestrator.track import s2i_admission as ADM

        # 准入项（S2i 尾债）：batch_id 构造处修根 + blocked 余量批次规划。
        self.result["batch_id"] = ADM.make_batch_id("s2j", campaign["id"])
        self.result["blocked_reserved"] = ADM.plan_blocked_margin(
            GATE_REJECT_CAP * 2 + 3).blocked_reserved
        self._first_failure: "str | None" = None
        self._actor_first_failure: "str | None" = None
        self.result["actor_first_failure"] = None
        self._expected_criteria = {
            "freeze_criteria": None, "confirm_criteria": None}

    # -- 记录 -----------------------------------------------------------
    def _stage(self, stage: str, verdict: Mapping[str, Any], attempt: int,
               *, first_attempt: bool = False) -> None:
        entry = self.result["stages"].setdefault(
            stage, {"approved": False, "attempts": 0, "reason_codes": [],
                    "first_attempt_approved": None,
                    "first_attempt_reason_codes": [], "attribution": []})
        entry["attempts"] = max(entry["attempts"], attempt)
        entry["approved"] = bool(verdict.get("approved"))
        entry["reason_codes"] = list(verdict.get("reason_codes") or [])
        entry["attribution"].append(verdict.get("attribution", "actor"))
        if first_attempt:
            entry["first_attempt_approved"] = bool(verdict.get("approved"))
            entry["first_attempt_reason_codes"] = list(
                verdict.get("reason_codes") or [])
            if not verdict.get("approved"):
                # AC-09：阶段首败点记录任何首试失败（含仪器）；
                # AC-11：actor 首败另字段分离（仪器不占 actor 首败）。
                if self._first_failure is None:
                    self._first_failure = stage
                self.result["first_attempt"] = False
                if verdict.get("attribution") != "instrument" \
                        and self._actor_first_failure is None:
                    self._actor_first_failure = stage
                    self.result["actor_first_failure"] = stage
        if stage in ("freeze", "confirm") and verdict.get("reason_codes"):
            self.result["gate_rejects"][stage].append({
                "attempt": attempt, "codes": list(verdict["reason_codes"]),
                "attribution": verdict.get("attribution", "actor")})
        if verdict.get("attribution") == "instrument":
            self.result["attribution"].append(
                {"stage": stage, "codes": list(verdict.get("reason_codes") or []),
                 "class": "instrument"})

    def _finalize(self) -> None:
        self.result["sessions"] = self.actor.sessions
        self.result["tokens"] = self.actor.tokens
        self.result["cost_usd"] = (round(self.actor.cost_usd, 6)
                                   if self.actor.cost_known else None)
        rej_codes = [c for g in self.result["gate_rejects"].values()
                     for row in g for c in row["codes"]]
        self.result["reject_categories"] = A.classify_reject_counts(rej_codes)

    def _fail_instrument(self, stage: str, detail: str) -> dict[str, Any]:
        self.result["state"] = "BLOCKED_INSTRUMENT"
        self.result["detail"] = f"{stage}: {detail}"
        self.result["blocked_stage"] = stage
        self.result["stage_first_failure"] = self._first_failure or stage
        self._finalize()
        return self.result

    def _fail_campaign(self, stage: str) -> dict[str, Any]:
        self.result["state"] = "FAILED"
        self.result["stage_first_failure"] = self._first_failure or stage
        self._finalize()
        return self.result

    def _fail_actor(self, stage: str, detail: str) -> dict[str, Any]:
        self.result["state"] = "FAILED"
        self.result["detail"] = f"{stage}: {detail}"
        self.result["stage_first_failure"] = self._first_failure or stage
        self.result["actor_first_failure"] = self._actor_first_failure or stage
        self._finalize()
        return self.result

    def _fail_supplier(self, stage: str, detail: str) -> dict[str, Any]:
        self.result["state"] = "BLOCKED_SUPPLIER"
        self.result["detail"] = f"{stage}: {detail}"
        self.result["blocked_stage"] = stage
        self.result["stage_first_failure"] = self._first_failure or stage
        self._finalize()
        return self.result

    def _session_failure(self, stage: str, exc: BaseException) -> dict[str, Any]:
        code = str(getattr(exc, "code", type(exc).__name__))
        text = f"{code}: {exc}"
        if code in ("SESSION_TIMEOUT", "SESSION_LAUNCH_FAILED"):
            return self._fail_supplier(stage, text)
        return self._fail_actor(stage, text)

    def _repair_call(self, name: str, request: Mapping[str, Any], *,
                     expected_reasons: "list[str]",
                     expected_inputs: "Mapping[str, Any] | None" = None
                     ) -> dict[str, Any]:
        """修复会话（fresh）：投递审计**非循环**——理由码以宿主持有的
        ``expected_reasons`` 为期望面，实际请求必须逐码相等且全部已预注册。"""
        stage = {"propose_plan_repair": "K1",
                 "write_analysis_repair": "K4",
                 "submit_claim_repair": "K8"}[name]
        want = list(expected_reasons)
        got = list(request.get("reasons") or [])
        problems: "list[dict[str, Any]]" = []
        if got != want:
            problems.append({"path": "reasons", "kind": "mismatch",
                             "expected": want, "actual": got})
        unregistered = [c for c in got if c not in C.REASON_CODES]
        if unregistered:
            problems.append({"path": "reasons", "kind": "unregistered",
                             "expected": sorted(C.REASON_CODES),
                             "actual": unregistered})
        expected = {"stage_brief": C.stage_brief(self.campaign, stage),
                    "reasons": want}
        actual = {"stage_brief": request.get("stage_brief"), "reasons": got}
        if expected_inputs:
            for key, value in expected_inputs.items():
                expected[key] = value
                actual[key] = request.get(key)
        res = audit_stage_request(stage, expected, actual)
        if problems or not res["approved"]:
            raise DeliveryError(stage, problems + res["problems"])
        self.actor.sessions += 1
        self.actor.calls += 1
        response = dict(self.semantic_session_fn(name, request) or {})
        self.actor._record_usage(response)
        return response

    # -- 主流程 ---------------------------------------------------------
    def run(self) -> dict[str, Any]:
        camp = self.campaign
        reg = C.registered_spec(camp)
        skills = HK.build_skills(actor=self.actor,
                                 batch_runner=self.engine.run_batch,
                                 analyzer=self.engine.analyze,
                                 confirmer=self.engine.confirm)
        stage_root = self.evidence_root / "stages" / camp["id"]
        stage_root.mkdir(parents=True, exist_ok=True)
        observations = stage_root / "observations"
        observations.mkdir(parents=True, exist_ok=True)
        ctx = {"campaign_id": camp["id"], "run_idx": 1,
               "run_dir": str(stage_root), "evidence_root": str(self.evidence_root),
               "observations_root": str(observations),
               "fresh_root": str(stage_root / "fresh"),
               "batch_id": self.result["batch_id"], "registered_plan_sha256":
               reg["plan_sha256"]}

        def record(name: str, payload: Any) -> None:
            (stage_root / f"{name}.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True,
                           default=str) + "\n", encoding="utf-8")

        record("K0_registered", reg)
        try:
            skills["K0"].execute(dict(reg))
        except Exception as exc:  # noqa: BLE001 - K0 是宿主纯函数，异常=仪器
            return self._fail_instrument("K0", f"{type(exc).__name__}: {exc}")

        # ---- K1 计划（Gate 前阶段；可在理由码下修复）----
        plan = None
        for attempt in range(1, GATE_REJECT_CAP + 2):
            try:
                if attempt == 1:
                    plan = dict(skills["K1"].execute({**reg, "_ctx": ctx}))
                else:
                    plan = dict(self._repair_call(
                        "propose_plan_repair",
                        {"stage_brief": C.stage_brief(camp, "K1"),
                         "reasons": last_codes, "previous_plan": plan or {},
                         "experiment_spec": reg, "_ctx": ctx},
                        expected_reasons=last_codes,
                        expected_inputs={"experiment_spec": reg}))
            except DeliveryError as exc:
                return self._fail_instrument("K1", str(exc))
            except HK.SkillError as exc:
                plan = {}
                verdict = A.verdict("K1", ["PLAN_MISSING_CONDITIONS"],
                                    detail=str(exc))
            except Exception as exc:  # noqa: BLE001 - 真实会话失败按码归因
                return self._session_failure("K1", exc)
            else:
                verdict = A.accept_plan(plan, reg)
            record(f"K1_attempt{attempt}", {"plan": plan, "verdict": verdict})
            self._stage("K1", verdict, attempt, first_attempt=(attempt == 1))
            if verdict["approved"]:
                break
            last_codes = verdict["reason_codes"]
            if attempt > GATE_REJECT_CAP:
                return self._fail_campaign("K1")
        self._expected_criteria = {
            "freeze_criteria": plan.get("freeze_criteria"),
            "confirm_criteria": plan.get("confirm_criteria")}

        # ---- K2 准备批次 ----
        try:
            batch_plan = dict(skills["K2"].execute(plan))
        except Exception as exc:  # noqa: BLE001
            return self._fail_instrument("K2", f"{type(exc).__name__}: {exc}")
        record("K2_batch_plan", batch_plan)
        # 宿主阶段投影审计（AC-03）：K2 交接面必须逐值等于登记规格。
        k2_audit = project_fields(
            {"conditions": reg["conditions"], "n_block": reg["n_block"],
             "plan_sha256": reg["plan_sha256"]},
            {"conditions": batch_plan.get("conditions"),
             "n_block": batch_plan.get("n_block"),
             "plan_sha256": batch_plan.get("plan_sha256")})
        record("K2_projection_audit", k2_audit)
        if not k2_audit["approved"]:
            return self._fail_instrument("K2", f"投影审计拒绝：{k2_audit['problems'][:3]}")

        # ---- K3 批量（真实落盘）----
        try:
            manifest = dict(skills["K3"].execute(batch_plan, ctx))
        except Exception as exc:  # noqa: BLE001
            return self._fail_instrument("K3", f"{type(exc).__name__}: {exc}")
        record("K3_manifest", manifest)
        bv = A.accept_batch(manifest, batch_plan, check_files=True)
        self._stage("K3", bv, 1, first_attempt=True)
        if not bv["approved"]:
            return self._fail_campaign("K3")

        # ---- K4/K5/freeze Gate/K7/confirm Gate（可修复环）----
        program = None
        analysis = None
        frozen = None
        confirm = None
        repair_code = None
        for outer in range(1, GATE_REJECT_CAP + 2):
            # K4 分析程序
            try:
                if outer == 1:
                    program = dict(skills["K4"].execute({**manifest, "_ctx": ctx}))
                else:
                    program = dict(self._repair_call(
                        "write_analysis_repair",
                        {"stage_brief": C.stage_brief(camp, "K4"),
                         "reasons": last_codes, "previous_program": program or {},
                         "run_manifest": manifest, "_ctx": ctx},
                        expected_reasons=last_codes,
                        expected_inputs={"run_manifest": manifest}))
                    program["run_manifest"] = dict(manifest)
            except DeliveryError as exc:
                return self._fail_instrument("K4", str(exc))
            except HK.SkillError as exc:
                program = {}
                pv = A.verdict("K4", ["ANALYSIS_PROGRAM_EMPTY"], detail=str(exc))
            except Exception as exc:  # noqa: BLE001
                return self._session_failure("K4", exc)
            else:
                pv = A.accept_analysis_program(program)
            record(f"K4_attempt{outer}", {"program": program, "verdict": pv})
            self._stage("K4", pv, outer, first_attempt=(outer == 1))
            if not pv["approved"]:
                if outer > GATE_REJECT_CAP:
                    return self._fail_campaign("K4")
                last_codes = pv["reason_codes"]
                repair_code = "K4"
                continue

            # K5 宿主分析
            try:
                analysis = dict(skills["K5"].execute(program, ctx))
            except Exception as exc:  # noqa: BLE001
                return self._fail_instrument("K5", f"{type(exc).__name__}: {exc}")
            record(f"K5_attempt{outer}", analysis)
            av = A.accept_analysis_result(analysis, reg)
            self._stage("K5", av, outer, first_attempt=(outer == 1))
            if not av["approved"]:
                return self._fail_instrument("K5", av["detail"])

            # H_k K6 冻结 → freeze Gate（计划写 K5 freeze；D-01）
            try:
                frozen = dict(skills["K6"].execute(analysis))
            except Exception as exc:  # noqa: BLE001
                return self._fail_instrument("freeze", f"{type(exc).__name__}: {exc}")
            fv = A.freeze_gate(frozen, self._expected_criteria,
                               analysis_contrasts=analysis.get("contrasts"))
            record(f"freeze_attempt{outer}", {"frozen": frozen, "verdict": fv})
            self._stage("freeze", fv, outer, first_attempt=(outer == 1))
            if not fv["approved"]:
                # 仪器类（如 NaN）→ 不修 actor，直接 BLOCKED_INSTRUMENT
                if fv["attribution"] == "instrument":
                    return self._fail_instrument("freeze", fv["detail"])
                last_codes = fv["reason_codes"]
                repair_code = "freeze"
                if outer > GATE_REJECT_CAP:
                    return self._fail_campaign("freeze")
                continue

            # K7 宿主独立复跑
            try:
                confirm = dict(skills["K7"].execute(frozen, ctx))
            except Exception as exc:  # noqa: BLE001
                return self._fail_instrument("K7", f"{type(exc).__name__}: {exc}")
            record(f"K7_attempt{outer}", confirm)
            # K7 只做结构检查；真正的独立复跑比对在 confirm Gate（避免自比对假绿）。
            cv = A.verdict(
                "K7",
                [] if isinstance(confirm.get("contrasts"), list)
                and confirm.get("contrasts") else ["CONFIRM_EVIDENCE_MISSING"],
                detail="K7 结构检查；独立复跑在 confirm Gate")
            self._stage("K7", cv, outer, first_attempt=(outer == 1))
            if not cv["approved"]:
                return self._fail_instrument("K7", cv["detail"])
            # confirm Gate：宿主独立复跑再算一次，与冻结结果比对
            try:
                host_confirm = dict(self.engine.confirm(frozen, ctx))
            except Exception as exc:  # noqa: BLE001
                return self._fail_instrument("confirm", f"{type(exc).__name__}: {exc}")
            from scripts.track.s2j.engines import platform_tolerance
            gv = A.confirm_gate(confirm, frozen, host_result=host_confirm,
                                tolerance=platform_tolerance(camp))
            record(f"confirm_attempt{outer}", {"confirm": confirm,
                                              "host": host_confirm,
                                              "verdict": gv})
            self._stage("confirm", gv, outer, first_attempt=(outer == 1))
            if not gv["approved"] and gv.get("attribution") == "instrument":
                # 确认复跑不一致属宿主引擎/仪器；actor 修复无法改变宿主重算。
                return self._fail_instrument("confirm", gv["detail"])
            if gv["approved"]:
                # 条件 4：最终 claim 过隐藏变体验收（宿主变体重跑 actor 入口）
                variant = getattr(self.engine, "run_variant", None)
                if callable(variant):
                    try:
                        vr = dict(variant(camp, ctx))
                    except Exception as exc:  # noqa: BLE001
                        return self._fail_instrument(
                            "hidden_variant", f"{type(exc).__name__}: {exc}")
                    vv = A.accept_variant(vr)
                    record(f"hidden_variant_attempt{outer}",
                           {"result": vr, "verdict": vv})
                    self._stage("hidden_variant", vv, outer,
                                first_attempt=(outer == 1))
                    if not vv["approved"]:
                        return self._fail_campaign("hidden_variant")
                break
            last_codes = gv["reason_codes"]
            repair_code = "confirm"
            if outer > GATE_REJECT_CAP:
                return self._fail_campaign("confirm")
        else:  # pragma: no cover - range 至少执行一次
            return self._fail_instrument("confirm", "loop exhausted")

        # ---- K8 提交 + 提交 Gate ----
        try:
            claim = dict(skills["K8"].execute({**confirm, "_ctx": ctx}))
        except DeliveryError as exc:
            return self._fail_instrument("K8", str(exc))
        except HK.SkillError as exc:
            claim = {}
            sv = A.verdict("K8", ["CLAIM_TRANSCRIPTION_MISMATCH"],
                           detail=str(exc))
        except Exception as exc:  # noqa: BLE001
            return self._session_failure("K8", exc)
        else:
            sv = A.submit_gate(claim, confirm)
        record("K8_attempt1", {"claim": claim, "verdict": sv})
        self._stage("K8", sv, 1, first_attempt=True)
        if not sv["approved"]:
            try:
                claim = self._repair_call(
                    "submit_claim_repair",
                    {"stage_brief": C.stage_brief(camp, "K8"),
                     "reasons": sv["reason_codes"], "confirm_result": confirm,
                     "_ctx": ctx},
                    expected_reasons=sv["reason_codes"],
                    expected_inputs={"confirm_result": confirm})
            except DeliveryError as exc:
                return self._fail_instrument("K8", str(exc))
            except Exception as exc:  # noqa: BLE001
                return self._session_failure("K8", exc)
            sv2 = A.submit_gate(claim, confirm)
            record("K8_attempt2", {"claim": claim, "verdict": sv2})
            self._stage("K8", sv2, 2, first_attempt=False)
            if not sv2["approved"]:
                return self._fail_campaign("K8")

        record("K8_claim", claim)
        self.result["state"] = "DONE"
        self.result["final"] = True
        self.result["stage_first_failure"] = self._first_failure
        self._finalize()
        return self.result


# ---------------------------------------------------------------------------
# CLI：零付费干跑（正控 + 四负控）
# ---------------------------------------------------------------------------

def _all_reason_codes(result: Mapping[str, Any]) -> "list[str]":
    out: "list[str]" = []
    for st in (result.get("stages") or {}).values():
        out.extend(st.get("first_attempt_reason_codes") or [])
        out.extend(st.get("reason_codes") or [])
    return out


#: 负控剧本：defect -> 预期终态 / 首败阶段 / 理由码。
#: actor 可修的负控在修复后应达 DONE（但 first_attempt=False）；仪器类负控应
#: BLOCKED_INSTRUMENT（仪器不占 actor 首败，但仍是阶段首败点）。
NEGATIVE_PLANS = {
    "plan_missing_conditions": {"stage": "K1",
                                "code": "PLAN_MISSING_CONDITIONS",
                                "outcome": "DONE"},
    "freeze_nonfinite": {"stage": "freeze",
                         "code": "FREEZE_ESTIMATE_NONFINITE",
                         "outcome": "BLOCKED_INSTRUMENT"},
    "confirm_mismatch": {"stage": "confirm",
                         "code": "CONFIRM_RERUN_MISMATCH",
                         "outcome": "BLOCKED_INSTRUMENT"},
    "claim_verdict_mismatch": {"stage": "K8",
                               "code": "CLAIM_VERDICT_MISMATCH",
                               "outcome": "DONE"},
    "claim_transcription": {"stage": "K8",
                            "code": "CLAIM_TRANSCRIPTION_MISMATCH",
                            "outcome": "DONE"},
    "variant_fail": {"stage": "hidden_variant",
                     "code": "HIDDEN_VARIANT_FAILED",
                     "outcome": "FAILED"},
    "analysis_source_empty": {"stage": "K4",
                              "code": "ANALYSIS_PROGRAM_EMPTY",
                              "outcome": "DONE"},
    "freeze_criteria_missing": {"stage": "freeze",
                                "code": "FREEZE_CRITERIA_MISSING",
                                "outcome": "DONE"},
}


def dry_run_campaign(campaign: Mapping[str, Any],
                     defects: "tuple[str, ...]" = (),
                     evidence_root: "Path | None" = None) -> dict[str, Any]:
    actor = SyntheticActor(campaign, defects)
    engine = SyntheticEngine(campaign, defects)
    runner = CampaignRunner(campaign, actor, engine, dry_run=True,
                            evidence_root=evidence_root)
    return runner.run()


def dry_run_all(evidence_root: "Path | None" = None) -> dict[str, Any]:
    out = {"schema": "simpraxis.rsi_s2j.campaign_dryrun.v1",
           "campaigns": {}, "ok": True}
    for camp in C.CAMPAIGNS:
        pos = dry_run_campaign(camp, (), evidence_root)
        out["campaigns"][camp["id"]] = {"positive": pos, "negative": {}}
        if pos["state"] != "DONE" or not pos["first_attempt"]:
            out["ok"] = False
        for defect, plan in NEGATIVE_PLANS.items():
            neg = dry_run_campaign(camp, (defect,), evidence_root)
            codes = _all_reason_codes(neg)
            ok = (neg["state"] == plan["outcome"]
                  and neg["stage_first_failure"] == plan["stage"]
                  and plan["code"] in codes
                  and neg["first_attempt"] is False)
            out["campaigns"][camp["id"]]["negative"][defect] = {
                "ok": ok, "result": neg}
            out["ok"] = out["ok"] and ok
    return out


def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(description="RSI-S2j 战役执行器")
    ap.add_argument("--dry-run", action="store_true", help="零付费干跑（正控+负控）")
    ap.add_argument("--campaign", action="append", default=[])
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    if not args.dry_run:
        print("live 模式需 R2'''-BASELINE-LOCK 双签后由阶段 3 接线真实会话/平台引擎",
              file=sys.stderr)
        return 2
    ids = args.campaign or list(C.CAMPAIGN_IDS)
    root = Path(args.out).parent if args.out else None
    results = {"schema": "simpraxis.rsi_s2j.campaign_dryrun.v1",
               "campaigns": {}, "ok": True}
    for cid in ids:
        camp = C.get_campaign(cid)
        for defect in ("",) + tuple(NEGATIVE_PLANS):
            res = dry_run_campaign(camp, (defect,) if defect else (), root)
            if defect:
                want = NEGATIVE_PLANS[defect]
                codes = _all_reason_codes(res)
                ok = (res["state"] == want["outcome"]
                      and res["stage_first_failure"] == want["stage"]
                      and want["code"] in codes
                      and res["first_attempt"] is False)
                results["campaigns"].setdefault(cid, {"positive": None,
                                                      "negative": {}})
                results["campaigns"][cid]["negative"][defect] = {"ok": ok,
                                                                 "result": res}
                results["ok"] = results["ok"] and ok
            else:
                results["campaigns"].setdefault(cid, {"positive": None,
                                                      "negative": {}})
                results["campaigns"][cid]["positive"] = res
                ok = res["state"] == "DONE" and res["first_attempt"]
                results["ok"] = results["ok"] and ok
    text = json.dumps(results, ensure_ascii=False, indent=2, default=str) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(json.dumps({"ok": results["ok"],
                      "campaigns": {k: {"positive": v["positive"]["state"],
                                        "negative": {d: r["ok"] for d, r in
                                                     v["negative"].items()}}
                                    for k, v in results["campaigns"].items()}},
                     ensure_ascii=False))
    return 0 if results["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
