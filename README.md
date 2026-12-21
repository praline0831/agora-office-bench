# ACA V3：档案核验基准（Archive Claim Audit）

面向作业三的 **确定性档案核验基准**：基于 AGORA 官方 9,643 份真实工作档案（8 个领域），
每题给出一条待核验主张（claim），被测 agent 需要自己在档案库中检索、核对表格的行/列/期间/单位并计算，提交：

```json
{"verdict": "SUPPORTED | REFUTED | INSUFFICIENT",
 "corrected_value": 35.28, "corrected_unit": "个百分点",
 "evidence": [{"doc_id": "doc_R02392", "quote": "…档案原文逐字片段…"}]}
```

标准答案（verdict / 纠偏值 / 原文锚点）全部由 Python 从档案表格事实重算与重放校验，**不使用 LLM 判官**。
本仓库以 ACA V3 为当前基准；早期 v1/v2 的合成台账 demo（hard_demo20/50、benchmark_v2）及其构造脚本已移除。

---

## 1. 数据集：`data/aca_v3/`

- **65 个 family / 195 条 claim**：每个 family 含 1 条 clean（T，SUPPORTED）与 2 条孪生扰动
  （E1 数值错；E2 公式/口径错），均需判错并给出 corrected_value / corrected_unit。
- **模板**（`template_meta.template`，均为档案级跨文档范围）：
  - `X1`（跨档案选 M 最高者→其增速）、`X2`（跨档案同指标极值相对差）、`X3`（跨档案选 D 最高档案→档案内 N/D 占比差）、
    `X4`（跨档案选 M 增速最高档案→档案内两增速差）、`X5`（同表 N/D 最高占比）、`X7`（跨档案极值两端的 N 之比）
  - 原单文档多步链 T1/T2/T3 已在 2026-12-21 审计后移除：题面未限定具体档案，而同一公司在语料中有多份研报、
    财务预测表数值不同，答案不唯一；被替换/污染的敏感指标（P/E、P/S、归母净利润/权益、总资产、EBIT）family 亦已剔除。
- **证据规模**：每题需覆盖 3–6 份档案、3–20 条表格事实（每条事实带字符级原文锚点）。
- **V3 硬化**（相对 V2，gold 数值不变）：
  1. **题面措辞遮挡**：单位（`以百万元披露→以百万人民币为单位披露`）、中文预测期后缀（`2024E→2024年预测`，英文保持 `2024E`）。
     **不改写指标名**（同义词会与档案中真实行标签碰撞而改变范围）。
  2. **绑定级证据**：对每个数值，必须有一条 ≤700 字符的原文片段**同时包含行标签与数值单元格**，
     并另给列头期间与单位的原文片段；只贴数字或整张大表格不算通过。
  3. **范围卫生**：过滤 OCR 畸形数字（如 `8,316,37`），绑定词须逐字存在于原文，跨文档范围强制全库唯一；
     拒绝数值标签有歧义/近义变体的指标 family（P/E、P/S、归母净利润、归母权益、总资产、EBIT）。
  4. **指标口径约定**：题中指标名称指档案表格内行标签名称（去空格及括号内单位后字面一致），同义不同名不算同一指标
     （已写入 `questions.jsonl` 与 `run_model.py` 系统提示）。
- **自检**：`python -m aca.v3 --verify` →
  195/195 oracle（从原文拼出的合法绑定答案）strict+binding 通过；195/195 裸数字答案被 binding 拒绝；
  结构错误 0。详见 `data/aca_v3/verify_report.json`。
- **实测筛选（修复前历史）**：旧 V3（360 claims）上同批 5 题 V2 strict 3/5 → V3 0/5，扩到 25 候选仍 0/25；
  2026-12-21 题目审计发现其中 15 个候选为题目定义缺陷（T 模板跨研报歧义、指标别名改变范围、P/E 变体、EBIT 同义标签），已修复并重建为 195 claims。
  修复后保留的 11 个已筛候选仍 0 strict pass；8 个题面未变的失败经核对为真实模型失败（详见 `data/aca_v3/screening_report.md`、`screening_results_valid.jsonl`）。

### `data/aca_v3/` 文件

| 文件 | 说明 |
|---|---|
| `claims.jsonl` | 195 条 claim（题面 + 模板/gold 元信息 + 原文锚点证据） |
| `gold.jsonl` | 判分 gold：verdict、corrected_value/unit、证据锚点、`bindings`（行标签/期间/单位） |
| `questions.jsonl` | 题面 + 输出格式提示 |
| `docs.jsonl` | 9,643 份档案元数据（doc_id、文件名、领域、语言、sha256；**不含正文**） |
| `manifest.json` / `report.md` / `verify_report.json` | 构建清单与自检报告 |
| `screening_report.md` / `screening_results.jsonl` / `screening_results_valid.jsonl` / `model_runs/*.json` | 题目审计报告、修复前 25 候选逐题结果、修复后仍有效的 11 条映射与 trace |

> 原始 9,643 份档案正文不入库（AGORA 官方 gated 语料，约 1.2GB）；用 `fetch_agora.py` + `extract_real_agora.py` 本地重建到 `data/real_agora/docs/`。

---

## 2. 目录结构

