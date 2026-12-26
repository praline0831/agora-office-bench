# ACA V3.2：档案核验基准（作业三）

一句话版本：**这是一套给 AI 出的"查档案、辨真假"考试题（65 道），外加一套不用大模型、纯靠 Python 算对错的阅卷程序。**

## 1. 任务场景

真实工作里，经常有人拿着一份材料说："根据档案，某某公司去年利润增长了 162%。"
你的任务是翻一堆档案，判断这句话：

- **SUPPORTED（站得住）**：档案确实能推出这个结论；
- **REFUTED（说错了）**：档案和这句话矛盾，要指出正确数字是多少、单位是什么；
- **INSUFFICIENT（证据不够）**：档案里找不到足够依据，不能下结论。

我们的工作分两块：

1. **出题**：从 AGORA 官方语料（9,643 份真实工作档案，8 个领域）里自动找出事实、拼出题目，并算出标准答案。
2. **阅卷**：写一个确定性程序，检查 AI 交上来的"判定 + 正确数字 + 原文证据"对不对。**全程不用大模型当裁判。**

答案的标准格式是这样的：

```json
{"verdict": "REFUTED",
 "corrected_value": 35.28, "corrected_unit": "个百分点",
 "evidence": [{"doc_id": "doc_R02392", "quote": "档案原文逐字片段…"}]}
```

## 2. 题库（`data/aca_v3/`）

- 一共 **65 道题（65 条 claim，一题一判）**，不再是"65 题族 × 3 条改数字的近乎重复题"。
  47 道跨档案题覆盖 **26 组不同 scope**，同一组 scope 最多 4 题（旧版最多 6 题共用、35/65 落在 10 组）；
  除 X3 因语料只有 1 组合法数据-group 而保留 1 对同句式外，**没有两道题是同一句题干只换数字/年份**
  （构建与自检都会把数字抹成 `<N>` 后查重）。
- **判定分布**：SUPPORTED 22 / REFUTED 25 / INSUFFICIENT 18，三类都足够多，macro-F1 和假支持率才有意义。
- **题型 12 类**（模板见 `aca/synth_cross.py` 与 `aca/gen_u2.py`）：
  - 跨档案 47 题：X1 跨档案最高者增速、X2 跨档案极值相对差、X3 最高者的 N/D 占比变化、
    X4 最高增速者的增速差、X5 同一表内最高占比、X6 跨档案两期占比差的均值、
    X7 两端档案的**同表同期**伙伴指标倍数、X8 最高者占组内合计比重、X9 组内极差、X10 组内算术平均、
    X11 组内上升档案数；X4 明确写"增速减增速"的方向；
  - 缺证 18 题（U）：题干给出某实体某指标某期的具体数值，但全库提到该实体的**全部档案**
    （5–10 份）都查不到该期该指标的披露，且同年任何其他期间形式（如 `2024E`、`2023A` 历史实际列）
    也没有该指标的披露，gold = INSUFFICIENT（避免把预测值/实际值列当成缺失而误判）。
- **每个跨档案题的 scope 都是 3–6 份档案、3–20 条表格事实**，逐条能从程序重算并在原文定位字符；
  18 道 U 题的缺证范围是 5–10 份档案的原文全文 + 独立解析的原始表格。
- **领域**：Finance & Economics 49、Healthcare 5、Architecture 4、Agriculture 3、Business 2、Technology 2；
  法律/教育领域在官方语料里没有可用的数值表格事实（Law 只有 1 份文档 12 条增长率、Education 为 0 条），无法出这类数值核验题。
- **语言**：中文 63、英文 2（英文只保留渲染无歧义的百分比极差题，避免金额单位中英混排）。
- 为了让题"硬"且无歧义（相比旧 V2/V3）：
  1. **scope 写成字面定义**："同一张表格"就是同一个 `<table>`；比值题写明同一表内两数单位相同；
     跨期题写明同一表内同时披露两期。每道跨档案题都用**独立原始表解析器**（`rawtables.py`）重新数一遍
     scope，47/47 与 gold 完全一致。
  2. **题面藏线索**：中文题把"以百万元披露"改写成"以百万人民币为单位披露"、"2024E"改写成"2024年预测"，
     数字不变（构建与自检都断言替换前后数字序列一致）。
  3. **分层 binding**：
     - 关键绑定：每个 gold 数值都要有一条 ≤700 字的原文片段，**同时包含行标签并覆盖数值锚点**（裸数字不行）；
     - 上下文绑定：每个不同的列头期间、每个不同的单位（表上有的）各至少在一条 ≤700 字片段中出现（同表头可共用）。
  4. **筛掉脏数据**：OCR 畸形数字、可能撞名的敏感指标（市盈率/市净率/归母净利润/总资产/EBIT 等）不出题；
     指标名按行标签字面一致，同义词不算。
  5. **构建期 scope 复核**：候选在入选前就要通过独立原始表审计；若题面定义范围与 gold 不一致
     （例如长表格之间的“单位：元”标题导致解析漏项），构建时直接剔除并替补，不等到交付后才发现。
     本次构建剔除了 1 道 X8 候选。

