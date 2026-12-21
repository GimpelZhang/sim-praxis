"""研究结论 → 知识候选的确定性提取器（SimPraxis 1.1 E 批 Track-2，0 模型会话）。

* 输入：研究单结果包 ``result.json``（``simpraxis.product.live_result.v1``）+
  ``intake.json``（任务号/原话）与可选证据目录；**只读**，不改写研究单原 result。
* 输出：沿用现有候选 schema（与 ``live_service._validate_result_summary`` 产出的
  doc 候选同构：id/kind/title/problem/approach/applicable_conditions/
  failed_attempts/limitations/content/entry/files/evidence_refs/
  candidate_version_digest），并显式携带六字段：
    结论 / 适用条件 / 局限 / 证据 / 拟入库范围 / 来源。
* 契约 v2：研究单默认生成候选（宿主确定性提取）；历史研究单
  ``signoff_required=false`` 为机制事实，不改写其 result。
* 全流程无网络、无模型、无随机性：同一输入逐字节同一输出。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Mapping

from orchestrator.product.errors import ProductError

EXTRACTOR_VERSION = "simpraxis.product.research_extract.v1"
EXTRACTION_SCHEMA = "simpraxis.product.research_candidate_extraction.v1"
TARGET_SCOPE_TEXT = (
    "仅本条所选版本写入私有知识库（private_kb）；不授权 Git 外发、公开、"
    "再分发或后续新版本；不包含研究单隐藏输入或未经验证的声明。")
_LIVE_SCHEMA = "simpraxis.product.live_result.v1"


def canon(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def candidate_version_digest(cand: Mapping[str, Any]) -> str:
    """与 live_service 候选版本摘要同构（排除候选摘要本身）。"""
    files = []
    for f in cand.get("files") or []:
        files.append({"relpath": f.get("relpath"),
                      "sha256": f.get("sha256"),
                      "text_sha256": sha_text(str(
                          f.get("text", f.get("content", ""))))})
    body = {
        "id": cand.get("id"), "title": cand.get("title"),
        "problem": cand.get("problem"), "approach": cand.get("approach"),
        "applicable_conditions": cand.get("applicable_conditions"),
        "failed_attempts": cand.get("failed_attempts"),
        "limitations": cand.get("limitations"),
        "content": cand.get("content", ""),
        "entry": cand.get("entry", ""), "files": files,
    }
    return sha_text(canon(body))


def _sentences(text: str) -> "list[str]":
    parts = re.split(r"(?<=[。；;!?！？])\s*|\n+", text or "")
    return [p.strip() for p in parts if p.strip()]


def _extract_scope_sentence(answer: str) -> str:
    """从结论正文确定性抽取范围/适用条件句（优先含范围标记的句子）。"""
    sents = _sentences(answer)
    markers = ("在本", "在固定", "在冻结", "在本轮", "网格内", "工作区内",
               "范围内", "仅限", "仅覆盖", "本轮")
    for s in sents:
        if any(m in s for m in markers) and len(s) >= 12:
            return s
    if sents:
        return sents[0]
    return "见研究单原话与结果包范围说明。"


def _failed_key_lines(key_values: Mapping[str, Any]) -> "list[str]":
    """从 key_values 自动摘取负结果/失败条件条目（确定性排序）。"""
    out: list[str] = []
    for k in sorted(key_values):
        v = key_values[k]
        if isinstance(v, (dict, list)):
            vs = json.dumps(v, ensure_ascii=False, sort_keys=True)
        else:
            vs = str(v)
        kl = str(k).lower()
        vl = vs.lower()
        picked = (
            kl.startswith("c_") and re.search(r"\b0/\d+", vs) is not None
        ) or any(t in kl for t in ("fail", "fallen", "failure", "all_failed",
                                   "robustness_claim", "delta_success_rate"))
        if not picked and re.search(r"(^|[^0-9])(0/\d+)", vs):
            picked = True
        if not picked and ("失败" in vs or "not_in_zone" in vl
                           or "no_contact" in vl):
            picked = True
        if picked:
            if len(vs) > 240:
                vs = vs[:237] + "…"
            out.append(f"{k}: {vs}")
    return out[:16]


def _evidence_summary(result: Mapping[str, Any],
                      intake: Mapping[str, Any] | None,
                      evidence_dir: Path | None,
                      result_path: Path,
                      intake_path: Path | None) -> dict[str, Any]:
    checks = list(result.get("checks") or [])
    checks_ok = sum(1 for c in checks if isinstance(c, Mapping) and c.get("ok"))
    verdict = result.get("verdict") or {}
    evidence_items: list[dict[str, Any]] = []
    if isinstance(verdict, Mapping) and verdict.get("checks"):
        vchecks = list(verdict.get("checks") or [])
        vok = sum(1 for c in vchecks if isinstance(c, Mapping) and c.get("ok"))
    else:
        vok = checks_ok
        vchecks = checks
    evidence_items.append({
        "kind": "result", "name": result_path.name,
        "bytes": result_path.stat().st_size,
        "sha256": sha_file(result_path),
        "note": "研究单原始结果包（只读来源，未改写）"})
    if intake_path and intake_path.is_file():
        evidence_items.append({
            "kind": "intake", "name": intake_path.name,
            "bytes": intake_path.stat().st_size,
            "sha256": sha_file(intake_path), "note": "接单原话与任务号快照"})
    media = []
    for i, m in enumerate(result.get("media") or []):
        if not isinstance(m, Mapping):
            continue
        media.append({
            "index": i, "kind": str(m.get("kind", "image")),
            "source_rel": str(m.get("source_rel", "")),
            "path": str(m.get("path", "")),
            "bytes": m.get("bytes"),
            "sha256": str(m.get("sha256", "")),
            "caption": str(m.get("caption", "")),
        })
        evidence_items.append({
            "kind": f"media:{m.get('kind', 'image')}",
            "name": str(m.get("source_rel") or Path(str(m.get("path", ""))).name),
            "bytes": m.get("bytes"), "sha256": str(m.get("sha256", "")),
            "note": str(m.get("caption", ""))[:160]})
    ev_files: list[dict[str, Any]] = []
    if evidence_dir is not None and evidence_dir.is_dir():
        for rel in ("intake.json", "gate1_card_sent.json",
                    "result_card_sent.json"):
            p = evidence_dir / rel
            if p.is_file() and not p.is_symlink():
                item = {"kind": "evidence_file", "name": rel,
                        "bytes": p.stat().st_size, "sha256": sha_file(p),
                        "note": "证据目录文件"}
                ev_files.append(item)
                evidence_items.append(item)
    return {
        "checks_total": len(checks), "checks_ok": checks_ok,
        "verdict_checks_total": len(vchecks), "verdict_checks_ok": vok,
        "verdict_accepted": bool(verdict.get("accepted")) if isinstance(
            verdict, Mapping) else None,
        "media": media, "files": ev_files, "items": evidence_items,
    }


def extract_research_candidates(*, result: Mapping[str, Any],
                                intake: Mapping[str, Any] | None,
                                result_path: "str | Path",
                                intake_path: "str | Path | None" = None,
                                evidence_dir: "str | Path | None" = None,
                                label: str = "") -> dict[str, Any]:
    """从一份研究单 result/intake 生成一个研究结论候选（六字段，确定性）。"""
    if not isinstance(result, Mapping) or result.get("schema") != _LIVE_SCHEMA:
        raise ProductError("RESEARCH_SOURCE_SCHEMA",
                           f"结果包 schema 必须为 {_LIVE_SCHEMA}")
    status = str(result.get("status", ""))
    if status not in ("accepted", "success"):
        raise ProductError("RESEARCH_SOURCE_NOT_ACCEPTED",
                           f"只从已验收结果提取（status={status!r}）")
    task_id = str(result.get("task_id") or "")
    if not task_id:
        raise ProductError("RESEARCH_SOURCE_TASK_ID", "结果包缺 task_id")
    answer = str(result.get("answer") or "").strip()
    headline = str(result.get("headline") or "").strip()
    if not answer or not headline:
        raise ProductError("RESEARCH_SOURCE_EMPTY",
                           "结果包缺直接答案或 headline")
    rp = Path(result_path)
    if not rp.is_file():
        raise ProductError("RESEARCH_SOURCE_MISSING", str(rp))
    ip = Path(intake_path) if intake_path else None
    statement = ""
    if isinstance(intake, Mapping):
        understood = intake.get("understood") or {}
        if isinstance(understood, Mapping):
            statement = str(understood.get("statement") or "").strip()
    ev_dir = Path(evidence_dir) if evidence_dir else None
    key_values = dict(result.get("key_values") or {})
    limits = [str(x) for x in (result.get("limits") or [])]
    unknowns = [str(x) for x in (result.get("unknowns") or [])]
    ev = _evidence_summary(result, intake, ev_dir, rp, ip)
    failed_lines = _failed_key_lines(key_values)

    # 六字段
    conclusion_md = headline + "\n\n" + answer
    if key_values:
        conclusion_md += "\n\n### 关键数值\n" + "\n".join(
            f"- `{k}`: {json.dumps(key_values[k], ensure_ascii=False, sort_keys=True) if isinstance(key_values[k], (dict, list)) else key_values[k]}"
            for k in sorted(key_values))
    applicable = _extract_scope_sentence(answer)
    limitations_md = "\n".join(f"- {x}" for x in limits) or "- （结果包未列局限）"
    if unknowns:
        limitations_md += "\n\n未知项：\n" + "\n".join(f"- {x}" for x in unknowns)
    failed_text = ("\n".join(f"- {x}" for x in failed_lines)
                   if failed_lines else "本结果包 key_values 未给出显式负结果条目")
    evidence_md_lines = [
        f"- 原始研究结果包 `{rp.name}` sha256 `{ev['items'][0]['sha256']}`"
        f"（{rp.stat().st_size} B）",
        f"- 宿主校验：verdict.accepted={ev['verdict_accepted']}；"
        f"checks {ev['checks_ok']}/{ev['checks_total']}；"
        f"verdict checks {ev['verdict_checks_ok']}/{ev['verdict_checks_total']}",
    ]
    if ev["media"]:
        evidence_md_lines.append(
            f"- 媒体证据 {len(ev['media'])} 件（sha256 逐件见候选 evidence_refs）："
            + "；".join(
                f"{m['kind']} `{m['source_rel'] or Path(m['path']).name}` "
                f"`{m['sha256'][:12]}…`" for m in ev["media"]))
    if ev["files"]:
        evidence_md_lines.append(
            "- 证据目录文件：" + "；".join(
                f"`{f['name']}` sha256 `{f['sha256'][:12]}…`"
                for f in ev["files"]))
    evidence_md = "\n".join(evidence_md_lines)
    provenance = {
        "task_id": task_id,
        "statement": statement,
        "result_sha256": ev["items"][0]["sha256"],
        "engine_version": str(result.get("engine_version", "")),
        "finalized_utc": str(result.get("finalized_utc", "")),
        "extractor_version": EXTRACTOR_VERSION,
    }
    source_md = (
        f"- 任务 `{task_id}`（Track 2 研究单）；原话：{statement or '（未记录）'}\n"
        f"- 结果包 `result.json` sha256 `{provenance['result_sha256']}`；"
        f"引擎 `{provenance['engine_version']}`；"
        f"finalized_utc `{provenance['finalized_utc']}`\n"
        f"- 提取器 `{EXTRACTOR_VERSION}`（确定性、0 模型会话）；"
        "原始 result.json 未改写")
    label_clean = re.sub(r"[^A-Za-z0-9_.-]", "", str(label or "").lower())
    cid = f"research-{label_clean + '-' if label_clean else ''}{task_id}-conclusion"
    if len(cid) > 48:
        cid = cid[:48].rstrip("-._")
    title = headline if len(headline) <= 120 else headline[:117] + "…"
    problem = statement or f"研究任务 {task_id} 的结论是什么？"
    scope_sentence = (
        f"拟入库范围：{TARGET_SCOPE_TEXT}\n"
        f"来源：任务 {task_id}；结果包 sha256 "
        f"{provenance['result_sha256']}")
    content = (
        f"# {headline}\n\n"
        f"## 结论\n{conclusion_md}\n\n"
        f"## 适用条件\n{applicable}\n\n"
        f"## 局限\n{limitations_md}\n\n"
        f"## 失败尝试与负结果\n{failed_text}\n\n"
        f"## 证据\n{evidence_md}\n\n"
        f"## 拟入库范围\n{TARGET_SCOPE_TEXT}\n\n"
        f"## 来源\n{source_md}\n")
    evidence_refs = list(ev["items"])
    cand: dict[str, Any] = {
        "id": cid, "kind": "doc", "title": title,
        "problem": problem, "approach": headline,
        "applicable_conditions": applicable,
        "failed_attempts": failed_text,
        "limitations": "\n".join(f"- {x}" for x in limits),
        "content": content, "entry": "", "files": [],
        "evidence_refs": evidence_refs,
        "six_fields": {
            "结论": headline,
            "适用条件": applicable,
            "局限": limits,
            "证据": evidence_refs,
            "拟入库范围": TARGET_SCOPE_TEXT,
            "来源": provenance,
        },
        "evidence_summary": evidence_md,
        "provenance": source_md,
        "rights_visibility": {
            "rights": "私有签收候选（逐项授权后入私有 KB）",
            "visibility": "private", "scope": "private_kb",
        },
        "candidate_version_digest": "",
    }
    cand["candidate_version_digest"] = candidate_version_digest(cand)
    return {
        "schema": EXTRACTION_SCHEMA,
        "extractor_version": EXTRACTOR_VERSION,
        "extracted_utc": _now_iso(),
        "task_id": task_id,
        "label": label_clean,
        "source_result_path": str(rp),
        "source_result_sha256": ev["items"][0]["sha256"],
        "source_intake_path": str(ip) if ip else None,
        "source_evidence_dir": str(ev_dir) if ev_dir else None,
        "result_status": status,
        "signoff_required_original": (result.get("signoff") or {}).get(
            "required") if isinstance(result.get("signoff"), Mapping) else None,
        "candidates": [cand],
    }


def load_inputs(result_path: "str | Path",
                intake_path: "str | Path | None" = None) -> "tuple[dict, dict | None]":
    rp = Path(result_path)
    try:
        res = json.loads(rp.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ProductError("RESEARCH_SOURCE_UNREADABLE",
                           f"结果包不可读：{rp}（{exc}）") from None
    intake = None
    if intake_path:
        ip = Path(intake_path)
        try:
            intake = json.loads(ip.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ProductError("RESEARCH_SOURCE_UNREADABLE",
                               f"intake 不可读：{ip}（{exc}）") from None
    return res, intake


def attach_research_candidates_v2(contract: Mapping[str, Any],
                                  task: Mapping[str, Any],
                                  doc: Mapping[str, Any],
                                  *, result_path: "str | Path",
                                  intake_path: "str | Path | None" = None,
                                  evidence_dir: "str | Path | None" = None
                                  ) -> dict[str, Any] | None:
    """契约 v2：研究单默认生成候选（仅生成，不改写原 result/不自动签名）。

    仅当 ``contract_version >= 2`` 且任务为研究单（``signoff_required`` 为假）时生效；
    历史契约（无 contract_version 或 v1）保持原机制（signoff_required=false 不生成）。
    """
    try:
        ver = int(contract.get("contract_version", 1))
    except (TypeError, ValueError):
        ver = 1
    if ver < 2:
        return None
    if bool(contract.get("signoff_required")):
        return None
    res, intake = load_inputs(result_path, intake_path)
    extraction = extract_research_candidates(
        result=res, intake=intake, result_path=result_path,
        intake_path=intake_path, evidence_dir=evidence_dir,
        label=str(contract.get("research_label") or ""))
    docd = dict(doc)
    docd["research_candidate_extraction"] = {
        "schema": extraction["schema"],
        "extractor_version": extraction["extractor_version"],
        "contract_version": ver,
        "default_generate_candidates": True,
        "source_result_sha256": extraction["source_result_sha256"],
        "task_id": str(task.get("task_id", extraction["task_id"])),
    }
    docd["research_candidates"] = extraction["candidates"]
    return docd



def attach_research_candidates_in_memory(contract: Mapping[str, Any],
                                         task: Mapping[str, Any],
                                         doc: Mapping[str, Any], *,
                                         result_path: "str | Path",
                                         evidence_dir: "str | Path | None" = None
                                         ) -> dict[str, Any] | None:
    """契约 v2（引擎内路径）：对已验收 live_result doc 默认生成研究候选。

    仅当 contract_version>=2 且 signoff_required 为假时返回新 doc（副本，不改原
    result 文件）；历史契约返回 None（保持 signoff_required=false 机制事实）。
    """
    try:
        ver = int(contract.get("contract_version", 1))
    except (TypeError, ValueError):
        ver = 1
    if ver < 2 or bool(contract.get("signoff_required")):
        return None
    extraction = extract_research_candidates(
        result=doc,
        intake={"understood": {"statement": str(task.get("statement", ""))}},
        result_path=result_path, intake_path=None,
        evidence_dir=evidence_dir,
        label=str(contract.get("research_label") or ""))
    out = dict(doc)
    out["research_candidate_extraction"] = {
        "schema": extraction["schema"],
        "extractor_version": extraction["extractor_version"],
        "contract_version": ver,
        "default_generate_candidates": True,
        "source_result_sha256": extraction["source_result_sha256"],
        "task_id": str(task.get("task_id", extraction["task_id"])),
    }
    out["research_candidates"] = extraction["candidates"]
    return out

def main(argv: "list[str] | None" = None) -> int:
    ap = argparse.ArgumentParser(prog="orchestrator.product.research_extract")
    ap.add_argument("--result", required=True)
    ap.add_argument("--intake", default=None)
    ap.add_argument("--evidence-dir", default=None)
    ap.add_argument("--label", default="")
    ap.add_argument("--out-dir", default=None,
                    help="落盘提取产物目录（不改写来源）")
    ns = ap.parse_args(argv)
    res, intake = load_inputs(ns.result, ns.intake)
    out = extract_research_candidates(
        result=res, intake=intake, result_path=ns.result,
        intake_path=ns.intake, evidence_dir=ns.evidence_dir, label=ns.label)
    if ns.out_dir:
        d = Path(ns.out_dir)
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        p = d / "candidates.json"
        p.write_text(json.dumps(out, ensure_ascii=False, indent=2,
                                sort_keys=True) + "\n", encoding="utf-8")
        try:
            p.chmod(0o600)
        except OSError:
            pass
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
