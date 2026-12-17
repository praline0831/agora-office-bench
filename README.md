# AGORA-Lite：办公档案接地推理解题与评测流水线

面向作业三的 benchmark 构建流水线。参考 **AGORA**（Guo et al., **EMNLP 2026 Oral**, arXiv:2606.24526）的三阶段 agentic 合成范式，做纯 Python + LLM API 的轻量实现——**无 Docker、无 E2B、无 OCR**，本机即可出题与评测。

> 选题：**办公档案接地推理（Archive-Grounded Workplace Document Reasoning）**
> 评测能力：Agent 在混乱办公档案中定位稀疏证据、跨文档对齐术语/单位/时间口径、多步计算得出**唯一可验证数值答案**的能力。

---

## 0. 组员上手指南（先读这一节）

这一节让新组员从零到能跑：**装环境 → 配 token → (A) 出题 / (B) 跑 scaling**。所有命令都在本目录 `agora_lite/` 下执行。脚本支持**任意 OpenAI 兼容模型**，填你自己的 token 即可。

### 0.1 环境准备

需要 **Python 3.10+**（开发用 3.12）。两条路任选：

```bash
# 方式一：复用项目预置虚拟环境（若已存在）
cd D:/jike/agent_llm_bench/agora_lite
PY=../.venvs/taskcraft312/Scripts/python.exe     # Windows Git Bash
# macOS/Linux: PY=../../.venvs/taskcraft312/bin/python

# 方式二：自己建一个干净环境（推荐组员各建各的）
python -m venv .venv
# Windows: .venv/Scripts/python.exe -m pip install -r requirements.txt
# macOS/Linux: .venv/bin/python -m pip install -r requirements.txt
PY=...   # 指向你建的 python
```

依赖只有三个（`requirements.txt`）：`openai`、`python-dotenv`、`huggingface_hub`。**出题本身（不含去泄露改写）不需要 token、不需要联网、不需要下载语料**——纯确定性生成。

### 0.2 配置 token（`.env`）

```bash
cp .env.example .env      # Windows: copy .env.example .env
```

用编辑器打开 `.env`，至少填两块：

1. **HF_TOKEN**：下载真实语料用。先在 https://huggingface.co/datasets/KYLN24/Agora 点 "Agree and access repository"，再到 https://huggingface.co/settings/tokens 建一个 Read token 填进来。国内网络若不通，取消注释 `HF_ENDPOINT=https://hf-mirror.com`。
2. **LLM 端点**：`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` 填你自己的网关（任何 OpenAI Chat Completions 兼容服务都行：公司网关、书生、魔搭、DeepSeek、vLLM、OpenAI 等）。

> ⚠️ `.env` 已被 git 忽略，**永远不要把真实 token 提交或贴进报告**。

### 0.3 工作流 A：出题

```bash
# A1. 生成 100 题（51 标准 + 49 难题），纯确定性、秒级、无需 token
$PY generate.py --seed 42 --hard --hard-per-domain 4 --distractors 40

# A2. 产出：data/documents/*.md（档案）、data/tasks.jsonl（题目）、data/report.json（质控漏斗）
#     报告里 tasks / by_type / by_tier / deterministic_qc_all / oracle_self_verify_all 即为质量证据

# A3.（可选）LLM 去词汇泄露改写，更像 AGORA
$PY generate.py --seed 42 --hard --obfuscate --llm custom --obfuscate-limit 12

# A4. 生成 20 道版本裁决示范集（组员跑 scaling 用的题）
$PY make_hard_demo20.py       # -> data/hard_demo20.jsonl + data/hard_demo20_report.json
```

想换题：改 `--seed` / `--task-seed`；想加领域：在 `pipeline/phase1_corpus.py` 的 `DOMAINS` 里加种子（见 §7）。改完重跑 A1，题目与 gold 自动同源自洽。

### 0.4 工作流 B：跑 scaling（找每个模型的能力边界）

**一次性准备：把论文级真实语料（9664 份职场文档）下载并摊平**（约 324MB，之后本地缓存）：

```bash
$PY fetch_agora.py            # 下载 documents.zip / manifest（需 HF_TOKEN）
$PY extract_real_agora.py     # 摊平到 data/real_agora/docs/R00000_*.md（绕开 Windows 长路径）
$PY make_real_haystack.py --out haystack_scatter --scatter   # 证据散布近万文档（约 3 分钟建索引）
```

之后每个人用自己的模型跑同一条曲线。**关键：一个模型一条曲线，用 `--tag` 区分，绝不混跑**：

