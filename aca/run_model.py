"""Agentic evaluation of ACA claims over the frozen 9,643-doc AGORA archive.

The model never sees the documents up front.  It interacts through one JSON
action per turn:

  {"action":"search","q":"kw1 kw2","page":1}          AND-substring search over all docs
  {"action":"find","doc_id":"doc_Rxxxxx","q":"kw"}     occurrences + context inside a doc
  {"action":"read","doc_id":"doc_Rxxxxx","offset":0,"limit":5000}
  {"action":"answer","answer":{...}}                   final structured verdict

Final answers are scored deterministically by aca.verifier (verdict, corrected
value/unit, verbatim evidence coverage) with ``strict`` requiring all fields.

Usage (from agora_lite/):
  ../.venvs/taskcraft312/Scripts/python.exe -m aca.run_model \
      --ids Q293,Q236,Q161,Q356,Q221 --llm modelscope --model Qwen/Qwen3.8-27B
"""
from __future__ import annotations

import argparse
import json
import re
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

from pipeline.llm import make_llm

from .common import ROOT, read_jsonl
from .safe_tools import run_bash, run_calc, run_python
from .verifier import _covers, _ev_list, score_one

DOCS_DIR = ROOT / "data" / "real_agora" / "docs"
DEFAULT_DATA = ROOT / "data" / "aca_full_run"

SYSTEM_PROMPT = """你是一名档案核验（claim audit）智能体。档案库包含 9,643 份真实工作档案（主要是中文/英文财务报告、券商研报及跨领域文档，表格多为 HTML <table>），每份文档有唯一 id，形如 doc_Rxxxxx。

你的任务：判断给定主张能否由档案事实推出，并给出结论与原文证据：
- SUPPORTED：档案能推出该结论（数值、期间、单位、计算口径均一致）
- REFUTED：档案与主张矛盾；必须给出 corrected_value（正确数值，纯数字）和 corrected_unit（单位，如 百分点、%、倍、百万元）
- INSUFFICIENT：档案证据不足

每轮只输出一个 JSON 动作（不要输出解释、Markdown 代码块或多余文字）。可用动作：
1) 全库检索：{"action":"search","q":"关键词1 关键词2","page":1}
   - 空格分隔多个关键词，要求文档同时包含全部关键词（子串匹配，忽略大小写）。
   - 关键词可用双引号包住连续短语做精确匹配，例如 "市盈率 P/E"、"经营活动产生的现金流量净额"（表格行标签常写作 市盈率 P/E(倍)，引号内文字需连续出现）。
   - 返回匹配文档总数，以及当前页文档的 doc_id、标题、领域、各关键词出现次数和关键词附近片段（含字符偏移 @N）。排序优先“所有关键词同处一个 <table> 表格中（且表较小、更集中）”的文档，其次是关键词彼此靠近的文档。
   - 可加 {"action":"search","q":"...","compact":true} 只返回全部匹配文档的 doc_id 列表（最多 300 个），用于系统枚举。
   - 结果多时用 page 翻页；一次匹配上百条说明关键词过泛，请补充更具体/更完整的行标签、年份、单位或公司名。不要只搜一次就放弃。
2) 文档内定位：{"action":"find","doc_id":"doc_Rxxxxx","q":"关键词1 关键词2"}
   - 返回关键词在该文档内的出现位置（字符偏移 @N）与上下文窗口。
3) 按偏移读文档：{"action":"read","doc_id":"doc_Rxxxxx","offset":0,"limit":5000}
   - 文档可能很长（几十万字符），用 find 的偏移或 read 的 offset 查看相关表格/段落。
4) 提交答案（结束）：
   {"action":"answer","answer":{"verdict":"SUPPORTED|REFUTED|INSUFFICIENT","corrected_value":<数字或null>,"corrected_unit":"<单位或null>","evidence":[{"doc_id":"doc_Rxxxxx","quote":"原文逐字片段"}, ...]}}

提交要求（确定性判分，请看仔细）：
- evidence 必须列出得出该结论所需的全部档案原文片段，每条 {"doc_id","quote"} 的 quote 必须是该文档中真实存在、连续、逐字的子串：直接摘录表格数字单元格、行标签或文字；不要改写、不要加省略号。
- 每一项参与推理或计算的数值都要有覆盖它的原文片段；若主张涉及跨多份档案的比较，必须给出所有参与比较与极值筛选的档案中的对应原文片段（包括为了确定最高/最低/选定档案而比较过的全部档案）。
- REFUTED 必须给出正确的 corrected_value 与 corrected_unit。
- INSUFFICIENT 必须令 corrected_value=null、corrected_unit=null、evidence=[]；即使你看到了相关行，也不要附引用片段（附了会被判失败）。
- 只有 verdict 正确、REFUTED 的纠偏值与单位正确、evidence 完整覆盖所有应有原文位置，才算严格通过（strict pass）。
- 指标口径：题中指标名称指档案表格内的【行标签名称】（去除空格及括号内单位后字面一致）；同义但不同名的行（如「EBIT」与「息税前利润」、「归属于母公司股东的净利润」与「归母净利润」、「营业收入」与「营业总收入」）不算同一指标，不得混入范围或替代取值。
- 先检索定位相关档案集合，再逐份核对期间、单位、口径与表格行列，精确计算后再提交；不要凭空猜测证据或数值。你最多有 {max_turns} 轮工具调用预算。"""

