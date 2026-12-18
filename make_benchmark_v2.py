#!/usr/bin/env python
"""Benchmark v2 generator: 6 domains, natural conflicts, varied natural questions.

Differences from v1 (hard_demo50):
  - 6 domains: finance / retail / manufacturing + healthcare / education / logistics
  - natural conflicts instead of the "v1/v2 stale archive + 最新核验版 label" recipe:
      audited detail ledger (authoritative), correction notice, draft ledger (未审定),
      budget-vs-actual ledger, cumulative ledger (retail), tax table (finance/healthcare),
      quick-view with "—" cells, summary report with other units
  - 12 task types, natural user-style phrasings, no explicit "don't use v1/v2" hints
  - deterministic; gold derived from the same FactStore; stdlib only

Outputs:
  data/documents_v2/*.md + _facts_v2.json
  data/benchmark_v2_50.jsonl
  data/benchmark_v2_report.json
"""
from __future__ import annotations

import json
import os
import random
import re
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
DOCS_DIR = os.path.join(DATA, "documents_v2")
SEED = 20261218
CODE_CHARS = list("甲乙丙丁戊己庚辛")

DOMAINS = {
    "finance": {
        "zh": "财务",
        "code_term": "业务单元",
        "group_term": "主体",
        "entities": ["华星科技", "远航制造", "蓝海商贸", "中岳能源", "启明服务"],
        "metrics": {
            "revenue": {"zh": "营业收入", "unit": "万元", "lo": 8000, "hi": 52000},
            "operating_cost": {"zh": "营业成本", "unit": "万元", "lo": 3000, "hi": 30000},
            "rd_spend": {"zh": "研发费用", "unit": "万元", "lo": 500, "hi": 9000},
            "headcount": {"zh": "员工人数", "unit": "人", "lo": 200, "hi": 6000},
        },
        "periods": ["FY2022", "FY2023", "FY2024"],
        "table_labels": {"FY2022": "2022财年", "FY2023": "2023财年", "FY2024": "2024财年"},
        "unit_convert": ("revenue", "元", 10000.0, 2),
    },
    "retail": {
        "zh": "零售",
        "code_term": "大区",
        "group_term": "大区",
        "entities": ["华东大区", "华南大区", "西北大区", "西南大区"],
        "metrics": {
            "gmv": {"zh": "成交额", "unit": "万元", "lo": 12000, "hi": 90000},
            "orders": {"zh": "订单量", "unit": "单", "lo": 5000, "hi": 80000},
            "refund": {"zh": "退款额", "unit": "万元", "lo": 200, "hi": 5000},
        },
        "periods": ["2023Q1", "2023Q2", "2023Q3", "2023Q4", "2024Q1"],
        "table_labels": {
            "2023Q1": "2023年一季度", "2023Q2": "2023年二季度", "2023Q3": "2023年三季度",
            "2023Q4": "2023年四季度", "2024Q1": "2024年一季度",
        },
        "unit_convert": ("gmv", "元", 10000.0, 2),
    },
    "manufacturing": {
        "zh": "制造",
        "code_term": "产线",
        "group_term": "产线",
        "entities": ["一号产线", "二号产线", "三号产线"],
        "metrics": {
            "output": {"zh": "产量", "unit": "件", "lo": 10000, "hi": 250000},
            "defects": {"zh": "次品数", "unit": "件", "lo": 50, "hi": 3000},
            "downtime": {"zh": "停机时长", "unit": "小时", "lo": 100, "hi": 600},
        },
        "periods": ["2023H1", "2023H2", "2024H1"],
        "table_labels": {"2023H1": "2023上半年", "2023H2": "2023下半年", "2024H1": "2024上半年"},
        "unit_convert": ("downtime", "分钟", 60.0, 2),
    },
    "healthcare": {
        "zh": "医疗",
        "code_term": "院区",
        "group_term": "院区",
        "entities": ["总院", "东院区", "西院区", "南院区", "滨江分院"],
        "metrics": {
            "visits": {"zh": "门诊量", "unit": "人次", "lo": 300000, "hi": 1500000},
            "inpatient_revenue": {"zh": "住院收入", "unit": "万元", "lo": 3000, "hi": 20000},
            "inpatient_count": {"zh": "住院人数", "unit": "人", "lo": 5000, "hi": 30000},
            "surgeries": {"zh": "手术量", "unit": "台", "lo": 1000, "hi": 12000},
        },
        "periods": ["2022年", "2023年", "2024年"],
        "table_labels": {"2022年": "2022年", "2023年": "2023年", "2024年": "2024年"},
        "unit_convert": ("inpatient_revenue", "元", 10000.0, 2),
    },
    "education": {
        "zh": "教育",
        "code_term": "学院",
        "group_term": "学院",
        "entities": ["计算机学院", "商学院", "法学院", "外国语学院", "数学学院"],
        "metrics": {
            "enrollment": {"zh": "本科招生数", "unit": "人", "lo": 800, "hi": 4000},
            "research_funding": {"zh": "科研经费", "unit": "万元", "lo": 300, "hi": 3000},
            "faculty": {"zh": "专任教师数", "unit": "人", "lo": 150, "hi": 900},
        },
        "periods": ["2022学年", "2023学年", "2024学年"],
        "table_labels": {"2022学年": "2022学年", "2023学年": "2023学年", "2024学年": "2024学年"},
        "unit_convert": ("research_funding", "元", 10000.0, 2),
    },
    "logistics": {
        "zh": "物流",
        "code_term": "仓库",
        "group_term": "仓库",
        "entities": ["华东仓", "华北仓", "华南仓", "华中仓", "西南仓"],
        "metrics": {
            "shipments": {"zh": "发货量", "unit": "件", "lo": 100000, "hi": 1500000},
            "transport_cost": {"zh": "运输成本", "unit": "万元", "lo": 2000, "hi": 16000},
            "complaints": {"zh": "投诉单量", "unit": "单", "lo": 500, "hi": 9000},
            "avg_time": {"zh": "平均时效", "unit": "小时", "lo": 100, "hi": 600},
        },
        "periods": ["2023H1", "2023H2", "2024H1"],
        "table_labels": {"2023H1": "2023上半年", "2023H2": "2023下半年", "2024H1": "2024上半年"},
        "unit_convert": ("transport_cost", "元", 10000.0, 2),
    },
}