> 档案原文太大（约 1.2GB，且有访问限制），**没有放进仓库**，仓库里只有元数据和题目。
> 需要原文时按第 4 节自己下载重建。

### `data/aca_v3/` 里每个文件的内容

| 文件 | 有什么用 |
|---|---|
| `questions.jsonl` | 题面（给 AI 看的，只有 id/domain/claim/prompt 四个字段） |
| `claims.jsonl` | 题目 + 模板/程序 + 标准答案证据（出题与审计用） |
| `gold.jsonl` | 标准答案：判定、正确值、单位、证据位置、分层绑定、U 题的缺证范围与缺失模式 |
| `docs.jsonl` | 9,643 份档案的目录信息（编号、文件名、领域、语言、指纹），**不含正文** |
| `manifest.json` / `report.md` / `verify_report.json` | 打包清单、自检报告与逐项结果 |
| `screening_report.md` / `model_runs/` | 新版抽样试跑记录与逐题轨迹 |
| `qid_pins.json` | 题号稳定映射：定向修题时未变动的题目保持原 QID |
| `legacy_v3_20261221/` / `screening_results*.jsonl` | **仅本地归档**（被 `.gitignore` 忽略，不在远端仓库），为旧版 195 claim 筛选记录 |

## 3. 目录结构

```
agora_lite/
├── fetch_agora.py / extract_real_agora.py   # 下载并解压官方档案
├── pipeline/llm.py                          # 调大模型的通用客户端
├── aca/                                     # 核心代码
│   ├── full_freeze.py / full_mine.py / full_index.py   # 登记档案 → 挖表格事实 → 建索引
│   ├── synth_cross.py / synth_chains.py                # 跨文档/单文档模板与候选程序
│   ├── rawtables.py                                     # 独立原始表解析器（scope 审计用）
│   ├── gen_u2.py                                        # 全库缺证 U 题生成与选择
│   ├── v3.py                                            # V3.2 构建 + 自检（--build / --verify）
│   ├── verifier.py                                      # 判分程序
│   ├── run_model.py                                     # 让 AI 做题的考场程序
│   ├── safe_tools.py                                    # calc / python / bash 受限工具
│   └── tests/test_safe_tools.py                         # 受限工具单元测试
└── data/aca_v3/                                         # 已做好的题库和报告
```

## 4. 怎么跑起来（照着做就行）

### 第 0 步：装环境

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

打开 `.env` 填两样东西：`HF_TOKEN`（下语料用）、大模型的地址和密钥（跑模型用）。

### 第 1 步：下载官方档案（只需做一次）

```bash
python fetch_agora.py        # 下载到 data/real_agora/docs/，约 1.2GB
python extract_real_agora.py
```

### 第 2 步：整理档案、挖事实（重做题库时才需要）

```bash
python -m aca.full_freeze    # 把全部档案登记一遍，生成 docs.jsonl
python -m aca.full_mine      # 从表格里挖出约 56 万条事实，每条带原文位置
python -m aca.full_index     # 清洗、过滤，生成可用索引
```

### 第 3 步：出题并自检

```bash
python -m aca.v3 --build                # 生成 65 道新题（确定性 seed，需 data/aca_full_run）
python -m aca.v3 --verify               # 完整自检：程序重放、scope 审计、缺证复证、变异测试、确定性重建
python -m aca.v3 --verify --offline     # 干净仓库轻量自检：不依赖 v2 facts.jsonl，跳过程序重放与确定性重建
python -m aca.verifier --self-test      # 判分器自测（默认 data/aca_v3，可用 ACA_OUT_DIR 覆盖）
```

