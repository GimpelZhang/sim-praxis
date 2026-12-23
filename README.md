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

### 6. 后台生产服务（`worker-prod`）部署与试用

一次部署后，用户只需在前台 `run` 一句话并关掉终端；后台服务自动从队列领取任务：
发 Gate1 卡 → 批准后设计/求解/修复 → 宿主独立验证 → 发布与报告 → 逐项签收（未签收保持 pending）。
离线测试与真实运行走同一段调度代码，只在容器/模型、传输、存储边界换替身。

**配置示例**（在 §2 的配置基础上补齐；不含任何密钥与真实接收人 ID，`human_approver_id` 用占位符）：

```json
{
  "root": "/home/<user>/simpraxis-demo/product_root",
  "bank_mode": "private",
  "track1_bank": "/path/to/track_1.txt",
  "track2_bank": "/path/to/track_2.txt",
  "run_mode": "production",
  "human_approver_id": "human:owner",
  "external_contact_scope": ["model provider endpoint only"],
  "authorized_link_hosts": [],
  "extra": {
    "execution_enabled": true,
    "worker_poll_s": 2.0,
    "lease_ttl_s": 120,
    "executor": {"kind": "container", "image": "<runtime-image>"},
    "platforms": {
      "mujoco": {
        "image": "<runtime-image>",
        "platform_profile": "<optional-platform-profile.json>",
        "design_timeout_s": 2400,
        "solve_timeout_s": 2700,
        "gate1_timeout_s": 3600,
        "signoff_timeout_s": 3600
      }
    },
    "default_research_platform": "<optional-platform-key-for-research-orders>",
    "data_root": "/path/to/kb-data",
    "kb_root": "/path/to/public-kb"
  }
}
```

- **兼容门**：只有 `extra.execution_enabled` 显式为 `true` 才执行；否则 `worker-prod` 行为同旧版只读检查
  （输出 `blocked`/`ready_check`，`started=0`，不执行）。
- **能力不足阻塞**：缺 `extra.executor`/镜像/平台依赖时输出阻塞原因与 `fallback="none"`，绝不回退 toy。
- **领取与选取顺序**：每个 tick 先 `reconcile_stale()`（到期租约先审原进程/容器/未决副作用，原进程活着不动）；
  再做非阻塞值班（`awaiting_confirmation/authorization` 确认+生成契约+发/轮询 Gate1 卡；
  `delivered` 且签收 pending 调 `poll_signoff`，重启后由循环续办）；最后按队列 FIFO
  至多领取/执行 **一单** 已批准的 `queued` 任务。值班不占主槽、不消耗“一单”配额，
  因此待批/待签轮询不会让后面的已批准任务饿死。
- **后台启动（一条命令）与停止（不安装系统服务）**：

```bash
CFG=~/simpraxis-demo/config.json
nohup $PY -m orchestrator.product.cli --config "$CFG" worker-prod \
  > ~/simpraxis-demo/worker.log 2>&1 &
echo $! > ~/simpraxis-demo/worker.pid
# 停止：kill $(cat ~/simpraxis-demo/worker.pid)
# 单次最多执行一单（含非阻塞值班）：worker-prod --once
```

- **修订子命令**：重开已交付任务走 `cli revision <task_id> [--reason ...]`；`live_service` 不再有独立 `__main__` 入口。
- **Gate1 待对账**：若 Gate1 停在待对账（已存卡摘要与本次绑定不一致，`gate1_effect_reconcile_required`），不要复用旧卡点击或静默重发；取消该任务（`cli cancel <task_id> --reason ...`）后重新 `cli run` 提交新任务。
- 研究单（track_2 契约 v2）默认不弹签收卡、发布后生成研究候选；track_1 结果发布后逐项签收。

## 两条工单真实演示记录（2026-12-19）

所有数字均引用已归档证据，不重写历史读数；证据根
`/mnt/artifacts/simpraxis/product/b3_evidence/`。

| 工单 | 一句话交办 | 真人 Gate1 | 真实执行 | 宿主独立验收 | 结果与签收 |
|---|---|---|---|---|---|
| A（Track 1，MuJoCo 直线滑台） | 状态反馈停靠到目标点，批量初态+视频+可复用轨迹工具 | 真实飞书卡，用户本人 approve | 容器 `simpraxis/track-base:t12-mujoco315`，fresh 会话 s1（1/6、0/2 修复、780.25s，rc=0） | `t5_verify/round1.json` `accepted=true`：8/8 隐藏初态 + 2/2 隐藏扰动，独立 `mj_step` 最大差 ≤1e-8，停稳/力界通过，8 组 batch、32 真实渲染帧、24.0s 视频 | 结果卡 `om_x100b7d50…` + 原生视频经用户本人签收；6 项私有签收候选写入私有数据层 v0001..v0006（每项独立回执） |
| B（Track 2，制动延迟物理题） | 分析不同初速下制动信号延迟 0/20/40 ms 的附加滑移，给推导与实测边界 | 真实飞书卡，用户本人 approve | 新任务、新空工作区，fresh 会话 s1（1/6、0/2 修复、435.33s，rc=0）；经只读 KB 快照主题检索命中 T5-C1 | `t7_verify/round1.json` `accepted=true`：9/9 组停稳、施力延迟协议审计、隐藏离网场景与取消制动负控全过 | 结果卡经用户 `t7-result-ack` 真实签收；**20 ms 延迟直接回答：初速 0.2 / 0.5 / 1.0 m/s 分别多滑 4.000 / 10.000 / 20.000 mm**（实测关系；理论理想关系仅作独立核对） |