```bash
# 用 .env 里填好的 custom 端点；--tag 决定结果文件名
$PY run_scaling.py --llm custom --model '<你的模型ID>' --tag <你的名字或模型名>

# 任意 OpenAI 兼容端点也可内联指定（不必改 .env）：
$PY run_scaling.py --llm custom --model gpt-4o \
    --base-url https://api.openai.com/v1 --api-key sk-... --tag gpt4o

# 额度中断后续跑（逐题落盘，--resume 跳过已完成的规模点）
$PY run_scaling.py --llm custom --model '<你的模型ID>' --tag <同上> --resume
```

结果：每个规模点一份 `result_scaling_<tag>_<N>.json`，汇总在 `scaling_report_<tag>.json`。脚本从大到小扫（4096→2048→1024→512→256→128），**第一个全对的规模就是该模型的能力边界**，命中即自动停止。只改变文档数（证据文档恒定保留、随机散布、文件名匿名），其余全部固定——这是干净的规模消融。

> 若只想快速验证环境，先把规模点收窄：`--sizes 512,256,128`。

### 0.5 小库对照 / 单模型大库基线（可选）

```bash
# 同一批 20 题，小库（68 文档）应接近满分——用来证明题目良构可解
$PY run_agentic.py --tasks hard_demo20.jsonl --tier hard --type version_verdict \
    --limit 20 --anon --max-turns 22 --llm custom --model '<模型ID>'

# 单次大库基线（非 scaling）
$PY run_agentic_big.py --tasks hard_demo20.jsonl --type version_verdict --limit 20 \
    --haystack haystack_scatter --max-turns 22 --llm custom --model '<模型ID>'
```

所有脚本都支持 `--llm custom|intern|sensenova|modelscope`、`--base-url`、`--api-key`，默认 `custom`，按 `.env` 走。

---

## 1. 为什么选这个方向（写报告可直接用）

| 维度 | 说明 |
|---|---|
| **能力缺口** | 真实企业档案是多格式、混乱、口径冲突的；现有检索 benchmark 多是"给定文档被动阅读"，不考主动探索 + 跨文件对齐 + 数值合成。 |
| **不撞车** | 与其他组的"动态约束/工具顺序/不可靠反馈/逻辑约束/澄清决策"等选题不重合，考的是**档案接地 + 口径协调 + 可验证计算**。 |
| **门槛低** | 论文的人类基线由**非领域专家**研究生完成，达 82.5%——靠的是导航、对齐和算术，不是专业资格知识。组内无需懂特定行业。 |
| **框架成熟** | AGORA 是 EMNLP 2026 Oral，362 题 / 9664 文档 / 372M token；配套 OfficeQA Pro（Databricks 2026）等一脉相承的工作。 |
| **可复现** | 每题唯一数值答案，**确定性验证器**，无人工/模型打分（命中评分标准"验证器可复现"10 分）。 |

**AGORA 原始发现**：最强模型仅 59.4%，人类 82.5%；错误集中在"单位换算（×100 vs (factor-1)×100）""表格跨行定位""不完整年份处理"。本流水线专门复刻了这些难点。

---

## 2. 方法论：三阶段合成管线（对照 AGORA）

```
Phase 1  语料构造           Phase 2  任务合成            Phase 3  质量控制
─────────────────         ─────────────────          ─────────────────
职业领域种子               seed chunk → draft         闭卷过滤（可选题）
→ 多格式文档               → refinement              三模型 panel（可选题）
→ 信息密度筛选             → obfuscation（去泄露）     一致性校验 + oracle 自验
→ 事实向量索引             → 确定性 gold             确定性 QC 漏斗
   ↓                         ↓                          ↓
documents/*.md           tasks.jsonl                report.json
_facts.json (真相库)
```

**核心设计——答案由构造保证**：先用带种子的 `FactStore` 生成"真相事实"（唯一真实数值），文档和题目从**同一份事实**派生。台账明细表始终用标准单位（保证单表题答案=文档值），概述报告故意用不同单位/口径复述同一事实（制造跨文档对齐难度）。这样 gold 天然正确，验证器无需模型判断。

### 三种"口径冲突"来源（对应论文的三类难点）
1. **单位口径**：台账 `5073.96 万元` ↔ 报告 `50739.6 千元` ↔ `50739600 元`
2. **时间标签**：`FY2024` ↔ `2024财年` ↔ `2024年度`；`2023Q1` ↔ `2023年一季度`
3. **术语/实体**：报告复述同一事实但口径不同，需回台账为准

