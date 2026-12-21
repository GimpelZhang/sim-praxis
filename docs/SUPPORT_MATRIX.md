# 纸浅 1.1 平台支持矩阵（实测；最后验证版本）

本表只列**已真实执行并留有证据**的平台/任务族；未运行项写未运行。引擎版本为 1.1
`product/v1.1-a` 分支提交短 sha；跨版本重验（每对 ≤12 会话）按主计划 §5 须用户另批，
未另批前只标最后实测版本，不判「1.1 完整候选」。

| 平台 / 任务族 | 真实订单（入口） | 最后实测引擎版本 | 环境 / 镜像 / 平台清单 | 工程或研究结论 | 复用证据级别 | 证据根 |
|---|---|---|---|---|---|---|
| MuJoCo 3.15.0 一维倒立摆（Track 1 工程 A1） | A1 `pt-873064a2e315`（生产 CLI） | `d03ec4c`（收官修复批 `f8249d1` 未重验） | `simpraxis/track-base:t12-mujoco315`；py3.10/numpy 1.26.4/mujoco 3.15.0 | delivered/success **assisted**（4 项 B 接线缺陷 hotfix；15/15 独立验证；4/4 签收入库 v0008–v0011） | L4 同单签收 + L5 宿主独立验证 | `b_evidence/` |
| MuJoCo 3.15.0 倒立摆 频率×延迟（Track 2 研究 A2） | A2 `pt-bae859172dcf`（生产 CLI） | `d03ec4c` | 同上 | delivered/success；27 轨迹 16/27 稳定（0 ms 9/9、40 ms 7/9、84 ms 0/9）；**AC15 NOT MET**（与 A1 旋转摆资产设计不匹配） | 检索/投递有、采用无增益；结论候选经 E 批提取后签收入库 v0017 | `b_evidence/A2/` |
| ManiSkill 3.0.1 / SAPIEN 3.0.3 推物（Track 1 工程 B1） | B1 `pt-363b2972e23d`（生产 CLI） | B1 终评 `ac26023`（平台接线 `0c7fbae`/C-D3 `011b29d`） | 镜像 `sim-praxis/sandbox:phase0` + `platform_caches/maniskill_sapien/platform_profile.json`（RO PhysX 缓存 + 每会话 HOME） | delivered/success（revision-4；C-D3/C-D4 修复归一化；签收 2/2 → v0012/v0013） | L4 同单签收 + L5 独立验证 | `c_evidence/B1/` |
| ManiSkill 3.0.1 / SAPIEN 3.0.3 推物（Track 2 研究 B2） | B2 `pt-1ed048c737c5`（生产 CLI） | `cebb25d`（C-D6 修复后） | 同上 | delivered/success；6/24 成功（仅 mhigh+flow 3/3）；失败 not_in_zone_at_release 18/18；n=3 非总体估计 | 采用 B1 两条资产（`kb_usage used=true`）；结论候选 E 批签收入库 v0018 | `c_evidence/B2/` |
| RoboCasa 1.0.0 / GR00T-N1.5（Track 1 工程 C1） | C1 `pt-d43f2a9104ee`（生产 CLI） | 首跑 `f2aff1c`；正式重评 `e8d081b` | 镜像 `sim-praxis/sandbox:phase0` + `platform_caches/robocasa_vla/platform_profile.json`（GR00T checkpoint-60000 + 独立 venv） | delivered/success（revision-2）；公开 1/4 成功+独立复跑成功；隐藏留出诚实失败；签收 3/3 → v0014–v0016 | L4 同单签收 + L5 独立验证 | `d_evidence/C1/` |
| RoboCasa 1.0.0 / GR00T-N1.5 单因素（Track 2 研究 C2） | C2 `pt-bb29c0d28c37`（生产 CLI） | `fe8023b` | 同上 | delivered/success（revision-2）；4 臂×4 配对全 0/4；baseline 全败→无可比基线；不宣称鲁棒性/泛化（AC20 诚实负结论） | 跨单 C1 资产可见/投递；结论候选 E 批签收入库 v0019 | `d_evidence/C2/` |
| 基础离线入口（预览/状态/报告/离线恢复） | 无新单（E 批隔离演练；非正式生产单） | 见 `e_evidence/ac21_22/`（E 批引擎；同机新根，**不称跨机器验证**） | 独立受控 venv（core/knowledge 层；不安装三套引擎与旧 RSI 全栈）；bwrap 隔离 | AC21/AC22 演练通过；删/搬/改冻结路径与跨机器交付未做 | 离线演练（0 模型会话） | `e_evidence/` |
| Genesis / CARLA / IsaacLab-Arena / 旧 RSI 栈 | **未运行（1.1 未开正式单）** | — | 仅保留 `research-legacy` 依赖层与历史记录 | 未验证；不在此表声明支持 | — | `CLAUDE.md` 历史索引 |

## 安装层与构建方式

- 七层定义与钉版文件：`requirements/layers/{core,knowledge,feishu,mujoco,maniskill,isaac,research-legacy}.txt`；
  `python -m orchestrator.product.cli --config CFG deps [--platform P|--layer L]` 检查/报告缺件。
- core 运行时仅 Python 3.10 标准库；knowledge/feishu/mujoco 为宿主可选层；maniskill/isaac 为平台层
  （容器镜像/独立 venv，不装入 core）；research-legacy 为历史研究依赖（产品路径不需要）。
- 平台选择才检查其依赖：缺件给出准确缺件清单并阻塞（`PLATFORM_DEPENDENCY_MISSING`）；不松任何钉版。
