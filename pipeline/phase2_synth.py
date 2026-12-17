"""Phase 2: Multi-type task synthesis.

AGORA Phase 2 = drafting -> refinement -> obfuscation. Here we implement the
equivalent deterministically: 8 question types are drafted from the FactStore,
then optionally rephrased by an LLM (obfuscation) to remove lexical leakage
while preserving the cross-file dependency and the gold answer.

All 8 types require combining evidence across the archive; none is answerable
from a single number alone (matching AGORA's "cross-document, multi-hop" contract).

Question types:
  1. lookup          - single fact, but with unit/period-label reconciliation
  2. unit_convert    - fact rendered in a different unit; must normalize
  3. cross_doc_sum   - sum a metric across entities (multi-row, multi-doc)
  4. growth_rate     - compute YoY/HoH growth (the (v2-v1)/v1 trap)
  5. multi_hop       - entity A's value feeds a second computation (bridging)
  6. superlative     - find max/min across entities, return its value
  7. share_pct       - one entity's share of a total, as percentage
  8. time_align      - same metric stated in report vs ledger, reconcile
"""

from __future__ import annotations

import random
from typing import Dict, List, Optional

from .schemas import Document, Fact, Task
from .phase1_corpus import DOMAINS, UNIT_RENDERINGS, PERIOD_LABELS

METRIC_NAMES = {
    d: {k: v[0] for k, v in spec["metrics"].items()} for d, spec in DOMAINS.items()
}
CANON_UNIT = {
    d: {k: v[1] for k, v in spec["metrics"].items()} for d, spec in DOMAINS.items()
}


def _by(domain: str, facts: List[Fact], **kw) -> List[Fact]:
    out = []
    for f in facts:
        ok = True
        for k, v in kw.items():
            if getattr(f, k, None) != v:
                ok = False
                break
        out.append(f) if ok else None
    return out


def _round(x: float) -> float:
    return round(float(x), 2)


def _new_task(domain, tid, ttype, question, gold, unit, path, refs, hops, source_facts) -> Task:
    return Task(
        task_id=tid,
        domain=domain,
        task_type=ttype,
        question=question,
        gold_answer=_round(gold),
        answer_unit=unit,
        reasoning_path=path,
        reference_files=sorted(set(refs)),
        hop_count=hops,
        gold_source_facts=source_facts,
    )