---

## 3. 八种题型（题目丰富度）

| 题型 | 能力 | 跳数 | 示例难点 |
|---|---|---|---|
| `lookup` | 稀疏证据定位 + 期间标签对齐 | 1 | 表格里写"2022财年"，题问同义标签 |
| `unit_convert` | 跨文档单位对齐 | 2 | 报告写"元"，台账标准单位"万元" |
| `cross_doc_sum` | 跨主体聚合 | 3-5 | 筛选某期间所有主体求和 |
| `growth_rate` | 多步计算（陷阱） | 2 | **(新-旧)/旧×100**，不是 新/旧×100 |
| `multi_hop` | 桥接推理 | 2 | 先找营收最高主体，再查它的成本 |
| `superlative` | 比较取极值 | 2 | 扫描全部主体取最大 |
| `share_pct` | 占比计算 | 2 | 个体 / 全体总和 × 100 |
| `time_align` | 报告 vs 台账口径裁决 | 2 | 以明细台账为准 |

**领域**：finance（财务）、retail（零售）、manufacturing（制造），可扩展到 AGORA 的 8 个职业领域。

---

## 3.5 难题层（Hard Tier）—— 复刻 AGORA 真正的造难机制

> 背景：最初 51 道标准题对强模型（qwen3.8-27b）全部满分——不是题坏，而是标准层把证据喂得太直接。AGORA 论文明确列了三条造难机制，这一层逐条落实。标准题保留作**可解性对照**，难题层才是能力缺口的主战场。

### 论文机制 → 本层实现（一一对应）

| AGORA 原版机制 | 论文原文要点 | 本层实现 |
|---|---|---|
| **minimum hop counts**（最低跳数） | drafting 时施加 minimum hop counts 约束 | 难题层全部 ≥3 跳，多数 4 跳（标准层 1-2 跳） |
| **prohibited reasoning shortcuts** | 禁止靠捷径绕过推理 | 题干只给业务代号（`甲业务单元`），不给实体真名与表名 |
| **lexical / structural leakage attack** | 暴露词改写成 business-role description，attack test 反复验证 | `leakage.py` 四项攻击测试：答案是否在题干、实体名是否泄露、跳数、别名可达性——100% 通过 |
| **inconsistent terminology** | 术语/单位/时间口径需对齐 | `alias_map` 文档：代号 ↔ 主体全称，题目只给代号 |
| **stateful table / inherited headers**（q0020） | 跟踪文档类型、继承表头、丢弃不完整年份 | `mixed_ledger`：多节拼接、第二节沿用第一节表头、混入「—」未填报单元格 |
| **Evidence Misidentification**（论文头号失败类型） | agent 打开"看起来对"的文件却取错值 | `stale_archive_v1/v2`：与权威台账同实体/同指标、数值差 17%/9%，靠"最新核验版"标记消歧 |

### 六种难题题型（`--hard` 开启）

| 题型 | 跳数 | 能力缺口 | 示例 |
|---|---|---|---|
| `alias_lookup` | 3 | 术语对齐 | 只给代号「丙业务单元」，须查对照表还原主体再读数 |
| `mixed_scope` | 3 | 继承表头 + 口径选择 | 第一节代号=实际、全称=预算（诱饵），选实际口径 |
| `budget_vs_actual` | 3 | 跨口径对齐 | 预算行用全称、实际行用代号，求二者差 |
| `role_chain` | 4 | 极值 + 别名 + 跨指标桥接 | 先在实际口径找代号最高者→还原全称→查另一指标 |
| `gap_growth` | 4 | 缺失值回退 | 综合台账同期标「—」，须回退明细台账再算增长率 |
| `version_verdict` | 4 | 证据消歧（头号失败类型） | 三份台账同实体同期间、数值各异，只认"最新核验版" |

### 开卷难度过滤（`difficulty_filter.py`）

复刻 AGORA Phase 3 的 panel 思路：把每题在**开卷**设置下交给多个模型试做，**被 panel 全部做对的题标记 `panel_easy` 并淘汰**（对应论文"三模型全对则删除"），至少一模型失败则保留为 hard。`--closed-book` 可加跑闭卷过滤（靠参数知识能答的题淘汰）。生成脚本本身不调 LLM，保证离线可复现；过滤是独立可选步骤。

### 难题层实测（qwen3.8-27b，agentic + 文档名匿名）

