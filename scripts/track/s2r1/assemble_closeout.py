#!/usr/bin/env python3
"""生成 closeout/ability_matrix.json 与 recursive_axis.json（从各 runs/<item>/result.json 汇总）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.clock import utc_now_iso_z  # noqa: E402
from orchestrator.common.runtime_paths import rsi_s2r1_closeout_dir, rsi_s2r1_runs_dir  # noqa: E402
from scripts.track.s2r1 import spec as S  # noqa: E402


def main() -> int:
    closeout = rsi_s2r1_closeout_dir()
    runs = rsi_s2r1_runs_dir()
    ability = {"schema": "simpraxis.s2r1.ability_matrix.v1", "created_at_iso": utc_now_iso_z(),
               "A1": {}, "A3": {}, "e1_status": {}}
    overhead = []
    for it, meta in S.E1_ITEMS.items():
        p = runs / it / "result.json"
        res = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        status = "missing" if not p.is_file() else ("complete" if res.get("pass") else "partial")
        entry = {"title": meta["title"], "status": status,
                 "subitems": meta.get("subitems", []),
                 "checks": res.get("checks", {}),
                 "metrics": res.get("metrics", {}),
                 "result_path": str(p) if p.is_file() else None,
                 "wallclock_s": res.get("wallclock_s")}
        ability["A1" if it.startswith("A1") else "A3"][it] = entry
        ability["e1_status"][it] = status
        overhead.append({"item": it, "wallclock_s": res.get("wallclock_s"),
                         "pass": res.get("pass")})
    (closeout / "ability_matrix.json").write_text(json.dumps(ability, ensure_ascii=False, indent=1), encoding="utf-8")

    rec = {
        "schema": "simpraxis.s2r1.recursive_axis.v1",
        "note": ("递归性副轴（不进本次判决）：为第二篇复现登记开销曲线 + playbook 清单；"
                 "成本机器计数=墙钟（少）+ 本台账/提交记录/证据件计数；USD 未产生网关实呼（账 2926 rows 见 closure）。"),
        "overhead_curve": overhead,
        "playbook_contents": [
            {"id": "P-ENV-1", "title": "上游 Real2Worlds2Real host venv 安装（py3.12, extras 分离）+ Blender 4.5.15 LTS + ffmpeg 7 静态件"},
            {"id": "P-ENV-2", "title": "Isaac Sim 6.2/Lab3 pip 环境：unset LD_LIBRARY_PATH 避免 usd-exchange 26.8 与 Kit USD 25.11 冲突；pxr/isaaclab 重导入必须放在 SimulationApp/launch_simulation 之后"},
            {"id": "P-ENV-3", "title": "USDZ 场景时间线：缺 timeCode 范围的场景须先 SetStartTimeCode/SetEndTimeCode 再 play，否则单帧循环不步进"},
            {"id": "P-HARNESS-1", "title": "real2sim-harness external-agent：task init → workspace build_scene() → task call run_blender；无 Codex/OpenAI 授权时可以在同一 harness 用参数化 Blender 源生成 cousins 变体并留存 manifest sha"},
            {"id": "P-PHYS-1", "title": "physics_inference.run_trial + NewtonExperimentRunner：observations.events 未在 rollout 发出的键会使 complete=false（应去掉或声明 interventions）；shape_material_mu 同时绑定 ground 与 box 两个 shape id 才能统一接触摩擦"},
            {"id": "P-ACT-1", "title": "station train_act 契约：act_prep.py 输出 train/dev.npz + normalization.pth；checkpoint metadata 必须含 obs/action min-max、action_target='delta_to_measured_state'、gear_input、point_ops_backend；纯 torch 点云编码器可声明 backend='torch' 被 station 等价接受"},
            {"id": "P-ACT-2", "title": "act_policy_station.py 运行时调用链：build_point_features_torch(X(E,3,N)) → on.normalize(q29) → model.predict(pts,q)[:,0] → an.unnormalize + q29，hold=measured joints"},
            {"id": "P-CLEAN-1", "title": "/mnt 清理：先扫描 preserved 文件对删除区的引用并把引用文件副本落 closeout/evidence_keep；权重逐文件 sha256+repo/revision provenance；archives 先流式提取文档/判件再删数据 tar"},
            {"id": "P-LOCK-1", "title": "预注册两轴正交：smoke_criteria 只判交付/管线/契约（不含数字阈值），数值阈值只放 numeric_compare_table；否则 REPRODUCED_WITH_DEVIATIONS 不可达"},
            {"id": "P-LOCK-2", "title": "盲评清单必须条目化且分母与聚合公式一致（12 项，双通道≥0.8+无 HIGH 未决）"},
            {"id": "P-ISO-1", "title": "对照隔离：非 LLM 数值锚（Titanic film decoded hash/PhysX smoke）与合成替代任务阈值分开登记，不混为一谈"},
        ],
        "cost_accounting": "见台账 §1.3/§2；本会话为主执行上下文，子代理实现 A3-2/A3-3/A1-4；网关实呼 0 未触账（账 2926 仍注册待用）。",
    }
    (closeout / "recursive_axis.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ability_status": ability["e1_status"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