TASK_TEMPLATE = """任务领域：{domain}
待核验主张：
{claim}

请开始：输出一个 JSON 动作。"""

CALC_TOOLS_PROMPT = """
5) 快速算术：{"action":"calc","expr":"(1572.04 - 905.99) / 905.99 * 100"}
   - 纯算术表达式，支持 + - * / // % ** 与白名单函数 abs/round/min/max/sum/sqrt/log/log10/exp/floor/ceil/pow；不支持变量、赋值或单位文字。
6) 受限 Python 计算：{"action":"python","code":"vals = [1.2, 3.4, 5.6]\\nprint(sum(vals) / len(vals))"}
   - 支持赋值、for、if、print、列表/字典与白名单函数；禁止 import、文件/网络/系统调用、属性访问、while、自定义函数。用于多档案数值汇总、极差、均值、比值重算。
   - 输出通过 print 查看；代码在执行前做 AST 白名单校验，并在独立子进程限时运行。
"""

BASH_TOOL_PROMPT = """
7) 只读 bash：{"action":"bash","command":"grep -Hn '营业总收入' R07431_*.md | head -20"}
   - 建议 grep 加 -H 以显示文件名（便于对应 doc_id）；返回结果会自动列出输出中出现的 doc_id。
   - 在档案目录内执行，仅允许只读白名单命令（ls/find/grep/rg/cat/head/tail/wc/sort/uniq/cut/tr/echo/pwd/basename/dirname/file/stat/du/paste/comm/diff/nl）；
     禁止重定向、绝对路径、..、后台执行与任何写操作。
   - 档案文件名前缀 Rxxxxx 对应 doc_id "doc_Rxxxxx"（例如 R07431_xxx.md -> doc_R07431）；
     提交 evidence 时 doc_id 仍须写 doc_Rxxxxx，quote 仍须逐字来自档案原文。
   - 精确取证与生成引用建议继续用 search/find/read；bash 适合批量枚举、跨文件 grep、表头/行标签快速核对。
"""

BINDING_PROMPT = """
额外证据要求（V3.2 分层 binding 判分）：
- 关键绑定（每个数值都必须满足）：对每一个用到的数值，evidence 中必须有一条 ≤700 字符的原文片段同时包含【该行的行标签】和【覆盖该数值的单元格】（通常是该 <tr> 行）；
- 上下文绑定：所涉的每个【列头期间】（如 2024E / 2025E / 2022年度）与每个【表格单位】（如 百万元 / 万元 / 元，若表上有）各至少出现在一条 ≤700 字符的片段中；同一期间/同一单位可共用一条片段（例如整行表头）。
- 每条 quote 必须逐字来自档案原文且 ≤ 700 字符；超过 700 字符的 quote 在 binding 判分中被忽略。
- 只给裸数字不通过关键绑定；只贴不含行标签的整段大表格也不算。"""