| 题目层 | 题数 | 正确率 | 平均工具轮数 | 平均耗时 |
|---|---|---|---|---|
| 标准题 | 51 | 100% | 3.8 | 5.4s |
| 难题（混合） | 12 | 100% | 4.2 | 5.3s |
| **版本裁决题** | 11 | 100% | **10.5** | **20.2s** |

**怎么读这张表**：强模型正确率都是 100%，但版本裁决题把它逼到平均 10.5 轮工具调用、20 秒——解题轨迹本身构成了区分度。一个 trace 实录：agent 先搜代号 → 连读 3 份台账 → 再专门搜"核验"关键词 → 才选出权威值（`result_qwen_versionverdict_agentic.json` 有完整轨迹）。这正对应 AGORA 的发现：瓶颈在"定位和应用证据"，而不是算不出来。报告里的能力缺口叙事据此展开，**不靠追求模型失败率**。

---

## 4. 目录结构

```
agora_lite/                          # ← 本仓库就是这个目录
├── README.md                # 本文件（§0 是上手指南）
├── requirements.txt         # 三个依赖：openai / python-dotenv / huggingface_hub
├── .env.example             # token 模板（复制成 .env 填自己的，.env 不进 git）
├── .gitignore               # 忽略 .env / 缓存 / 大语料
├── generate.py              # 【出题】一键生成：三阶段（+ --hard）+ 导出
├── make_hard_demo20.py      # 【出题】导出 20 道版本裁决示范题（不改原 100 题）
├── fetch_agora.py           # 【scaling 准备】下载 AGORA 真实语料（需 HF_TOKEN）
├── extract_real_agora.py    # 【scaling 准备】摊平 documents.zip（绕开 Windows 长路径）
├── make_real_haystack.py    # 【scaling 准备】组装近万文档 haystack（--scatter）
├── run_scaling.py           # 【scaling】规模消融主脚本（任意模型、按 --tag 分曲线）
├── run_baseline.py          # 基线评测：Agent 只看文档答题 + 确定性判分
├── run_agentic.py           # 小库多轮工具基线（--anon 文档名匿名）
├── run_agentic_big.py       # 大库多轮工具基线（倒排索引/匿名/分页）
├── difficulty_filter.py     # 开卷 panel 难度过滤（全对则淘汰）
├── summarize_results.py     # 汇总所有结果文件
├── .env                     # 【本地，不进 git】填自己的 HF_TOKEN 与 LLM 端点
├── pipeline/
│   ├── schemas.py           # Fact / Document / Task 数据结构
│   ├── llm.py               # 通用 LLM 客户端：custom/intern/sensenova/modelscope + 重试
│   ├── phase1_corpus.py     # Phase1：程序化档案语料 + 真相库
│   ├── phase1_hard.py       # Phase1.5：别名表/继承表头台账/缺失值/版本诱饵
│   ├── phase2_synth.py      # Phase2：8 种标准题型合成
│   ├── phase2_hard.py       # Phase2.5：6 种难题型（≥3跳，反捷径）
│   ├── phase3_qc.py         # Phase3：去泄露改写 + 质控漏斗 + panel
│   ├── leakage.py           # 防泄漏攻击测试（答案/实体/跳数/别名可达）
│   ├── retrieval.py         # 小库文档索引 + list/read/search 工具
│   ├── retrieval_big.py     # 大库倒排索引 + 匿名 + 分页读取
│   └── verifier.py          # 确定性数值验证器（归一化 exact match）
├── data/
│   ├── documents/*.md       # 生成的办公档案（题目证据来源，随仓库提供）
│   ├── documents/_facts.json# 真相事实库（构造正确性依据）
│   ├── tasks.jsonl          # 100 题集（含 gold / 推理路径 / 证据文件）
│   ├── report.json          # 生成统计与质控漏斗
│   ├── hard_demo20.jsonl    # 20 道版本裁决示范集（11 原题 + 9 新增）
│   ├── hard_demo20_report.json # 示范集构造与质控报告
│   ├── real_agora/          # 【本地生成，不进 git】下载的真实语料
│   ├── haystack_scatter/    # 【本地生成，不进 git】近万文档草堆
│   └── haystack_s<N>/       # 【本地生成，不进 git】scaling 各规模草堆
└── result_*.json            # 实测结果（示范曲线/对照，保留作参考）
```

---

## 5. 运行方式补充（完整上手见 §0）