完整 `--verify` 依赖第 2 步生成的 `data/aca_full_run/facts.jsonl`（127MB，未进仓库；用于程序重放与确定性重建）以及已下载的原始档案正文；
若只拿到仓库里的 `data/aca_v3/` + 原始档案正文，用 `--verify --offline` 仍可检查结构、近重复、scope 复用、
证据锚点、分层 binding、原始表白名单、U 缺证、变异测试和判分器度量。
`aca.verify_dataset` 是早期 V2/smoke 的校验器（要求 `facts.jsonl`），不适用于 V3.2，会用明确提示指向上面的命令。

自检（2026-12-23，`data/aca_v3/verify_report.json`）：
- 65 题：SUPPORTED 22 / REFUTED 25 / INSUFFICIENT 18；12 类模板；6 个领域；中文 63 + 英文 2
- oracle 答案 strict + 分层 binding：47/47 跨档案题通过，U 题 18/18 通过
- 只贴裸数字的答案：47/47 base strict 通过但被 binding 拒绝；缺失证据/错值/错判定变异全部被拒
- 原始表白名单 scope 审计：47/47 通过；U 题缺证复证 0 错误（含同年 `YYYYE` 预测与 `YYYYA` 历史实际列排查）
- 近重复措辞组 0（仅 X3 保留语料强制的 1 对）；跨档案 scope 复用上限 4；X7 同表同期、X4 减法方向全部检查通过
- 两次构建 claims/gold/questions 哈希一致（确定性）
- 构建期因原始表 scope 不一致剔除 1 道候选并自动替补
- 判分器自测：oracle strict=1.0、macro-F1=1.0；全判 SUPPORTED 的 naive 答案 false_support_rate=1.0

### 第 4 步：让 AI 上考场

```bash
python -m aca.run_model --data-dir data/aca_v3 --binding-evidence \
  --ids Q001,Q015,Q049 \
  --llm modelscope --model Qwen/Qwen3.8-27B --no-think --max-turns 14
```

考场上 AI 以「一轮一个 JSON 动作」与档案交互，默认最多 14 轮。动作集由 `--tool-profile` 控制
（默认 `extended`，判分器 `verifier.py` 在任何档位下都不变）：

| 档位 | 动作 |
|---|---|
| `legacy`（原 4 动作） | `search`（全库搜关键词）、`find`（文档内定位）、`read`（按偏移读）、`answer`（交卷） |
| `calc` | legacy + `calc`（AST 白名单算术表达式）+ `python`（受限 Python 计算，独立子进程限时） |
| `extended`（默认） | calc + `bash`（档案目录内只读命令白名单，建议 `grep -Hn` 以便映射 `doc_Rxxxxx`） |

`calc` / `python` / `bash` 的实现与安全边界见 `aca/safe_tools.py`（只读白名单 + AST 校验，
防误写/逃逸，非对抗性沙箱；强隔离需把整个 harness 放进容器）。用同一批题跑
`--tool-profile legacy` 与 `--tool-profile extended` 即可做 harness A/B；轨迹 JSON 会记录 `tool_profile`。
单测：`python -m unittest discover -s aca/tests -p 'test_*.py'`。

## 5. 怎么判分

一道题要同时满足下面几条，才算"全对"（strict）：

1. **判定对**：SUPPORTED / REFUTED / INSUFFICIENT 三选一必须和标准答案一样；
2. **数字对**（仅 REFUTED 需要）：容差 1%（带小量 floor 0.005），单位归一化后要一致；
3. **引用真**：AI 贴的原文片段必须能在档案里一字不差找到，并且盖住标准答案标注的**全部**证据位置
   （跨档案题即所有参与比较/计算的档案）；
4. **分层绑定**：
   - 关键绑定：每个 gold 数值都有一条 ≤700 字引用同时含"行标签 + 数值"；
   - 上下文绑定：每个不同期间、每个不同单位各至少有一条 ≤700 字引用覆盖。
   U 题判 INSUFFICIENT 时必须没有 corrected_value、没有 evidence；乱提交判定记为假支持。

## 6. 目前的结果（说点实话）

- 旧版（65 题族 × 3 claim = 195 条）存在四类问题：同一题改数字重复、没有 INSUFFICIENT、
  "同一报表"等 scope 措辞有歧义、binding 要求每个事实都带期间/单位过严导致误杀。
  本轮已重做为 **65 道独立题**（见上），并修掉口径与判分问题。