PLAN = {
    "finance": ["direct_lookup", "alias_lookup", "unit_convert", "growth_rate",
                "share_pct", "superlative", "correction", "budget_vs_actual", "tax_exclusive"],
    "retail": ["direct_lookup", "alias_lookup", "unit_convert", "growth_rate",
               "cross_doc_sum", "superlative", "correction", "single_quarter", "budget_vs_actual"],
    "manufacturing": ["direct_lookup", "alias_lookup", "unit_convert", "growth_rate",
                      "share_pct", "superlative", "correction", "missing_fallback"],
    "healthcare": ["direct_lookup", "alias_lookup", "unit_convert", "growth_rate",
                   "cross_doc_sum", "superlative", "correction", "tax_exclusive"],
    "education": ["direct_lookup", "alias_lookup", "unit_convert", "growth_rate",
                  "share_pct", "superlative", "correction", "budget_vs_actual"],
    "logistics": ["direct_lookup", "alias_lookup", "unit_convert", "growth_rate",
                  "cross_doc_sum", "superlative", "correction", "missing_fallback"],
}

PHRASINGS = {
    "direct_lookup": [
        "帮我查一下：{entity} {period} 的{metric}是多少{unit}？",
        "{entity} {period} 的{metric}是多少（单位：{unit}）？",
        "档案里 {entity} 在 {period} 的{metric}具体是多少{unit}？给我个准数。",
    ],
    "alias_lookup": [
        "代号「{code}」在 {period} 的{metric}是多少{unit}？",
        "帮我查一下「{code}」{period} 的{metric}是多少{unit}。",
        "「{code}」对应的那个单位，{period} 的{metric}是多少{unit}？",
    ],
    "unit_convert": [
        "{entity} {period} 的{metric}如果换算成{target_unit}是多少？",
        "把 {entity} {period} 的{metric}改用{target_unit}表示是多少？",
        "{entity} {period} 的{metric}折合{target_unit}是多少？",
    ],
    "growth_rate": [
        "{entity} 的{metric}从 {p_prev} 到 {p_cur} 同比增长百分之多少（%）？",
        "{entity} {p_cur} 的{metric}相比 {p_prev} 的增长率是多少（%）？",
        "算一下 {entity} 在 {p_cur} 相对 {p_prev} 的{metric}同比增速（%）。",
    ],
    "cross_doc_sum": [
        "{period} 所有{group_term}的{metric}合计是多少{unit}？",
        "把 {period} 全部{group_term}的{metric}加起来，总数是多少（{unit}）？",
    ],
    "share_pct": [
        "{entity} {period} 的{metric}占全部{group_term}的百分之几（%）？",
        "{entity} {period} 的{metric}在同期总量中占比是多少（%）。",
    ],
    "superlative": [
        "{period} 哪个{group_term}的{metric}最高？最高和最低相差多少{unit}？",
        "{period} 的{metric}最高值与最低值之差是多少（{unit}）？",
    ],
    "correction": [
        "{entity} {period} 的{metric}我印象里原来写的是 {wrong}，后来发过更正公告——现在正确的数值是多少（{unit}）？",
        "按最近发布的更正公告，{entity} {period} 的{metric}应该是多少{unit}？",
        "{metric}明细表里 {entity} {period} 那一行被更正过，更正后的数值是多少{unit}？",
    ],
    "budget_vs_actual": [
        "{entity} {period} 的{metric}，实际数比预算数相差多少（{unit}，按实际−预算）？",
        "对照预算执行台账，{entity} {period} 的{metric}实际与预算的差额是多少{unit}（实际−预算）？",
    ],
    "tax_exclusive": [
        "{entity} {period} 的{metric}含税金额是多少万元？",
        "按财税明细表，{entity} {period} 的{metric}含税口径金额（万元）是多少？",
    ],
    "single_quarter": [
        "{entity} {p_cur} 的单季成交额是多少万元？",
        "看累计表帮我算一下：{entity} {p_cur} 这一季单季的成交额是多少万元？",
    ],
    "missing_fallback": [
        "速览表里 {entity} {period} 的{metric}是「—」，实际数值是多少{unit}？",
        "{entity} {period} 的{metric}在速览表里没填（—），实际数值是多少{unit}？",
    ],
}


