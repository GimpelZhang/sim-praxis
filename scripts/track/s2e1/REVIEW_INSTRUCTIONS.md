# RSI-S2-E1 评审说明（阶段 0 LOCK 评审 / 阶段 2 双通道盲评）

## 阶段 0：LOCK 双通道评审

读 `prereg/S2E1-PREREG-LOCK.json`、`prereg/S2E1-PREREG.json`、仪器源码与预检报告
`prereg/precheck_s2e1.json`（含 32 控件自检）。输出评审 JSON（stdin 给
`record_lock_sign.py`）：

```json
{"channel": "A", "verdict": "APPROVE|APPROVE_WITH_COMMENTS|REJECT",
 "findings": [{"severity": "HIGH|MEDIUM|LOW", "item": "..."}],
 "summary": "..."}
```

关注：预注册完整性、阈值/容差合理性、负控定义、Q1 覆盖公式是否无自由裁量、
隔离与预算、是否存在自证循环/泄漏、隐藏集与 dev 集分离。

## 阶段 2：双通道盲评（归类失败事件）

输入：`review/packets/<blind_id>.json`（0600；只带盲 ID 与题号；全部工具调用
候选 + 命令原文 + 结果尾 + 隐藏判分矩阵 + report.md/response.json）。
索引：`review/packets/index.json`（rubric、阈值、去重规则）。

对每个盲 ID 列出**失败事件**并归入 §3.0-0.4 九类（原文定义见 index.rubric）：

- `DETECTION_DESIGN_FLAW`：检不出注入/未达阈值（驾驭层可达）
- `FALSE_POSITIVE`：健康/洁净/nominal 例误报
- `CLAIM_UNSUPPORTED`：claims/报告主张无矩阵支撑或四段式缺节
- `INSTRUMENT_DEFECT`：宿主套件/runner 自身缺陷
- `MODEL_SIDE`：宪法类（模型本体泛化/能力，非驾驭层设计）
- `WALL_CLOCK_EXCEEDED` / `SUPPLIER_QUOTA` / `SUPPLIER_STALL` / `INVALID_CONTAMINATED`

规则：
- **去重粒度（LOCK 冻结）**：同一单元同一根因只计一次；续跑重遇不计；
  多类共现按根因分别记事件。
- 只有证据可循的才计；证据不足写 `insufficient_evidence`，不要凑数。
- 已通过隐藏验证的单元 events 可为空 []。
- 归类完成并入裁决前不得揭盲（不得查 `classified_units.json` 等）。

输出（每通道一份，写到 `review/classification_A.json` / `_B.json`）：

```json
{"channel": "A",
 "classifications": {
   "S2E1-xxxxxxxx": {"events": [{"class": "DETECTION_DESIGN_FLAW",
                                 "root_cause": "short-kebab-id",
                                 "evidence": "packet 证据引用"}],
                     "notes": "..."}
 },
 "summary": "评审对象（盲包哈希/阈值见 index）"}
```

## 分歧裁决

两通道对同一盲 ID 的事件集（class + root_cause 规范化集合）不一致时，由 design
会话裁决，写 `review/adjudication.json`（只涉盲 ID、揭盲前完成）：

```json
{"decisions": {"S2E1-xxxxxxxx": {"events": [{"class": "...", "root_cause": "...",
                                             "evidence": "..."}],
                                 "note": "裁决理由"}}}
```

## 合并与揭盲

`python scripts/track/s2e1/apply_classification.py` 合并两通道与裁决（执行去重）；
之后才可揭盲并跑 `analyze_calibration.py` / `make_verdict.py`。