- 旧版筛选里的 Q236/Q242（X3）：模型判定、纠偏值、10/10 证据覆盖都对，但只给了 1 份档案的期间列头，
  旧 binding 4/10 判失败。新分层 binding 下这类答案会通过（关键绑定 10/10 + 期间/单位全局覆盖）。
- 新版抽样试跑见 `data/aca_v3/screening_report.md`（含逐题轨迹与失败归类）。
- **本地 Qwen4-35B-A3B-FP8 全量基线（2026-12-23，修订后 hard-65 `028cb86`，vLLM PP=4，4×RTX 5090，`--binding-evidence --no-think` + `chat_template_kwargs.enable_thinking=false`，4 分片）**：
  - 22 道改动题（16 道 gold 变更 + 6 道仅措辞）在 `a2f9200` 上重跑，Q004/Q013/Q051 在 `028cb86` 上补跑，43 道未变题沿用 2026-12-22 基线结果（逐字段不变的 43 题）。
  - **14 轮（默认协议）**：strict **1/65（1.5%）**；5 题交卷，60 题 `max_turns_exhausted`（strict 为 Q053）。
  - **48 轮（扩展预算）**：strict **26/65（40.0%）**；54 题交卷，11 题 `max_turns_exhausted`；作答中差一步（判定+数值/单位对、证据/绑定不全）9 题、判错 9 题、判定对但数值/单位错 10 题；evidence_ok 31/54、binding_ok 13/54；平均 31.3 轮 / 44.7s 一题。
  - 分判定：SUPPORTED 6/22、REFUTED 3/25、INSUFFICIENT 17/18；分模板：U 17/18，跨档案 9/47（X9/X10 各 2/5；X11/X3/X4/X7/X8 各 1；X1/X2/X5/X6 为 0）。
  -   完整轨迹：`data/aca_v3/model_runs/qwen4-35b-a3b_v32_hard65_t14_nonthink_20261223.json` / `qwen4-35b-a3b_v32_hard65_t48_nonthink_20261223.json`。2026-12-22 旧题库基线文件 `..._20261222.json` 保留作修订记录，不用于新题库评分。
- **LongCat-2.5（美团 API）全量基线（2026-12-24，hard-65 `028cb86`，`--llm custom --binding-evidence`，未关思考模式）**：

  | 预算 | strict | 交卷 / 超轮次 |
  |---|---|---|
  | 14 轮 | 1/65（1.5%） | 1 / 64 |
  | 48 轮 | 10/65（15.4%） | 11 / 54 |

  48 轮交卷 11 题：判定对 11、数值对 10、单位对 11、证据对 11；strict 通过 Q005/Q009/Q010/Q012/Q016/Q025/Q034/Q049/Q053/Q055；平均 45.9 轮 / 378.9s 一题。轨迹：`LongCat-2.5_aca_20261224_005924.json`（14 轮）/ `..._005956.json`（48 轮）。
- **LongCat-2.5 关思考对照（2026-12-24，同上配置，加 `--no-think`）**：

  | 预算 | strict | 交卷 / 超轮次 |
  |---|---|---|
  | 14 轮 | 1/65（1.5%） | 1 / 64 |
  | 48 轮 | 7/65（10.8%） | 7 / 58 |

  14 轮通过 Q010，48 轮交卷 7 题全部 strict（通过 Q006/Q009/Q010/Q016/Q020/Q021/Q049），平均 46.7 轮 / 309.8s 一题。关思考后 48 轮 strict 低于未关思考（10→7）、14 轮打平（均 1 题），思考模式帮助有限，仅省时约 18%。轨迹：`LongCat-2.5_aca_t14_nonthink_20261224.json`（14 轮）/ `..._135427.json`（48 轮）。