def _loads(s: str):
    return json.loads(s)


def build_world(seed: int):
    rng = random.Random(seed)
    facts = []
    for dom, spec in DOMAINS.items():
        for ent in spec["entities"]:
            for i, per in enumerate(spec["periods"]):
                for mk, ms in spec["metrics"].items():
                    base = rng.randint(ms["lo"], ms["hi"]) / 10.0
                    val = round(base * (1 + 0.08 * i), 2)
                    facts.append({
                        "key": f"{dom}|{ent}|{per}|{mk}", "domain": dom, "entity": ent,
                        "period": per, "metric": mk, "metric_zh": ms["zh"],
                        "unit": ms["unit"], "value": val,
                    })
    return facts


def build_docs(facts, seed):
    docs = []
    meta = {}

    def add_doc(doc_id, domain, title, lines, tags):
        docs.append({"doc_id": doc_id, "domain": domain, "title": title,
                     "content": "\n".join(lines), "tags": tags})

    for di, (dom, spec) in enumerate(DOMAINS.items()):
        drng = random.Random(seed * 17 + di)
        dfacts = [f for f in facts if f["domain"] == dom]
        bym = defaultdict(list)
        for f in dfacts:
            bym[f["metric"]].append(f)
        ents, pers = spec["entities"], spec["periods"]
        codes = {e: f"{CODE_CHARS[i]}{spec['code_term']}" for i, e in enumerate(ents)}
        code2ent = {v: k for k, v in codes.items()}
        primary = list(spec["metrics"].keys())[0]
        pms = spec["metrics"][primary]
        pzh, punit = pms["zh"], pms["unit"]
        fact_key = {(f["entity"], f["period"]): f for f in bym[primary]}

        # corrections (2 primary-metric cells)
        cands = bym[primary][:]
        drng.shuffle(cands)
        corr = {}
        for f in cands[:2]:
            wrong = round(f["value"] * 0.92, 2)
            if abs(wrong - f["value"]) < 0.01:
                wrong = round(f["value"] + 1.23, 2)
            corr[(f["entity"], f["period"])] = (wrong, f["value"])

        # budget (primary metric, all cells)
        budget = {}
        for f in bym[primary]:
            factor = drng.uniform(0.88, 1.16)
            b = round(f["value"] * factor, 2)
            if abs(b - f["value"]) < 0.02:
                b = round(f["value"] + 5.0, 2)
            budget[(f["entity"], f["period"])] = b

        # cumulative (retail only)
        cum = {}
        if dom == "retail":
            for e in ents:
                s = 0.0
                for p in pers:
                    s = round(s + fact_key[(e, p)]["value"], 2)
                    cum[(e, p)] = s

        # tax table (finance / healthcare): first 万元-unit metric
        tax, tax_rate, tax_metric = {}, {"finance": 0.13, "healthcare": 0.06}.get(dom), None
        if tax_rate is not None:
            tax_metric = next(k for k, v in spec["metrics"].items() if v["unit"] == "万元")
            for f in bym[tax_metric]:
                tax[(f["entity"], f["period"])] = (
                    round(f["value"] * (1 + tax_rate), 2), f["value"])

        # quick-view "—" cells (primary metric)
        miss_cands = [(f["entity"], f["period"]) for f in bym[primary]
                      if (f["entity"], f["period"]) not in corr]
        drng.shuffle(miss_cands)
        missing = set(miss_cands[:2])

        meta[dom] = {"codes": codes, "code2ent": code2ent, "corrections": corr,
                     "budget": budget, "cum": cum, "tax": tax, "missing": missing,
                     "primary": primary, "tax_metric": tax_metric}

        # --- alias map -----------------------------------------------------
        lines = [f"# {dom} 主体代号对照表", "",
                 "> 部分内部材料以代号指代主体，本表给出代号与名称的对应关系。", "",
                 "| 代号 | 名称 |", "|---|---|"]
        for e in ents:
            lines.append(f"| {codes[e]} | {e} |")
        add_doc(f"{dom}_alias_map", dom, f"{dom}主体代号对照表", lines, [dom, "alias"])

        # --- audited detail tables (one per metric) ------------------------
        for mk, ms in spec["metrics"].items():
            lines = [f"# {ms['zh']}明细表（{dom}）", "",
                     f"| 主体 | 期间 | {ms['zh']}（{ms['unit']}） |", "|---|---|---|"]
            for f in bym[mk]:
                if mk == primary and (f["entity"], f["period"]) in corr:
                    v = corr[(f["entity"], f["period"])][0]  # original (wrong) value
                else:
                    v = f["value"]
                per_s = spec["table_labels"].get(f["period"], f["period"])
                lines.append(f"| {f['entity']} | {per_s} | {v} |")
            lines += ["", f"> 数据来源：{dom}业务台账（审定版），单位：{ms['unit']}。"]
            add_doc(f"{dom}_table_{mk}", dom, f"{ms['zh']}明细表", lines,
                    [dom, "table", mk])

        # --- correction notice ---------------------------------------------
        lines = [f"# {dom} 数据更正公告", "",
                 f"> 经复核，对《{pzh}明细表》中下列数据予以更正，其余数据不变；"
                 "如与原表不一致，以本公告为准。", "",
                 "| 主体 | 期间 | 指标 | 原列示 | 更正后 |", "|---|---|---|---|---|"]
        for (e, p), (wrong, truth) in corr.items():
            lines.append(f"| {e} | {p} | {pzh} | {wrong} | {truth} |")
        add_doc(f"{dom}_correction_notice", dom, "数据更正公告", lines,
                [dom, "correction"])

        # --- budget ledger (actual uses code, budget uses full name) -------
        lines = [f"# {dom} {pzh}预算执行台账", "",
                 f"> 「实际」为实际数（以代号列示），「预算」为年初预算数，仅供对照。", "",
                 f"| 主体 | 期间 | {pzh}（{punit}） | 口径 |", "|---|---|---|---|"]
        for f in bym[primary]:
            e, p = f["entity"], f["period"]
            lines.append(f"| {codes[e]} | {p} | {f['value']} | 实际 |")
            lines.append(f"| {e} | {p} | {budget[(e, p)]} | 预算 |")
        add_doc(f"{dom}_budget_ledger", dom, "预算执行台账", lines,
                [dom, "budget"])

        # --- cumulative ledger (retail only) -------------------------------
        if dom == "retail":
            lines = [f"# {dom} {pzh}累计表", "",
                     "> 本表为年初至本期末的累计数；单季数 = 本期累计 − 上期累计。", "",
                     f"| 主体 | 期间 | 累计{pzh}（{punit}） |", "|---|---|---|"]
            for e in ents:
                for p in pers:
                    lines.append(f"| {e} | {p} | {cum[(e, p)]} |")
            add_doc(f"{dom}_cumulative_ledger", dom, f"{pzh}累计表", lines,
                    [dom, "cumulative"])

        # --- tax table (finance / healthcare) ------------------------------
        if tax_rate is not None:
            tmzh = spec["metrics"][tax_metric]["zh"]
            lines = [f"# {dom} {tmzh}财税明细表", "",
                     f"> 适用增值税税率 {int(round(tax_rate * 100))}%；未特指时以不含税口径为准。", "",
                     f"| 主体 | 期间 | 含税金额（万元） | 不含税金额（万元） |", "|---|---|---|---|"]
            for f in bym[tax_metric]:
                incl, excl = tax[(f["entity"], f["period"])]
                lines.append(f"| {f['entity']} | {f['period']} | {incl} | {excl} |")
            add_doc(f"{dom}_tax_table", dom, f"{tmzh}财税明细表", lines, [dom, "tax"])

        # --- quick view with "—" -------------------------------------------
        lines = [f"# {dom} {pzh}速览表", "",
                 "> 速览数据仅供快速浏览；标「—」表示本期未填报，以明细表为准。", "",
                 f"| 主体 | 期间 | {pzh}（{punit}） |", "|---|---|---|"]
        for f in bym[primary]:
            e, p = f["entity"], f["period"]
            v = "—" if (e, p) in missing else f["value"]
            lines.append(f"| {e} | {p} | {v} |")
        add_doc(f"{dom}_quick_view", dom, f"{pzh}速览表", lines, [dom, "quickview"])

        # --- summary report with other units -------------------------------
        lines = [f"# {dom} 经营情况概述（对外口径）", ""]
        sample = bym[primary][:3]
        for f in sample:
            if punit == "万元":
                alt_unit, factor = drng.choice([("千元", 10.0), ("元", 10000.0)])
                alt_val = round(f["value"] * factor, 1)
            elif punit in ("件", "人", "人次", "台", "单", "小时"):
                alt_unit, alt_val = "万" + punit, round(f["value"] / 10000.0, 2)
            else:
                alt_unit, alt_val = punit, f["value"]
            lines.append(f"- {f['entity']}在{f['period']}的{pzh}约为 {alt_val} {alt_unit}。")
        lines += ["", "> 本摘要为对外口径，单位与取整可能与明细表不同；如不一致，以明细表为准。"]
        add_doc(f"{dom}_summary_report", dom, "经营情况概述", lines, [dom, "summary"])

        # --- draft ledger (未审定) -----------------------------------------
        lines = [f"# {dom} {pzh}台账（初稿·未审定）", "",
                 "> 本表为初稿数据，未经复核；与审定版明细表不一致时，以明细表为准。", "",
                 f"| 主体 | 期间 | {pzh}（{punit}） |", "|---|---|---|"]
        for f in bym[primary]:
            lines.append(f"| {f['entity']} | {f['period']} | {round(f['value'] * 0.89, 2)} |")
        add_doc(f"{dom}_draft_ledger", dom, f"{pzh}台账（初稿）", lines,
                [dom, "draft"])

        # --- policy note ----------------------------------------------------
        rules = [
            f"- 各指标《…明细表》为**审定后的最终数据**；草稿、摘要报告等不作为最终数值依据。",
            "- 《数据更正公告》与明细表不一致时，以更正公告为准。",
            "- 预算执行台账中「实际」口径为准；「预算」口径仅供对照。",
            "- 速览表中「—」表示本期未填报，请查阅明细表对应数值。",
            "- 同比 = (本期 − 上期) / 上期 × 100，用百分数表示。",
            "- 占比 = 个体数值 / 全部主体合计 × 100。",
            "- 预算差额 = 实际数 − 预算数。",
            "- 部分材料以代号指代主体，对照见《主体代号对照表》。",
        ]
        if dom == "retail":
            rules.append("- 累计表为年初至本期末累计；单季数 = 本期累计 − 上期累计（Q1 即 Q1 累计）。")
        if tax_rate is not None:
            rules.append("- 财税明细表同时列示含税与不含税金额；未特指时以不含税口径为准。")
        lines = [f"# {dom} 档案口径说明（内部）", ""] + rules
        add_doc(f"{dom}_policy_note", dom, "档案口径说明", lines, [dom, "policy"])

    return docs, meta


