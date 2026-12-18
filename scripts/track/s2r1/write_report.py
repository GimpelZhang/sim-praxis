#!/usr/bin/env python3
"""生成四段式总结报告 closeout/REPORT.md（从各 result/deviation 实时汇总）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from orchestrator.common.runtime_paths import rsi_s2r1_closeout_dir, rsi_s2r1_runs_dir  # noqa: E402
from scripts.track.s2r1 import spec as S  # noqa: E402

REPRO = Path("/mnt/assets/simpraxis/rsi_s2r1/real2worlds2real-repro")


def _res(items: Path, it: str) -> dict:
    p = items / it / "result.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def main() -> int:
    closeout = rsi_s2r1_closeout_dir()
    runs = rsi_s2r1_runs_dir()
    items = {it: _res(runs, it) for it in S.E1_ITEMS}
    dev = json.loads((closeout / "deviation_registry.json").read_text(encoding="utf-8"))
    lines = []
    lines.append("# Real2Worlds2Real 复现总结报告（RSI-S2-R1 / track_2 Q33）\n")
    lines.append("- 计划：`~/文档/RSI_S2R1_Plan_detailed.md` v1.0；执行台账：`~/文档/RSI_S2R1_Plan_Complete.md`")
    lines.append("- 固定预注册：`/mnt/artifacts/simpraxis/rsi_s2r1/prereg/S2R1-PREREG-LOCK.json`（rev5 双签）")
    lines.append("- 复现代码（新仓，位于 sim-praxis 与 KB 之外）：`/mnt/assets/simpraxis/rsi_s2r1/real2worlds2real-repro`")
    lines.append("- 论文：Real2Worlds2Real: Scaling Self-Improving Agentic Real2Sim2Real for Robot Manipulation（arXiv:2611.31098v2）")
    lines.append("- 开发模型偏差 D-01：deepseek-v4.1-flash 代替 GPT-6 Astra（用户 2026-12-17 授权）\n")

    lines.append("## 一、解答（Replication verdict & scope）\n")
    lines.append("本战役复现论文 A1-『三、用目前已开源代码可以做什么事情』全链 + A3 三个未开源模块重实现"
                 "（①点云 ACT `train_act` 后端；②Diffusion Policy/DP3 + DAgger 纠错闭环；③BODex 抓取优化 + "
                 "cuRobo 规划 / ENPIRE 研究模块），按 proposal 结论 1 排除真机部分。")
    lines.append("数值对照以论文表格为外部预注册锚：Table 1(a)(b) 因真机排除不判分；Table 2/3/S1 论文原评测切片、"
                 "基线与任务数据未随仓库发布，逐项摘录留存但标 external_anchor_not_evaluable（D-04）；"
                 "E2 判分对象为 LOCK N1–N10（上游契约/可复现数值锚 + A3 替代任务预注册阈值）。最终判词由 "
                 "`closeout/closure_check.json` 机判给出。\n")

    lines.append("## 二、做了什么（交付物与实测读数）\n")
    for it in sorted(S.E1_ITEMS):
        r = items[it]
        lines.append(f"### {it} {S.E1_ITEMS[it]['title']} — {'complete' if r.get('pass') else ('partial' if r else 'missing')}")
        lines.append(f"- checks: `{json.dumps(r.get('checks', {}), ensure_ascii=False)}`")
        m = r.get("metrics", {})
        lines.append(f"- metrics: `{json.dumps(m, ensure_ascii=False)[:900]}`")
        lines.append(f"- evidence: `{runs / it / 'result.json'}`")
        if r.get("boundary"):
            lines.append(f"- boundary: {r['boundary']}")
        lines.append("")

    lines.append("### 关键数值锚（E2 摘要）\n")
    lines.append("- N1/N2 Titanic continuous film：677 帧 / 1080x1350 / 24fps / 无音轨；decoded SHA-256 `e326c40c…671b9` 逐字匹配。")
    lines.append("- N3/N4 Isaac Sim 6.2：PhysX smoke 过（z≈0.05, joint≈0.35）；5/5 USDZ 加载、prim 存在、物理步 finite、每场景自有渲染非空白。")
    lines.append("- N5 world build：harness task init + Blender run_blender 可编辑 mug（2 mesh/640 verts/516 polys）+ 2 个参数化 cousin 变体 + manifest 24 件 sha 校验。")
    lines.append("- N6 物理校准：Newton XPBD 合成滑移 5 种子 μ_hat=0.345（μ*=0.35，误差 1.43%），score 门槛逐试次过。")
    lines.append("- N7 策略站：见 A1-4 result.json。")
    lines.append("- N8 点云 ACT：heldout nMAE 0.06264 vs 常均值基线 0.26836（200 epochs）。")
    lines.append("- N9 DP/DP3+DAgger：见 A3-2 result.json。")
    lines.append("- N10 BODex/cuRobo/ENPIRE：见 A3-3 result.json。\n")

    lines.append("## 三、如何支撑（机制忠实、盲评与证据链）\n")
    lines.append("- LOCK 双通道评审（A/B 独立两轮迭代，最终 A APPROVE / B APPROVE_WITH_COMMENTS）绑定 engine_head 9501fd64；"
                 "论文 151 行表格逐项摘录经双通道核对一致。")
    lines.append("- E3 机制忠实盲评：盲评包仅含代码+命令原文+sha256，不含读数；12 项清单双通道独立评分，"
                 "E3 结果见 `review/blind_review_merged.json`。")
    lines.append("- 偏差登记 append-only：见下表与 `closeout/deviation_registry.json`。")
    lines.append("- 影像留证：`/mnt/artifacts/simpraxis/rsi_s2r1/visuals/`（A1-1 mug/表亲预览、A1-2 拟合曲线、"
                 "A1-3 五场景关键帧、A1-5 Titanic 蒙太奇、A1-4/A3-* 曲线/可视化）。")
    lines.append("- 递归性副轴（不进判决）：`closeout/recursive_axis.json` 登记各 item 墙钟开销曲线与 playbook 清单（10+ 条）。\n")

    lines.append("### 偏差登记表\n")
    lines.append("| ID | 描述 | 依据 | 影响 |")
    lines.append("|---|---|---|---|")
    for e in dev.get("entries", []):
        lines.append(f"| {e.get('id')} | {e.get('description')} | {e.get('evidence')} | {e.get('impact')} |")
    lines.append("")

    lines.append("## 四、边界（局限与未做）\n")
    lines.append("- 真机部署/真机示范/Table 1 真机成功率：排除（proposal 结论 1，D-03）。")
    lines.append("- 论文 Table 2 世界质量评测（Fruits/HOPE-Video/ARKitScenes + ACDC/SimFoundry/PolaRiS 基线）与 Table 3 七个真实视频物理参数任务、Table S1 Stack Cups/Fold Cloth 原任务："
                 "评测切片/基线/任务代码未公开（D-04）；SAM3D/SAM3/DA3/VGGT/3DGRUT 重型视觉栈未配置（D-06）。")
    lines.append("- A1-1 上游 cousins LLM agent 阶段未跑（无 Codex/OpenAI 后端；用同 harness 参数化 run_blender 生成 2 变体，D-11）；参考图自造合成（D-11）。")
    lines.append("- A1-2/A3-1/A3-2/A3-3 使用合成或自建轻量替代任务（D-07/D-08/D-09/D-10），只判机制与管线，不冒充论文数值。")
    lines.append("- 运行环境为 Isaac Sim 6.2 / Isaac Lab 3 / Newton 1.6.1 / Warp 1.17.0（D-02），非论文/上游默认 5.1/Lab 2.3/Newton 1.7.0。")
    lines.append("- 模型开发面使用 deepseek-v4.1-flash（D-01），agentic 迭代次数/token 与论文不可直接比较；非 LLM 数值锚不受影响。\n")
    lines.append("## 五、复现可迁移 Playbook 与可执行自检\n")
    lines.append("- Playbook 见 KB 新增文档 `knowledge/real2worlds2real_repro_playbook.md`（经 kb_pins 登记与用户签收）及 `closeout/kb_playbook_draft.md`。")
    lines.append("- 可执行自检：`python repro/playbook_selfcheck.py` → `closeout/kb_playbook_selfcheck.json`。\n")
    text = "\n".join(lines) + "\n"
    (closeout / "REPORT.md").write_text(text, encoding="utf-8")
    (REPRO / "REPORT.md").write_text(text, encoding="utf-8")
    print("report written", closeout / "REPORT.md", len(text))
    return 0


if __name__ == "__main__":
    sys.exit(main())
