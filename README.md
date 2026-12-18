# AGORA-Lite：办公档案接地推理解题与评测流水线

面向作业三的 benchmark 工具包。参考 **AGORA**（Guo et al., EMNLP 2026, arXiv:2606.24526）的三阶段 agentic 合成范式，纯 Python + LLM API 实现——无 Docker、无 E2B、无 OCR，本机即可出题与跑 scaling。

> **仓库随附 20 道示范题 `data/hard_demo20.jsonl`、50 道 v1 完整版 `data/hard_demo50.jsonl` 与 50 道 v2（6 领域 / 12 题型 / 自然冲突）`data/benchmark_v2_50.jsonl`（各带质控报告），克隆后即可拿来跑 scaling / 基线。**
> 其余 100 题、文档、结果文件和 AGORA 原文语料都不入库：文档由脚本在本地重建，真实职场文档按官方流程自行下载。

---

## 1. 环境准备

```bash
# Python 3.10+；建议用虚拟环境
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS/Linux
source .venv/bin/activate

pip install -r requirements.txt     # openai / python-dotenv / huggingface_hub
```

复制 token 模板并填自己的值（`.env` 已被 git 忽略）：

```bash
cp .env.example .env
```

| 用途 | 配置项 | 说明 |
|---|---|---|
| 下载官方语料 | `HF_TOKEN` | 先在 [KYLN24/Agora](https://huggingface.co/datasets/KYLN24/Agora) 点 "Agree and access"，再到 [HF Tokens](https://huggingface.co/settings/tokens) 建 Read token |
| 跑模型（可选） | `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | 任意 OpenAI Chat Completions 兼容端点；跑 scaling 才需要 |

> ⚠️ 别把真实 token 提交或贴进报告。国内访问 HF 不通时，取消注释 `HF_ENDPOINT=https://hf-mirror.com`。

---

## 2. 出题：版本裁决题是怎么生成的（20 道示范 + 30 道扩展 = 50 道）

这些题（`version_verdict` 类型）不是从任何数据集抄来的，而是**由代码从零构造**的：先造"真相事实"，再从同一份事实派生文档和题目，因此答案天然正确、验证器可复现。**仓库已随附 20 道示范题（`hard_demo20.jsonl`）和 50 道完整版（`hard_demo50.jsonl`，含 gold），可直接跑 scaling / 基线；下面的生成步骤只在需要复现或换题时才做。**

### 2.1 三步生成（顺序不能反）

```bash
# 第 1 步：生成基础题库（51 标准 + 49 难题，共 100 题）
python generate.py --seed 42 --hard --hard-per-domain 4 --distractors 40
#   -> data/documents/*.md   合成的档案文档（台账/报告/别名表/存档v1v2...）
#   -> data/tasks.jsonl      100 道题（其中 11 道 version_verdict）
#   -> data/report.json      质控漏斗（QC / 防泄漏攻击 / oracle 自验统计）

# 第 2 步：从 100 题里抽出 20 道版本裁决题，作为统一示范集
python make_hard_demo20.py
#   -> data/hard_demo20.jsonl        20 道题（仓库已随附，重跑会覆盖）
#   -> data/hard_demo20_report.json  构造与质控报告（同上）

# 第 3 步：同法扩展到其余 7 个指标，再出 30 道（20 + 30 = 50 道完整版）
python make_verdict_extra.py
#   -> data/documents/<domain>_stale_archive_<metric>_v{1,2}.md  新增 14 份旧存档诱饵
#   -> data/verdict_extra30.jsonl    30 道新题（agora-H059..H088，本地生成）
#   -> data/hard_demo50.jsonl        20 示范 + 30 新 = 50 道（仓库已随附）
#   -> data/hard_demo50_report.json  构造与质控报告（同上）
```

三步都是**确定性的、秒级完成、不需要 token**。第 2 步强依赖第 1 步的产物——`make_hard_demo20.py` 会读取 `tasks.jsonl` 里已有的 11 道 version_verdict 题，再补 9 道更早期间的；第 3 步同样依赖第 1 步的 `data/documents/`（并向其中写入 14 份新诱饵文档），因此**必须先跑 `generate.py`**。`--seed` 可换一批题。

`make_verdict_extra.py` 把 demo20 的方法（三份台账冲突 → 只认最新核验版 → 先查别名）从主指标（营业收入 / 成交额 / 产量）扩到其余 7 个指标（营业成本、研发费用、员工人数、订单量、退款额、次品数、停机时长），补 14 份同格式的历史存档 v1/v2（v1 = 真值 ×0.83，v2 = ×1.09），生成 30 道 4 跳新题；50 题合计 finance 17 / retail 17 / manufacturing 16，覆盖 10 个指标、11 个期间。

### 2.2 这些题难在哪

`version_verdict`（版本裁决）复刻了 AGORA 论文的头号失败类型 **Evidence Misidentification**——agent 打开"看起来对"的文件却取错值：

- 同一主体、同一期间，存在**三份台账**：`stale_archive_v1.md`、`stale_archive_v2.md`、权威的 `*_table_*.md`；
- v1 / v2 的数值被人为偏移（±17% / ±9%），但文件名和表头都"像真的"；
- 权威台账（`*_table_*.md`）的**标题和正文都明确标注"最新核验版"**，并声明"历史存档 v1/v2 已作废，冲突时以本表为准"；题干与材料用词一致，可直接据此判断，不必靠排除法；
- 题干只给**业务代号**（如"甲业务单元"），不写主体真名和表名，须先查 `*_alias_map.md` 还原；
- 全部 **≥4 跳**：找代号 → 查别名表 → 比对三份台账 → 认准核验版 → 读数。

构造时的质量门（报告里可查）：20/20 确定性 QC 通过、20/20 防泄漏攻击（答案不在题干 / 实体名不泄露 / 跳数达标 / 别名可达）通过、20/20 oracle 自验通过。

> 修复记录：权威台账原先没有自称"最新核验版"，只有存档免责声明提到它，导致题干与材料用词对不上。现在权威表标题和正文均已明确标注，重新生成后 100 题与 20 题的 SHA-256 完全不变——只改文档文本，不改题目、gold 或验证逻辑。若你之前已跑过 scaling，请用新文档重新组装草堆并重跑，历史结果不再对应当前语料。

### 2.3 换题与扩展

- 换题：`generate.py` 改 `--seed` / `--task-seed`。
- 加领域：在 `pipeline/phase1_corpus.py` 的 `DOMAINS` 里加种子。
- 加题型：在 `pipeline/phase2_hard.py` 的 `synth_hard_tasks` 里加新类型分支。

### 2.4 v2：6 领域 / 12 题型 / 自然冲突（`benchmark_v2_50.jsonl`）

`make_benchmark_v2.py` 生成第二版 50 题（v2），替代 v1 单一 `version_verdict` 模板：

- **领域 6 个**：finance / retail / manufacturing + **healthcare / education / logistics**
- **题型 12 种**：direct_lookup / alias_lookup / unit_convert / growth_rate / share_pct / cross_doc_sum / superlative / correction / budget_vs_actual / tax_exclusive / single_quarter / missing_fallback（每种题型有 2–3 套自然口吻的问法）
- **文档 66 份**：审定版明细表、**更正公告**（原表列示错→公告更正）、**预算执行台账**（实际用代号 / 预算用全称）、**累计表**（retail，单季 = 本期累计 − 上期累计）、**财税明细表**（含税/不含税，finance & healthcare）、**速览表**（「—」需回明细表）、摘要报告（不同/取整单位）、**初稿·未审定**（干扰）、主体代号对照表、口径说明
- 不再出现「最新核验版」标注或「不要采用 v1/v2」提示；答案唯一性由 `*_policy_note.md` 保证
- 生成：`python make_benchmark_v2.py`（确定性、无需 token）→ `data/documents_v2/`、`data/benchmark_v2_50.jsonl`、`data/benchmark_v2_report.json`
- 小库基线：`python run_agentic.py --tasks benchmark_v2_50.jsonl --docs-dir data/documents_v2 --limit 50 --llm intern --model qwen3.8-27b`
- 大库：`python make_real_haystack.py --out haystack_scatter_v2 --scatter --synth documents_v2 --refs-from benchmark_v2_50.jsonl`，再 `python run_agentic_big.py --tasks benchmark_v2_50.jsonl --limit 50 --haystack haystack_scatter_v2 --max-turns 22 ...`
- mini-swe-agent 对照（bash-only + bwrap 沙箱，仅小库）：`python run_miniswe_v2.py --limit 50 --model qwen3.8-27b`（见 `run_miniswe_v2.py` 头注释）
- 判分容差：`pipeline/verifier.py` 默认 `atol=0.05, rtol=1e-3`（`max(0.05, 0.1%×|gold|)`）；题干不写小数位，接受合理四舍五入；单位等价（万元↔元↔千元、1.1万↔11000元）仍按 `answer_unit` 对齐

---

## 3. 跑 scaling：找每个模型的能力边界

固定同一批 20 题、同一 22 轮预算、同一个模型，**只改文档数量**，测模型从"全对"掉到"答不出"的临界规模。一人负责一个模型，用自己的 token 跑完整条曲线。

### 3.1 一次性准备：下载官方真实语料当草堆

AGORA 官方数据集的**文档**只用作 haystack（背景噪音）——题目和答案仍来自第 2 节我们自己的构造，官方自带的题一道都不用。

```bash
# 下载 documents.zip（约 324MB，9664 份真实职场文档；需 HF_TOKEN）
python fetch_agora.py

# 摊平到 data/real_agora/docs/R00000_*.md
# 官方 zip 内路径约 305 字符，Windows 会触发 MAX_PATH，这步把长路径拍平
python extract_real_agora.py

# 组装近万文档草堆，把证据随机散布进去
python make_real_haystack.py --out haystack_scatter --scatter
```

> 前提：20 道题本身仓库已自带，无需生成；但 `make_real_haystack.py` 需要 `data/documents/` 里的合成证据文档，所以要**先跑一次第 2.1 步的 `generate.py`**（秒级、无需 token，产物留在本地不入库）。

### 3.2 跑曲线（每人一个模型）

```bash
# 用 .env 里填好的端点；--tag 决定结果文件名，不同模型必须不同 tag
python run_scaling.py --llm custom --model '<你的模型ID>' --tag <你的tag>

# 或内联任意 OpenAI 兼容端点，不必改 .env
python run_scaling.py --llm custom --model gpt-4o \
    --base-url https://api.openai.com/v1 --api-key sk-... --tag gpt4o

# 额度中断后续跑（逐题落盘，--resume 跳过已完成规模）
python run_scaling.py --llm custom --model '<你的模型ID>' --tag <同上> --resume

# 快速冒烟测试（只跑末尾三个规模点）
python run_scaling.py --llm custom --model '<模型ID>' --tag <同上> --sizes 512,256,128
```

脚本从大到小扫 `4096 → 2048 → 1024 → 512 → 256 → 128`（只增减无关文档数，证据文档恒定保留、随机散布、文件名匿名），**第一个 20/20 全对的规模就是该模型的能力边界**，命中即自动停止。网关报错自动重试、不计成答错。

产物：每个规模点一份 `result_scaling_<tag>_<N>.json`，汇总在 `scaling_report_<tag>.json`。

> **一个模型一条曲线**：中途换模型/端点会让曲线作废，须换新 `--tag` 从头跑。结果 JSON 的 `model`/`endpoint`/`base_url` 记录真实值——这是数据元数据，不能造假。

### 3.3 小库对照（可选，证明题目可解）

```bash
python run_agentic.py --tasks hard_demo20.jsonl --tier hard --type version_verdict \
    --limit 20 --anon --max-turns 22 --llm custom --model '<模型ID>'
```

小库（82 文档）上强模型应接近满分；同一批题放进近万文档草堆会明显掉分。**题目相同、gold 相同，唯一变量是文档规模**——这就是 scaling 要量化的能力边界。

---

## 4. 目录结构

```
agora_lite/
├── README.md                # 本文件
├── requirements.txt         # 依赖：openai / python-dotenv / huggingface_hub
├── .env.example             # token 模板（复制成 .env，.env 不进 git）
├── generate.py              # 出题：三阶段合成 100 题
├── make_hard_demo20.py      # 出题：抽 20 道版本裁决题
├── make_verdict_extra.py    # 出题：扩到其余 7 个指标，再出 30 道（合成 50 道）
├── make_benchmark_v2.py     # 出题：v2（6 领域 / 12 题型 / 自然冲突）
├── run_miniswe_v2.py        # mini-swe-agent（bash-only, bwrap）小库对照 runner
├── fetch_agora.py           # 下载 AGORA 官方真实文档（需 HF_TOKEN）
├── extract_real_agora.py    # 摊平 documents.zip（绕开 Windows 长路径）
├── make_real_haystack.py    # 组装近万文档草堆（--scatter）
├── run_scaling.py           # 规模消融：任意模型 / --tag 分曲线
├── run_baseline.py          # 单遍基线（oracle / noise）
├── run_agentic.py           # 小库多轮检索基线
├── run_agentic_big.py       # 大库多轮检索基线
├── difficulty_filter.py     # 开卷 panel 难度过滤
├── summarize_results.py     # 汇总结果
├── pipeline/                # 核心实现：合成 / 质控 / 检索 / 验证 / LLM 客户端
└── data/
    ├── hard_demo20.jsonl       # ✅ 已入库：20 道示范题（含 gold）
    ├── hard_demo20_report.json # ✅ 已入库：构造与质控报告
    ├── hard_demo50.jsonl       # ✅ 已入库：20 示范 + 30 扩展 = 50 道（含 gold）
    ├── hard_demo50_report.json # ✅ 已入库：50 道构造与质控报告
    ├── benchmark_v2_50.jsonl   # ✅ 已入库：v2 50 题（6 领域 / 12 题型 / 自然冲突）
    ├── benchmark_v2_report.json # ✅ 已入库：v2 构造与质控报告
    └── 以下均本地生成，不进 git：
        ├── documents/          # generate.py / make_verdict_extra.py 产出的合成证据文档
        ├── documents_v2/       # make_benchmark_v2.py 产出的 66 份 v2 文档（+ _facts_v2.json）
        ├── tasks.jsonl         # generate.py 产出的 100 题
        ├── verdict_extra30.jsonl # make_verdict_extra.py 产出的 30 道新题
        ├── real_agora/docs/    # 官方真实文档（摊平后）
        ├── haystack_scatter/   # 近万文档草堆（含 14 份新诱饵）
        └── haystack_s<N>/      # 各规模草堆
```

---

## 5. 常见问题

**Q：题库从哪来？是官方数据集的吗？**
A：不是。仓库随附的 20 道示范题、50 道完整版（20 + 30）与本地重建的 100 题都由 `generate.py` / `make_hard_demo20.py` / `make_verdict_extra.py` 用种子程序化合成，gold 从同一份 FactStore 派生；完整 100 题不入库，需要时本地跑一次 `generate.py`。AGORA 官方只提供**真实职场文档**当检索草堆（`fetch_agora.py` 下载），官方自带的题从未进入我们的题库。

**Q：这些版本裁决题是难题还是简单题？**
A：属于 49 道难题层里的 `version_verdict` 类型，全部 ≥4 跳、反捷径；50 道完整版覆盖 10 个指标、11 个期间。小库（82 文档）上强模型可满分，同一批题放进近万文档草堆会明显掉分——难度主要来自"规模 + 证据消歧"，不是计算本身。

**Q：换模型要注意什么？**
A：一个模型一条曲线，用不同 `--tag`；中途换模型/端点则整条曲线作废，须用新 tag 从头跑。token 只放 `.env`，不进 git。