def _phr(ttype, rng, **kw):
    return rng.choice(PHRASINGS[ttype]).format(**kw)


def build_tasks(facts, docs, meta, seed):
    doc_ids = {d["doc_id"] for d in docs}
    trng = random.Random(seed + 999)
    tasks = []
    tid = 0

    def add(dom, ttype, q, gold, unit, reason, refs, hops, src, tier="standard"):
        nonlocal tid
        tid += 1
        for r in refs:
            assert r in doc_ids, (dom, ttype, r)
        tasks.append({
            "task_id": f"v2-{tid:03d}", "domain": dom, "task_type": ttype,
            "question": q, "gold_answer": round(float(gold), 4), "answer_unit": unit,
            "reasoning_path": reason, "reference_files": sorted(set(refs)),
            "hop_count": hops, "gold_source_facts": [src],
            "qc": {}, "metadata": {"tier": tier, "conflict": ttype},
        })

    for dom, plan in PLAN.items():
        spec = DOMAINS[dom]
        m = meta[dom]
        ents, pers = spec["entities"], spec["periods"]
        dfacts = [f for f in facts if f["domain"] == dom]
        bymet = defaultdict(list)
        for f in dfacts:
            bymet[f["metric"]].append(f)
        primary = m["primary"]
        pzh, punit = spec["metrics"][primary]["zh"], spec["metrics"][primary]["unit"]
        codes, corr = m["codes"], m["corrections"]

        def clean_facts(mk):
            return [f for f in bymet[mk]
                    if not (mk == primary and (f["entity"], f["period"]) in corr)]

        for ttype in plan:
            if ttype == "direct_lookup":
                mk = trng.choice(list(spec["metrics"]))
                f = trng.choice(clean_facts(mk))
                ms = spec["metrics"][mk]
                q = _phr(ttype, trng, entity=f["entity"], period=f["period"],
                         metric=ms["zh"], unit=ms["unit"])
                reason = [f"读《{ms['zh']}明细表》，取 {f['entity']} / {f['period']} 行",
                          f"按口径说明以审定明细为准，得 {f['value']} {ms['unit']}"]
                add(dom, ttype, q, f["value"], ms["unit"], reason,
                    [f"{dom}_table_{mk}", f"{dom}_policy_note"], 2, f["key"],
                    tier="standard")

            elif ttype == "alias_lookup":
                mk = trng.choice(list(spec["metrics"]))
                f = trng.choice(clean_facts(mk))
                ms = spec["metrics"][mk]
                code = codes[f["entity"]]
                q = _phr(ttype, trng, code=code, period=f["period"],
                         metric=ms["zh"], unit=ms["unit"])
                reason = [f"查《主体代号对照表》：{code} → {f['entity']}",
                          f"读《{ms['zh']}明细表》{f['entity']} / {f['period']} 行，得 {f['value']} {ms['unit']}"]
                add(dom, ttype, q, f["value"], ms["unit"], reason,
                    [f"{dom}_alias_map", f"{dom}_table_{mk}", f"{dom}_policy_note"], 3,
                    f["key"], tier="hard")

            elif ttype == "unit_convert":
                mk, target_unit, factor, dec = spec["unit_convert"]
                f = trng.choice(clean_facts(mk))
                ms = spec["metrics"][mk]
                gold = round(f["value"] * factor, dec)
                q = _phr(ttype, trng, entity=f["entity"], period=f["period"],
                         metric=ms["zh"], target_unit=target_unit)
                reason = [f"读《{ms['zh']}明细表》得 {f['value']} {ms['unit']}",
                          f"{f['value']} {ms['unit']} × {factor:g} = {gold} {target_unit}"]
                add(dom, ttype, q, gold, target_unit, reason,
                    [f"{dom}_table_{mk}", f"{dom}_policy_note"], 2, f["key"])

            elif ttype == "growth_rate":
                mk = trng.choice([k for k in spec["metrics"] if k != "headcount"])
                ms = spec["metrics"][mk]
                e = trng.choice(ents)
                i = trng.randint(1, len(pers) - 1)
                p_prev, p_cur = pers[i - 1], pers[i]
                f0 = next(f for f in bymet[mk] if f["entity"] == e and f["period"] == p_prev)
                f1 = next(f for f in bymet[mk] if f["entity"] == e and f["period"] == p_cur)
                gold = round((f1["value"] - f0["value"]) / f0["value"] * 100, 2)
                q = _phr(ttype, trng, entity=e, metric=ms["zh"], p_prev=p_prev, p_cur=p_cur)
                reason = [f"读《{ms['zh']}明细表》：{e} {p_prev}={f0['value']}，{p_cur}={f1['value']}",
                          "同比 = (本期 − 上期) / 上期 × 100 = "
                          f"({f1['value']} − {f0['value']}) / {f0['value']} × 100 = {gold}%"]
                add(dom, ttype, q, gold, "%", reason,
                    [f"{dom}_table_{mk}", f"{dom}_policy_note"], 3,
                    f["key"] if False else f"{dom}|{e}|{p_cur}|{mk}")

            elif ttype == "cross_doc_sum":
                mk = trng.choice([k for k in spec["metrics"] if k not in ("headcount", "avg_time")])
                ms = spec["metrics"][mk]
                p = trng.choice(pers)
                vals = [f for f in bymet[mk] if f["period"] == p]
                gold = round(sum(f["value"] for f in vals), 2)
                q = _phr(ttype, trng, period=p, metric=ms["zh"], unit=ms["unit"],
                         group_term=spec["group_term"])
                reason = [f"读《{ms['zh']}明细表》{p} 各主体数值共 {len(vals)} 行，求和",
                          f"合计 = {gold} {ms['unit']}"]
                add(dom, ttype, q, gold, ms["unit"], reason,
                    [f"{dom}_table_{mk}", f"{dom}_policy_note"], 3,
                    f"{dom}|ALL|{p}|{mk}")

            elif ttype == "share_pct":
                mk = trng.choice([k for k in spec["metrics"] if k not in ("headcount", "avg_time")])
                ms = spec["metrics"][mk]
                e = trng.choice(ents)
                p = trng.choice(pers)
                vals = [f for f in bymet[mk] if f["period"] == p]
                total = sum(f["value"] for f in vals)
                v = next(f["value"] for f in vals if f["entity"] == e)
                gold = round(v / total * 100, 2)
                q = _phr(ttype, trng, entity=e, period=p, metric=ms["zh"],
                         group_term=spec["group_term"])
                reason = [f"读《{ms['zh']}明细表》{p} 行：{e}={v}，合计={round(total,2)}",
                          f"占比 = {v} / {round(total,2)} × 100 = {gold}%"]
                add(dom, ttype, q, gold, "%", reason,
                    [f"{dom}_table_{mk}", f"{dom}_policy_note"], 3,
                    f"{dom}|{e}|{p}|{mk}")

            elif ttype == "superlative":
                mk = trng.choice([k for k in spec["metrics"] if k != "headcount"])
                ms = spec["metrics"][mk]
                p = trng.choice(pers)
                vals = [(f["entity"], f["value"]) for f in bymet[mk] if f["period"] == p]
                vmax = max(vals, key=lambda x: x[1])
                vmin = min(vals, key=lambda x: x[1])
                gold = round(vmax[1] - vmin[1], 2)
                q = _phr(ttype, trng, period=p, metric=ms["zh"], unit=ms["unit"],
                         group_term=spec["group_term"])
                reason = [f"读《{ms['zh']}明细表》{p} 行：最高 {vmax[0]}={vmax[1]}，最低 {vmin[0]}={vmin[1]}",
                          f"差值 = {vmax[1]} − {vmin[1]} = {gold} {ms['unit']}"]
                add(dom, ttype, q, gold, ms["unit"], reason,
                    [f"{dom}_table_{mk}", f"{dom}_policy_note"], 3,
                    f"{dom}|MAX-MIN|{p}|{mk}")

            elif ttype == "correction":
                (e, p), (wrong, truth) = trng.choice(list(corr.items()))
                f = next(x for x in bymet[primary] if x["entity"] == e and x["period"] == p)
                q = _phr(ttype, trng, entity=e, period=p, metric=pzh, unit=punit,
                         wrong=wrong)
                reason = [f"《数据更正公告》：{e} {p} 的{pzh} 原列示 {wrong} → 更正为 {truth}",
                          f"按口径说明以更正公告为准，得 {truth} {punit}"]
                add(dom, ttype, q, truth, punit, reason,
                    [f"{dom}_correction_notice", f"{dom}_table_{primary}",
                     f"{dom}_policy_note"], 3, f["key"], tier="hard")

            elif ttype == "budget_vs_actual":
                bmap = m["budget"]
                e = trng.choice(ents)
                p = trng.choice(pers)
                f = next(x for x in bymet[primary] if x["entity"] == e and x["period"] == p)
                b = bmap[(e, p)]
                gold = round(f["value"] - b, 2)
                q = _phr(ttype, trng, entity=e, period=p, metric=pzh, unit=punit)
                reason = [f"读《预算执行台账》：{e} {p} 实际（{codes[e]}）={f['value']}，预算={b}",
                          f"差额 = 实际 − 预算 = {gold} {punit}"]
                add(dom, ttype, q, gold, punit, reason,
                    [f"{dom}_budget_ledger", f"{dom}_alias_map", f"{dom}_policy_note"], 4,
                    f["key"], tier="hard")

            elif ttype == "tax_exclusive":
                tmap = m["tax"]
                tmk = m["tax_metric"]
                tms = spec["metrics"][tmk]
                e = trng.choice(ents)
                p = trng.choice(pers)
                incl, excl = tmap[(e, p)]
                q = _phr(ttype, trng, entity=e, period=p, metric=tms["zh"])
                reason = [f"读《{tms['zh']}财税明细表》：{e} {p} 含税 {incl}、不含税 {excl}",
                          f"题目问含税口径，取 {incl} 万元"]
                add(dom, ttype, q, incl, "万元", reason,
                    [f"{dom}_tax_table", f"{dom}_policy_note"], 2,
                    f"{dom}|{e}|{p}|{tmk}", tier="hard")

            elif ttype == "single_quarter":
                e = trng.choice(ents)
                i = trng.randint(1, len(pers) - 1)
                p_cur = pers[i]
                f = next(x for x in bymet[primary] if x["entity"] == e and x["period"] == p_cur)
                gold = f["value"]
                cum = m["cum"]
                prev = pers[i - 1]
                q = _phr(ttype, trng, entity=e, p_cur=p_cur)
                reason = [f"读《{pzh}累计表》：{e} {prev} 累计={cum[(e,prev)]}，{p_cur} 累计={cum[(e,p_cur)]}",
                          f"单季 = {cum[(e,p_cur)]} − {cum[(e,prev)]} = {gold} 万元"]
                add(dom, ttype, q, gold, "万元", reason,
                    [f"{dom}_cumulative_ledger", f"{dom}_policy_note"], 3, f["key"],
                    tier="hard")

            elif ttype == "missing_fallback":
                e, p = trng.choice(sorted(m["missing"]))
                f = next(x for x in bymet[primary] if x["entity"] == e and x["period"] == p)
                q = _phr(ttype, trng, entity=e, period=p, metric=pzh, unit=punit)
                reason = [f"《{pzh}速览表》中 {e} {p} 为「—」",
                          f"按口径说明回查《{pzh}明细表》得 {f['value']} {punit}"]
                add(dom, ttype, q, f["value"], punit, reason,
                    [f"{dom}_quick_view", f"{dom}_table_{primary}", f"{dom}_policy_note"],
                    3, f["key"], tier="hard")

    assert len(tasks) == 50, len(tasks)
    return tasks