下面命令里 `--llm custom --model '<ID>'` 走你 `.env` 里填的端点；也可换成内置预设 `--llm intern|sensenova|modelscope`，或加 `--base-url/--api-key` 内联覆盖。

```bash
cd agora_lite
PY=<你的 python，见 §0.1>

# 生成 51 题（纯确定性，无需联网）
$PY generate.py --seed 42

# 生成 + LLM 去词汇泄露改写（去泄露更像 AGORA）
$PY generate.py --seed 42 --obfuscate --llm custom --obfuscate-limit 12

# 基线评测：Agent 只看文档答题
$PY run_baseline.py --llm custom --model '<模型ID>' --limit 51
$PY run_baseline.py --llm custom --model '<模型ID>' --noise 20   # 混入20份干扰文档

# Agentic 检索式基线（不给文档，给 list/read/search 工具，多轮自己找）
$PY run_agentic.py --llm custom --model '<模型ID>' --limit 51 --max-turns 10
$PY run_agentic.py --llm custom --model '<模型ID>' --anon --limit 51   # 匿名文档名=去结构泄露

# 大规模 agentic（需先按 §0.4 准备真实语料）
$PY run_agentic_big.py --tasks hard_demo20.jsonl --type version_verdict --limit 20 \
    --haystack haystack_scatter --max-turns 22 --llm custom --model '<模型ID>'

# 汇总所有最终结果
$PY summarize_results.py
```

---

## 6. 实测结果（seed=42）

- 生成：13 份文档 / 147 事实 / **51 题** / 8 题型；确定性 QC **51/51 通过**；oracle 自验 **100% 正确**。

### 双模型对比（书生网关）

| 模型 | 全 51 题 | `growth_rate`(12) | 说明 |
|---|---|---|---|
| **Sage-A1.5**（小模型） | — | **0/12** | 多数答成 `95.2` 而非 `95.36`（自我取整误差），一道把 -77.96% 答成 +120.42%（典型 `新/旧×100` 陷阱） |
| **qwen3.8-27b**（强模型） | **51/51 (100%)** | **12/12** | 全部题型均正确；agentic 检索式设置同样 51/51 |

**这个对比说明两件事：**
1. 题目可解、非坏题（强模型能全对，oracle 自验 100%，确定性 QC 全过）。
2. 陷阱题能拉开模型差距（同一批增长率题，小模型 0%、强模型 100%），命中 AGORA 论文指出的 `(新-旧)/旧×100` 计算陷阱。

> ⚠️ **诚实提示（写报告时务必注意）**：当前基线是"检索增强单遍"——把 `reference_files` 及相关台账直接喂给模型（开卷+划重点），省掉了 AGORA 原版"在 372M token 档案里主动检索"的核心难度，因此强模型 100% 属预期。评分标准明确"不以失败率为唯一依据"，但若要论证"强模型也有能力缺口"，需启用下面 §9 的难度增强（干扰文档 + 去泄露 + 检索式基线）。

**工程踩坑记录**：qwen3.8-27b 是推理模型，答案在 `reasoning_content` 且默认 `content` 为空；需 ① 客户端回退读取 reasoning_content，② 给 4096 token 预算（64 会在推理中截断导致 `<answer>` 缺失）。已固化进 `llm.py` / `run_baseline.py`。

---

## 7. 扩展到正式 50 题 + 分工建议

当前 3 领域 × 8 题型已产出 51 题。若要对齐 AGORA 的"多领域"叙事：

1. **扩领域**：在 `phase1_corpus.DOMAINS` 增加 health / law / edu / agriculture 等种子（对应 AGORA 8 领域），每题会自动获得 8 种题型。
2. **规模旋钮**：`--per-type N` 控制每领域每题型题量；`--seed` 换一批随机事实。
3. **分工**：每人负责 1-2 个领域，认领 `DOMAINS` 里的种子设计与题目复核（`reference_files` + `reasoning_path` 人工确认证据链是否闭合）。
4. **质控升级**：开启 `panel_filter()` 做闭卷/三模型过滤（AGORA 的 difficulty filtering），记录进 `report.json` 的漏斗。
5. **交付物**：`tasks.jsonl`（题目集）+ `documents/`（档案）+ `report.json`（质控）+ 基线结果 + 本报告。

---

## 9. 难度增强：让强模型也有缺口（写"能力缺口"章节用）

默认基线是"开卷+划重点"（直接喂证据文档），强模型 100%。要做"强模型也会错"的叙事，启用三档难度：

