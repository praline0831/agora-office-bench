# ACA V3.2（hard-65）造题复核与抽样试跑报告

日期：2026-12-22　版本：`aca_v3.2-hard65`　seed：`aca-v3.2-hard65-20261222`
模型：`Qwen/Qwen3.8-27B`（ModelScope，`enable_thinking=false`，`--max-turns 14 --max-tokens 3072 --binding-evidence`）
解释器：`../.venvs/taskcraft312/Scripts/python.exe`（系统 python 缺 `dotenv`，不能跑考场）

## 1. 这轮改了什么（按发现顺序）

1. **65 道独立题**：1 claim = 1 题，47 跨档案 + 18 缺证；判定 22 SUPPORTED / 25 REFUTED / 18 INSUFFICIENT；
   模板 X1–X11 + U；中文 63 / 英文 2；领域 6 个（法律、教育在该语料无可用数值表格事实）。
2. **U 题年份歧义（试跑发现，真实题目缺陷）**：旧 U 题「五矿新能2024年营业成本…」的 scope 文档
   `doc_R04381` 里有 2024E 营业成本 5,585 百万元，模型据此判 REFUTED 并非完全无理。
   → `gen_u2.py` 与 `v3._verify_u` 都收紧为：**同年任意期间形式**（2024 / 2024E / 2024年预测等）
   都不得有该指标披露；重建后 18 道 U 题复查 0 冲突。
3. **U 题判卷协议歧义（试跑发现）**：模型给出 `verdict=INSUFFICIENT` 但附了相关引用片段，
   旧判分按"U 不得有 evidence"判失败。→ `v3.V3_PROMPT` 与 `run_model.py` 系统提示都明确写出
   `corrected_value=null、corrected_unit=null、evidence=[]`；重建后再试跑，同类答案 strict 通过。
4. **原始表解析器漏单位标题**：`rawtables._table_unit` 原来只回看 800 字符，`doc_R01087` 的
   "单位：万元"标题距其现金流量表 1,770 字符，导致该表事实漏解析，独立 scope 审计与 gold 不一致。
   → 改为回看 6,000 字符并取最后一个单位行；随后 `Q003` 暴露出一个真正 scope 不一致的 X8 候选
   （`doc_R05993` 的「六、期末现金及现金等价物余额」在独立解析下也合格）。
   → `v3.build` 增加**构建期 scope 复核**：被独立审计判不一致的候选直接剔除并替补（本次剔除 1 个）。
5. 旧版筛查记录、日志、旧运行轨迹已移入 `data/aca_v3/legacy_v3_20261221/`。

## 2. 三轮抽样试跑（逐题）

### 第 1 轮：重建前（4 题，留档 `legacy_v3_20261221/hard65_probe_20261222_112433.json`）

| 题 | 模板 | gold | 模型答案 | 关键失败 |
|---|---|---|---|---|
| Q004 | X8 | SUPPORTED | 未提交（14 轮耗尽） | 反复搜索/翻页、在一篇长文档里来回读 |
| Q020 | X5 | REFUTED | SUPPORTED | 只找到 1/3 范围档案，证据 2/6 |
| Q045 | X5 | SUPPORTED | 未提交（14 轮耗尽） | 多次全库搜索后仍未枚举完范围 |
| Q001 | U | INSUFFICIENT | REFUTED 5,585 百万元 | 把 2024E 预测当 2024 年实际（题目歧义） |

strict 0/4。第 4 行确认是题目缺陷，触发 U 题同年预测排除规则。

### 第 2 轮：U 修复后、提示词修复前（6 题，`model_runs/hard65_v32_20261222_113232.json`）

| 题 | 模板 | gold | 模型判定 | verdict | 证据 | binding | strict |
|---|---|---|---|---|---|---|---|
| Q001 | U | INSUFFICIENT | INSUFFICIENT | ✅ | 附了 1 条引用 → 失败 | — | ❌ |
| Q003 | X8 | SUPPORTED | REFUTED 100% | ❌ | 0/3 | 0/3 | ❌ |
| Q017 | X5 | REFUTED | REFUTED 2874.9% | ✅ 但值错 | 0/6 | 0/6 | ❌ |
| Q030 | X5 | SUPPORTED | SUPPORTED | ✅ | 0/6 | 0/6 | ❌ |
| Q039 | U | INSUFFICIENT | 未提交 | — | — | — | ❌ |
| Q049 | X2(en) | SUPPORTED | SUPPORTED | ✅ | 3/3 | 3/3 | **✅** |