## SimPraxis 1.1 轻量安装、迁移恢复与研究候选（E 批 T7）

以下为 1.1 收尾增补；1.0 的离线演示与两条真实工单记录保持原样（历史读数不重写）。

### 轻量安装分层（不把平台强装进 core）

依赖按 `requirements.lock` 与实际导入图分为七层，钉版文件在 `requirements/layers/`：
`core`（命令行/任务系统/配置/基础验证；**运行时仅标准库**，文件内为 pytest 基础验证闭包）、
`knowledge`（检索/生产索引/向量模型：numpy/PyYAML/fastembed）、`feishu`（lark-oapi/requests）、
`mujoco`（宿主 MuJoCo 验收）、`maniskill`、`isaac`（平台层：容器镜像/独立 venv，不装入 core）、
`research-legacy`（历史 RSI/旧图，产品路径不需要）。

```bash
# 仅查看各层状态（不联网）与锁覆盖核对；不修改任何已装环境
$PY -m orchestrator.product.cli --config ~/simpraxis-demo/config.json deps
# 选择某平台时才检查其依赖；缺件给准确缺件清单并阻塞（exit 2）
$PY -m orchestrator.product.cli --config ~/simpraxis-demo/config.json deps --platform core
$PY -m orchestrator.product.cli --config ~/simpraxis-demo/config.json deps --platform maniskill
```

在独立受控环境中安装某宿主层：`python -m pip install -r requirements/layers/<layer>.txt`
（版本全部钉死，不松版；不改指定 venv）。`semantic_index`/`migration`/`retrieval`/`solutions.resolver`
的重量依赖已改为函数内延迟导入，缺件时给出层与钉版提示。平台支持的最后实测版本见
[`docs/SUPPORT_MATRIX.md`](docs/SUPPORT_MATRIX.md)。

### 全新根迁移恢复与离线回放（AC21/AC22）

```bash
# 新根恢复前五项校验（哈希/版本/维度/可见性/依赖）与物化；公开与私有清单不混装
$PY -c "from orchestrator.product import migration as M; print(M.restore_package('<manifest.json>', payload_roots={'public': '<payload>'}, dest_root='<new_root>'))"
```

私有清单构建会逐件纳入已签收解法包多文件、排除已撤销项并随包恢复 `revocations.json`；
缺件/摘要不符/许可未授权/路径依赖原开发目录/符号链接回读/权限错误分别以明确 `ProductError`
拒绝。迁移恢复演练证据在 `/mnt/artifacts/simpraxis/product/e_evidence/ac21_22/`
（**同机新根**，不称跨机器验证；删除/搬迁/改冻结路径仍须另批）。

### 资源预置包络（ProductConfig.provisioning，常设授权）

```json
{
  "root": "/home/vipuser/simpraxis-demo/product_root",
  "provisioning": {
    "allowed_sources": ["hf-mirror", "mirrors.aliyun.com"],
    "max_batch_download_bytes": 10737418240,
    "min_free_bytes": 21474836480,
    "cleanup_roots": ["cache", "tmp"],
    "download_root": "cache/downloads"
  }
}
```

- 允许来源默认仅 `hf-mirror`（`hf-mirror.com`）+ 配置显式白名单，其他来源拒绝；
- 单批下载声明总量上限默认 10 GiB；磁盘底线硬下限 20 GiB（配置不得低于）；
- 仅开放许可（Apache-2.0/MIT/BSD/CC-BY 等）可自动预置，受限/未知许可仍须用户逐次批准；
- 清理只允许 `cleanup_roots` 之下的字面绝对路径（禁通配符/符号链接/根自身/他方目录），
  任何删除前先 ls 枚举并写 `state/provisioning_audit.jsonl`；硬规则 6 删除守卫不放宽；
- 平台就绪检查在包络内自动预置并报告回执，越界抛 `ProductError` 停下请示。
  本批只交付代码与离线 fixture 测试，未执行真实下载。

### 研究结论 → 知识候选（契约 v2 默认生成；确定性、0 模型会话）

```bash
$PY -m orchestrator.product.research_extract \
  --result <result.json> --intake <intake.json> --evidence-dir <evidence_dir> \
  --label a2 --out-dir <new_dir>
```

- 只读研究单 `result.json` 与 `intake.json`，不改写原 result；输出沿用现有候选 schema
  并显式携带六字段（结论/适用条件/局限/证据/拟入库范围/来源）。
- 新研究契约 v2（`contract_version: 2` 且 `signoff_required: false`）默认生成
  `research_candidates`；历史研究单 `signoff_required=false` 为机制事实，不改写。
- 签收仍逐项由真人飞书卡点击；签收项经生产七步链真实写入（逐项刷新 current）。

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
# 产品测试（2026-12-21 E 批：tests/product 全过；1.0 B4 终态基线 116 passed）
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
- SimPraxis 1.1 各批台账：`~/文档/SimPraxis_1.1_Plan_Complete.md`、`SimPraxis_1.1_Batch{A,B,C,D,E}_*_{Summary,Complete}.md`；
  平台支持最后实测版本见 `docs/SUPPORT_MATRIX.md`。