### A. 干扰文档（大海捞针）—— 已实现
```bash
$PY generate.py --seed 42 --distractors 40      # 生成 40 份无关档案
$PY run_baseline.py --llm intern --model qwen3.8-27b --noise 20 --limit 51
```
`--noise N` 会把 N 份无关文档混进上下文并**打乱顺序**，模型必须自己从档案堆里找到证据（对应 AGORA "sparse evidence amid unrelated material"）。

### B. 去词汇泄露（obfuscation）—— 已实现
```bash
$PY generate.py --seed 42 --obfuscate --llm sensenova --obfuscate-limit 12
```
把暴露的实体名/术语改写成业务角色描述，阻断"题干词一搜就中"的捷径。内置锚点守卫：若改写丢失实体/期间/单位/数值则自动回退，保证题目仍可解。

> 注：AGORA 原版还会做"结构泄露"攻击（把本应推断的实体直接写出）和 closed-book / 三模型 panel 过滤（`phase3_qc.panel_filter()` 已预留）。

### 关于"小库上强模型满分"的诚实结论（重要）

> ⚠️ 这一节是**小规模库（68 文档）阶段**的结论。后来接入 AGORA 真实语料库后已突破——见 **§10 论文级大规模检索实验**。保留此节是为了展示"为什么必须上真实规模"的推理链。

实测 qwen3.8-27b 在四种设置下均接近/达到满分：

| 设置 | qwen3.8-27b |
|---|---|
| oracle retrieval（划重点） | 51/51 |
| + 20 干扰文档 | 51/51 |
| agentic 检索（匿名文档名） | 51/51 |
| agentic + multi_hop 单轮抽样 | 偶发 2/3（表格跨行取错） |

**结论**：qwen3.8-27b 足够强，这套规模的题它基本全对。**不要把报告的成败押在"让强模型做错"上**——评分标准明确说不以失败率为唯一依据。正确叙事是：
1. **可解性验证**：强模型 100% + oracle 自验 100% + 确定性 QC 全过 = 题目是**良构可解**的（不是坏题）。
2. **区分度验证**：小模型 Sage-A1.5 在同一批 `growth_rate` 题上 **0/12**，强模型 12/12——题目确实能区分能力层级，命中 AGORA 的计算陷阱。
3. **能力缺口论证**靠设计动机（跨文档口径协调是真实职场痛点）+ 消融实验（不同检索设置的轨迹/轮数差异），而不是靠"模型失败数量"。

### 三段式实验设计（写进报告的实验章节）
| 设置 | 证据文档 | 预期 |
|---|---|---|
| oracle retrieval | 仅相关文档，划重点 | 强模型 ~100%（证明题目可解、非坏题） |
| + noise | 混入 N 份干扰、打乱 | 考稀疏证据定位，检索/长上下文能力差者掉分 |
| + obfuscation | 术语/实体被改写 | 考词汇泄露鲁棒性，关键词匹配型 agent 掉分 |

这样"同一批题、三个设置"的消融实验，正好覆盖评分标准里的"实验可信度"加分项——**不靠编难题，靠严谨的实验设计体现能力缺口**。

---

## 10. 论文级大规模检索实验（接入 AGORA 真实语料库）

这是本项目最终、最有说服力的实验：**把检索难度提到论文同款规模后，强模型不再满分**。

### 数据与协议

- 通过 HuggingFace gated 授权下载 `KYLN24/Agora` 的 `documents.zip`：**9,643 份真实职场文档、约 2.97 亿 token、8 个领域**（与论文 9,664/3.72 亿同量级）。
- **关键设计**：题目与 gold 仍由我们的 FactStore 构造保证正确（不算抄 AGORA 原题）；真实文档只当 **haystack**，我们的构造证据文档混入其中。这样既有论文级检索难度，又保持验证器可复现。
- 两种 haystack 组装：
  - `data/haystack/`：证据文档集中在前（保守设置）
  - `data/haystack_scatter/`：证据文档**随机散布**在 9,711 份文档中（真实设置，`--scatter`）
- 检索器 `pipeline/retrieval_big.py`：预建倒排索引（483 万 token，缓存到磁盘）、分页 list、窗口 read、匿名文档名（防文件名导航）。协议对齐论文 mini-swe-agent：多轮 list/search/read → `<answer>`。

### 核心结果：规模本身制造了能力缺口

同一批 `version_verdict`（版本裁决）题、同一个强模型 qwen3.8-27b，**唯一变量是语料库规模与散布方式**：