- **LongCat-2.6-Flash-Preview 全量基线（2026-12-24/25，美团 API，hard-65 `028cb86`，`--llm custom --binding-evidence`，默认开思考，`max_tokens=16384`）**：

  | 预算 | strict | 交卷 / 未交卷 | 分判定 strict |
  |---|---|---|---|
  | 14 轮 | 11/65（16.9%） | 15 / 50（49 轮次耗尽 + 1 LLM 400） | SUPPORTED 2/22、REFUTED 1/25、INSUFFICIENT 8/18 |
  | 48 轮 | 24/65（36.9%） | 38 / 27（26 轮次耗尽 + 1 LLM 400） | SUPPORTED 7/22、REFUTED 2/25、INSUFFICIENT 15/18 |

  48 轮作答中差一步 6、判错 2、判定对但数值/单位错 6；evidence_ok 27/38、binding_ok 11/38；平均 29.2 轮 / 383.5s 一题；分模板 U 15/18，跨档案 9/47（X10 3/5，X11/X2/X3/X7/X8/X9 各 1）。相比 LongCat-2.5（14 轮 1/65、48 轮 10/65）明显提升。轨迹：`data/aca_v3/model_runs/LongCat-2.6-Flash-Preview_aca_t14_20261224.json` / `LongCat-2.6-Flash-Preview_aca_t48_20261224.json`。
- **本地 Qwen4-35B-A3B-FP8 开思考 low 全量基线（2026-12-24，hard-65 `028cb86`，vLLM PP=4，4×RTX 5090，`--binding-evidence`，`chat_template_kwargs.reasoning_effort="low"`，`max_tokens=8192`，48 轮，4 分片）**：
  - **48 轮**：strict **38/65（58.5%）**；62 题交卷，3 题 `max_turns_exhausted`；作答中差一步（判定+数值/单位对、证据/绑定不全）7 题、判错 10 题、判定对但数值/单位错 7 题；evidence_ok 45/62、binding_ok 28/62；平均 23.2 轮 / 261.0s 一题；0 个 LLM 报错、约 90 次 invalid 轮次；整轮墙钟约 1 小时 35 分钟。
  - 分判定：SUPPORTED 13/22、REFUTED 8/25、INSUFFICIENT 17/18；分模板：U 17/18，跨档案 21/47（X10 4/5、X9 3/5，X1、X4、X5、X7、X8 各 2，X11、X2、X3、X6 各 1）。
  - 与关思考 48 轮基线（26/65，`max_tokens=3072`）相比 strict +12（新增 13 题、丢失 Q029），有作答 54→62；本档思考需更大输出预算故 `max_tokens=8192`。完整轨迹：`data/aca_v3/model_runs/qwen4-35b-a3b_v32_hard65_t48_low_20261224.json`。
- **本地 Qwen4-35B-A3B-FP8 开思考 high 全量基线（2026-12-24/25，hard-65 `028cb86`，vLLM PP=4，4×RTX 5090，`--binding-evidence`，`chat_template_kwargs.reasoning_effort="high"`，`max_tokens=8192`，48 轮，4 分片）**：
  - **48 轮**：strict **41/65（63.1%）**；63 题交卷，2 题 `max_turns_exhausted`；作答中差一步（判定+数值/单位对、证据/绑定不全）8 题、判错 8 题、判定对但数值/单位错 6 题；evidence_ok 47/63、binding_ok 28/63；平均 26.6 轮 / 420.2s 一题；0 个 LLM 报错；整轮墙钟约 2 小时 25 分钟。
  - 分判定：SUPPORTED 11/22、REFUTED 12/25、INSUFFICIENT 18/18；分模板：U 18/18，跨档案 23/47（X9 4/5、X5 3/7，X10/X11/X2/X3/X4/X7/X8 各 2，X1/X6 各 1）。
  - 三档对比（48 轮）：关思考 26/65（40.0%）→ low 38/65（58.5%）→ high **41/65（63.1%）**。完整轨迹：`data/aca_v3/model_runs/qwen4-35b-a3b_v32_hard65_t48_high_20261224.json`。
- **Harness B 对照（`--tool-profile extended`）——Qwen4-35B-A3B-FP8 low 档（2026-12-25，hard-65 `028cb86`，本地 vLLM PP=4，`--binding-evidence`，`reasoning_effort="low"`，`max_tokens=8192`，48 轮，4 分片）**：
  - **48 轮**：strict **40/65（61.5%）**；61 题交卷，4 题 `max_turns_exhausted`；作答中差一步 6 题、判错 8 题、判定对但数值/单位错 7 题；evidence_ok 50/61、binding_ok 31/61；平均 27.6 轮 / 287.0s 一题；0 个 LLM 报错。
  - 分判定：SUPPORTED 12/22、REFUTED 11/25、INSUFFICIENT 17/18；分模板：U 17/18，跨档案 23/47（X9 4/5、X10 3/5、X2 3/5，X11/X3/X4/X5/X7/X8 各 2，X1 1，X6 0）。
  - 与 Harness A（legacy low，38/65）相比 strict **+2**（新增 Q035/Q037/Q038/Q046/Q054/Q061，丢失 Q028/Q030/Q043/Q044）；有作答 62→61、evidence_ok 45/62→50/61、binding_ok 28/62→31/61。轨迹：`data/aca_v3/model_runs/qwen4-35b-a3b_v32_hard65_t48_low_extended_20261225.json`（`tool_profile=extended`）。
