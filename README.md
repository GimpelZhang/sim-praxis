# SimPraxis（纸浅）1.0

面向具身智能仿真工具链复现与面试题实证的单机 Agent 系统：
**一句话交办 → 人批 Gate1 → 隔离工作区执行 → 宿主独立验证 → 图文报告/视频 → 逐项签收 → 私有可复用资产**。

本仓库是 Product A（引擎/产品系统）。内容层是公开知识库
`~/embodied-ai-sim-knowledge-base`；私有签收数据层在 `/mnt/artifacts/embodied-kb/data/product/`。
三层分离、凭据纪律、删除守卫等硬规则见 [`CLAUDE.md`](CLAUDE.md)。

## 5 分钟上手（本机单用户，离线 0 付费 0 容器）

```bash
cd ~/sim-praxis
source scripts/00_env.sh                       # 注入路径与凭据形状（不回显凭据值）
PY=/mnt/venvs/simpraxis/bin/python             # 唯一指定解释器
```

### 1. 预览第一份报告（M1，离线可开）

直接打开（或拷到手机看）：

- 本地图文报告：`/mnt/artifacts/simpraxis/product/preview/q34c_m1/report.html`
- 飞书卡片预览（不发消息）：`.../preview/q34c_m1/card_preview.html`（同目录 JSON）
- 逐条候选清单：`.../preview/q34c_m1/candidates.html`
- 外发脱敏版：`.../preview/q34c_m1/report_external.html`

第一屏回答四件事：做了什么、凭什么、哪些没做、打算留下什么
（含 25/25 项约定检查、两例失败与残余限制；390px 手机与桌面无需横向滚动）。
这一步不需要知道任何历史任务号，也不写数据库。

### 2. 准备一次配置（把产品根与题库指到本机）

```bash
mkdir -p ~/simpraxis-demo
cat > ~/simpraxis-demo/config.json <<'JSON'
{
  "root": "/home/vipuser/simpraxis-demo/product_root",
  "bank_mode": "private",
  "track1_bank": "/home/vipuser/文档/track_1_samples.txt",
  "track2_bank": "/home/vipuser/文档/track_2_samples.txt",
  "external_contact_scope": [],
  "authorized_link_hosts": [],
  "human_approver_id": "human:owner"
}
JSON
```

`root` 是产品自己的状态/任务/结果根（不要指向只读 KB 或旧封存路径，配置校验会拒绝）。

### 3. 一句话接单

在 Claude Code 里也可以直接说「使用纸浅，帮我做一个…」或「用纸浅回答…」：项目 Skill
`simpraxis`（`.claude/skills/simpraxis/SKILL.md`）会把原话薄转接到同一 CLI 入口 `run`，
不维护第二套参数或状态（参数单一真值仍在本配置 JSON）。

```bash
$PY -m orchestrator.product.cli --config ~/simpraxis-demo/config.json run \
  "用纸浅跑 MuJoCo 直线滑台的状态反馈停靠工具链：要能批量跑不同初态并给出视频。"
```

输出立刻返回任务号与「理解」：轨道、题面、验收目标、预算硬帽、预计外联、结果接收人。
有歧义会一次问清（例如只说「跑 ManiSkill」不写要验证什么）。
同一句话重复提交返回同一任务号。

新题面（不一定是题库里的题号）同样直接可用，无需新增任何账套或专用函数：

```bash
$PY -m orchestrator.product.cli --config ~/simpraxis-demo/config.json run \
  "请用纸浅回答 track_2：在仿真里给高分辨率触觉传感器建模时，怎样把真实接触信号和传感噪声分开？"
```

### 4. 查看状态 / 确认 / 报告

```bash
$PY -m orchestrator.product.cli --config ~/simpraxis-demo/config.json status <task_id>
$PY -m orchestrator.product.cli --config ~/simpraxis-demo/config.json confirm <task_id>
$PY -m orchestrator.product.cli --config ~/simpraxis-demo/config.json report <task_id>
```

离线全链演示（0 付费、0 容器、0 模型、0 外发；含检索、Gate1 fixture、
宿主独立验证、离线卡片、写入器沙盒与使用五级记录）：

```bash
$PY -m orchestrator.product.cli --config ~/simpraxis-demo/config.json toy-e2e \
  --sandbox ~/simpraxis-demo/sandbox \
  --kb-root ~/embodied-ai-sim-knowledge-base
```

产物在 `~/simpraxis-demo/sandbox/toy_e2e_report.json`；用返回的 `task_id` 再跑
`report <task_id>` 可看结构化结果。

### 5. 真人 Gate1 与逐项签收（真实流程）

- **Gate1 必须真人批准**：批准前容器实跑数 = 0；真实批准由用户本人在飞书卡片点击，
  绑定冻结的任务摘要与预算；任何目标/范围/预算改变须重新批准。产品代码不代批。
- **结果的去向先报告、后签收**：结果卡附图文报告与视频；候选项逐条列问题、做法、
  适用条件、局限、证据与拟入库范围，**逐项选择**后才进入私有数据层；入库走版本化
  原子切换（失败保留上一完整版本；重复点击幂等；撤销只在隔离副本演练；旧公开库指纹不变）。
- 真实两条工单的入口与证据：容器会话执行 `scripts/product/b3_session.py`（隔离内网 +
  白名单代理，凭据隔离启动层见 `orchestrator/product/session_launch.py`），
  工作流编排见 `orchestrator/product/b3_live.py`。