def run_qc(tasks, docs):
    doc_map = {d["doc_id"]: d for d in docs}
    ent_names = sorted({e for spec in DOMAINS.values() for e in spec["entities"]},
                       key=len, reverse=True)
    code_re = re.compile(r"[甲乙丙丁戊己庚辛](?:业务单元|大区|产线|院区|学院|仓库)")

    import sys
    sys.path.insert(0, HERE)
    from pipeline.verifier import verify_task

    for t in tasks:
        q = t["question"]
        gold_str = str(t["gold_answer"])
        gold_tokens = set(re.findall(r"\d[\d,]*(?:\.\d+)?", gold_str))
        q_tokens = set(re.findall(r"\d[\d,]*(?:\.\d+)?", q))
        refs_ok = all(r in doc_map for r in t["reference_files"])
        codes = set(code_re.findall(q))
        entity_leak = any(e in q for e in ent_names)
        checks = {
            "gold_finite": t["gold_answer"] == t["gold_answer"],
            "has_question": bool(q.strip()),
            "has_reasoning": len(t["reasoning_path"]) >= 2,
            "has_reference": len(t["reference_files"]) >= 1,
            "refs_exist": refs_ok,
            "no_answer_in_stem": not (gold_tokens & q_tokens),
            "no_entity_in_stem": (not entity_leak) if codes else True,
            "min_hop_2": t["hop_count"] >= 2,
        }
        t["qc"]["checks"] = checks
        t["qc"]["passed"] = all(checks.values())
        ok, detail = verify_task(f"<answer>{t['gold_answer']}</answer>", t)
        t["qc"]["oracle_self_verify"] = bool(ok)
        if not ok:
            t["qc"]["oracle_detail"] = {k: detail.get(k) for k in
                                        ("pred_number", "gold_number", "reason")}
    return tasks