- **Harness B 对照（`--tool-profile extended`）——Qwen4-35B-A3B-FP8 high 档（2026-12-25，hard-65 `028cb86`，本地 vLLM PP=4，`--binding-evidence`，`reasoning_effort="high"`，`max_tokens=8192`，48 轮，4 分片）**：
  - **48 轮**：strict **32/65（49.2%）**；52 题交卷，13 题 `max_turns_exhausted`；作答中差一步 5 题、判错 9 题、判定对但数值/单位错 6 题；evidence_ok 41/52、binding_ok 23/52；平均 27.6 轮 / 578.5s 一题；0 个 LLM 报错。
  - 分判定：SUPPORTED 10/22、REFUTED 5/25、INSUFFICIENT 17/18；分模板：U 17/18，跨档案 15/47（X10 3，X2/X4/X8 各 2，X11/X3/X5/X6/X7/X9 各 1，X1 0）。
  - 与 Harness A（legacy high，41/65）相比 strict **-9**（新增 Q047/Q058，丢失 Q014/Q017/Q029/Q033/Q035/Q037/Q040/Q046/Q052/Q054/Q059）；有作答 63→52。轨迹：`data/aca_v3/model_runs/qwen4-35b-a3b_v32_hard65_t48_high_extended_20261225.json`。
- **Harness B 对照（`--tool-profile extended`）——LongCat-2.6-Flash-Preview（2026-12-25，美团 API，hard-65 `028cb86`，默认开思考，`max_tokens=16384`）**：
  - **14 轮**：strict **14/65（21.5%）**；14 题交卷且全部 strict，51 题 `max_turns_exhausted`，0 个 LLM 报错，平均 10.4 轮 / 38.8s；比 legacy 14 轮（11/65）**+3**。
  - **48 轮**：strict **22/65（33.8%）**；29 题交卷，36 题未交卷（18 题 `max_turns_exhausted` + **18 题 `503 Model temporarily unavailable` 接口错误**）；作答中差一步 1、判错 2、判定对但数值/单位错 4；evidence_ok 23/29、binding_ok 9/29；平均 27.2 轮 / 428.5s。受 18 次 503 影响，不能直接当作与 legacy 48 轮（24/65）的净对比。
  - 轨迹：`data/aca_v3/model_runs/LongCat-2.6-Flash-Preview_aca_extended_t14_20261225.json` / `LongCat-2.6-Flash-Preview_aca_extended_t48_20261225.json`。
  - Harness A→B strict 汇总：Qwen4 low 38→40（+2）、Qwen4 high 41→32（-9）、LongCat-2.6 14 轮 11→14（+3）、48 轮 24→22（-2，含 18 次 503）。
- 注：2026-12-25 上午及之前的 Qwen4 / LongCat 结果使用 legacy 4 动作 harness（Harness A：`search/find/read/answer`）；2026-12-25 下午起新增 Harness B（`--tool-profile extended`，增加受限 calc/python/bash）的对照结果。`e35a4db` 起默认已是 `extended`，复现旧结果需显式 `--tool-profile legacy`。
- **外部评审复核修复（2026-12-23 下午）**：
  ① **Q051（X6）gold 算错**：原 `parse_number` 直接删逗号，把 `doc_R02947` 股东权益合计 2021 的 OCR 单元格 `8,316,37`（同表勾稽 2,718.54 + 8,316.37 = 11,034.91）解析成 831,637，gold 因此算成 6.56 个百分点。已在 `parse_number` 补规则"末段 1–2 位的逗号是小数点"（同时修正 168 条欧式小数，如 `30,47%`/`0,61 %` 原被放大 100 倍成 3047/61），重挖 facts 并重建：Q051 的 gold 变为 **0.08 个百分点**（claim 69.34 → 3.02，判定仍 REFUTED），**其余 64 题 gold 逐字节不变**（含 QID）。
  ② **Q004/Q013（X7）"最高/最低"有符号歧义**：两题的 M=「支付股利及利息」全为负值。X7 模板改为仅在 M 存在负值时于题面补明"按表内带符号数值（代数值）比较"（英文题面同理），gold 不变（2.65 倍 / 0.24 倍）；其余 3 道 X7 正值题题面不变。
  ③ 判分器 `UNIT_ALIASES` 把 份/个/家 归一到"份"（Q021/Q035 是数档案题）。
  ④ Q004/Q013/Q051 已在 2026-12-23 基线中补跑（Q004/Q013 仍 verdict 对但 value/证据不足，Q051 48 轮未交卷；Q051 gold 与题面变化），其余 62 题不受影响。