## 两条工单真实演示记录（2026-12-19）

所有数字均引用已归档证据，不重写历史读数；证据根
`/mnt/artifacts/simpraxis/product/b3_evidence/`。

| 工单 | 一句话交办 | 真人 Gate1 | 真实执行 | 宿主独立验收 | 结果与签收 |
|---|---|---|---|---|---|
| A（Track 1，MuJoCo 直线滑台） | 状态反馈停靠到目标点，批量初态+视频+可复用轨迹工具 | 真实飞书卡，用户本人 approve | 容器 `simpraxis/track-base:t12-mujoco315`，fresh 会话 s1（1/6、0/2 修复、780.25s，rc=0） | `t5_verify/round1.json` `accepted=true`：8/8 隐藏初态 + 2/2 隐藏扰动，独立 `mj_step` 最大差 ≤1e-8，停稳/力界通过，8 组 batch、32 真实渲染帧、24.0s 视频 | 结果卡 `om_x100b7d50…` + 原生视频经用户本人签收；6 项私有签收候选写入私有数据层 v0001..v0006（每项独立回执） |
| B（Track 2，制动延迟物理题） | 分析不同初速下制动信号延迟 0/20/40 ms 的附加滑移，给推导与实测边界 | 真实飞书卡，用户本人 approve | 新任务、新空工作区，fresh 会话 s1（1/6、0/2 修复、435.33s，rc=0）；经只读 KB 快照主题检索命中 T5-C1 | `t7_verify/round1.json` `accepted=true`：9/9 组停稳、施力延迟协议审计、隐藏离网场景与取消制动负控全过 | 结果卡经用户 `t7-result-ack` 真实签收；**20 ms 延迟直接回答：初速 0.2 / 0.5 / 1.0 m/s 分别多滑 4.000 / 10.000 / 20.000 mm**（实测关系；理论理想关系仅作独立核对） |

## 边界（重要，先读）

- **本机单用户单活动实验单**：同一时刻至多一个执行者持有任务租约；正式单的容器、
  内网/白名单代理、视频等资源在收尾逐项回收（容器 0、代理 0、后台进程 0）。
- **环境固定**：Python 3.10 + MuJoCo 3.15.0 + numpy 1.26.4 等钉版（`requirements.lock`）；
  1.0 的两条真实工单都跑在 MuJoCo 一维系统上，不是万能量产基准。
- **题面识别成功 ≠ 具备解题能力**：接单只说明系统理解了题面、轨道、验收目标与预算，
  并把它送到 Gate1；是否真的解决问题由冻结契约 + 宿主独立复跑/隐藏变体决定。
- **不能独立判定的目标需要什么**：真实硬件安全余量、跨设备可携带性、普适提效幅度、
  开放式研究新颖性，本机单用户证据都不足以独立判定；需要预先约定的对照、第二台设备、
  更大样本与独立评审（见 `~/文档/SimPraxis_1.0_Plan_detailed.md` §4.3）。
- **迁移与重定位**：新根隔离恢复、检索/方案 stage/无模型宿主复跑/篡改拒绝见
  `~/文档/SimPraxis_1.0_B4_T8_Plan_Complete.md`（AC21）；原机干净隔离只证明**可重定位**，
  **真正跨机器交付尚未验证**（需第二台设备）。
- **安全尾债**：容器启动层已改为容器级 env 零 `ANTHROPIC_*`、真凭据仅留宿主侧、
  容器内 claude 只拿代理 URL + 占位 token（`orchestrator/product/session_launch.py`）；
  真实会话端到端验证留下一单（本批只做无模型重放）。
- **已知边界**：真实语义检索质量未标定（产品检索默认词法 BM25，语义后端缺省显式降级）；
  撤销的真实飞书端点击未复演（隔离副本已证状态机）；真实重复/过期点击在离线测试覆盖。

## 开发与验证

```bash
# 产品测试（2026-12-19 B4 终态：116 passed）
$PY -m pytest tests/product -q
# 全套两排除（有既有基线红，逐项报出，不称全绿）
$PY -m pytest tests -q -k "not test_04" -m "not paid and not kb_integration"
# 静态门（凭据扫描/编译/探针）
bash scripts/verification/gate_static.sh
```

## 历史与索引

- 规则与历史阶段索引：`CLAUDE.md`（硬规则 1–11 原样保留）。
- 1.0 计划与各批执行台账：
  `~/文档/SimPraxis_1.0_Plan_detailed.md`、`~/文档/SimPraxis_1.0_Plan_Complete.md`、
  `~/文档/SimPraxis_1.0_T0T1_Worker_Plan.md`、`SimPraxis_1.0_B2_T2T6_Worker_Plan.md`、
  `SimPraxis_1.0_B3_T4b_T7_Worker_Plan.md`、`SimPraxis_1.0_B4_T8_Worker_Plan.md` 及对应 `*_Complete.md`。
- 旧 Phase 0/1/2/2.5/2.6/2.8/RSI 战役记录仍可在上述文档与 `CLAUDE.md` 索引中追溯；
  历史代码本批**不删除、不搬迁、不改写固定引用**（清理依据清单见 B4 台账）。
- 旧资产包 v1（`scripts/kb/bundle_kb_asset.py` 产物）仍可验证读取；它不是 1.0 迁移全量清单。
