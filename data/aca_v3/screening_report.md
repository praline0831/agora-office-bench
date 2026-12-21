# ACA V3 硬化版：构造 + 筛选结果

日期：2026-12-20 ~ 2026-12-21

## V3 做了什么（`agora_lite/aca/v3.py`）

在 V2 已验证的 gold 之上做三件确定性硬化，**gold 数值与证据锚点完全不变**：

1. **题面遮挡（obfuscation）**
   - 指标同义词：`经营活动产生的现金流量净额→经营活动现金净流量`、`归属于母公司股东的净利润→归母净利润`、
     `归属于母公司股东权益/归属母公司股东权益→归母净资产`、`资产总计→总资产`、`市盈率 P/E→市盈率（P/E）`。
   - 单位措辞：`以百万元披露→以百万人民币为单位披露`、其余 `百万元→百万人民币`。
   - 预测期后缀：`2024E→2024年预测`（数字不变，只改写法）。
   - 构建时断言：替换前后题面中的数字序列完全一致，否则丢弃。
2. **绑定级证据（binding evidence）**
   - 每个 gold 事实记录 `row_label`、`period_text`、`unit_text` 与数值锚点。
   - 判分要求：对每个数值，必须有一条 ≤700 字符的原文片段**同时包含行标签 + 覆盖数值单元格**，
     另需包含列头期间与单位的原文片段；超过 700 字符的 quote 一律不计入 binding。
3. **结构卫生**
   - 跳过 OCR 畸形数字（如 `8,316,37`），要求绑定词在原文逐字存在，排除 X6/T6/U 模板，只保留较难跨文档/T1–T3 模板。

产物：`agora_lite/data/aca_v3/`（120 families / 360 claims：T1 42, T2 42, T3 36, X1 36, X2 48, X3 18, X4 42, X5 54, X7 42）。

自检（`python -m aca.v3 --verify`）：
- 结构错误 **0**
- oracle（用原文拼出的合法答案 + 绑定证据）strict+binding **360/360 通过**
- 只贴裸数字的答案（base strict 通过但无行标签/期间/单位）**360/360 被 binding 拒绝**

## 筛选设置

- 模型：`Qwen/Qwen3.8-27B`（ModelScope，`enable_thinking=false`，`max_turns=16`，`max_tokens=2048`）
- 题目：每个 family 取 E1 变体（数值错孪生，gold=REFUTED，需判错+纠偏+证据+binding）
- 判分：`aca.run_model --binding-evidence`（V3 strict：verdict + corrected value/unit + 全部锚点证据 + binding 全过）
- 题目选择：从各模板 E1 按 id 轮询抽取候选，覆盖全部 9 个模板

## 汇总（去重后 25 个有效候选，0 strict pass）

| 失败类别 | 数量 | 说明 |
|---|---|---|
| `timeout_no_answer` | 12 | 16 轮预算内未提交答案 |
| `wrong_verdict` | 8 | 判成 SUPPORTED/INSUFFICIENT（gold REFUTED） |
| `right_verdict_wrong_value` | 2 | 判 REFUTED 但纠偏值错（Q086 / Q182） |
| `binding_only_fail` | 2 | verdict、纠偏值、证据覆盖 10/10 全对，但 binding 仅 4/10（Q236 / Q242） |
| `wrong_evidence` | 1 | 结论/值对但证据只覆盖 2/6（Q323） |
| **strict pass** | **0** | |

按模板覆盖：X1 4、X3 4、X4 4、T1 3、T2 3、X5 3、X7 2、T3 1、X2 1。

### 同批 5 题 V2 → V3 对比