- **评审意见修订（2026-12-23）**：① 5 道 X7 题干补明伙伴指标"同一张表格中、同期间"，3 道 X4 写明"增速减增速"；
  ② 消除 8 对"只换数字/年份"的近重复题（替换 11 道跨档案题，另 1 处 X3 因语料仅 1 组合法数据组而不可避免），
  跨档案 scope 复用从最多 6 题降到最多 4 题；③ 修好 `verifier --self-test` 默认路径、旧 `verify_dataset` 的提示，
  新增 `--verify --offline` 以脱离 v2 事实表复现检查，并修正 README 失效路径引用。
  `qid_pins.json` 锁定未变动题目编号；相对远端基线，Q006/Q009/Q014/Q016/Q021/Q027/Q029/Q034/Q036/Q043/Q050/Q053/Q057/Q059/Q062 为替换题，
  Q063 变体翻转，其余 49 题判定与答案不变（其中 Q004/Q013/Q025/Q042/Q052/Q055 仅措辞更明确）。
  上述 16 个 QID 已在 2026-12-23 修订版基线中重跑（22 道改动题重跑，43 道未变题复用旧结果）。
- **U 题缺证漏洞修复（2026-12-22 晚，基于上述全量基线发现）**：原 `canon_period` 把研报里的历史实际列 `2023A` / `2022A` 解析为空，导致 Q006/Q029/Q036/Q053 四道 U 题漏检了 scope 内的真实披露，模型判 REFUTED 才是对的。现已新增 `canon_period_actual` 并用于 U 生成与自检；这 4 题已替换为经严格复核的缺证题，其余 61 题（含 QID）逐字节不变（`qid_pins.json` 固定编号）。这 4 题已替换并在 2026-12-23 修订版基线中重跑（旧 2026-12-22 结果仅作修订记录保留）；U 题修复后 18/18 独立复核无同年披露，指标分布仍为 22/25/18。
- 已知边界：U 题缺证按"包含实体简称的档案全文 + 独立原始表解析"证明；同年任意期间形式（含 `YYYYE`、`YYYYA` 历史实际列）的披露一律排除；
  不含简称、只用全称提及同一公司的档案理论上仍可能漏检（抽检选中实体未发现这种档案），未做别名/曾用名扩展。
  REFUTED 题的 claim 与 gold 差距最小的是 Q054（6.38 vs 6.16，相对差 3.57%，仍高于 1% 容差，其余 REFUTED 均 ≥10%）；
  Q010/Q054 是唯一 1 对同句式题（年份对与 scope 不同、判定不同）；领域分布偏 Finance（49/65），Law/Education 无可用数值表格事实。
- 判卷协议：判 INSUFFICIENT 时 `corrected_value=null`、`corrected_unit=null`、`evidence=[]`；这条要求已写进题面 prompt
  和考场系统提示（否则模型判定正确却附上相关引用会被判失败）。

## 7. 名词表

| 词 | 意思 |
|---|---|
| claim / 题 | 一条待核验主张；本数据集 65 条 |
| gold | 标准答案 |
| oracle | "开卷答案"：按标准证据直接拼出来的答案，用来检验判分程序本身是否好用 |
| binding | 分层绑定证据：关键绑定（行标签+数值，逐数值）+ 上下文（期间/单位，按去重各一次） |
| strict | 严格通过：判定、数值、单位、证据、绑定全对 |
| template | 出题模板（X1–X11 跨档案，U 缺证） |
| scope | 一道题参与比较/计算的档案集合 |