def _clip(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    return s[: n - 20] + f"\n...[truncated {len(s) - n + 20} chars]"


def _terms(q: str) -> list[str]:
    """Split a query into AND terms; quoted phrases stay one (exact substring) term."""
    q = (q or "").strip()
    out = []
    for m in re.finditer(r'"([^"]+)"|“([^”]+)”|\'([^\']+)\'|([^\s,，;；]+)', q):
        t = next((g for g in m.groups() if g is not None), "").strip()
        if t:
            out.append(t)
    return out[:6]


def _collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _snip(text: str, pos: int, length: int, radius: int = 85) -> str:
    lo = max(0, pos - radius)
    hi = min(len(text), pos + length + radius)
    frag = _collapse(text[lo:hi])
    if len(frag) > 300:
        frag = frag[:300] + "…"
    return f"...{frag}... (@{pos})"


def _win(text: str, pos: int, length: int, radius: int = 180) -> str:
    lo = max(0, pos - radius)
    hi = min(len(text), pos + length + radius)
    frag = _collapse(text[lo:hi])
    if len(frag) > 480:
        frag = frag[:480] + "…"
    return frag


# ---------------------------------------------------------------- worker scan
_TABLE_RE = re.compile(r"<table\b[^>]*>.*?</table>", re.S | re.I)


def _specs(terms: list[str]):
    specs = []
    for t in terms:
        if re.search(r"[A-Za-z]", t):
            specs.append((t, re.compile(re.escape(t), re.I)))
        else:
            specs.append((t, None))
    return specs


def _match_spec(text: str, spec) -> bool:
    t, rx = spec
    return bool(rx.search(text)) if rx is not None else (t in text)


def _hits_shard(args: tuple[list[str], list[str]]) -> list[str]:
    files, terms = args
    specs = _specs(terms)
    out = []
    for fn in files:
        try:
            text = (DOCS_DIR / fn).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if all(_match_spec(text, sp) for sp in specs):
            out.append(fn)
    return out


def _tight_span(text: str, specs, cap: int = 250) -> int:
    occ = []
    for idx, (t, rx) in enumerate(specs):
        pos = []
        if rx is not None:
            for m in rx.finditer(text):
                pos.append(m.start())
                if len(pos) >= cap:
                    break
        else:
            s = 0
            while len(pos) < cap:
                i = text.find(t, s)
                if i < 0:
                    break
                pos.append(i)
                s = i + 1
        for p in pos:
            occ.append((p, idx))
    occ.sort()
    need = len(specs)
    cnt: dict[int, int] = {}
    have = 0
    left = 0
    best = 10 ** 9
    for right in range(len(occ)):
        idx = occ[right][1]
        cnt[idx] = cnt.get(idx, 0) + 1
        if cnt[idx] == 1:
            have += 1
        while have == need:
            best = min(best, occ[right][0] - occ[left][0])
            li = occ[left][1]
            cnt[li] -= 1
            if cnt[li] == 0:
                have -= 1
            left += 1
    return best


def _stats_shard(args):
    """For candidate files: term counts, same-table hit count/size, tightest span."""
    files, terms = args
    specs = _specs(terms)
    out = []
    for fn in files:
        try:
            text = (DOCS_DIR / fn).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        counts = []
        for t, rx in specs:
            counts.append(len(rx.findall(text)) if rx is not None else text.count(t))
        tbl_hits = 0
        min_tbl = 10 ** 9
        for m in _TABLE_RE.finditer(text):
            tb = m.group(0)
            ok = True
            for t, rx in specs:
                if rx is not None:
                    if not rx.search(tb):
                        ok = False
                        break
                elif t not in tb:
                    ok = False
                    break
            if ok:
                tbl_hits += 1
                if len(tb) < min_tbl:
                    min_tbl = len(tb)
        tight = _tight_span(text, specs)
        out.append((fn, counts, len(text), tbl_hits, min_tbl, tight))
    return out


class Archive:
    """Archive access + tool implementations shared across questions."""

    def __init__(self, docs_meta: list[dict], workers: int = 8):
        self.docs = docs_meta
        self.by_id = {d["doc_id"]: d for d in docs_meta}
        self.files = [d["source_file"] for d in docs_meta]
        self.workers = max(1, workers)
        self.pool = ProcessPoolExecutor(max_workers=self.workers) if self.workers > 1 else None

    def close(self) -> None:
        if self.pool is not None:
            self.pool.shutdown(wait=False)

    def doc_text(self, doc_id: str) -> str | None:
        row = self.by_id.get(doc_id)
        if not row:
            return None
        p = DOCS_DIR / row["source_file"]
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    # ---- tool: search -----------------------------------------------------
    def search(self, q: str, page=1, per_page=12, compact=False) -> str:
        terms = _terms(q)
        if not terms:
            return ('ERROR: empty query. Use space-separated keywords, e.g. '
                    '{"action":"search","q":"\\"市盈率 P/E\\" 2025E 倍"}.')
        chunks = [self.files[i :: self.workers] for i in range(self.workers)]
        args = [(c, terms) for c in chunks if c]
        if self.pool is not None:
            parts = list(self.pool.map(_hits_shard, args))
        else:
            parts = [_hits_shard(a) for a in args]
        cand_files = [fn for part in parts for fn in part]
        total = len(cand_files)
        if total == 0:
            return (f"[search] q={q!r} terms={terms}: no document contains all terms. "
                    "Try fewer keywords / shorter partial metric names.")

        file2id = {d["source_file"]: d["doc_id"] for d in self.docs}
        if compact:
            ids = sorted(file2id[fn] for fn in cand_files)[:300]
            more = f" ... (+{total - 300} more)" if total > 300 else ""
            return f"[search:ids] matched={total} docs: " + ", ".join(ids) + more

        try:
            page = int(page)
        except (TypeError, ValueError):
            page = 1
        try:
            per_page = max(3, min(int(per_page), 20))
        except (TypeError, ValueError):
            per_page = 12
        pages = max(1, (total + per_page - 1) // per_page)
        page = max(1, min(page, pages))

        if total > 300:
            # too broad to score: deterministic doc-id order, cheap snippets
            ordered = sorted((file2id[fn], fn) for fn in cand_files)
            lo = (page - 1) * per_page
            slice_ = ordered[lo: lo + per_page]
            lines = [f"[search] q={q!r} terms={terms} matched={total} docs (too broad; showing doc_id order) "
                     f"| page {page}/{pages} (showing {len(slice_)})"]
            for did, fn in slice_:
                d = self.by_id[did]
                text = self.doc_text(did) or ""
                counts = [len(re.findall(re.escape(t), text, re.I)) for t in terms]
                lines.append(f"{did} | {_collapse(d.get('title', ''))[:46]} | {d.get('domain','')[:26]} | "
                             f"{d.get('n_chars')} chars | counts={counts}")
                shown = 0
                for t in sorted(terms, key=len, reverse=True):
                    m = re.search(re.escape(t), text, re.I)
                    if m and shown < 2:
                        lines.append("   " + _snip(text, m.start(), len(t)))
                        shown += 1
            lines.append("(Too many matches: add quoted exact phrases, metric full names, years, units or "
                         "company names to narrow down — do NOT stop after this broad result.)")
            return "\n".join(lines)

        hit_files = sorted(cand_files)
        shards = [hit_files[i:: self.workers] for i in range(self.workers)]
        sargs = [(s, terms) for s in shards if s]
        if self.pool is not None:
            stat_parts = list(self.pool.map(_stats_shard, sargs))
        else:
            stat_parts = [_stats_shard(a) for a in sargs]
        ranked = []
        for part in stat_parts:
            for fn, counts, n_chars, tbl_hits, min_tbl, tight in part:
                did = file2id[fn]
                if tbl_hits == 1:
                    grp, prox = 0, min_tbl
                elif tbl_hits > 1:
                    grp, prox = 1, min_tbl
                else:
                    grp, prox = 2, tight
                ranked.append(((grp, prox, -sum(min(c, 40) for c in counts), did),
                               did, counts, tbl_hits, tight))
        ranked.sort()
        lo = (page - 1) * per_page
        hi = min(total, lo + per_page)
        lines = [f"[search] q={q!r} terms={terms} matched={total} docs | page {page}/{pages} "
                 f"(showing {max(0, hi - lo)}; ranked by same-table co-occurrence then keyword proximity)"]
        for _, did, counts, tbl_hits, tight in ranked[lo:hi]:
            d = self.by_id[did]
            text = self.doc_text(did) or ""
            lines.append(f"{did} | {_collapse(d.get('title', ''))[:46]} | {d.get('domain','')[:26]} | "
                         f"{d.get('language')} | {d.get('n_chars')} chars | counts={counts} | "
                         f"tables_with_all={tbl_hits}")
            used = []
            for t in sorted(terms, key=len, reverse=True):
                m = re.search(re.escape(t), text, re.I)
                if m and len(used) < 2:
                    if any(abs(m.start() - p) < 100 for p in used):
                        continue
                    used.append(m.start())
                    lines.append("   " + _snip(text, m.start(), len(t)))
        if pages > page:
            lines.append(f"(Next page: add \"page\":{page + 1} to the search action.)")
        return "\n".join(lines)

    # ---- tool: find -------------------------------------------------------
    def find(self, doc_id: str, q: str, limit=8) -> str:
        text = self.doc_text(doc_id)
        if text is None:
            return f"ERROR: unknown doc_id {doc_id!r}. Use a doc_Rxxxxx id returned by search."
        terms = _terms(q)
        if not terms:
            return "ERROR: empty query for find."
        try:
            limit = max(1, min(int(limit), 15))
        except (TypeError, ValueError):
            limit = 8
        occ = []
        for t in terms:
            for m in re.finditer(re.escape(t), text, re.I):
                occ.append((m.start(), t))
        if not occ:
            return f"[find] {doc_id} q={q!r}: 0 occurrences in document ({len(text)} chars)."
        occ.sort()
        picked = []
        last = -10**9
        for pos, t in occ:
            if pos - last < 160:
                continue
            picked.append((pos, t))
            last = pos
            if len(picked) >= limit:
                break
        lines = [f"[find] {doc_id} q={q!r}: {len(occ)} occurrences; showing first {len(picked)}"]
        for pos, t in picked:
            lines.append(f"@{pos} [{t}] {_win(text, pos, len(t))}")
        lines.append(f"(doc has {len(text)} chars; use read with offset for more context)")
        return "\n".join(lines)

    # ---- tool: read -------------------------------------------------------
    def read(self, doc_id: str, offset=0, limit=5000) -> str:
        text = self.doc_text(doc_id)
        if text is None:
            return f"ERROR: unknown doc_id {doc_id!r}. Use a doc_Rxxxxx id returned by search."
        try:
            offset = max(0, int(offset))
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = max(200, min(int(limit), 8000))
        except (TypeError, ValueError):
            limit = 5000
        chunk = text[offset: offset + limit]
        end = offset + len(chunk)
        return f"{chunk}\n[read {doc_id}: chars {offset}-{end} of {len(text)}; use offset={end} to continue]"


# ---------------------------------------------------------------- action parse
def parse_action(text: str) -> dict:
    if not text:
        return {"action": "invalid", "raw": ""}
    raw = text.strip()
    fence = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    dec = json.JSONDecoder()
    for s in (fence, raw):
        for i, ch in enumerate(s):
            if ch != "{":
                continue
            try:
                obj, _ = dec.raw_decode(s[i:])
            except Exception:
                continue
            if isinstance(obj, dict) and "action" in obj:
                return obj
    return {"action": "invalid", "raw": raw[:300]}


_VERDICT_ALIASES = {
    "SUPPORTED": "SUPPORTED", "SUPPORT": "SUPPORTED", "TRUE": "SUPPORTED", "ENTAILED": "SUPPORTED",
    "REFUTED": "REFUTED", "REFUTE": "REFUTED", "CONTRADICTED": "REFUTED", "FALSE": "REFUTED",
    "INSUFFICIENT": "INSUFFICIENT", "ABSTAIN": "INSUFFICIENT", "INSUFFICIENT_EVIDENCE": "INSUFFICIENT",
    "UNKNOWN": "INSUFFICIENT",
}


def norm_answer(obj) -> dict | None:
    if isinstance(obj, str):
        s = obj.strip()
        try:
            obj = json.loads(s)
        except Exception:
            m = re.search(r"\{.*\}", s, re.S)
            if not m:
                return None
            try:
                obj = json.loads(m.group(0))
            except Exception:
                return None
    if not isinstance(obj, dict):
        return None
    v = str(obj.get("verdict") or "").strip().upper().replace(" ", "_")
    v = _VERDICT_ALIASES.get(v)
    if not v:
        return None
    cv = obj.get("corrected_value")
    if isinstance(cv, str):
        s = cv.strip().replace(",", "").replace("，", "")
        if s.lower() in ("", "null", "none", "n/a", "na"):
            cv = None
        else:
            m = re.search(r"-?\d+(?:\.\d+)?", s)
            cv = float(m.group(0)) if m else None
    elif isinstance(cv, bool) or cv is None:
        cv = None
    else:
        try:
            cv = float(cv)
        except Exception:
            cv = None
    cu = obj.get("corrected_unit")
    if cu is not None:
        cu = str(cu).strip() or None
    ev = obj.get("evidence")
    if ev is None:
        ev = []
    elif isinstance(ev, dict):
        ev = [ev]
    elif not isinstance(ev, list):
        ev = []
    out_ev = []
    for e in ev:
        if not isinstance(e, dict):
            continue
        did = str(e.get("doc_id") or e.get("doc") or e.get("id") or "").strip()
        m = re.search(r"(?:doc_)?(R\d{5})", did)
        if m:
            did = "doc_" + m.group(1)
        q = e.get("quote")
        if q is None:
            q = e.get("text")
        q = "" if q is None else str(q).strip()
        if did and q:
            out_ev.append({"doc_id": did, "quote": q})
    return {"verdict": v, "corrected_value": cv, "corrected_unit": cu, "evidence": out_ev}


def repair_quote(doc_text: str, quote: str) -> str:
    """Best-effort exact-substring recovery for whitespace differences."""
    if not quote:
        return quote
    if quote in doc_text:
        return quote
    parts = quote.split()
    if len(parts) > 1:
        pat = r"\s+".join(re.escape(p) for p in parts)
        m = re.search(pat, doc_text)
        if m:
            return m.group(0)
    return quote


# ---------------------------------------------------------------- solve/score
def solve_question(llm, archive: Archive, claim_row: dict, max_turns: int,
                   max_tokens: int, verbose=print, binding: bool = False,
                   tool_profile: str = "extended", bash_timeout: float = 20.0,
                   python_timeout: float = 5.0) -> dict:
    qid = claim_row["id"]
    domain = claim_row.get("domain", "")
    sys_prompt = SYSTEM_PROMPT.replace("{max_turns}", str(max_turns))
    if tool_profile in ("extended", "calc"):
        sys_prompt = sys_prompt + "\n" + CALC_TOOLS_PROMPT
    if tool_profile == "extended":
        sys_prompt = sys_prompt + "\n" + BASH_TOOL_PROMPT
    if binding:
        sys_prompt = sys_prompt + "\n" + BINDING_PROMPT
    user_prompt = TASK_TEMPLATE.format(domain=domain, claim=claim_row["claim"])
    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_prompt},
    ]
    trace = []
    answer = None
    error = None
    t0 = time.time()
    turns = 0
    for turn in range(1, max_turns + 1):
        t1 = time.time()
        try:
            resp = llm.chat(messages, max_completion_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            error = f"llm_error: {type(e).__name__}: {str(e)[:200]}"
            verbose(f"  [{qid}] turn {turn}: LLM ERROR {error}")
            break
        dt = time.time() - t1
        turns = turn
        action = parse_action(resp)
        act = str(action.get("action", "")).strip().lower()
        arg_preview = ""
        if act == "search":
            arg_preview = f"q={action.get('q','')!r} page={action.get('page',1)}" + (" compact" if action.get("compact") else "")
            obs = archive.search(action.get("q", ""), page=action.get("page", 1),
                                 per_page=action.get("per_page", 12), compact=bool(action.get("compact", False)))
        elif act == "find":
            arg_preview = f"doc={action.get('doc_id','')} q={action.get('q','')!r}"
            obs = archive.find(str(action.get("doc_id", "")), str(action.get("q", "")), limit=action.get("limit", 8))
        elif act == "read":
            arg_preview = f"doc={action.get('doc_id','')} offset={action.get('offset',0)} limit={action.get('limit',5000)}"
            obs = archive.read(str(action.get("doc_id", "")), offset=action.get("offset", 0), limit=action.get("limit", 5000))
        elif act == "calc" and tool_profile in ("extended", "calc"):
            arg_preview = f"expr={str(action.get('expr', ''))[:200]!r}"
            obs = run_calc(str(action.get("expr", "")))
        elif act == "python" and tool_profile in ("extended", "calc"):
            arg_preview = f"code={str(action.get('code', ''))[:200]!r}"
            obs = run_python(str(action.get("code", "")), timeout=python_timeout)
        elif act == "bash" and tool_profile == "extended":
            arg_preview = f"cmd={str(action.get('command', ''))[:200]!r}"
            obs = run_bash(str(action.get("command", "")), DOCS_DIR, timeout=bash_timeout)
        elif act == "answer":
            arg_preview = "answer"
            ans = norm_answer(action.get("answer", action))
            trace.append({"turn": turn, "action": act, "args": arg_preview, "obs_len": 0,
                          "elapsed": round(dt, 1), "resp_preview": resp[:400]})
            if ans is None:
                obs = ('ERROR: invalid answer format. It must be JSON with keys "verdict" '
                       '("SUPPORTED"|"REFUTED"|"INSUFFICIENT"), "corrected_value", "corrected_unit", '
                       '"evidence":[{"doc_id","quote"}]. Output the answer action again.')
                messages.append({"role": "assistant", "content": resp})
                messages.append({"role": "user", "content": "OBSERVATION:\n" + obs + "\n\nNext JSON action:"})
                verbose(f"  [{qid}] turn {turn}: invalid answer -> asking again ({dt:.1f}s)")
                continue
            answer = ans
            verbose(f"  [{qid}] turn {turn}: ANSWER {ans['verdict']} corrected={ans['corrected_value']} "
                    f"{ans['corrected_unit']} evidence={len(ans['evidence'])} ({dt:.1f}s)")
            break
        else:
            allowed = ['{"action":"search","q":"kw1 kw2","page":1}',
                       '{"action":"find","doc_id":"doc_Rxxxxx","q":"kw"}',
                       '{"action":"read","doc_id":"doc_Rxxxxx","offset":0,"limit":5000}']
            if tool_profile in ("extended", "calc"):
                allowed += ['{"action":"calc","expr":"..."}',
                            '{"action":"python","code":"..."}']
            if tool_profile == "extended":
                allowed += ['{"action":"bash","command":"..."}']
            allowed += ['{"action":"answer","answer":{...}}']
            obs = 'INVALID ACTION. Output exactly one JSON object with "action": ' + " | ".join(allowed)
        obs = _clip(obs or "", 6500)
        trace.append({"turn": turn, "action": act, "args": arg_preview[:300], "obs_len": len(obs),
                      "elapsed": round(dt, 1), "obs_preview": obs[:240], "resp_preview": resp[:300]})
        extra = f" RAW={resp[:160]!r}" if act == "invalid" else ""
        verbose(f"  [{qid}] turn {turn}: {act} {arg_preview[:110]} -> {len(obs)} chars ({dt:.1f}s){extra}")
        messages.append({"role": "assistant", "content": resp})
        messages.append({"role": "user", "content": "OBSERVATION:\n" + obs + "\n\nNext JSON action:"})
    if answer is None and error is None:
        error = "max_turns_exhausted"
    return {"qid": qid, "template": (claim_row.get("template_meta") or {}).get("template"),
            "claim": claim_row["claim"], "turns": turns, "seconds": round(time.time() - t0, 1),
            "answer": answer, "error": error, "trace": trace}


def score_answer(ans: dict, gold: dict, docs_meta: dict, text_cache: dict,
                 binding_required: bool = False) -> dict:
    gold_evs = _ev_list(gold)

    def _text(did: str) -> str:
        if did not in text_cache:
            row = docs_meta.get(did)
            p = DOCS_DIR / row["source_file"] if row else None
            text_cache[did] = p.read_text(encoding="utf-8", errors="replace") if p and p.exists() else ""
        return text_cache[did]

    evs = []
    repaired = 0
    for e in ans.get("evidence") or []:
        did, q = e["doc_id"], e["quote"]
        tx = _text(did) if did in docs_meta else ""
        rq = repair_quote(tx, q) if tx else q
        if rq != q:
            repaired += 1
        evs.append({"doc_id": did, "quote": rq})
    pred = {"id": gold["id"], "verdict": ans["verdict"], "corrected_value": ans["corrected_value"],
            "corrected_unit": ans["corrected_unit"], "evidence": evs}
    doc_texts = {g["doc_id"]: _text(g["doc_id"]) for g in gold_evs}
    row = score_one(pred, gold, doc_texts)
    covered = sum(1 for g in gold_evs if _covers(evs, _text(g["doc_id"]), g))
    row.update({
        "evidence_covered": covered,
        "evidence_total": len(gold_evs),
        "evidence_quote_repaired": repaired,
        "pred_evidence_size": len(evs),
    })
    if binding_required and gold.get("bindings"):
        from .v3 import binding_score
        b = binding_score(evs, gold["bindings"], _text)
        row.update(b)
        row["strict"] = bool(row["strict"] and b["binding_ok"])
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", default="Q293,Q236,Q161,Q221,Q320")
    ap.add_argument("--llm", default="modelscope", choices=["custom", "intern", "sensenova", "modelscope"])
    ap.add_argument("--model", default="")
    ap.add_argument("--base-url", default="")
    ap.add_argument("--api-key", default="")
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA))
    ap.add_argument("--max-turns", type=int, default=14)
    ap.add_argument("--max-tokens", type=int, default=3072)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--no-think", action="store_true", help="disable Qwen thinking mode (enable_thinking=false)")
    ap.add_argument("--chat-template-kwargs", default="", help="JSON object passed as vLLM chat_template_kwargs in request body")
    ap.add_argument("--binding-evidence", action="store_true", help="V3: require row-label + period + unit binding quotes")
    ap.add_argument("--tool-profile", default="extended", choices=["extended", "calc", "legacy"],
                    help="extended: search/find/read + calc/python/bash; calc: +calc/python; legacy: original 4 actions")
    ap.add_argument("--bash-timeout", type=float, default=20.0, help="per-command timeout for bash action")
    ap.add_argument("--python-timeout", type=float, default=5.0, help="per-script timeout for python action")
    ap.add_argument("--tag", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    docs_list = read_jsonl(data_dir / "docs.jsonl")
    docs_meta = {d["doc_id"]: d for d in docs_list}
    claims = {c["id"]: c for c in read_jsonl(data_dir / "claims.jsonl")}
    golds = {g["id"]: g for g in read_jsonl(data_dir / "gold.jsonl")}
    ids = [x.strip() for x in args.ids.split(",") if x.strip()]

    archive = Archive(docs_list, workers=args.workers)
    llm = make_llm(args.llm, args.model, base_url=args.base_url, api_key=args.api_key)
    if args.no_think or args.chat_template_kwargs:
        llm.cfg.extra_body = {}
        if args.no_think:
            llm.cfg.extra_body["enable_thinking"] = False
        if args.chat_template_kwargs:
            llm.cfg.extra_body["chat_template_kwargs"] = json.loads(args.chat_template_kwargs)
    run_tag = args.tag or f"{llm.cfg.model.replace('/', '_')}_aca"
    out_dir = data_dir / "model_runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out) if args.out else out_dir / f"{run_tag}_{datetime.now():%Y%m%d_%H%M%S}.json"

    print(f"=== ACA agentic run: llm={args.llm} model={llm.cfg.model} n={len(ids)} "
          f"max_turns={args.max_turns} max_tokens={args.max_tokens} no_think={args.no_think} "
          f"binding_evidence={args.binding_evidence} tool_profile={args.tool_profile} "
          f"archive={len(docs_list)} docs ===")
    print(f"questions: {ids}")
    results = []
    text_cache: dict = {}
    for idx, qid in enumerate(ids, 1):
        c, g = claims[qid], golds[qid]
        ndocs = len({e["doc_id"] for e in g.get("evidence") or []})
        print(f"\n[{idx}/{len(ids)}] {qid} template={c['template_meta']['template']} "
              f"gold={g['verdict']} corr={g.get('corrected_value')} {g.get('corrected_unit')} "
              f"evidence={len(g.get('evidence') or [])} facts across {ndocs} docs")
        print(f"  claim: {c['claim']}")
        res = solve_question(llm, archive, c, args.max_turns, args.max_tokens,
                             binding=args.binding_evidence, tool_profile=args.tool_profile,
                             bash_timeout=args.bash_timeout, python_timeout=args.python_timeout)
        if res.get("answer"):
            res["score"] = score_answer(res["answer"], g, docs_meta, text_cache,
                                        binding_required=args.binding_evidence)
            s = res["score"]
            btxt = ""
            if "binding_ok" in s:
                btxt = (f" binding={s['binding_facts_ok']}/{s['binding_total']}"
                        f"(row {s['binding_row_ok']},period {s['binding_period_ok']},unit {s['binding_unit_ok']})")
            print(f"  => pred={s['pred']} verdict_ok={s['verdict_ok']} value_ok={s['value_ok']} "
                  f"unit_ok={s['unit_ok']} evidence_covered={s['evidence_covered']}/{s['evidence_total']} "
                  f"evidence_ok={s['evidence_ok']} STRICT={s['strict']}{btxt}")
        else:
            print(f"  => NO ANSWER: {res.get('error')}")
        results.append(res)
        payload = {
            "model": llm.cfg.model, "llm": args.llm, "base_url": llm.cfg.base_url,
            "data_dir": str(data_dir), "max_turns": args.max_turns, "max_tokens": args.max_tokens,
            "binding_evidence": args.binding_evidence, "no_think": args.no_think,
            "tool_profile": args.tool_profile, "bash_timeout": args.bash_timeout,
            "python_timeout": args.python_timeout,
            "timestamp": datetime.now().isoformat(timespec="seconds"), "ids": ids, "results": results,
        }
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n================ SUMMARY ================")
    for res in results:
        s = res.get("score")
        if s:
            btxt = (f" binding={s['binding_facts_ok']}/{s['binding_total']}"
                    if "binding_ok" in s else "")
            print(f"{res['qid']} {res['template']:<3} turns={res['turns']:<2} {res['seconds']:>6.1f}s "
                  f"verdict_ok={s['verdict_ok']} value_ok={s['value_ok']} unit_ok={s['unit_ok']} "
                  f"ev={s['evidence_covered']}/{s['evidence_total']}{btxt} strict={s['strict']}")
        else:
            print(f"{res['qid']} {res['template']:<3} turns={res['turns']:<2} {res['seconds']:>6.1f}s "
                  f"NO ANSWER ({res.get('error')})")
    n = len(results)
    strict = sum(1 for r in results if (r.get("score") or {}).get("strict"))
    print(f"strict pass: {strict}/{n}")
    print(f"saved -> {out_path}")
    archive.close()


if __name__ == "__main__":
    main()