```
agora_lite/
├── README.md
├── requirements.txt            # openai / python-dotenv / huggingface_hub
├── .env.example                # 复制为 .env，填 HF_TOKEN 与 LLM 端点（不入库）
├── fetch_agora.py              # 下载官方 AGORA 文档（需 HF_TOKEN）
├── extract_real_agora.py       # 摊平 documents.zip（绕开 Windows 长路径）
├── pipeline/
│   └── llm.py                  # OpenAI 兼容客户端（支持 extra_body，如 enable_thinking=false）
├── aca/                        # ACA 实现
│   ├── common.py periods.py chain_utils.py rules.py
│   ├── full_freeze.py full_mine.py mine_facts.py full_index.py   # 语料冻结 / 表格事实挖掘 / 过滤索引
│   ├── factgraph.py docstore.py derived_ops.py build_claims.py
│   ├── synth_chains.py synth_cross.py gen_u.py gen_programs.py   # 程序化查询链与 claim 生成（V2）
│   ├── verifier.py             # 确定性判分（verdict/value/unit/证据锚点）
│   ├── v3.py                   # V3 硬化：题面遮挡 + 绑定级证据 + 自检（--build / --verify）
│   └── run_model.py            # agent harness：search / find / read / answer，多进程全库检索
└── data/aca_v3/                # 已入库的 V3 基准数据与报告（见上）
```

---

## 3. 复现流程

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # 填 HF_TOKEN；跑模型再填 LLM 端点
```

### 3.1 下载并摊平官方语料（一次性）

```bash
python fetch_agora.py           # -> data/real_agora/docs/...（约 1.2GB）
python extract_real_agora.py
```

### 3.2 冻结语料 → 挖掘事实 → 构建过滤索引

```bash
python -m aca.full_freeze       # data/aca_full/docs.jsonl（9,643 份元数据 + sha256）
python -m aca.full_mine         # data/aca_full/facts.jsonl（约 56 万条表格事实 + 字符锚点）
python -m aca.full_index        # data/aca_full_run/{docs,facts}.jsonl（清洗后索引）
```

### 3.3 生成 V2 claims（可选，仓库已带 V3 数据）

```bash
ACA_OUT_DIR=data/aca_full_run python -m aca.gen_u
ACA_FULL=1 ACA_OUT_DIR=data/aca_full_run python -m aca.gen_programs
```

### 3.4 构建并自检 V3

```bash
python -m aca.v3 --build        # V2 -> data/aca_v3（遮挡题面、生成 bindings、跳过歧义指标/畸形数据）
python -m aca.v3 --verify       # 195/195 oracle strict+binding；裸数字证据全部被拒
```

### 3.5 跑模型（agentic）

```bash
# ModelScope 预设
python -m aca.run_model --data-dir data/aca_v3 --binding-evidence \
  --ids Q293,Q236,Q161,Q221,Q320 \
  --llm modelscope --model Qwen/Qwen3.8-27B --no-think \
  --max-turns 16 --max-tokens 2048

# 任意 OpenAI 兼容端点
python -m aca.run_model --data-dir data/aca_v3 --binding-evidence \
  --ids Q293,Q236,Q161,Q221,Q320 \
  --llm custom --base-url https://your-endpoint/v1 --api-key $KEY --model your-model-id
```

`run_model.py` 每轮只给一个 JSON 动作：`search`（全库 AND 子串，支持引号短语，按同表共现/邻近排序）、
`find`（文档内定位）、`read`（按偏移读长文档）、`answer`；`--binding-evidence` 启用 V3 绑定级证据判分。

---

## 4. 判分

- `verdict` 必须一致；`REFUTED` 的 `corrected_value` 需在 1% 相对容差内、`corrected_unit` 归一化后一致；
- 证据：预测 quote 必须是原文逐字子串并覆盖 gold 的每个字符锚点；
- **V3 binding**：每个 gold 事实还要求短 quote（≤700 字）含行标签+数值，另含列头期间与单位；
- `strict` = verdict + value + unit + 证据覆盖 + binding 全通过。

---

## 5. 当前结果与注意

- 题目审计（2026-12-21）：旧 25 个有效候选中 15 个依赖题目缺陷（T1–T3 单文档未限定文档：紫金矿业 5 份研报分别得
  `-9.86/-9.83/-10.22/-13.77/-6.99`；恺英网络 2 份得 `14.77/14.50`；指标别名碰撞、P/E 变体、EBIT vs 息税前利润等），
  已从 V3 删除并重建（65 families / 195 claims）。
- 修复后保留的 11 个已筛候选仍 **0 strict pass**；8 个题面未变的失败为真实模型失败（Q236/Q242 值/基础证据全对但缺期间列头；
  Q248/Q251/Q335/Q410/Q416 16 轮未提交；Q320 判 INSUFFICIENT），3 个因删去指标别名题面改变待重跑。
- ModelScope 余额截至 2026-12-21 仍返回 `429 insufficient balance`，修复后尚未重跑（Q110/Q194/Q218/Q224 等也未开始）。
- 已知口径限制：`2022A/2023A` 列名当前 `periods.py` 未规范化，X6 类未纳入 V3；后续修正后可重新放开 X6。
