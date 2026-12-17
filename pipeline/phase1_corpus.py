"""Phase 1: Programmatic archive-corpus construction.

Mirrors AGORA Phase 1 (Data Collection & Preprocessing) in a lightweight, fully
reproducible way. Instead of downloading 9,664 real documents, we synthesize a
small archive of realistic workplace documents from a seeded FactStore.

Key AGORA idea preserved:
  - documents span mixed formats (here: Markdown tables / reports / CSV-style)
  - the SAME fact is rendered with inconsistent terminology, units and time
    conventions across files -> the agent must reconcile, not just look up
  - every fact is machine-known -> gold answers stay verifiable by construction
"""

from __future__ import annotations

import random
from collections import defaultdict
from typing import Dict, List, Tuple

from .schemas import Document, Fact

# ---------------------------------------------------------------------------
# Domain seeds (AGORA uses 8 occupational domains; we use a compact subset)
# ---------------------------------------------------------------------------
DOMAINS = {
    "finance": {
        "entities": ["华星科技", "远航制造", "蓝海商贸", "中岳能源", "启明服务"],
        "metrics": {
            "revenue": ("营业收入", "万元", 8000, 52000),
            "operating_cost": ("营业成本", "万元", 3000, 30000),
            "rd_spend": ("研发费用", "万元", 500, 9000),
            "headcount": ("员工人数", "人", 200, 6000),
        },
        "periods": ["FY2022", "FY2023", "FY2024"],
    },
    "retail": {
        "entities": ["华东大区", "华南大区", "西北大区", "西南大区"],
        "metrics": {
            "gmv": ("成交额", "万元", 12000, 90000),
            "orders": ("订单量", "单", 5000, 80000),
            "refund": ("退款额", "万元", 200, 5000),
        },
        "periods": ["2023Q1", "2023Q2", "2023Q3", "2023Q4", "2024Q1"],
    },
    "manufacturing": {
        "entities": ["一号产线", "二号产线", "三号产线"],
        "metrics": {
            "output": ("产量", "件", 10000, 250000),
            "defects": ("次品数", "件", 50, 3000),
            "downtime": ("停机时长", "小时", 10, 800),
        },
        "periods": ["2023H1", "2023H2", "2024H1"],
    },
}

# How a canonical fact is deliberately MIS-rendered to create reconciliation load.
# (canonical unit -> displayed unit, divisor for value)
UNIT_RENDERINGS = {
    "万元": [("万元", 1), ("元", 1e4), ("千元", 10)],
    "人": [("人", 1), ("百人", 100)],
    "单": [("单", 1), ("千单", 1000)],
    "件": [("件", 1), ("千件", 1000)],
    "小时": [("小时", 1)],
}
# time conventions: same period can be labelled differently
PERIOD_LABELS = {
    "FY2022": ["2022财年", "FY2022", "2022年度"],
    "FY2023": ["2023财年", "FY2023", "2023年度"],
    "FY2024": ["2024财年", "FY2024", "2024年度"],
    "2023Q1": ["2023年一季度", "2023Q1"],
    "2023Q2": ["2023年二季度", "2023Q2"],
    "2023Q3": ["2023年三季度", "2023Q3"],
    "2023Q4": ["2023年四季度", "2023Q4"],
    "2024Q1": ["2024年一季度", "2024Q1"],
    "2023H1": ["2023上半年", "2023H1"],
    "2023H2": ["2023下半年", "2023H2"],
    "2024H1": ["2024上半年", "2024H1"],
}


