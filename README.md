# Archive Claim Audit：档案核验基准（作业三）

**数据集来源**：[AGORA（HuggingFace，KYLN24/Agora）](https://huggingface.co/datasets/KYLN24/Agora)（arXiv:2606.24526），使用其中 9,643 份真实工作档案，原文不修改；题目和标准答案全部重新构建。
**项目仓库**：https://github.com/praline0831/agora-office-bench

一句话：给 AI 出 65 道「查档案、辨真假」的题，再用一套纯 Python 程序判分，不用大模型当裁判。完整报告见 `report/作业三_报告_初稿.tex`。

## 1. 题目长什么样

给 AI 一条关于公司财务指标的说法，让它去档案里核对：

- **SUPPORTED**：档案能推出这个说法；
- **REFUTED**：说法和档案矛盾，要给出正确数字和单位；
- **INSUFFICIENT**：档案没披露，不能下结论，也不要引用证据。

交卷格式：

```json
{"verdict": "REFUTED",
 "corrected_value": 35.28, "corrected_unit": "个百分点",
 "evidence": [{"doc_id": "doc_R02392", "quote": "档案原文逐字片段"}]}
```

## 2. 题库

65 道题放在 `data/aca_v3/`：47 道跨档案计算题、18 道缺证（INSUFFICIENT）题；判定分布 SUPPORTED 22 / REFUTED 25 / INSUFFICIENT 18；12 类模板、6 个领域、中文 63 题 + 英文 2 题。

**题和标准答案怎么来**：程序从 9,643 份 HTML 档案里抽出约 61 万条带原文位置的表格事实，按 X1–X11 规则执行计算程序得出正确结果，再生成 SUPPORTED（写对）、REFUTED（改错一个数或用错算法）两种题；缺证题则扫描全库锁定提到该实体的 5–10 份档案，用另一套独立的原始表格解析器确认目标期间及同年其他写法（`2024E`、`2023A` 等）都没有披露。选题和编号由固定 `seed`、`qid_pins.json` 锁定，两次构建哈希一致。

**怎么确认标准答案是对的**：`python -m aca.v3 --verify` 逐题重跑计算程序、逐字核对原文、用独立表格解析器复核 47/47 题的参与档案、重查 18 道缺证题，并用正确答卷和 7 类故意答错的答卷测判分器（65/65 通过，答错全部被拒）。这套核对在迭代中真抓出过算错：早期缺证题漏看 `2023A`/`2022A` 历史实际列（Q006/Q029/Q036/Q053），Q051 把 OCR 数字 `8,316,37` 当成千分位读错，修复后都重算并重跑。

| 文件 | 内容 |
|---|---|
| `questions.jsonl` | 题面（给 AI 看的） |
| `claims.jsonl` | 计算程序、用到的原文位置和出题元数据 |
| `gold.jsonl` | 标准答案：判定、正确值、单位、证据位置、分层绑定 |
| `docs.jsonl` | 9,643 份档案的目录信息（不含正文） |
| `verify_report.json` / `qid_pins.json` | 自检结果 / 题号稳定映射 |
| `model_runs/` | 各次实验的逐题结果与轨迹 |

档案原文约 1.2GB，未放进仓库；需要原文时按第 4 节下载。

## 3. 怎么判分

一道题算「全对」（strict）要同时满足：判定对；REFUTED 的修正值在 1% 容差内且单位一致；引用是原文逐字片段且覆盖标准答案标注的全部证据；分层绑定过关——每个数值有一条 ≤700 字引用同时含行标签和数值，每个不同期间、单位也各至少在一条 ≤700 字引用中出现。U 题判 INSUFFICIENT 时不能带纠正值、单位或证据。判分器是 `aca/verifier.py`，全程确定性检查。

## 4. 怎么跑

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # 填 HF_TOKEN（下语料用）和模型地址/密钥
```

下载官方档案（只需一次，跑评测可跳过）：

```bash
python fetch_agora.py         # 需先在 HuggingFace 页面同意访问 KYLN24/Agora
python extract_real_agora.py
```

重建题库与自检（只有重做题库才需要）：

```bash
python -m aca.full_freeze && python -m aca.full_mine && python -m aca.full_index
python -m aca.v3 --build
python -m aca.v3 --verify --offline
python -m aca.verifier --self-test
```

### 4.1 自造harness（默认）

模型每轮输出一个 JSON 动作，最多 14 轮（可改 `--max-turns`），只有四个动作，不带计算工具：

| 动作 | 作用 |
|---|---|
| `search` | 全库搜关键词 |
| `find` | 在指定文档内定位关键词 |
| `read` | 按字符偏移读片段 |
| `answer` | 交卷 |

```bash
python -m aca.run_model --data-dir data/aca_v3 --binding-evidence \
  --ids Q001,Q015,Q049 --llm custom --model qwen4-35b-a3b \
  --base-url http://127.0.0.1:18000/v1 --api-key EMPTY --max-turns 48
```

### 4.2 可选：mini-swe-agent bash-only

在同一套题库和判分器上，把行动空间换成 bash（沙箱内可自由 `grep`/`python3` 计算，不挂载标准答案和题库文件，断网、清空环境变量）。Linux 上需要 `bubblewrap`：

```bash
pip install "mini-swe-agent>=3.1.0" openai python-dotenv
sudo apt install bubblewrap

python -m aca.run_miniswe --data-dir data/aca_v3 --binding-evidence \
  --llm custom --model qwen4-35b-a3b \
  --base-url http://127.0.0.1:18000/v1 --api-key EMPTY \
  --max-turns 48 --max-tokens 8192 \
  --chat-template-kwargs '{"reasoning_effort": "low"}' \
  --model-mode textbased --env bwrap
```

模型把答案写入 `answer.json` 并执行 `COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` 才算交卷。开跑前会实测沙箱并调用一次真实 LLM，地址/密钥/参数不对直接中止；只重试超时和 5xx，鉴权错误立即失败；逐题结果原子落盘，可断点续跑。离线单测：`python -m unittest discover -s aca/tests -p 'test_*.py'`。

## 5. 实验结果

![三模型轮数消融](figures/Archive_Claim_Audit_轮数消融_三模型对比.png)

| 模型 / 配置 | 轮数 | 自造（strict） | mini-swe（strict） |
|---|---|---|---|
| Qwen4-35B-A3B-FP8 关思考 | 48 | 26/65（40.0%） | — |
| Qwen4 low | 48 | 38/65（58.5%） | **45/65（69.2%）** |
| Qwen4 high | 48 | 41/65（63.1%） | 44/65（67.7%） |
| Qwen4 xhigh | 48 | 39/65（60.0%） | — |
| Qwen4 low | 14 | 27/65（41.5%） | 34/65（52.3%） |
| LongCat-2.6-Flash-Preview | 48 | 24/65（36.9%） | **46/65（70.8%）** |
| LongCat-2.6-Flash-Preview | 32 | 29/65（44.6%） | — |
| Sage-A1.5-1124 | 48 | 28/65（43.1%） | 42/65（64.6%） |

Sage-A1.5-1124 在自造 harness 下 14/24/32/48 轮依次为 5/11/14/28，Qwen4 low 为 27/33/37/38，LongCat-2.6 为 11/23/29/24（32 轮最高）。mini-swe 在所有对照配置上都有提升；另外，系统提示里写死的总轮数会改变模型的探索和交卷节奏，所以轮数消融必须逐档实跑，不能拿 48 轮轨迹切片代替。

结果 JSON 都在 `data/aca_v3/model_runs/`；mini-swe 的逐题完整轨迹保存在服务器，未入仓库。