| 题 | 模板 | V2 strict | V3 结论 | V3 strict | V3 失败点 |
|---|---|---|---|---|---|
| Q293 | X4 | ✅ | SUPPORTED（错） | ❌ | 同义词检索未命中目标表，误判 |
| Q236 | X3 | ✅ | REFUTED 2.78 个百分点 | ❌ | 证据 10/10 全对，binding 4/10（缺期间列头） |
| Q161 | X1 | ✅ | SUPPORTED（错） | ❌ | 只读 2 份档案即下结论（证据 2/12） |
| Q221 | X2 | ❌ | 16 轮未提交 | ❌ | 口径/检索失败 |
| Q320 | X5 | ❌ | INSUFFICIENT（错） | ❌ | 8 轮即放弃（证据 0/10） |

### 全部已筛候选（`screening_results.jsonl`，25 有效）

| 题 | 模板 | 结果类别 | 轮数 | 预测 | 证据 | binding |
|---|---|---|---|---|---|---|
| Q008 | T1 | wrong_verdict | 8 | SUPPORTED | 0/5 | 0/5 |
| Q020 | T1 | timeout_no_answer | 16 | — | — | — |
| Q032 | T1 | wrong_verdict | 4 | SUPPORTED | 5/5 | 5/5 |
| Q083 | T2 | timeout_no_answer | 16 | — | — | — |
| Q059 | T2 | wrong_verdict | 5 | SUPPORTED | 7/7 | 7/7 |
| Q074 | T2 | wrong_verdict | 9 | SUPPORTED | 7/7 | 7/7 |
| Q086 | T3 | right_verdict_wrong_value | 6 | REFUTED | 7/7 | 7/7 |
| Q161 | X1 | wrong_verdict | 10 | SUPPORTED | 2/12 | 2/12 |
| Q167 | X1 | timeout_no_answer | 16 | — | — | — |
| Q176 | X1 | timeout_no_answer | 16 | — | — | — |
| Q182 | X1 | right_verdict_wrong_value | 8 | REFUTED | 6/8 | 2/8 |
| Q221 | X2 | timeout_no_answer | 16 | — | — | — |
| Q236 | X3 | binding_only_fail | 11 | REFUTED（值对） | 10/10 | 4/10 |
| Q242 | X3 | binding_only_fail | 11 | REFUTED（值对） | 10/10 | 4/10 |
| Q248 | X3 | timeout_no_answer | 16 | — | — | — |
| Q251 | X3 | timeout_no_answer | 16 | — | — | — |
| Q260 | X4 | timeout_no_answer | 16 | — | — | — |
| Q266 | X4 | timeout_no_answer | 16 | — | — | — |
| Q275 | X4 | wrong_verdict | 11 | SUPPORTED | 0/10 | 0/10 |
| Q293 | X4 | wrong_verdict | 13 | SUPPORTED | 0/14 | 0/14 |
| Q320 | X5 | wrong_verdict | 8 | INSUFFICIENT | 0/10 | 0/10 |
| Q323 | X5 | wrong_evidence | 9 | REFUTED（值对） | 2/6 | 2/6 |
| Q335 | X5 | timeout_no_answer | 16 | — | — | — |
| Q410 | X7 | timeout_no_answer | 16 | — | — | — |
| Q416 | X7 | timeout_no_answer | 16 | — | — | — |

另有 **Q116（T3）** 在第 1 轮遇到 ModelScope `429 insufficient balance`（余额用尽）而中止，未计入模型失败；
Q110、Q194、Q218、Q224 因余额用尽未开始。

## 结论

- 25 个有效候选（覆盖全部 9 个模板）在 V3 strict 下 **0/25 通过**；模型的最强项也只是做到
  “结论+纠偏值+10/10 证据全对”，仍被 binding（缺期间列头/单位）挡下（Q236、Q242）。
- 失败并不单一：16 轮导航/检索未收敛（12）、直接判错（8）、算错纠偏值（2）、绑定证据不全（2）、证据缺漏（1）。
- 这份 25 题集合可作为 V3 hard pool；后续在额度允许时补齐 T3/X2/X7 等模板的覆盖，并可用其它
  模型/端点复筛（`--llm custom --base-url ...`）。