def build_corpus(seed: int = 42, per_domain_entities: int = 5) -> Tuple[List[Fact], List[Document]]:
    """Build a seeded FactStore plus rendered documents."""
    rng = random.Random(seed)
    facts: List[Fact] = []
    docs: List[Document] = []

    for domain, spec in DOMAINS.items():
        entities = spec["entities"][:per_domain_entities]
        # ---- build ground-truth facts -------------------------------------
        domain_facts: List[Fact] = []
        for ent in entities:
            for period in spec["periods"]:
                for mkey, (mname, unit, lo, hi) in spec["metrics"].items():
                    base = rng.randint(lo, hi) / 10.0  # finer granularity
                    # gentle growth trend so growth-rate questions are meaningful
                    period_idx = spec["periods"].index(period)
                    value = round(base * (1 + 0.08 * period_idx), 2)
                    fid = f"{domain}|{ent}|{period}|{mkey}"
                    domain_facts.append(
                        Fact(
                            entity=ent,
                            metric=mkey,
                            period=period,
                            value=value,
                            unit=unit,
                            source_doc="",
                            aliases=[mname],
                        )
                    )

        # ---- render documents with inconsistent units / time labels -------
        by_metric: Dict[str, List[Fact]] = defaultdict(list)
        by_entity: Dict[str, List[Fact]] = defaultdict(list)
        for f in domain_facts:
            by_metric[f.metric].append(f)
            by_entity[f.entity].append(f)

        # Doc type A: one ledger table per metric. The ledger ALWAYS uses the
        # canonical unit so single-table questions are reliable; the difficulty
        # is sparse evidence + period-label aliases (FY2023 vs 2023财年).
        for mkey, (mname, unit, _, _) in spec["metrics"].items():
            doc_id = f"{domain}_table_{mkey}"
            rows = [f for f in domain_facts if f.metric == mkey]
            header = "| 主体 | 期间 | " + mname + f"（{unit}） |"
            sep = "|---|---|---|"
            # The authoritative ledger must self-identify as the latest verified
            # version. version_verdict tasks explicitly tell the agent to prefer
            # "最新核验版"; without this marker the only textual evidence is the
            # stale archives' disclaimer, so stem and materials do not align.
            lines = [f"# {mname}明细表（{domain}·最新核验版）", "", header, sep]
            label_cache: Dict[str, str] = {}
            for f in rows:
                if f.period not in label_cache:
                    label_cache[f.period] = rng.choice(PERIOD_LABELS.get(f.period, [f.period]))
                label = label_cache[f.period]
                lines.append(f"| {f.entity} | {label} | {f.value} |")
                f.source_doc = doc_id if not f.source_doc else f.source_doc
                f.rendered_unit = unit
                f.table_period_label = label
            lines += [
                "",
                "> 版本说明：本表为最新核验版，是本指标唯一的权威数据源；"
                "历史存档 v1/v2 已作废，冲突时以本表为准。",
                f"> 数据来源：{domain}运营台账，单位：{unit}。",
            ]
            docs.append(Document(
                doc_id=doc_id,
                domain=domain,
                title=f"{mname}明细表",
                content="\n".join(lines),
                tags=[domain, mname, "table"],
            ))

        # Doc type B: a narrative report restating a few facts with a DIFFERENT
        # unit convention (cross-document reconciliation trap). The displayed
        # value is written back onto the Fact so questions quote the document
        # faithfully: report_value = value * multiplier.
        doc_id = f"{domain}_report_summary"
        report_lines = [f"# {domain} 经营情况概述", ""]
        chosen = [f for f in domain_facts
                  if f.metric in ("revenue", "gmv", "output")
                  and f.period == spec["periods"][-1]]
        for f in chosen:
            unit = f.unit
            candidates = [(u, m) for (u, m) in UNIT_RENDERINGS[unit] if m != 1]
            display_unit, multiplier = rng.choice(candidates) if candidates else (unit, 1)
            disp_val = round(f.value * multiplier, 2)
            mname = spec["metrics"][f.metric][0]
            report_lines.append(
                f"- {f.entity}在{f.period}的{mname}约为 {disp_val} {display_unit}"
                f"（口径：{display_unit}）。"
            )
            f.report_doc = doc_id
            f.report_value = disp_val
            f.report_unit = display_unit
            f.note += f" also in {doc_id}"
        report_lines.append("\n> 说明：本报告口径可能与明细台账不一致，请以明细台账为准或自行换算。")
        docs.append(Document(
            doc_id=doc_id,
            domain=domain,
            title=f"{domain}经营情况概述",
            content="\n".join(report_lines),
            tags=[domain, "report", "summary"],
        ))

        facts.extend(domain_facts)

    return facts, docs


def build_distractors(seed: int = 99, n: int = 40) -> List[Document]:
    """Generate irrelevant-but-plausible archive documents (needle-in-haystack).

    AGORA's core difficulty is that evidence is SPARSE amid large unrelated
    material. These distractors look like real ledgers/reports but contain no
    fact used by any task, forcing the agent to actually search and disambiguate.
    """
    rng = random.Random(seed)
    docs: List[Document] = []
    themes = [
        ("设备维护记录", ["巡检日期", "设备编号", "处理结果"], ["正常", "更换滤芯", "停机检修"]),
        ("会议纪要", ["议题", "参会人", "结论"], ["同意", "暂缓", "需复核"]),
        ("供应商名录", ["供应商", "类别", "合作状态"], ["在册", "暂停", "待审"]),
        ("费用报销台账", ["报销人", "事由", "金额"], ["差旅", "办公", "招待"]),
        ("库存盘点表", ["品名", "仓区", "数量"], ["A区", "B区", "C区"]),
    ]
    for i in range(n):
        theme, cols, vals = themes[i % len(themes)]
        dom = list(DOMAINS.keys())[rng.randrange(len(DOMAINS))]
        lines = [f"# {theme}（{dom}，批次{i+1}）", "",
                 "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        for _ in range(rng.randint(6, 14)):
            row = [f"条目{rng.randint(100,999)}", rng.choice(cols[1:]), rng.choice(vals)]
            lines.append("| " + " | ".join(row[:len(cols)]) + " |")
        docs.append(Document(
            doc_id=f"noise_{theme}_{i:03d}",
            domain=dom,
            title=f"{theme}-{i}",
            content="\n".join(lines),
            tags=[dom, "distractor"],
        ))
    return docs


def save_corpus(facts: List[Fact], docs: List[Document], out_dir: str) -> None:
    """Persist documents as Markdown files and facts as JSON for reproducibility."""
    import json
    import os

    os.makedirs(out_dir, exist_ok=True)
    for d in docs:
        with open(os.path.join(out_dir, f"{d.doc_id}.md"), "w", encoding="utf-8") as fh:
            fh.write(d.content)
    fact_rows = [f.__dict__ for f in facts]
    with open(os.path.join(out_dir, "_facts.json"), "w", encoding="utf-8") as fh:
        json.dump(fact_rows, fh, ensure_ascii=False, indent=2)