strict 1/6。Q017 的 2874.9% 来自把同一档案的**两张不同表**（表 91 经营现金流 212.24、表 92 分配股利 6,101.68）拼在一起算，违反题面"同一张表格"；属于模型误读而非 gold 错误。

### 第 3 轮：最终题库（6 题，`model_runs/hard65_final_20261222_115109.json`）

| 题 | 模板 | gold | 模型判定 | 轮数 | strict | 备注 |
|---|---|---|---|---|---|---|
| Q001 | U | INSUFFICIENT | INSUFFICIENT | 6 | **✅** | 提示词修复后 `evidence=[]`，全项通过 |
| Q039 | U | INSUFFICIENT | 未提交 | 14 | ❌ | 反复搜索实体/年份/数值，还试了旧名"长远锂科"，未交卷 |
| Q015 | X8 | REFUTED | 未提交 | 14 | ❌ | 预算耗尽 |
| Q017 | X5 | REFUTED | 未提交 | 14 | ❌ | 预算耗尽 |
| Q049 | X2(en) | SUPPORTED | 未提交 | 14 | ❌ | 上轮 9 轮全对；本轮在 5 份档案间反复 `find`，未交卷 |
| Q008 | X8 | REFUTED | 未提交 | 14 | ❌ | 14 轮全用于搜索翻页 |

strict 1/6。模型行为有明显随机性（同一道 Q049 上一轮 9 轮 strict pass，本轮 14 轮未交卷）。

## 3. 自检结果（`verify_report.json`，含确定性重建）

- 题数 65；判定分布 22 / 25 / 18；模板配额全部吻合；questions.jsonl 无泄漏、题干互异；
- 47 道跨档案题：程序重放、证据锚点、分层 binding、REFUTED 值与纠偏值不重合全部通过；
- 原始表独立 scope 审计 **47/47**；U 题缺证复证 **0 错误**（含同年预测排查）；
- 变异测试：oracle 47/47，裸数字被 binding 拒绝 47/47，错值/缺证据/错判定全部拒绝；
  U 题 oracle/false-support/非空纠偏/带证据四组各 18/18；
- 判分器自测：oracle `strict=1.0`、`macro-F1=1.0`；全判 SUPPORTED 的 naive 基线
  `false_support_rate=1.0`、`strict=0.0`；
- 两次独立重建的 claims/gold/questions sha256 完全一致（determinism ok）；
- `errors_n=0`。

## 4. 失败归因与结论

- **题目侧缺陷已清零**：本轮从试跑中定位并修复了 2 个真实缺陷（U 同年预测歧义、原始表单位漏解析导致的
  scope 不一致），并把它们的检查固化到构建与自检代码里；构建期自动剔除 1 道 scope 不一致候选。
- **剩余失败都是求解侧**：14 轮预算内反复全库检索/翻页、跨多档案枚举不全、把不同表格拼在一起、
  判定正确却漏/多交证据。Q049 的两轮差异说明模型策略随机性很大，不能把单次未通过当成题目错误。
- **难度来源**：47 题需从 9,643 份档案中确定 3–6 份 scope 并逐条引用；18 题需在提到实体的 5–10 份档案中
  排除同年任意形式的披露；分层 binding 要求"行标签+数值"同框、期间/单位全局覆盖。难度来自范围判定与
  证据约束，而非单一改数字。
- **已知边界**：U 题按"含实体简称的档案全文 + 独立原始表解析"证明；未做别名/曾用名扩展。
  法律/教育领域语料中没有可用的数值表格事实，无法覆盖 8/8 领域。

产物：题库 `data/aca_v3/{claims,gold,questions,docs}.jsonl` + `manifest.json` + `verify_report.json`；
三轮轨迹分别在 `legacy_v3_20261221/` 与 `model_runs/hard65_v32_*.json`、`hard65_final_*.json`。
