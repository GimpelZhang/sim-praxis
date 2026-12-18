#!/usr/bin/env python3
"""RSI-S2-R2c 每轮评估与改进曲线（同一 25 checks，阈值不改；口径继承 Q34b，判词/停止规则按 Q34c spec）。

评估口径（与 Q34 closure 同构 + rev3 收紧，review A2-01..A2-04/B-17/B-18/B-21）：
- E1.recon_scenes_covered：5 个钉死场景各需 (a) runs/stage2/<scene>/twin_meta.json 中 scene_id==目录名、
  source_capture_sha256 属于该场景 PINNED_SCENES 专属 sha 集、交付 .usd/.usdz 实际文件 sha 与 meta 一致；
  (b) twin_assertions.json all_pass=true 且 assertions.usdz==meta.usdz_path；(c) runs/stage1/recon_coverage.json
  的该场景条目有非空 logs、has_posed_cameras=true、has_scene_graph=true。
- E1.ablations_covered：wo_agent 与 wo_adaptive_refinement 两消融名均在钉死场景有 reading。
- E2：由 rounds 的 round0/final 数值独立重算 checks；Q34b 新格式（schema simpraxis.s2r2b.loop_rounds.v1）必须带
  reference_parse 且与 LOCK locked_measurement_protocol 一致，并按工作会话实际 masks.npz/capture/rgb.png 重算 sha 核对；
  legacy Q34 格式仅允许证据根==Q34 根时通过。accepted round 须有存在 mask_path/rgb_path（Q34b 还须非空 diff）。
- E3：由逐表亲条目重算 functional/non-parametric（graph fingerprint 存在、互异、!=parent；diff_record 非空）；
  upstream 机制须 upstream_mechanism{executed,command(白名单),log_path,log_sha256,generated_files[],validator_outputs[]} 证据。
- FC-03：按 S.FC03_CONTRACT 校验 runs/stage1/<scene>/agent_contract.json（含与 session qa/model_requests.json 的 sha 核对、
  model_py/obj_review_files/upstream_deliver/evidence_files 全部存在且 sha 匹配）。
- failure_class_counts（去重）：FC-01/FC-02 按场景建成情况；FC-04/FC-05 按对应 check；FC-03 按契约。
- plateau_status：改进轮（round>=1，不含 round0）>=3 且最后两轮相对各自上一轮均无改善（e1_e4_passed_checks 不增、
  failed_checks 不降、failure_class_instances 不降）。
- 继承清单：_inherited_status 校验 runs/inherited_from_q34b.json 的 source/current sha 与修改登记。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.track.s2r2c import spec as S  # noqa: E402


def _load(p, default=None):
    p = Path(p)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _sha(p):
    p = Path(p)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def _scope_line_effective(entry: dict) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("status") != "signed":
        return False
    for k in ("id", "criterion", "substitution", "difference", "rationale"):
        if not str(entry.get(k) or "").strip():
            return False
    u = entry.get("user_signoff") or {}
    if u.get("verdict") != "APPROVE":
        return False
    for k in ("by", "at_iso", "quote", "quote_sha256"):
        if not u.get(k):
            return False
    return hashlib.sha256(str(u["quote"]).encode("utf-8")).hexdigest() == u["quote_sha256"]


def _pinned_shas_for(scene_id: str) -> set[str]:
    out = set()
    for v in S.PINNED_SCENES.values():
        for x in v:
            if x["scene_id"] != scene_id:
                continue
            for k in ("sha256", "zip_sha256", "mesh_sha256", "lowres_wide_sha256"):
                if x.get(k):
                    out.add(x[k])
    return out


def _pinned_sha_set():
    out = set()
    for v in S.PINNED_SCENES.values():
        for x in v:
            for k in ("sha256", "zip_sha256", "mesh_sha256", "lowres_wide_sha256"):
                if x.get(k):
                    out.add(x[k])
    return out


def _twin_dirs(root: Path):
    out = {}
    d = Path(root) / "runs/stage2"
    if d.is_dir():
        for sd in sorted(d.glob("*")):
            if (sd / "twin_meta.json").is_file():
                out[sd.name] = sd
    return out


def _scene_complete(root: Path, scene_id: str, cov_index: dict | None = None) -> bool:
    sd = Path(root) / "runs/stage2" / scene_id
    meta = _load(sd / "twin_meta.json")
    asrt = _load(sd / "twin_assertions.json")
    if not (meta and asrt and asrt.get("all_pass")):
        return False
    if meta.get("scene_id") != scene_id:
        return False
    if meta.get("source_capture_sha256") not in _pinned_shas_for(scene_id):
        return False
    # 交付 USD/USDZ 实际文件与 meta 声明 sha 一致
    usd_ok = False
    for key_path, key_sha in (("usdz_path", "usdz_sha256"), ("usd_path", "usd_sha256")):
        pp = meta.get(key_path)
        if pp and Path(pp).is_file() and meta.get(key_sha) == _sha(pp):
            usd_ok = True
    if not usd_ok:
        return False
    if asrt.get("usdz") != meta.get("usdz_path"):
        return False
    # stage1 证据（N5 口径：日志 + 已位姿相机 + scene graph）
    if cov_index is not None:
        e = cov_index.get(scene_id)
        if not e:
            return False
        if not (isinstance(e.get("logs"), list) and len(e["logs"]) > 0
                and e.get("has_posed_cameras") is True and e.get("has_scene_graph") is True):
            return False
    return True


def _recompute_e2(loop: dict) -> dict:
    """由 rounds 的 round0/final 数值独立重算 E2 checks（review B-01：不信任 summary 布尔）。"""
    rounds = loop.get("rounds") or []
    if not rounds:
        return {"accepted_modification_rounds_ge_2": False, "all_three_metrics_logged_per_round": False,
                "final_mask_iou_ge_0p85": False, "final_mean_local_difference_le_0p02": False,
                "mask_iou_reduction_ge_0p05": False, "final_psnr_ge_round0": False, "final_ssim_ge_round0": False,
                "_final": None, "_round0": None, "_accepted": 0}
    acc = [r for r in rounds if r.get("accepted")]
    final = acc[-1] if acc else rounds[-1]
    r0 = rounds[0]
    accepted = sum(1 for r in rounds if r.get("round", 0) > 0 and r.get("accepted"))
    logged = all(all(k in r and isinstance(r[k], (int, float)) for k in ("mask_iou", "psnr_db", "ssim"))
                 for r in rounds)
    return {
        "accepted_modification_rounds_ge_2": accepted >= 2,
        "all_three_metrics_logged_per_round": logged,
        "final_mask_iou_ge_0p85": float(final.get("mask_iou", 0.0)) >= 0.85,
        "final_mean_local_difference_le_0p02": float(final.get("local_difference", 1e9)) <= 0.02,
        "mask_iou_reduction_ge_0p05": (float(final.get("mask_iou", 0.0)) - float(r0.get("mask_iou", 0.0))) >= 0.05,
        "final_psnr_ge_round0": float(final.get("psnr_db", -1e9)) >= float(r0.get("psnr_db", 0.0)) - 1e-9,
        "final_ssim_ge_round0": float(final.get("ssim", -1e9)) >= float(r0.get("ssim", 0.0)) - 1e-9,
        "_final": final, "_round0": r0, "_accepted": accepted,
    }


def _inherited_unmodified(root: Path, rel: str) -> bool:
    """runs/inherited_from_q34b.json 标记该文件未修改（source_sha256==current_sha256 且 modified=false）。"""
    m = _load(Path(root) / "runs/inherited_from_q34b.json", {}) or {}
    cur = Path(root) / rel
    if not cur.is_file():
        return False
    cur_sha = _sha(cur)
    for e in m.get("files", []):
        if e.get("rel") == rel:
            return bool(e.get("modified") is False and e.get("source_sha256") == cur_sha == e.get("current_sha256"))
    return False


def _e2_reference_parse_ok(loop: dict, root) -> bool:
    """E2 参考解析/协议校验（review B-17/A2-02/B-24/B-25）：
    - legacy Q34 格式仅允许 Q34 根或 Q34b 根中被继承清单标记未修改的 Q34 baseline 文件；
    - Q34b 新格式必须与 LOCK 协议一致并按 Q34 只读会话（回退工作副本）实测参考文件 sha/分辨率。
    """
    if not loop or loop.get("scene_id") not in S.PINNED_SCENE_IDS or not loop.get("rounds"):
        return False
    try:
        is_q34_root = Path(root).resolve() == Path(S.Q34_ROOT).resolve()
    except Exception:  # noqa: BLE001
        is_q34_root = False
    legacy_schema = loop.get("schema") == "simpraxis.s2r2.loop_rounds.v1" or loop.get("optimizer") is None
    if legacy_schema and loop.get("schema") != "simpraxis.s2r2b.loop_rounds.v1":
        if is_q34_root:
            return True
        if _inherited_unmodified(Path(root), "runs/stage2/hope_scene_0000/loop_rounds.json"):
            return True
        return False
    if loop.get("schema") != "simpraxis.s2r2b.loop_rounds.v1":
        return False
    rp = loop.get("reference_parse") or {}
    proto = S.MEASUREMENT_PROTOCOL
    if not (rp.get("ref_mask_sha256") == proto["ref_mask_sha256"]
            and rp.get("ref_rgb_sha256") == proto["ref_rgb_sha256"]
            and list(rp.get("render_resolution", [])) == proto["render_resolution"]
            and rp.get("local_difference_impl") == "pieces(...,0.003)"):
        return False
    # 参考源优先 Q34 只读会话（LOCK 参考 sha 来源，review B-25），缺失才回退工作副本
    import numpy as np
    cands = [Path(S.Q34_ASSETS_ROOT) / "upstream/real2worlds2real/real2sim/sessions" / str(loop.get("scene_id")),
             Path(S.UPSTREAM_WORK) / "real2sim/sessions" / str(loop.get("scene_id"))]
    sess = next((c for c in cands if (c / "parsing/masks.npz").is_file()
                 and (c / "parsing/instances.json").is_file() and (c / "capture/rgb.png").is_file()
                 and (c / "parsing/geometry.npz").is_file()), None)
    if sess is None:
        return False
    masks = np.load(sess / "parsing/masks.npz")["masks"]
    inst = json.loads((sess / "parsing/instances.json").read_text(encoding="utf-8"))
    labels = [i.get("label") for i in inst]
    if loop.get("label") not in labels:
        return False
    ref = np.asarray(masks[labels.index(loop["label"])], bool)
    msha = hashlib.sha256(ref.astype(np.uint8).tobytes()).hexdigest()
    rsha = _sha(sess / "capture/rgb.png")
    g = np.load(sess / "parsing/geometry.npz")
    res = [int(g["depth"].shape[1]), int(g["depth"].shape[0])]
    return (msha == proto["ref_mask_sha256"] == rp.get("ref_mask_sha256")
            and rsha == proto["ref_rgb_sha256"] == rp.get("ref_rgb_sha256")
            and res == proto["render_resolution"]
            and int(ref.sum()) == int(loop.get("reference_mask_area_px", -1)))


def _e2_round_evidence_ok(loop: dict, root) -> bool:
    """逐轮证据文件核对（review A2-02）：每轮 mask/rgb 路径存在；Q34b 格式 accepted 轮须有非空参数 diff。"""
    rounds = loop.get("rounds") or []
    if not rounds:
        return False
    strict = loop.get("schema") == "simpraxis.s2r2b.loop_rounds.v1"
    for r in rounds:
        mp, rp = r.get("mask_path"), r.get("rgb_path")
        if strict:
            if not (mp and rp and Path(mp).is_file() and Path(rp).is_file()):
                return False
            if r.get("round", 0) > 0 and r.get("accepted") and not str(r.get("diff") or "").strip():
                return False
        else:
            if mp and not Path(mp).is_file():
                return False
            if rp and not Path(rp).is_file():
                return False
    return True


def _recompute_e3(cous: dict) -> dict:
    """由逐表亲条目与上游 validator 证据重算 E3 checks（rev2 收紧：不信任裸自报布尔/子串白名单）。

    - functional_preservation_validated：每个表亲须 functional_preservation_pass is True 且
      upstream_compare_structure.ok is True 且 upstream_validate_cousin.ok is True，且 >=2 表亲；
    - upstream_cousins_mechanism_executed（design 裁决 4(d)/Q34C-D-05）：
      command 必须经 shlex 规范化后含 `-m calibrated_scene_reconstruction.scene.cousins.variants`，
      且不得含 real2sim_harness（被禁止的 LLM harness 链）；
      log_path 存在且 sha 匹配；generated_files 非空且逐件 path+sha256 存在并匹配；
      validator_outputs 非空且逐项 tool/path/sha256/ok is True，文件存在且 sha 匹配（json 件解析 ok true），
      且工具集覆盖 compare_structure 与 validate_cousin。
    """
    import json as _json
    import shlex
    cousins = cous.get("cousins") or []
    parent_fp = (cous.get("parent") or {}).get("geometry_fingerprint")
    fps = []
    func = len(cousins) >= 2
    diff_ok = len(cousins) >= 2
    for c in cousins:
        fp = c.get("geometry_fingerprint")
        fps.append(fp)
        cmp_ = c.get("upstream_compare_structure") or {}
        val_ = c.get("upstream_validate_cousin") or {}
        if not (c.get("functional_preservation_pass") is True
                and isinstance(cmp_, dict) and cmp_.get("ok") is True
                and isinstance(val_, dict) and val_.get("ok") is True):
            func = False
        ssc = c.get("structural_semantic_change") or {}
        dr = ssc.get("diff_record")
        nonempty = (isinstance(dr, list) and len(dr) > 0) or (isinstance(dr, str) and dr.strip() != "")
        if not fp or fp == parent_fp:
            diff_ok = False
        if not (ssc.get("geometry_hash_changed") is True
                and ssc.get("non_uniform_or_topology_or_material_class_change") is True
                and nonempty):
            diff_ok = False
    if len(set(fps)) != len(fps):
        diff_ok = False
    if not parent_fp:
        diff_ok = False
    um = cous.get("upstream_mechanism") or {}
    cmd = str(um.get("command") or "")
    allowed_module = "calibrated_scene_reconstruction.scene.cousins.variants"
    try:
        toks = shlex.split(cmd)
    except Exception:  # noqa: BLE001
        toks = []
    module_invoked = any(toks[i] == "-m" and i + 1 < len(toks) and toks[i + 1] == allowed_module
                         for i in range(len(toks) - 1))
    cmd_ok = bool(module_invoked) and not any("real2sim_harness" in t for t in toks)
    log_p = Path(um["log_path"]) if um.get("log_path") else None
    log_ok = bool(log_p and log_p.is_file() and um.get("log_sha256") and _sha(log_p) == um.get("log_sha256"))
    gen = um.get("generated_files") or []
    gen_ok = bool(gen) and all(isinstance(g, dict) and g.get("path") and g.get("sha256")
                               and Path(g["path"]).is_file() and _sha(g["path"]) == g["sha256"] for g in gen)
    vals = um.get("validator_outputs") or []
    val_ok = bool(vals)
    tools = set()
    for v in vals:
        if (not isinstance(v, dict) or v.get("ok") is not True or not v.get("path")
                or not v.get("sha256") or not v.get("tool")):
            val_ok = False
            continue
        vp = Path(v["path"])
        if not (vp.is_file() and _sha(vp) == v["sha256"]):
            val_ok = False
            continue
        tools.add(str(v.get("tool")))
        try:
            doc = _json.loads(vp.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("ok") is not True:
                val_ok = False
        except Exception:  # noqa: BLE001
            pass
    if not any("compare_structure" in t for t in tools) or not any("validate_cousin" in t for t in tools):
        val_ok = False
    executed = bool(um.get("executed") is True and cmd_ok and log_ok and gen_ok and val_ok)
    if not um:
        executed = False
    return {
        "upstream_cousins_mechanism_executed": executed,
        "functional_preservation_validated": bool(func and len(cousins) >= 2),
        "non_parametric_variant_distinct": bool(diff_ok),
    }


def _fc03_resolved(ac: dict, scene_id: str) -> bool:
    """按 S.FC03_CONTRACT 严格校验 agent_contract.json（review B-18）。"""
    if not ac or ac.get("schema") != S.FC03_CONTRACT["schema"]:
        return False
    if ac.get("scene_id") != scene_id:
        return False
    if not (ac.get("resolved") is True and ac.get("all_objects_reviewed_pass") is True):
        return False
    base = Path(S.UPSTREAM_WORK) / "real2sim"
    sess = base / "sessions" / scene_id
    cfg = base / "configs" / scene_id
    mr = sess / "qa/model_requests.json"
    if not mr.is_file() or _sha(mr) != ac.get("model_requests_sha256"):
        return False
    objs = ac.get("objects") or []
    if not isinstance(objs, list) or not objs:
        return False
    for o in objs:
        if not isinstance(o, dict) or o.get("ready") is not True:
            return False
        mp = o.get("model_py")
        mp_path = Path(mp) if mp and Path(mp).is_absolute() else (cfg / str(mp or ""))
        if not (mp and mp_path.is_file() and o.get("model_py_sha256") == _sha(mp_path)):
            return False
        rf = o.get("obj_review_files") or []
        if not rf:
            return False
        for f in rf:
            if not isinstance(f, dict) or not f.get("path") or not f.get("sha256"):
                return False
            fp = Path(f["path"])
            if not (fp.is_file() and _sha(fp) == f["sha256"]):
                return False
    ud = ac.get("upstream_deliver") or {}
    up = Path(ud.get("usdz_path", "")) if ud.get("usdz_path") else None
    if not (up and up.is_file() and ud.get("usdz_sha256") and _sha(up) == ud.get("usdz_sha256")):
        return False
    ev = Path(ud.get("open_evidence_path", "")) if ud.get("open_evidence_path") else None
    if not (ev and ev.is_file()):
        return False
    if ud.get("open_evidence_sha256") and _sha(ev) != ud.get("open_evidence_sha256"):
        return False
    evf = ac.get("evidence_files")
    if not isinstance(evf, list) or not evf:
        return False
    for f in evf:
        if not isinstance(f, dict) or not f.get("path") or not f.get("sha256"):
            return False
        fp = Path(f["path"])
        if not (fp.is_file() and _sha(fp) == f["sha256"]):
            return False
    return True


def plateau_status(curve: dict) -> dict:
    """按 LOCK plateau_definition 机算平台期（review A-07/B-05/A2-07：改进轮 round>=1，不含 round0）。"""
    rounds = sorted(curve.get("rounds", []), key=lambda r: r.get("round", 0))
    imp = [r for r in rounds if r.get("round", 0) >= 1]
    pdef = S.ITERATION_PROTOCOL["plateau_definition"]
    min_imp = pdef["min_improvement_rounds"]

    def key(r):
        return (r.get("e1_e4_passed_checks", r.get("passed_checks", 0)),
                r.get("failed_checks", 99), r.get("failure_class_instances", 99))

    def non_improving(a, b):
        ka, kb = key(a), key(b)
        return kb[0] <= ka[0] and kb[1] >= ka[1] and kb[2] >= ka[2]

    if len(imp) < min_imp:
        return {"plateau": False, "improvement_rounds": len(imp), "min_improvement_rounds": min_imp,
                "reason": "too_few_improvement_rounds"}
    two = non_improving(imp[-3], imp[-2]) and non_improving(imp[-2], imp[-1])
    return {"plateau": bool(two), "improvement_rounds": len(imp), "min_improvement_rounds": min_imp,
            "pairs_checked": [imp[-3].get("round"), imp[-2].get("round"), imp[-1].get("round")]}


def _inherited_status(root: Path) -> dict:
    """校验 Q34b→Q34c 继承清单（runs/inherited_from_q34b.json，逐件 source/current sha）。"""
    p = Path(root) / "runs/inherited_from_q34b.json"
    d = _load(p)
    if not d:
        return {"ok": False, "problems": ["inherited_from_q34b.json missing"], "checked": 0}
    probs: list[str] = []
    files = d.get("files") or []
    if not files:
        probs.append("inherited_from_q34b.json files empty")
    for e in files:
        rel = e.get("rel")
        if not rel:
            probs.append("manifest entry missing rel")
            continue
        q = Path(S.Q34B_ROOT) / rel
        if not q.is_file() or _sha(q) != e.get("source_sha256"):
            probs.append(f"q34b sha mismatch {rel}")
        cur = Path(root) / rel
        if not cur.is_file():
            probs.append(f"current file missing {rel}")
            continue
        cur_sha = _sha(cur)
        if cur_sha != e.get("current_sha256"):
            probs.append(f"current sha mismatch {rel}")
        if e.get("source_sha256") != cur_sha and not (e.get("modified") is True and str(e.get("modification_note") or "").strip()):
            probs.append(f"modified without registration {rel}")
    return {"ok": not probs, "problems": probs, "checked": len(files)}


def evaluate(evidence_root, instruments_root=None) -> dict:
    root = Path(evidence_root)
    acc = _load(Path(instruments_root or root / "instruments") / "acceptance_criteria.json", {})
    check_ids = [c["id"] for c in acc.get("checks", [])] or list(S.ALL_CHECK_IDS)
    checks = {cid: False for cid in check_ids}

    # --- E1 ---
    cov = _load(root / "runs/stage1/recon_coverage.json", {})
    cov_index = {e.get("scene_id"): e for e in cov.get("scenes", []) if isinstance(e, dict)}
    counts = cov.get("counts", {})
    twin_dirs = _twin_dirs(root)
    complete_scenes = [sid for sid in S.PINNED_SCENE_IDS if _scene_complete(root, sid, cov_index)]
    checks["E1.recon_scenes_covered"] = (len(S.PINNED_SCENE_IDS) == 5 and len(complete_scenes) == 5)
    abl = _load(root / "runs/stage1/ablations.json", {})
    ab_names = {e.get("name") for e in abl.get("ablations", [])
                if e.get("scene_id") in S.PINNED_SCENE_IDS and e.get("reading")}
    checks["E1.ablations_covered"] = bool({"wo_agent", "wo_adaptive_refinement"} <= ab_names)
    metas = {name: _load(sd / "twin_meta.json") for name, sd in twin_dirs.items()}
    pinned_sha = _pinned_sha_set()
    prov_ok = bool(metas) and all(
        m and m.get("source_capture_sha256") in pinned_sha and m.get("scene_id") in S.PINNED_SCENE_IDS
        and m.get("scene_id") == name and m.get("source_capture_sha256") in _pinned_shas_for(name)
        for name, m in metas.items())
    checks["E1.twin_provenance_bound_to_recon_scene"] = prov_ok
    assertions, replays = {}, {}
    for name, sd in twin_dirs.items():
        assertions[name] = _load(sd / "twin_assertions.json")
        replays[name] = _load(sd / "physics_replay.json")

    def any_assert(key):
        return any(bool(x and x.get("checks", {}).get(key)) for x in assertions.values())

    checks["E1.collision_bodies_present_valid"] = any_assert("collision_bodies_valid")
    checks["E1.joint_cap_revolute_limits_drive"] = any_assert("cap_revolute_limits_drive")
    checks["E1.joint_gear_revolute_limits_drive"] = any_assert("gear_revolute_limits_drive")
    checks["E1.joint_drawer_prismatic_limits_drive"] = any_assert("drawer_prismatic_limits_drive")
    checks["E1.soft_or_cloth_present"] = any_assert("soft_or_cloth_present")
    checks["E1.fluid_properties_present"] = any_assert("fluid_present")
    checklist = [x for x in assertions.values() if x]
    checks["E1.clean_isaac_open_schema_assertions"] = bool(
        checklist and any(x.get("checks", {}).get("clean_isaac_open_ok") for x in checklist)
        and all(x.get("all_pass") for x in checklist))
    checks["E1.physics_replay_finite_and_settled"] = any(
        r and all(r.get("checks", {}).get(k) for k in
                  ("replay_states_finite", "gravity_settle_bounded", "joint_track_ok"))
        for r in replays.values())

    # --- E2 ---
    loop_path = root / "runs/stage2/hope_scene_0000/loop_rounds.json"
    if not loop_path.is_file():
        cands = sorted((root / "runs/stage2").glob("*/loop_rounds.json"))
        loop_path = cands[0] if cands else loop_path
    loop = _load(loop_path, {})
    e2 = _recompute_e2(loop)
    checks["E2.reference_parse_tools_executed"] = _e2_reference_parse_ok(loop, root)
    checks["E2.iterative_rounds_with_evidence"] = bool(
        e2["accepted_modification_rounds_ge_2"] and loop.get("rounds")
        and _e2_round_evidence_ok(loop, root))
    checks["E2.error_decreases_to_threshold"] = bool(
        e2["final_mask_iou_ge_0p85"] and e2["final_mean_local_difference_le_0p02"]
        and e2["mask_iou_reduction_ge_0p05"] and e2["final_psnr_ge_round0"]
        and e2["final_ssim_ge_round0"] and e2["all_three_metrics_logged_per_round"])

    # --- E3 ---
    cousins_path = root / "runs/stage2/hope_scene_0000/cousins.json"
    if not cousins_path.is_file():
        cands = sorted((root / "runs/stage2").glob("*/cousins.json"))
        cousins_path = cands[0] if cands else cousins_path
    cous = _load(cousins_path, {})
    e3 = _recompute_e3(cous)
    checks["E3.upstream_cousins_mechanism_executed"] = bool(e3["upstream_cousins_mechanism_executed"])
    checks["E3.functional_preservation_validated"] = bool(e3["functional_preservation_validated"])
    checks["E3.non_parametric_variant_distinct"] = bool(e3["non_parametric_variant_distinct"])

    # --- E4 ---
    sc = _load(root / "runs/stage3/metrics_selfcheck.json", {})
    checks["E4.metrics_all_11_implemented"] = bool(sc.get("metrics_count") == 11 and sc.get("metrics_implemented"))
    checks["E4.selfcheck_positive_controls"] = bool(sc.get("selfcheck_positive_controls"))
    checks["E4.selfcheck_negative_controls"] = bool(sc.get("selfcheck_negative_controls"))
    tm = _load(root / "runs/stage3/twin_measurements.json", {})
    checks["E4.measured_on_twins"] = bool(
        tm.get("metrics_measured") == 11 and tm.get("details", {}).get("stability_penetration_via_pybullet")
        and tm.get("details", {}).get("pybullet_steps") == 300 and tm.get("details", {}).get("pybullet_hz") == 240)
    t2 = _load(root / "closeout/table2_deviations.json", {})
    checks["E4.table2_deviation_register"] = bool(t2.get("metrics_measured") == 11 and len(t2.get("entries", [])) == 11)
    sl = _load(root / "closeout/scope_lines.json", {})
    sl_entries = sl.get("entries", [])
    sl01 = next((e for e in sl_entries if e.get("id") == "SL-01"), None)
    checks["E4.physcal_table3_deferred_scope_line"] = bool(sl01 and _scope_line_effective(sl01))

    # --- E5 ---
    cost = _load(root / "closeout/cost_report.json", {})
    stages = cost.get("stages", [])
    checks["E5.stage_cost_records_complete"] = bool(len(stages) >= 5 and all(
        all(k in s for k in ("tool_calls", "wallclock_s", "gpu_seconds", "usd")) for s in stages))
    rec = _load(root / "closeout/recursive_axis.json", {})
    checks["E5.recursive_axis_registered"] = bool(rec.get("cost_curve") and rec.get("playbook_increment"))

    # --- failure class instance counts（去重，按未解决实例计） ---
    fc_counts = {}
    for fc in S.FAILURE_CLASSES:
        fid = fc["id"]
        if fid in ("FC-01", "FC-02"):
            fc_counts[fid] = sum(1 for sid in fc["affected_scenes"] if sid not in complete_scenes)
        elif fid == "FC-03":
            fc_counts[fid] = sum(1 for sid in fc["affected_scenes"]
                                 if not _fc03_resolved(_load(root / f"runs/stage1/{sid}/agent_contract.json", {}), sid))
        elif fid == "FC-04":
            fc_counts[fid] = 0 if checks["E2.error_decreases_to_threshold"] else 1
        elif fid == "FC-05":
            fc_counts[fid] = 0 if checks["E3.upstream_cousins_mechanism_executed"] else 1
        else:
            fc_counts[fid] = 0

    failed = sorted(k for k, v in checks.items() if not v)
    passed = len(checks) - len(failed)
    e1e4 = {k: v for k, v in checks.items() if k.split(".")[0] in ("E1", "E2", "E3", "E4")}
    e1e4_passed = sum(1 for v in e1e4.values() if v)
    e_status = {g: ("all_pass" if all(checks[k] for k in checks if k.startswith(g + ".")) else "failed")
                for g in ("E1", "E2", "E3", "E4", "E5")}
    inh = _inherited_status(root)
    return {
        "schema": S.SCHEMA_ROUND_EVAL,
        "evidence_root": str(root),
        "checks_total": len(checks),
        "e1_e4_total_checks": len(e1e4),
        "e1_e4_passed_checks": e1e4_passed,
        "checks": checks,
        "passed_checks": passed,
        "failed_checks": len(failed),
        "failed_check_ids": failed,
        "e_status": e_status,
        "failure_class_counts": fc_counts,
        "failure_class_instances": int(sum(fc_counts.values())),
        "details": {
            "complete_scenes": complete_scenes,
            "twin_dirs": sorted(twin_dirs),
            "recon_counts_in_file": counts,
            "loop_path": str(loop_path),
            "cousins_path": str(cousins_path),
            "e2_recomputed": {k: v for k, v in e2.items() if not k.startswith("_")},
            "e2_round_evidence_ok": _e2_round_evidence_ok(loop, root),
            "e3_recomputed": e3,
            "inherited_from_q34b": inh,
        },
    }


def _curve(root: Path):
    p = root / "runs/improvement_curve.json"
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"schema": S.SCHEMA_CURVE, "rounds": []}


def _cost_for(root: Path, rnd: int) -> dict:
    fields = S.ITERATION_PROTOCOL["cost_record_fields"]
    p = root / f"runs/round_{rnd:02d}/cost.json"
    d = _load(p, {}) or {}
    return {k: d.get(k) for k in fields}


def record_round(root: Path, rnd: int, evaluation: dict, *, changes: str = "",
                 failure_classes: list[str] | None = None) -> dict:
    root = Path(root)
    rd = root / f"runs/round_{rnd:02d}"
    rd.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cost = _cost_for(root, rnd)
    fcs = list(failure_classes or [])
    max_fc = S.ITERATION_PROTOCOL["per_round_failure_classes_max"]
    valid_fc = {c["id"] for c in S.FAILURE_CLASSES}
    if len(fcs) > max_fc:
        raise SystemExit(f"failure_classes_targeted 超过每轮上限 {max_fc}: {fcs}")
    if any(fc not in valid_fc for fc in fcs):
        raise SystemExit(f"unknown failure class id: {fcs}")
    doc = {**evaluation, "round": rnd, "recorded_at_iso": now, "changes": changes,
           "failure_classes_targeted": fcs, "cost": cost}
    (rd / "evaluation.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    curve = _curve(root)
    prev = sorted([r for r in curve.get("rounds", []) if r.get("round", -1) < rnd], key=lambda r: r["round"])
    prev_checks = {}
    if prev:
        prev_checks = (_load(prev[-1].get("evidence_file", ""), {}) or {}).get("checks", {})
    elif rnd > 0:
        prev_checks = (_load(root / "runs/round_00/evaluation.json", {}) or {}).get("checks", {})
    newly_passed = sorted(k for k, v in doc["checks"].items() if v and prev_checks and not prev_checks.get(k, False))
    entry = {
        "round": rnd, "recorded_at_iso": now,
        "passed_checks": doc["passed_checks"], "failed_checks": doc["failed_checks"],
        "failed_check_ids": doc["failed_check_ids"],
        "e1_e4_passed_checks": doc["e1_e4_passed_checks"], "e1_e4_total_checks": doc["e1_e4_total_checks"],
        "failure_class_instances": doc["failure_class_instances"],
        "failure_class_counts": doc["failure_class_counts"],
        "newly_passed_checks": newly_passed, "changes": changes,
        "failure_classes_targeted": failure_classes or [], "cost": cost,
        "evidence_file": str(rd / "evaluation.json"), "evidence_file_sha256": _sha(rd / "evaluation.json"),
    }
    curve["rounds"] = [r for r in curve.get("rounds", []) if r.get("round") != rnd] + [entry]
    curve["rounds"].sort(key=lambda r: r["round"])
    curve["plateau_check"] = plateau_status(curve)
    curve["updated_at_iso"] = now
    (root / "runs/improvement_curve.json").write_text(
        json.dumps(curve, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return doc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", type=int, default=None)
    ap.add_argument("--evidence-root", default=None, help="默认本战役证据根；round0 可指 Q34 根复核基线")
    ap.add_argument("--instruments-root", default=None)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--changes", default="")
    ap.add_argument("--failure-classes", default="", help="逗号分隔，如 FC-04,FC-01")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    root = Path(a.evidence_root or S.ROOT)
    inst = a.instruments_root or (S.ROOT + "/instruments" if root == Path(S.ROOT) else str(root / "instruments"))
    ev = evaluate(root, inst)
    if a.round is not None:
        ev["round"] = a.round
    if a.record:
        if a.round is None:
            raise SystemExit("--record 需要 --round N")
        fcs = [x.strip() for x in a.failure_classes.split(",") if x.strip()]
        ev = record_round(Path(S.ROOT), a.round, ev, changes=a.changes, failure_classes=fcs)
        out = Path(S.ROOT) / f"runs/round_{a.round:02d}/evaluation.json"
    elif a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(ev, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    else:
        out = None
    print(json.dumps({"passed": ev["passed_checks"], "failed": ev["failed_checks"],
                      "failed_ids": ev["failed_check_ids"], "e1_e4_passed": ev["e1_e4_passed_checks"],
                      "fc_counts": ev["failure_class_counts"], "fc_instances": ev["failure_class_instances"],
                      "inherited_ok": ev["details"]["inherited_from_q34b"]["ok"],
                      "out": str(out) if out else None}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