def synth_tasks(facts: List[Fact], docs: List[Document], seed: int = 7,
                target_per_type: int = 3) -> List[Task]:
    """Draft tasks from the FactStore. Returns a diversified task list."""
    rng = random.Random(seed)
    tasks: List[Task] = []
    counter: Dict[str, int] = {}

    # attach domain to facts for easier grouping (facts lack domain attr in schema)
    fdom: Dict[int, str] = {}
    doc_domain = {d.doc_id: d.domain for d in docs}
    for f in facts:
        fdom[id(f)] = doc_domain.get(f.source_doc, "finance")

    def domain_of(f: Fact) -> str:
        return fdom.get(id(f), "finance")

    domains = list(DOMAINS.keys())
    tid = 0

    def next_id():
        nonlocal tid
        tid += 1
        return f"agora-{tid:04d}"

    # ---------- type 1: lookup with label/unit reconciliation ----------
    for dom in domains:
        mkey = list(DOMAINS[dom]["metrics"].keys())[0]
        mname = METRIC_NAMES[dom][mkey]
        unit = CANON_UNIT[dom][mkey]
        pool = [f for f in facts if domain_of(f) == dom and f.metric == mkey]
        rng.shuffle(pool)
        for f in pool[:target_per_type]:
            cnt = counter.get("lookup", 0) + 1
            counter["lookup"] = cnt
            tasks.append(_new_task(
                dom, next_id(), "lookup",
                f"在{dom}档案的《{mname}明细表》中，{f.entity}在{f.table_period_label}的{mname}是多少{unit}？"
                f"请给出表格中的数值（单位：{unit}）。",
                f.value, unit,
                [f"定位{dom}_table_{mkey}表", f"读取{f.entity}行 / {f.table_period_label}列"],
                [f"{dom}_table_{mkey}"], 1,
                [f"{dom}|{f.entity}|{f.period}|{mkey}"],
            ))

    # ---------- type 2: unit conversion ----------
    for dom in domains:
        mkey = list(DOMAINS[dom]["metrics"].keys())[0]
        mname, unit = METRIC_NAMES[dom][mkey], CANON_UNIT[dom][mkey]
        pool = [f for f in facts
                if domain_of(f) == dom and f.metric == mkey
                and f.period == DOMAINS[dom]["periods"][-1]
                and f.report_value is not None]
        for f in pool[:target_per_type]:
            shown, display_unit = f.report_value, f.report_unit
            tasks.append(_new_task(
                dom, next_id(), "unit_convert",
                f"{dom}概述报告中写明：{f.entity}在{f.period}的{mname}为 {shown} {display_unit}。"
                f"但该口径与明细台账不同。请按明细台账的标准口径（{unit}）给出该数值。",
                f.value, unit,
                [f"报告口径为{display_unit}（{shown}）", f"到{dom}_table_{mkey}查同一事实的标准口径={f.value}"],
                [f"{dom}_report_summary", f"{dom}_table_{mkey}"], 2,
                [f"{dom}|{f.entity}|{f.period}|{mkey}"],
            ))

    # ---------- type 3: cross-document sum ----------
    for dom in domains:
        mkey = list(DOMAINS[dom]["metrics"].keys())[0]
        mname, unit = METRIC_NAMES[dom][mkey], CANON_UNIT[dom][mkey]
        period = DOMAINS[dom]["periods"][-1]
        pool = [f for f in facts if domain_of(f) == dom and f.metric == mkey and f.period == period]
        if len(pool) >= 2:
            total = sum(f.value for f in pool)
            ents = "、".join(f.entity for f in pool)
            label = pool[0].table_period_label
            tasks.append(_new_task(
                dom, next_id(), "cross_doc_sum",
                f"请计算{dom}中所有主体（{ents}）在{label}的{mname}合计，单位{unit}。",
                total, unit,
                [f"在{dom}_table_{mkey}中筛选{period}的所有主体"] + [f"读取{f.entity}={f.value}" for f in pool] + ["求和"],
                [f"{dom}_table_{mkey}"], len(pool),
                [f"{dom}|{f.entity}|{f.period}|{mkey}" for f in pool],
            ))

    # ---------- type 4: growth rate ----------
    for dom in domains:
        mkey = list(DOMAINS[dom]["metrics"].keys())[0]
        mname = METRIC_NAMES[dom][mkey]
        periods = DOMAINS[dom]["periods"]
        if len(periods) < 2:
            continue
        p0, p1 = periods[-2], periods[-1]
        for f in _by_metric(facts, domain_of, dom, mkey, p0):
            f1 = _f_at(facts, domain_of, dom, f.entity, p1, mkey)
            if f1 and f1.value != 0:
                growth = (f1.value - f.value) / f.value * 100
                tasks.append(_new_task(
                    dom, next_id(), "growth_rate",
                    f"请根据《{mname}明细表》计算：{f.entity}的{mname}从{f.table_period_label}到"
                    f"{f1.table_period_label}的增长率（百分比，保留两位小数，例如 12.34 表示 12.34%）。"
                    f"注意期间在表中的标签可能不是标准写法。",
                    growth, "%",
                    [f"读取{f.table_period_label}={f.value}", f"读取{f1.table_period_label}={f1.value}",
                     "计算 (新-旧)/旧×100（不是 新/旧×100）"],
                    [f"{dom}_table_{mkey}"], 2,
                    [f"{dom}|{f.entity}|{p0}|{mkey}", f"{dom}|{f.entity}|{p1}|{mkey}"],
                ))

    # ---------- type 5: multi-hop bridging ----------
    for dom in domains:
        mkeys = list(DOMAINS[dom]["metrics"].keys())
        if len(mkeys) < 2:
            continue
        ma, mb = mkeys[0], mkeys[1]
        period = DOMAINS[dom]["periods"][-1]
        # "which entity has the highest revenue, then report that entity's cost"
        pool = [f for f in facts if domain_of(f) == dom and f.metric == ma and f.period == period]
        if not pool:
            continue
        top = max(pool, key=lambda x: x.value)
        target = _f_at(facts, domain_of, dom, top.entity, period, mb)
        if target:
            label = top.table_period_label or target.table_period_label
            tasks.append(_new_task(
                dom, next_id(), "multi_hop",
                f"在{dom}中，先找出{label}的{METRIC_NAMES[dom][ma]}最高的主体，"
                f"再给出该主体在{label}的{METRIC_NAMES[dom][mb]}是多少{CANON_UNIT[dom][mb]}？",
                target.value, CANON_UNIT[dom][mb],
                [f"在{meta_table(dom, ma)}中找到{label}最大者={top.entity}",
                 f"再到{meta_table(dom, mb)}查{top.entity}的{mb}"],
                [f"{dom}_table_{ma}", f"{dom}_table_{mb}"], 2,
                [f"{dom}|{top.entity}|{period}|{ma}", f"{dom}|{top.entity}|{period}|{mb}"],
            ))

    # ---------- type 6: superlative ----------
    for dom in domains:
        mkey = list(DOMAINS[dom]["metrics"].keys())[0]
        mname, unit = METRIC_NAMES[dom][mkey], CANON_UNIT[dom][mkey]
        period = DOMAINS[dom]["periods"][-1]
        pool = [f for f in facts if domain_of(f) == dom and f.metric == mkey and f.period == period]
        if pool:
            top = max(pool, key=lambda x: x.value)
            label = top.table_period_label
            tasks.append(_new_task(
                dom, next_id(), "superlative",
                f"在{dom}的{label}中，哪个主体的{mname}最高？请直接给出该最高值（{unit}）。",
                top.value, unit,
                [f"比较所有主体的{mname}", f"最高者为{top.entity}={top.value}"],
                [f"{dom}_table_{mkey}"], 2,
                [f"{dom}|{top.entity}|{period}|{mkey}"],
            ))

    # ---------- type 7: share percentage ----------
    for dom in domains:
        mkey = list(DOMAINS[dom]["metrics"].keys())[0]
        mname = METRIC_NAMES[dom][mkey]
        period = DOMAINS[dom]["periods"][-1]
        pool = [f for f in facts if domain_of(f) == dom and f.metric == mkey and f.period == period]
        if len(pool) >= 2:
            f = pool[0]
            total = sum(x.value for x in pool)
            share = f.value / total * 100
            label = f.table_period_label
            tasks.append(_new_task(
                dom, next_id(), "share_pct",
                f"在{dom}的{label}，{f.entity}的{mname}占全体主体该指标总和的百分比是多少？"
                f"（保留两位小数，例如 23.45 表示 23.45%）",
                share, "%",
                [f"读取{f.entity}={f.value}", f"求总和={_round(total)}", "计算 个体/总和×100"],
                [f"{dom}_table_{mkey}"], 2,
                [f"{dom}|{f.entity}|{period}|{mkey}"],
            ))

    # ---------- type 8: time-alignment / report-vs-ledger ----------
    for dom in domains:
        mkey = list(DOMAINS[dom]["metrics"].keys())[0]
        mname = METRIC_NAMES[dom][mkey]
        period = DOMAINS[dom]["periods"][-1]
        pool = [f for f in facts if domain_of(f) == dom and f.metric == mkey and f.period == period]
        for f in pool[:target_per_type]:
            tasks.append(_new_task(
                dom, next_id(), "time_align",
                f"{dom}概述报告将{f.entity}在{period}的{mname}用不同于明细台账的口径表述，"
                f"而明细台账的标准口径单位为{CANON_UNIT[dom][mkey]}。"
                f"请以明细台账为准，给出{f.entity}在{period}的{mname}（{CANON_UNIT[dom][mkey]}）。",
                f.value, CANON_UNIT[dom][mkey],
                ["识别报告与台账口径不一致", f"以台账为准读取{f.entity}/{period}"],
                [f"{dom}_table_{mkey}", f"{dom}_report_summary"], 2,
                [f"{dom}|{f.entity}|{period}|{mkey}"],
            ))

    return tasks


def _f_at(facts, domain_of, dom, ent, period, metric) -> Optional[Fact]:
    for f in facts:
        if domain_of(f) == dom and f.entity == ent and f.period == period and f.metric == metric:
            return f
    return None


def _by_metric(facts, domain_of, dom, metric, period) -> List[Fact]:
    return [f for f in facts if domain_of(f) == dom and f.metric == metric and f.period == period]


def meta_table(dom: str, metric: str) -> str:
    return f"{dom}_table_{metric}"
