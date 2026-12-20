"""Build the full-archive working fact index for cross-document reasoning.

Reads the frozen 9,643-doc metadata (`data/aca_full/docs.jsonl`) and the full mined facts
(`data/aca_full/facts.jsonl`, 610k rows) and writes `data/aca_full_run/`:
  * docs.jsonl  - all 9,643 docs metadata, with a cleaned `entity` (company/short name when
                  recognisable, "" otherwise) and the original `title`;
  * facts.jsonl - every standard-period, standard-unit, well-labelled table fact across the
                  whole archive (full filtered index; cross-doc claims are exact over it);
  * manifest.json - snapshot id, hashes, counts.

Deterministic: pure function of the frozen inputs.  No model calls.
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from pathlib import Path

from .chain_utils import UNITS_OK, metric_ok_generic
from .common import ROOT, read_jsonl, sha256_file, write_jsonl
from .periods import canon_period

FULL = ROOT / "data" / "aca_full"
RUN = ROOT / "data" / "aca_full_run"
DOCS_DIR = ROOT / "data" / "real_agora" / "docs"

GENERIC_NAME = re.compile(
    r"^(?:证券研究报告|研究所|相关研究报告|相关研究|投资要点|目录|内容摘要|摘要|前言|引言|概述|"
    r"Table of Contents|Contents|Introduction|Foreword|Index|Disposal|Trademarks|"
    r".*证券研究报告.*|.*研究报告.*|.*行业研究$|.*周报.*|.*点评.*|.*深度报告.*|.*跟踪报告.*|"
    r".*月报.*|.*年报.*|.*半年报.*|.*季报.*|.*策略.*|.*专题.*|.*点评报告.*)$", re.I)
CODE_NAME = re.compile(r"(?<![\u4e00-\u9fffA-Za-z])"
                       r"([\u4e00-\u9fffA-Za-z]{2,12})\s*[（(]\s*(\d{6})(?:\.(?:SH|SZ|BJ|HK|CH))?\s*[)）]")
SUFFIX = ("股份|集团|科技|电子|药业|医药|银行|能源|新材|材料|智能|装备|电气|汽车|食品|化工|光电|通信|"
          "控股|工业|生物|医疗|环保|电力|航空|港口|铁路|农业|纺织|家居|商贸|实业|资本|保险|传媒|"
          "软件|网络|信息|技术|制造|机械|重工|建设|地产|精密|照明|电器|服饰|酒业|乳业|宠物|半导体|"
          "微电|电池|新能源|国际|发展|投资")
SUFFIX_NAME = re.compile(r"^([\u4e00-\u9fffA-Za-z]{2,12}(?:" + SUFFIX + r"))$")
INDUSTRY = {
    "医药生物", "家用电器", "食品饮料", "电子", "计算机", "机械设备", "电力设备", "汽车", "银行",
    "非银金融", "房地产", "建筑装饰", "建筑材料", "基础化工", "钢铁", "有色金属", "煤炭", "石油石化",
    "环保", "公用事业", "交通运输", "农林牧渔", "商贸零售", "社会服务", "传媒", "通信", "国防军工",
    "纺织服饰", "轻工制造", "美容护理", "综合", "证券", "保险", "期货", "基金",
}


def _clean(s: str) -> str:
    s = re.sub(r"[*_`#《》]", "", s).strip()
    s = re.sub(r"\s+", "", s)
    return s[:24]


def pick_entity(text: str) -> str:
    head = text[:4000]
    m = re.search(r"(?:证券简称|股票简称|公司简称)\s*[：:]\s*([^\s，,。；;|（）()]{2,10})", head)
    if m:
        v = _clean(m.group(1))
        if 2 <= len(v) <= 10 and not GENERIC_NAME.match(v):
            return v
    lines = [ln.strip() for ln in head.splitlines() if ln.strip() and not ln.strip().startswith("<!--")][:12]
    for ln in lines:
        l2 = re.sub(r"^#{1,4}\s*", "", ln)
        for m in CODE_NAME.finditer(l2):
            v = _clean(m.group(1))
            if not (2 <= len(v) <= 10):
                continue
            if GENERIC_NAME.match(v) or v in INDUSTRY:
                continue
            if re.search(r"(?:行业|研究|报告|点评|策略|专题|周报|月报|证券|期货|基金|宏观|债券|指数|板块)", v):
                continue
            return v
    for ln in lines[:6]:
        h = _clean(re.sub(r"^#{1,4}\s*", "", ln))
        if SUFFIX_NAME.match(h) and h not in INDUSTRY:
            return h
    return ""


def _norm_metric(m: str) -> str:
    m = (m or "").strip()
    prev = None
    while prev != m:
        prev = m
        m = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", m)
    return m.strip()


def main() -> None:
    t0 = time.time()
    RUN.mkdir(parents=True, exist_ok=True)
    docs = read_jsonl(FULL / "docs.jsonl")
    out_docs = []
    src = Counter()
    for d in docs:
        text = (DOCS_DIR / d["source_file"]).read_text(encoding="utf-8", errors="replace")
        name = pick_entity(text)
        src["entity" if name else "none"] += 1
        out_docs.append({
            "doc_id": d["doc_id"], "source_file": d["source_file"], "domain": d["domain"],
            "language": d["language"], "entity": name, "title": d.get("entity", ""),
            "n_chars": d["n_chars"], "source_sha256": d["source_sha256"],
        })
    write_jsonl(RUN / "docs.jsonl", out_docs)
    print("docs", len(out_docs), "entity picked", src, f"{time.time()-t0:.1f}s", flush=True)

    # sanity: a level/money metric tagged as % is a mis-sectioned growth/margin row;
    # a ratio/rate metric tagged with a money unit is a mis-aligned row.
    money_level = re.compile(
        r"^(?:营业收入|营业总收入|营业总成本|营业成本|利润总额|净利润|归母净利润|归属于.*净利润|毛利润?|"
        r"总资产|资产总计|所有者权益.*|股东权益.*|经营.*现金流量净额|EBIT|EBITDA|Revenue|"
        r"Gross profit|Net profit|Operating profit|Total assets|Operating income)$", re.I)
    rate_like = re.compile(r"(?:率|占比|比例|比重|margin|ratio|growth|增速|增长率|增幅)$", re.I)
    money_units = {"百万元", "万元", "亿元", "元", "千元"}
    generic_names = {"储备", "收入", "成本", "利润", "资产", "负债", "现金", "费用", "市值", "价格",
                     "规模", "金额", "数值", "合计", "小计", "总计", "其他", "项目", "指标", "比例", "占比"}
    incomplete_label = re.compile(r"^(?:应付|应收)票据及(?:应付|应收)$")
    valuation = re.compile(r"(?:P/E|P/EV|P/B|P/S|EV/EBITDA|市盈率|市净率|市销率)", re.I)
    facts = []
    by_dom = Counter()
    by_unit = Counter()
    fact_docs = Counter()
    dropped_sanity = Counter()
    dom_of = {d["doc_id"]: d["domain"] for d in out_docs}
    for line in open(FULL / "facts.jsonl", encoding="utf-8"):
        f = json.loads(line)
        if f.get("source") != "table":
            continue
        if canon_period(f.get("period")) is None:
            continue
        if f.get("unit") not in UNITS_OK:
            continue
        m = _norm_metric(f.get("metric", ""))
        if not m or m[0] in "+-－＋" or re.search(r"[及和与的、]$", m):
            continue
        if not metric_ok_generic(m):
            continue
        if f["unit"] == "%" and money_level.match(m) and not re.search(r"率|占比|比例", m):
            dropped_sanity["money_metric_in_pct"] += 1
            continue
        if f["unit"] in money_units and rate_like.search(m):
            dropped_sanity["rate_metric_in_money"] += 1
            continue
        if m in generic_names or incomplete_label.match(m):
            dropped_sanity["generic_or_incomplete_label"] += 1
            continue
        if valuation.search(m) and f["unit"] not in ("倍", "%"):
            dropped_sanity["valuation_with_wrong_unit"] += 1
            continue
        f["metric"] = m
        facts.append(f)
        by_dom[dom_of.get(f["doc_id"], "?")] += 1
        by_unit[f["unit"]] += 1
        fact_docs[f["doc_id"]] += 1
    print("sanity-dropped facts:", dict(dropped_sanity))
    facts.sort(key=lambda f: (f["doc_id"], f["start"], f["fact_id"]))
    write_jsonl(RUN / "facts.jsonl", facts)
    print("facts", len(facts), "over", len(fact_docs), "docs;", f"{time.time()-t0:.1f}s", flush=True)
    print("  by domain:", by_dom.most_common())
    print("  by unit:", by_unit.most_common(12))
    manifest = {
        "snapshot_id": "aca-full-run-v2",
        "n_docs": len(out_docs),
        "n_fact_docs": len(fact_docs),
        "n_facts": len(facts),
        "docs_sha256": sha256_file(RUN / "docs.jsonl"),
        "facts_sha256": sha256_file(RUN / "facts.jsonl"),
        "selection": "all 9,643 docs; facts = table facts with canonical standard period, "
                     "standard unit, generic-ok metric label (full filtered index)",
    }
    (RUN / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("manifest written; total", round(time.time() - t0, 1), "s")


if __name__ == "__main__":
    main()
