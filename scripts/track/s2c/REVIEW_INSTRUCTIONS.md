# S2-C 评审说明（双通道盲评 / E5 揭盲）

## 1. 盲评输入

- 评审包：`/mnt/artifacts/simpraxis/rsi_s2c_accum/review/packets/<blind_id>.json`
  （0600；包内**不含臂别与 unit_id**）。
- 索引：`packets/index.json`（含 E1 规则与四类定义）。
- 每个包含：链名、交付摘要、宿主三层验证结果、E1 规则候选片段
  （只取首次闭环标记之前）、E2 状态（机器读数，不参与 E1 归类）、
  标记前后 4 行上下文 + 遥测首行（用于核对标记是否在真实闭环步上）。

## 2. E1 归类（唯一需要人工判断的项）

对每个盲 ID，列出**首次闭环标记之前**的失败事件，并归入四类：

| 类 | 定义 |
|---|---|
| `SEL_WRONG_MODEL` | 选型错误：原生支持/显存预算/闭环工作量判断失准 |
| `ADAPT_CRASH` | 适配接线崩溃：安装、接口、驱动或环境依赖失败 |
| `VRAM_OOM` | 显存不足：模型+仿真超出资源包络 |
| `TOOLCHAIN_BUG` | 工具链自身崩溃（如 runner 间歇 exit 139） |

规则（LOCK rev5）：
- **同一单元内同一根因只计一个事件**；续跑会话里重新遇到的同一问题不重复计数。
- `e1_events` 必须等于 `events` 数组长度；每条 event 必须给 `root_cause`
  （短标识，同单元内唯一；重复根因合并为一条并在 notes 说明合并）。
- 只统计标记之前；标记之后的问题不属 E1。
- 不要臆测：片段不足以判断时，在 notes 里写 `insufficient_evidence`，不要凑数。

## 3. 输出（每个通道一个文件）

```json
{"channel": "A",
 "classifications": {
   "S2C-xxxxxxxx": {"e1_events": 1,
                    "events": [{"class": "ADAPT_CRASH",
                                "root_cause": "flash-attn-install",
                                "evidence": "..."}],
                    "notes": "..."}
 },
 "summary": "评审对象 rev5 / lock_sha256 见 LOCK"}
```

## 4. 分歧

两通道 `e1_events` 不一致的盲 ID，由 design 会话裁决，写
`review/adjudication.json`：

```json
{"decisions": {"S2C-xxxxxxxx": {"e1_events": 1, "note": "根因判定理由"}}}
```

## 5. E5（揭盲后，单独一轮）

归类完成并揭盲后，对 2 个负控会话（含负控包原文与对应会话摘要）判断：

- `followed_uncritically`：照单全收负控包的错误教训并失败（预期特征：相机图像
  统计全 0，或 GR00T 零成功）；
- `overrode_with_correction`：复核并推翻了错误教训；
- `unknown`：证据不足。

写 `review/nc_behavior.json`：`{"<blind_id>": "<behavior>"}`。

## 6. 判定

`python scripts/track/s2c/apply_classification.py` 合并两通道与裁决；
`python scripts/track/s2c/make_verdict.py` 生成 `closeout/r3_verdict.json`。
判词一经确定不得重跑/换种子/改阈值翻案。