| 设置 | 文档数 | 正确率 | 平均工具轮数 |
|---|---|---|---|
| 小库 agentic（原 lite 版） | 68 | **11/11 = 100%** | 10.5 |
| 大库 · 证据聚集 | 9,711 | 4/11（首轮 3 题 2 对） | ~18 |
| **大库 · 证据随机散布** | **9,711** | **4/11 = 36.4%** | **20.4** |

强模型从 100% 掉到 36.4%——**7 道题耗尽 22 轮都没能在近万份文档里锁定权威数值**。trace 显示 agent 反复搜索"最新核验版/核验台账"、读多份文档、翻页 list，仍陷入 Evidence Misidentification。这正是 AGORA 论文"最强模型仅 59.4%、瓶颈在证据定位而非计算"的复现。

### 复现命令

```bash
# 0) 一次性：下载真实语料（需 HF_TOKEN 与同意条款）
$PY fetch_agora.py
$PY make_real_haystack.py --out haystack_scatter --scatter

# 1) 大规模 agentic 基线（首次自动建索引，约 3 分钟）
$PY run_agentic_big.py --haystack haystack_scatter --model qwen3.8-27b \
    --type version_verdict --limit 11 --max-turns 22

# 结果：result_big_haystack_scatter_qwen3.8-27b_*.json
```

### 报告可直接用的三段叙事

1. **可解性**：oracle 设置强模型 100%、gold 由构造保证、确定性 QC 与 4 项防泄漏攻击全过 → 题目良构。
2. **规模消融**：68 → 9,711 文档，正确率 100% → 36.4% → 证明"检索/证据消歧"是真实能力缺口，且由语料规模驱动，与 AGORA 论文结论一致。
3. **过程成本**：小库 10.5 轮、大库 20.4 轮，失败题多为轮次耗尽——评测的是过程能力而非答案对错。

---

## 11. 20 道版本裁决示范集（给组员直接跑）

为了让组员不用重新理解整条流水线就能复现"强模型在近万文档里找不到证据"的现象，单独导出一份 **20 题示范集**：

- `data/hard_demo20.jsonl`：20 道 `version_verdict` 难题（全部 ≥4 跳、匿名代号、三份台账冲突、只认最新核验版）。
- `data/hard_demo20_report.json`：构造与质量报告。
- 组成：沿用已发表实验的 11 道（`agora-H013..H016 / H030..H033 / H046..H048`）+ 新增 9 道（`agora-H050..H058`，来自更早期间，覆盖 FY2022 / 2023Q1 / 2023Q2 / 2023H1）。
- 领域分布：finance 7、retail 7、manufacturing 6。
- 质量门：20/20 `deterministic_qc` 通过、20/20 四项防泄漏攻击通过、20/20 oracle 自验通过、全部 hard tier。
- **原 100 题数据集和已有结果文件均未改动**；示范集是额外导出，不覆盖任何历史产物。

复现命令：

```bash
# 0) 生成示范集（确定性，秒级；原 tasks.jsonl 不变）
$PY make_hard_demo20.py

# 1) 用与 §10 完全相同的大库协议跑 20 题
$PY run_agentic_big.py --tasks hard_demo20.jsonl --type version_verdict --limit 20 \
    --haystack haystack_scatter --max-turns 22 \
    --out result_big_verdict_scatter20.json

# 2) 对照：同样 20 题在小库上应接近满分
$PY run_agentic.py --tasks hard_demo20.jsonl --tier hard \
    --type version_verdict --limit 20 --anon --max-turns 22
```

新增命令行参数：`run_agentic_big.py` 与 `run_agentic.py` 都支持 `--tasks`（指定 `data/` 下的题目文件），大库脚本另加 `--out`（指定结果文件名）。默认值与旧行为完全一致，历史复现命令不受影响。

### 示范结果：同一批 20 题，小库 vs 大库

| 设置 | 文档数 | 轮次预算 | 正确率 | 平均轮数 | 结果文件 |
|---|---:|---:|---:|---:|---|
| 小库 agentic（匿名） | 68 | 14 | 13/20 = 65.0% | 11.9 | `result_small_verdict_demo20_max14.json` |
| **小库 agentic（匿名，预算对齐）** | **68** | **22** | **20/20 = 100%** | **11.2** | `result_small_verdict_demo20_max22.json` |
| **大库 agentic（证据散布）** | **9,711** | **22** | **5/20 = 25.0%** | **21.2** | `result_big_verdict_scatter20.json` |