def main():
    os.makedirs(DOCS_DIR, exist_ok=True)
    facts = build_world(SEED)
    docs, meta = build_docs(facts, SEED)
    tasks = build_tasks(facts, docs, meta, SEED)
    tasks = run_qc(tasks, docs)

    # write docs
    for d in docs:
        with open(os.path.join(DOCS_DIR, d["doc_id"] + ".md"), "w", encoding="utf-8") as fh:
            fh.write(d["content"])
    with open(os.path.join(DOCS_DIR, "_facts_v2.json"), "w", encoding="utf-8") as fh:
        json.dump(facts, fh, ensure_ascii=False, indent=1)

    with open(os.path.join(DATA, "benchmark_v2_50.jsonl"), "w", encoding="utf-8") as fh:
        for t in tasks:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")

    from collections import Counter
    report = {
        "n_tasks": len(tasks), "n_docs": len(docs), "n_facts": len(facts),
        "by_domain": dict(Counter(t["domain"] for t in tasks)),
        "by_type": dict(Counter(t["task_type"] for t in tasks)),
        "by_tier": dict(Counter(t["metadata"]["tier"] for t in tasks)),
        "qc_passed": sum(1 for t in tasks if t["qc"]["passed"]),
        "oracle_self_verify": sum(1 for t in tasks if t["qc"].get("oracle_self_verify")),
        "failures": [(t["task_id"], [k for k, v in t["qc"]["checks"].items() if not v])
                     for t in tasks if not t["qc"]["passed"] or not t["qc"].get("oracle_self_verify")],
    }
    with open(os.path.join(DATA, "benchmark_v2_report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in report.items() if k != "failures"}, ensure_ascii=False, indent=2))
    if report["failures"]:
        print("FAILURES:", report["failures"][:10])


if __name__ == "__main__":
    main()
