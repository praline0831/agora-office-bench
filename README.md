# Archive Claim Audit：档案核验基准（作业三）

**数据集来源**：[AGORA（HuggingFace，KYLN24/Agora）](https://huggingface.co/datasets/KYLN24/Agora)（arXiv:2606.24526），使用其中 9,643 份真实工作档案，原文不修改；题目和标准答案全部重新构建。
**项目仓库**：https://github.com/praline0831/agora-office-bench
**本地模型**：Qwen4-35B-A3B-FP8（35B 总参数、3B 激活参数的 MoE，FP8 权重量化；不是 Qwen4-Max 或其他 Qwen4 系列型号），使用 vLLM 0.35.0 部署。

一句话：给 AI 出 65 道「查档案、辨真假」的题，再用一套纯 Python 程序判分，不用大模型当裁判。完整报告见 `report/15_作业三.pdf`。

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

档案原文约 1.2GB，受提交附件体积限制不打包上传；仓库只保留 `docs.jsonl` 中的目录、元数据与指纹。复现时仅从上述 Hugging Face 官方页面获取，不使用第三方镜像，不修改原始档案，也不提交 `.env` 或任何密钥。

## 3. 怎么判分

一道题算「全对」（strict）要同时满足：判定对；REFUTED 的修正值在 1% 容差内且单位一致；引用是原文逐字片段且覆盖标准答案标注的全部证据；分层绑定过关——每个数值有一条 ≤700 字引用同时含行标签和数值，每个不同期间、单位也各至少在一条 ≤700 字引用中出现。U 题判 INSUFFICIENT 时不能带纠正值、单位或证据。判分器是 `aca/verifier.py`，全程确定性检查。

## 4. 怎么跑

完整复现顺序：获取仓库 → 安装依赖 → 配置 `HF_TOKEN` → 下载并解包 AGORA 原文 → 核对文档数量 → 运行单元测试与完整自检 → 配置模型端点并评测。

```bash
# 若从 GitHub 获取；使用提交 ZIP 时解压后直接进入仓库根目录
git clone https://github.com/praline0831/agora-office-bench.git
cd agora-office-bench

python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # 填写 HF_TOKEN；模型地址/密钥按需配置
```

下载官方档案（只需一次，跑评测可跳过）：

```bash
python fetch_agora.py         # 需先在 HuggingFace 页面同意访问 KYLN24/Agora
python extract_real_agora.py
# 确认 data/real_agora/docs/ 下共有 9,643 份文档
```

重建题库与完整自检（只有重做题库才需要；完整自检依赖上面的 AGORA 原文）：

```bash
python -m aca.full_freeze && python -m aca.full_mine && python -m aca.full_index
python -m aca.v3 --build
python -m aca.v3 --verify --offline
python -m aca.verifier --self-test
```

只检查代码与离线单元测试时，无需下载 AGORA 原文：

```bash
python -m unittest discover -s aca/tests -p 'test_*.py'
```

### 4.1 自造 harness（默认）

模型每轮输出一个 JSON 动作，最多 14 轮（可改 `--max-turns`），只有四个动作，不带计算工具：

| 动作 | 作用 |
|---|---|
| `search` | 全库搜关键词 |
| `find` | 在指定文档内定位关键词 |
| `read` | 按字符偏移读片段 |
| `answer` | 交卷 |

```bash
# 先设置 VLLM_BASE_URL 与 VLLM_API_KEY
python -m aca.run_model --data-dir data/aca_v3 --binding-evidence \
  --ids Q001,Q015,Q049 --llm custom --model qwen4-35b-a3b \
  --base-url "$VLLM_BASE_URL" --api-key "$VLLM_API_KEY" --max-turns 48
```

### 4.2 可选：mini-swe-agent bash-only

在同一套题库和判分器上，把行动空间换成 bash（沙箱内可自由 `grep`/`python3` 计算，不挂载标准答案和题库文件，断网、清空环境变量）。Linux 上需要 `bubblewrap`：

```bash
pip install "mini-swe-agent>=3.1.0" openai python-dotenv
sudo apt install bubblewrap

python -m aca.run_miniswe --data-dir data/aca_v3 --binding-evidence \
  --llm custom --model qwen4-35b-a3b \
  --base-url "$VLLM_BASE_URL" --api-key "$VLLM_API_KEY" \
  --max-turns 48 --max-tokens 8192 \
  --chat-template-kwargs '{"reasoning_effort": "low"}' \
  --model-mode textbased --env bwrap
```

模型把答案写入 `answer.json` 并执行 `COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` 才算交卷。开跑前会实测沙箱并调用一次真实 LLM，地址/密钥/参数不对直接中止（注意 preflight 测试调用上限固定为 `min(max_tokens, 2048)`，高思考档如 `xhigh` 若在 2048 token 内未写完 bash 代码块会被误判格式失败，可用 `--skip-preflight` 跳过测试调用，实际任务预算不变）；只重试超时和 5xx，鉴权错误立即失败；逐题结果原子落盘（注意：当前版本重新运行时会从头执行 `--ids` 指定的题目并覆盖输出文件，不会自动跳过已完成题）。离线单测：`python -m unittest discover -s aca/tests -p 'test_*.py'`。

## 5. 实验结果

三模型在自造 harness 下的轮数消融（实线答对题数，虚线交卷题数）：

![三模型轮数消融](figures/Archive_Claim_Audit_轮数消融_三模型对比.png)

四组代表模型的 48 轮对照（完整 48 轮对照见下表）：

![mini-swe 提升](figures/Archive_Claim_Audit_mini-swe_提升_条形图.png)

思考档位与两套 harness 的对照：

![思考档位与 harness 对照](report/figures/fig_thinking_harness.png)

轮数下界，以及「48 轮轨迹切片」与「按预算实跑」的差别：

![轮数下界与切片效应](report/figures/fig_min_turns_slicing.png)

### 5.1 mini-swe 48 轮完整对照（strict / 65）

| 模型 / 思考档位 | 自造 harness 48 轮 | mini-swe 48 轮 | 备注 |
|---|---:|---:|---|
| Qwen4-35B-A3B-FP8 关思考（mini-swe 为 max\_tokens=8192） | 24/65（8192；旧 3072 为 26/65） | 37/65 | mini-swe 交卷 61/65 |
| Qwen4-35B-A3B-FP8 low | 38/65 | 45/65 | mini-swe 交卷 62/65 |
| Qwen4-35B-A3B-FP8 high | 41/65 | 44/65 | mini-swe 交卷 63/65 |
| Qwen4-35B-A3B-FP8 xhigh | 39/65 | 43/65 | mini-swe 交卷 63/65 |
| LongCat-2.5（默认开思考） | 10/65（自造 max_tokens=3072） | 33/65 | mini-swe max_tokens=16384，21 题轮数耗尽 |
| LongCat-2.6-Flash-Preview（默认开思考） | 24/65 | 46/65 | 两边 max_tokens 均为 16384 |
| Sage-A1.5-1124（默认开思考） | 28/65（自造 max_tokens=8192） | 42/65 | mini-swe max_tokens=16384 |
| Sage-A1.5-1124（自造 max\_tokens=16384 对齐重跑） | 29/65（40 交卷） | 42/65 | 同为 16384 预算时跨 harness 仍差 13 题 |

**Qwen4-35B-A3B-FP8 low + mini-swe 轮数消融**：

| max_turns | 14 | 24 | 32 | 48 |
|---|---:|---:|---:|---:|
| strict | 34/65（52.3%） | 46/65（70.8%） | **48/65（73.8%）** | 45/65（69.2%） |
| 交卷 / 全部 | 45/65 | 58/65 | 63/65 | 62/65 |

- mini-swe 在所有 48 轮对照模型上都优于对应的自造 harness 基线，但**跨模型并未全体收敛**：Qwen low/high/xhigh、LongCat-2.6 与 Sage 集中在 42–46/65，而 LongCat-2.5 为 33/65。全场最高为 **Qwen4-35B-A3B-FP8 low + mini-swe T=32（48/65）**。

**Qwen4-35B-A3B-FP8 mini-swe 思考档位 × 轮数（strict/65，`max_tokens` 均为 8192）**：

| 思考档位 | T=14 | T=24 | T=32 | T=48 |
|---|---:|---:|---:|---:|
| 关思考 | 9/65 | 22/65 | 29/65 | 37/65 |
| low | 34/65 | 46/65 | **48/65** | 45/65 |
| high | 29/65 | 42/65 | 42/65 | 44/65 |
| xhigh | 24/65 | 40/65 | 39/65 | 43/65 |

在 `max_tokens=8192` 下，四个轮数档均严格满足 **`low > high > xhigh > 关思考`**；关思考随轮数单调上升但每一档最低，low 思考在 T=32 见顶。其中 xhigh 的 T=14/24/32 因上述 preflight 2048 token 限制首轮误判，改用 `--skip-preflight` 完成全量 65 题重跑（实际任务预算均为 8192）。

- 系统提示里写死的总轮数会改变模型的探索和交卷节奏，所以轮数消融必须逐档实跑，不能拿 48 轮轨迹切片代替（例如 mini-swe low T=24 切片 40/65，实跑 46/65）。
- **`max_tokens` 截断核查**：扫描全部 **19 组已完成 mini-swe 全量轨迹（1,235 题）共 22,417 条响应**，仅 **10 条（0.045%）**触发 `finish_reason=length`（全部在 `max_tokens=8192` 的 Qwen 运行中；LongCat/Sage 在 16384 下为 0），mini-swe 结果基本不受 `max_tokens` 截断影响。Sage 自造 `max_tokens=16384` 的有效重跑为 **29/65（40 交卷）**，记录了 **124/2430（5.1%）** `length` 响应，但对比 8192 的 28/65 只多 1 题——说明自造 harness 虽有约 5% 截断，放宽 `max_tokens` 本身并不显著提升 Sage 自造成绩，且同为 16384 时自造 29 vs mini-swe 42 的 harness 差距依然存在。LongCat-2.5 自造 `max_tokens=16384` 尝试因 **29/65 题触发 `402 Usage limit reached`**（账户用量耗尽）无效，不计入基线。

结果 JSON 都在 `data/aca_v3/model_runs/`；mini-swe 的逐题完整轨迹按 run 组织在 `data/aca_v3/model_runs/miniswe_trajs/`，体积较大，未纳入 Git 仓库，可按第 4 节复现生成。
