---
name: simpraxis
description: 纸浅（SimPraxis）项目 Skill 薄转接：把用户在 Claude Code 里的自然语言交办原样转给 orchestrator.product.cli 接单/查看，不维护第二套参数和状态（参数单一真值在 CLI 配置 JSON）。触发词：使用纸浅、用纸浅回答、纸浅、track_2 题号、看看报告。
triggers: ["使用纸浅", "用纸浅回答", "纸浅", "track_2", "题号"]
---

# 纸浅（SimPraxis）薄转接

本 Skill 只是**薄转接**：把中文自然语言原样送进产品 CLI 的同一入口；不复制参数、不新建状态、不代批。
参数与状态只由 `orchestrator/product/cli.py` 及其 `ProductConfig` 配置文件维护。

## 唯一真值与入口

- **参数单一真值**：CLI 的产品配置 JSON（见 `README.md` §2 的 `~/simpraxis-demo/config.json`；可用 `SIMPRAXIS_PRODUCT_CONFIG` 指向它）。
  产品根、题库路径、预算帽、接收人全在配置里；本 Skill 不定义/不保存任何额外参数或状态。
- **唯一入口**（在交付树根执行；1.1 轻量安装的 core 层只需 Python 3.10 标准库，
  可用 `SIMPRAXIS_PYTHON` 显式指定独立受控环境的解释器；必要时先 `source scripts/00_env.sh`，不回显凭据）：
  ```bash
  CFG="${SIMPRAXIS_PRODUCT_CONFIG:-$HOME/simpraxis-demo/config.json}"
  PY="${SIMPRAXIS_PYTHON:-python3}"
  "$PY" -m orchestrator.product.cli --config "$CFG" <命令>
  ```
- 缺平台/缺依赖会明确报错并阻塞（`PLATFORM_DEPENDENCY_MISSING`）；用同一 CLI 的
  `deps --platform <core|mujoco|maniskill|robocasa|feishu>` 查看缺件清单，**不要**把平台强装进 core，
  也不要松任何 pinned 版本。轻量安装不绕过真人 Gate1/签收与验收条件。
- 配置不存在：提示用户按 README §2 创建；不要自造第二套配置/状态，也不要直接操作 SQLite 数据库。

## 自然语言接单 → CLI `run`

把用户整句话**原样**作为 `run` 的单个参数（不改写、不补充参数、不拆成自创字段），并在接单前当场与用户确认 3–6 条“怎样算做成、怎样不算”的人话验收条款（由接单会话起草，用户确认或修改后随 `--clause` 逐条传入；不得代批、不得回退通用套话）：

```bash
"$PY" -m orchestrator.product.cli --config "$CFG" run "<用户原话>" \
  --clause "<条款1>" --clause "<条款2>" --clause "<条款3>"
```

- 条款 3–6 条、每条须是用户确认/修改后的原文；缺失或数量不符时 CLI 返回
  `needs_clarification` 要求补充，**不要自造条款或回退默认套话**。
- 这些条款会显示在首次 Gate1 卡并进入绑定摘要；设计会话只能把它们逐条映射到
  检查，不得改写或漏掉。

覆盖主计划 §2.1 的话术（全部走同一个 `run`，解析/预算/歧义/接收人均由 CLI 单一真值决定）：

- `使用纸浅，帮我做一个根据位置反馈自动刹停的 MuJoCo 滑台 demo`
- `用纸浅回答：滑台制动晚到 20 毫秒，会多滑多少？`
- `用纸浅回答 track_2 题号 24`（同入口支持 `track_2` 题号指定与自由文本）
- 其他 `track_1`/`track_2` 自然语言：原样传给 `run`，不维护第二套解析器或参数。

结果处理：

- `status=needs_clarification`：把 `clarifications` 原样转告用户并等待回答，不猜、不替用户补全。
- `status=accepted`：**提交后必须把 `task_id` 告诉用户**，并展示 `understood`（轨道/题面/验收目标/预算帽/预计外联/接收人）；
  同一句话重复提交由 CLI 幂等返回同一 `task_id`。
- **后台服务未运行时直说「未领取」**：`run` 只负责接单入队，实际领取/发 Gate1 卡由后台
  `worker-prod` 服务完成（部署与启停见 `README.md` §6）。若服务没在跑（或配置未启用执行），
  不得声称任务已开始/已执行，明确告诉用户「未领取」。
- **Gate1 待对账（存卡摘要与本次绑定不符）**：不得复用旧卡点击或反复重发；告知用户按 `README.md` §6 取消该任务后重新 `cli run` 提交新任务。

## 状态 / 确认 / 报告（同一 `task_id` + 同一配置）

```bash
"$PY" -m orchestrator.product.cli --config "$CFG" status <task_id>
"$PY" -m orchestrator.product.cli --config "$CFG" confirm <task_id>
"$PY" -m orchestrator.product.cli --config "$CFG" report <task_id>
```

- 不新造任务号、不另维护任务状态文件；状态/报告以 CLI 输出为准。

## 离线试用（0 付费 / 0 外发）

```bash
"$PY" -m orchestrator.product.cli --config "$CFG" toy-e2e \
  --sandbox ~/simpraxis-demo/sandbox --kb-root ~/embodied-ai-sim-knowledge-base
```

## 纪律

- 不调用旧网关/旧图/旧账；不自动批准 Gate1（真人批准必须由用户本人操作）；不发送真实飞书；不写 KB 或私有数据层；不推送/不公开。
- 如果用户要求「批准 / 入库 / 公开」，告知必须由真人在既有 Gate1 / 签收通道操作；本 Skill 不代批。