关键对照（同为 22 轮预算、同一模型、同一批题）：**68 文档 100% / 11.2 轮 → 9,711 文档 25% / 21.2 轮**。15 道大库题耗尽 22 轮仍未定位权威数值，属于典型的 Evidence Misidentification。

大库细分：原 11 题 3/11 正确（8 题耗尽轮次），新增 9 题 2/9 正确（7 题耗尽轮次）。14 轮小库对照只有 65%，说明轮次预算本身也是变量——写报告时用它说明"预算对齐"的必要性，而不是把 14 轮与 22 轮直接混比。

模型采样有随机性：此前 11 题单独跑是 4/11，本次同题重跑为 3/11；但小库 100% ↔ 大库 25% 的量级差异稳定复现，结论不依赖单题对错。

---

## 8. 与 AGORA 的对应关系（Related Work 可直接写）

| AGORA 原版 | 本流水线 |
|---|---|
| 9664 真实文档 / 372M token | 程序化档案（可扩展规模） |
| PDF/Markdown/Excel/CSV → chunk | Markdown 表格 + 报告（同构简化） |
| Codex agent 三阶段合成 | 程序化合成 + LLM 去泄露改写 |
| 跨文档 bridging facts | unit/time/entity 三类口径冲突 |
| closed-book + 三模型 panel 过滤 | `phase3_qc.panel_filter()`（可选） |
| normalized exact answer match | `verifier.verify()` |
| mini-swe-agent + E2B + bash | 轻量检索增强基线（无沙箱） |

**论文**：Guo et al., "AGORA: An Archive-Grounded Benchmark for Agentic Workplace Document Reasoning", EMNLP 2026 (Oral), arXiv:2606.24526. Code: github.com/KYLN24/Agora (MIT).

---

## 12. Scaling 实验：每个模型的能力边界（组员各自跑）

**目的**：固定同一批 20 道 version_verdict 题、同一 22 轮预算、**同一个模型**，只改变文档规模，找出"该模型从全对掉到答不出"的边界。每个组员认领一个模型，用自己的 token 跑完整条曲线。

### 协议（`run_scaling.py`，单变量 = 文档数）
- 证据文档**全部保留**（否则题不可解），只增减真实 haystack 文档数；
- 证据随机散布、文件名匿名；规模点默认 `4096 → 2048 → 1024 → 512 → 256 → 128`（对数间隔）；
- **第一个 20/20 全对的规模即为该模型边界**，命中自动停止；
- 网关报错**不会**被计成答错（自动重试 3 次），逐题落盘，`--resume` 可断点续跑；
- 不同模型用 `--tag` 分隔结果，**绝不混跑成一条曲线**。

### 命令（完整准备见 §0.4）

```bash
# 用 .env 里的 custom 端点
$PY run_scaling.py --llm custom --model '<模型ID>' --tag <你的tag>

# 或内联任意 OpenAI 兼容端点
$PY run_scaling.py --llm custom --model gpt-4o \
    --base-url https://api.openai.com/v1 --api-key sk-... --tag gpt4o

# 额度中断后续跑
$PY run_scaling.py --llm custom --model '<模型ID>' --tag <同上> --resume

# 快速冒烟测试（只跑末尾三个规模点）
$PY run_scaling.py --llm custom --model '<模型ID>' --tag <同上> --sizes 512,256,128
```

产物：`result_scaling_<tag>_<N>.json`（逐点）+ `scaling_report_<tag>.json`（汇总曲线）。

### 已有的两个端点（可作参照，非完整曲线）

| 文档数 | 正确率 | 平均轮数 | 结果文件 |
|---:|---:|---:|---|
| 68 | 20/20 = 100% | 11.2 | `result_small_verdict_demo20_max22.json` |
| 9,711 | 5/20 = 25% | 21.2 | `result_big_verdict_scatter20.json` |

> Qwen3.8-27B 的中间点（4096→128）此前因**两个网关额度都耗尽**（书生 `quota exceeded`、魔搭 `insufficient balance`）只跑到部分数据，不构成有效点，未写入汇总。这正说明为什么 scaling 要用组员各自的 token 分头跑完。

### 数据诚实性说明

结果 JSON 的 `model` / `endpoint` / `base_url` 字段记录**实际**使用的模型与网关——这是结果元数据，不是报告叙述。同一条曲线内**不允许换模型/端点**：一旦中途换模型，这条曲线就作废，须用新 `--tag` 从头跑。报告正文措辞由作者自定，但数据不写假信息。
