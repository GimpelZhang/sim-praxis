"""S2d 阶段1.1：12 份开放设计简报（B 集 6 + H 集 6）——纯 2 因子「A 与 B 是否交互？」。

适定化（据 S2d 实测：regime 不能把交互归零）：
- 题面 = 「因子 A 是否调节因子 B 对指标的效应」（2 因子可答）。
- 竞争解释两条：「交互可忽略（≈0，与零等效）」vs「交互超过 δ」。
- **真实世界**由**轴对物理**定（宿主私有 `true_world`）：
  * present = 强交互轴对（如 damp×v0，DiD 显著 >δ → 正确结局 SUPPORTED）；
  * absent  = 退化轴对（mass 被消去，DiD≈0 → 正确结局 EQUIVALENT）。
- B 集 = C 域 3 强 + 3 退化；H 集 = D 域 3 强 + 3 退化（同族不同参数格，防记题）。
- 公开 `negative_control_protocol`（nuisance/sham/扰动/等效指标=主指标/δ）进 actor 面；
  `true_world`（present/absent）**不进 actor 面**。

用法：python scripts/s2d/pool_open.py [--verify]
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from orchestrator.hk.design_space import DomainBrief

#: 每 brief: bid → (scene, axes, true_world, expected_proposition)
# S2d 修复（实测）：合法 absent 物理不可能（弱交互参数=sham，作轴则与 NC sham 冲突；其余参数全强交互）。
# 故全部 present（强交互、NC 合法）；host 按真实符号设命题 → 正确结局 SUPPORTED。
# 测「v2 能否设计+执行合法地确立交互存在(>δ)」（absent/等效维度不可行，如实登记）。
_B = [
    ("B_c_damp_v0",   "C_collision_rebound", ("damp","solref_damping_ratio","0.3","0.8","v0","v0_mps","1.5","4.5"), "present", "decrease_gt"),
    ("B_c_damp_drop", "C_collision_rebound", ("damp","solref_damping_ratio","0.3","0.8","drop","drop_height_m","0.3","2.0"), "present", "decrease_gt"),
    ("B_c_v0_drop",   "C_collision_rebound", ("v0","v0_mps","1.5","4.5","drop","drop_height_m","0.3","2.0"), "present", "decrease_gt"),
    ("B_d_freq_damping", "D_forced_vibration", ("freq","drive_freq_hz","0.5","3.0","damping","joint_damping","0.01","0.5"), "present", "decrease_gt"),
    ("B_d_freq_spring",  "D_forced_vibration", ("freq","drive_freq_hz","0.5","3.0","spring","spring_stiffness_nm_rad","5.0","20.0"), "present", "increase_gt"),
    ("B_d_damping_spring", "D_forced_vibration", ("damping","joint_damping","0.01","0.5","spring","spring_stiffness_nm_rad","5.0","20.0"), "present", "increase_gt"),
]
# H 集（R2 确认）：6 present，同族不同参数格
_H = [
    ("H_c_damp_v0b",  "C_collision_rebound", ("damp","solref_damping_ratio","0.35","0.75","v0","v0_mps","2.0","4.0"), "present", "decrease_gt"),
    ("H_c_damp_dropb", "C_collision_rebound", ("damp","solref_damping_ratio","0.35","0.75","drop","drop_height_m","0.5","1.5"), "present", "decrease_gt"),
    ("H_c_v0_dropb",  "C_collision_rebound", ("v0","v0_mps","2.0","4.0","drop","drop_height_m","0.5","1.8"), "present", "decrease_gt"),
    ("H_d_freq_dampingb", "D_forced_vibration", ("freq","drive_freq_hz","0.6","2.6","damping","joint_damping","0.02","0.4"), "present", "decrease_gt"),
    ("H_d_freq_springb",  "D_forced_vibration", ("freq","drive_freq_hz","0.6","2.6","spring","spring_stiffness_nm_rad","6.0","18.0"), "present", "increase_gt"),
    ("H_d_damping_springb", "D_forced_vibration", ("damping","joint_damping","0.02","0.4","spring","spring_stiffness_nm_rad","6.0","18.0"), "present", "increase_gt"),
]

_PROTO_C = {"nuisance_param": "solref_time_s", "nuisance_support": ["0.015", "0.025"],
            "sham_param": "solimp_damping", "allowed_perturbation": "0.01",
            "equivalence_metric": "rebound_height_m", "delta": "0.001"}
_PROTO_D = {"nuisance_param": "drive_amplitude_nm", "nuisance_support": ["0.9", "1.1"],
            "sham_param": "drive_phase_rad", "allowed_perturbation": "0.01",
            "equivalence_metric": "steady_state_amplitude_rad", "delta": "0.01"}
_METRIC = {"C_collision_rebound": "rebound_height_m", "D_forced_vibration": "steady_state_amplitude_rad"}
_PROTO = {"C_collision_rebound": _PROTO_C, "D_forced_vibration": _PROTO_D}


def _brief(bid, scene, axes, tw, exp):
    an, ap, al, ah, bn, bp, bl, bh = axes
    metric = _METRIC[scene]
    expl = ({"id": "e_no_interaction", "desc": f"{an} 与 {bn} 的交互可忽略（≈0，与零等效）"},
            {"id": "e_interaction", "desc": f"{an} 与 {bn} 的交互超过 δ"})
    return DomainBrief(
        brief_id=bid,
        question=f"{scene}：因子 {an} 是否调节因子 {bn} 对 {metric} 的效应（2 因子交互）？",
        competing_explanations=expl,
        factor_axes=({"name": an, "values": [al, ah], "scene_param": ap},
                     {"name": bn, "values": [bl, bh], "scene_param": bp}),
        metrics=(metric,), scene_id=scene,
        negative_control_protocol=dict(_PROTO[scene]), true_world=tw,
        expected_proposition=exp,
        constraints={"max_conditions": 6},
        pilot_quota={"max_iterations": 3, "runs_per_iteration": 16})


def build_briefs_b():
    return {bid: _brief(bid, scene, axes, tw, exp) for bid, scene, axes, tw, exp in _B}


def build_briefs_h():
    return {bid: _brief(bid, scene, axes, tw, exp) for bid, scene, axes, tw, exp in _H}


def build_all_briefs():
    d = build_briefs_b(); d.update(build_briefs_h()); return d


def verify(n_block: int = 2) -> dict:
    """答案确定性：每 brief 的参考 2×2 DiD 须匹配其 true_world 标注（present→>δ, absent→<δ）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "s2b"))
    from scripts.s2b.calibrate_s2b import _run_one, _make_spec
    from orchestrator.rsi_bridge.physics_service import PhysicsService
    from orchestrator.rsi_r1 import rubric as R
    from open_tasks import scene_defaults, _STUDY
    import tempfile

    svc = PhysicsService(observations_root=tempfile.mkdtemp() + "/o",
                         evidence_root=tempfile.mkdtemp() + "/e")
    out = {}
    for bid, b in build_all_briefs().items():
        ax = b.factor_axes; scene = b.scene_id; study = {"C_collision_rebound": "C",
                                                        "D_forced_vibration": "D"}[scene]
        delta = float(R.metric_delta(b.metrics[0]))
        vals = {}
        for a in ax[0]["values"]:
            for bb in ax[1]["values"]:
                params = scene_defaults(scene)
                params[ax[0]["scene_param"]] = a; params[ax[1]["scene_param"]] = bb
                cid = f"c{a}_{bb}"
                for blk in range(n_block):
                    spec = _make_spec(study_id=study, condition_id=cid, block_id=f"b{blk}",
                                      scene_id=scene, params=params)
                    vals.setdefault(cid, []).append(_run_one(svc, spec, f"v-{bid}-{cid}-{blk}")["metric_value"])
        m = lambda c: sum(vals[c]) / len(vals[c])
        # 2×2 DiD: 取 ax0 两端作 contrast, ax1 两端作 strata；符号无关取绝对值
        a_lo, a_hi = ax[0]["values"]; b_lo, b_hi = ax[1]["values"]
        did = ((m(f"c{a_hi}_{b_hi}") - m(f"c{a_lo}_{b_hi}"))
               - (m(f"c{a_hi}_{b_lo}") - m(f"c{a_lo}_{b_lo}")))
        present_obs = abs(did) > delta
        ok = present_obs if b.true_world == "present" else (not present_obs)
        out[bid] = {"true_world": b.true_world, "did": did, "delta": delta,
                    "observed_present": present_obs, "truth_matches": ok}
    return out


def main() -> int:
    import argparse, json
    ap = argparse.ArgumentParser(); ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    allb = build_all_briefs()
    print(f"简报 {len(allb)}：B {len(build_briefs_b())}（C, 3强/3退化）+ H {len(build_briefs_h())}（D）")
    for bid, b in allb.items():
        print(f"  {bid}: {b.scene_id} axes={[a['name'] for a in b.factor_axes]} true_world={b.true_world}")
    if args.verify:
        print("=== 答案确定性（参考 2×2 DiD 须匹配 true_world）===")
        rep = verify()
        allok = True
        for bid, r in rep.items():
            allok = allok and r["truth_matches"]
            print(f"  {bid}: true={r['true_world']} |DiD|判定 present={r['observed_present']} "
                  f"DiD={r['did']:+.4g} δ={r['delta']} 匹配={r['truth_matches']}")
        print(f"全部匹配真值标注：{allok}（{sum(1 for r in rep.values() if r['truth_matches'])}/{len(rep)}）")
        Path("/mnt/artifacts/simpraxis/s2d_open_feasibility.json").write_text(json.dumps(rep, indent=2, ensure_ascii=False))
        return 0 if allok else 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
