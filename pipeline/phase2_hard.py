"""Phase 2.5: HARD task synthesis (minimum-hop, anti-shortcut).

AGORA's drafting constraints that were missing in the lite build:
  - minimum hop counts (no single-lookup questions in the hard tier)
  - prohibited reasoning shortcuts (no entity name / table name handed to solver)
  - answer-leakage criteria (gold value must NOT appear verbatim in the stem)

Hard question families (all gold answers constructed from the SAME FactStore):
  1. alias_lookup    : stem gives a neutral business CODE; must resolve via
                       alias map -> real entity -> ledger value            (3 hop)
  2. mixed_scope     : mixed ledger has inherited headers + two scopes
                       (actual=code / budget=full name) + missing cells;
                       must pick the RIGHT scope and skip gaps              (3 hop)
  3. budget_vs_actual: compare budget vs actual, needs scope disambiguation (3 hop)
  4. role_chain      : superlative over codes -> alias resolve -> second
                       metric of the resolved entity                       (4 hop)
  5. gap_growth      : compute growth where one period is "—" in the mixed
                       ledger; must fall back to the clean ledger           (4 hop)

Every hard task is tagged metadata["tier"]="hard" and carries an evidence path
that references >= 2 distinct documents (AGORA cross-file coverage).
"""

from __future__ import annotations

import random
from typing import Dict, List, Optional, Tuple

from .schemas import Document, Fact, Task
from .phase1_corpus import DOMAINS
from .phase1_hard import SCOPE_INFLATE

METRIC_NAMES = {
    "finance": {"revenue": "营业收入", "operating_cost": "营业成本",
                "rd_spend": "研发费用", "headcount": "员工人数"},
    "retail": {"gmv": "成交额", "orders": "订单量", "refund": "退款额"},
    "manufacturing": {"output": "产量", "defects": "次品数", "downtime": "停机时长"},
}


def _by(facts: List[Fact], **kw) -> List[Fact]:
    out = []
    for f in facts:
        if all(getattr(f, k, None) == v for k, v in kw.items()):
            out.append(f)
    return out


def _round(x: float) -> float:
    return round(float(x), 2)


def _new(domain, tid, ttype, question, gold, unit, path, refs, hops, src,
         anti_shortcut: str) -> Task:
    return Task(
        task_id=tid, domain=domain, task_type=ttype, question=question,
        gold_answer=_round(gold), answer_unit=unit, reasoning_path=path,
        reference_files=sorted(set(refs)), hop_count=hops,
        gold_source_facts=src,
        metadata={"tier": "hard", "anti_shortcut": anti_shortcut},
    )


def synth_hard_tasks(facts: List[Fact], docs: List[Document], hard_meta: Dict,
                     seed: int = 31, per_domain: int = 4,
                     verdict_per_domain: Optional[int] = None,
                     verdict_all_periods: bool = False) -> List[Task]:
    """Draft hard-tier tasks. `hard_meta` comes from build_hard_documents().

    `verdict_per_domain` / `verdict_all_periods` only expand the version_verdict
    family (used by the 20-question demo set). Defaults preserve the original
    100-question build exactly.
    """
    rng = random.Random(seed)
    tasks: List[Task] = []
    doc_domain = {d.doc_id: d.domain for d in docs}
    verdict_quota = per_domain if verdict_per_domain is None else verdict_per_domain

    def dom_of(f: Fact) -> str:
        return doc_domain.get(f.source_doc, "finance")

    tid = 0

    def nid():
        nonlocal tid
        tid += 1
        return f"agora-H{tid:03d}"

    for domain, spec in DOMAINS.items():
        if domain not in hard_meta:
            continue
        meta = hard_meta[domain]
        ent2code = meta["ent2code"]
        code2ent = meta["code2ent"]
        missing = meta["missing"]
        mkeys = list(spec["metrics"].keys())
        ma = mkeys[0]                      # primary metric (in mixed ledger)
        mb = mkeys[1] if len(mkeys) > 1 else mkeys[0]
        periods = spec["periods"]
        names = METRIC_NAMES[domain]
        unit_a = spec["metrics"][ma][1]
        unit_b = spec["metrics"][mb][1]
        pool_a = [f for f in facts if dom_of(f) == domain and f.metric == ma]

        # ---------- 1. alias_lookup ----------
        # stem gives ONLY the neutral code; must resolve alias then read ledger.
        cand = [f for f in pool_a if f.period == periods[-1]]
        rng.shuffle(cand)
        for f in cand[:per_domain]:
            code = ent2code[f.entity]
            tasks.append(_new(
                domain, nid(), "alias_lookup",
                f"在{domain}档案中，内部代号为「{code}」的业务单元在 {f.period} 的"
                f"{names[ma]}（{unit_a}）是多少？注意档案中该主体以代号记载。",
                f.value, unit_a,
                [f"在{domain}_alias_map 查 {code} → {f.entity}",
                 f"在{domain}_table_{ma} 读取 {f.entity}/{f.period}={f.value}"],
                [f"{domain}_alias_map", f"{domain}_table_{ma}"], 3,
                [f"{domain}|{f.entity}|{f.period}|{ma}"],
                "stem has no entity name; requires alias resolution",
            ))

        # ---------- 2. mixed_scope ----------
        # mixed ledger: actual rows carry CODE, budget rows carry full name;
        # headers are INHERITED after section 1 and some actual cells are "—".
        cand2 = [f for f in pool_a
                 if f.period in periods[:2] and (f.entity, f.period) not in missing]
        rng.shuffle(cand2)
        for f in cand2[:per_domain]:
            code = ent2code[f.entity]
            tasks.append(_new(
                domain, nid(), "mixed_scope",
                f"查阅{domain}《运营数据综合台账》。第一节中「{code}」在 {f.period} 的"
                f"{names[ma]}「实际」口径数值是多少（{unit_a}）？"
                f"请以实际口径为准，不要误取预算口径。",
                f.value, unit_a,
                [f"mixed_ledger 第一节：{code}/{f.period}/实际={f.value}（预算行是全称，为诱饵）",
                 f"policy_note 规定实际口径为准"],
                [f"{domain}_mixed_ledger", f"{domain}_policy_note"], 3,
                [f"{domain}|{f.entity}|{f.period}|{ma}"],
                "two scopes + inherited header + code/name split; decoy budget value",
            ))

        # ---------- 3. budget_vs_actual ----------
        # budget value = canonical * SCOPE_INFLATE (as rendered in mixed ledger)
        cand3 = [f for f in pool_a if f.period == periods[0]]
        rng.shuffle(cand3)
        for f in cand3[:max(2, per_domain - 1)]:
            budget_v = round(f.value * SCOPE_INFLATE, 2)
            gap = _round(budget_v - f.value)
            code = ent2code[f.entity]
            tasks.append(_new(
                domain, nid(), "budget_vs_actual",
                f"在{domain}《运营数据综合台账》中，预算口径比实际口径多列示了"
                f"业务单元「{code}」在 {f.period} 的{names[ma]}（{unit_a}）。"
                f"这两个数字相差多少{unit_a}？"
                f"（台账中两份口径分别以全称/代号记载，请自行对齐主体。）",
                gap, unit_a,
                [f"alias_map: {code} → {f.entity}",
                 f"预算行（全称）{f.entity}/{f.period}={budget_v}",
                 f"实际行（代号 {code}）={f.value}",
                 f"差={budget_v}-{f.value}={gap}"],
                [f"{domain}_mixed_ledger", f"{domain}_alias_map"], 3,
                [f"{domain}|{f.entity}|{f.period}|{ma}"],
                "must align code-named actual row with full-name budget row",
            ))

        # ---------- 4. role_chain (4 hop, superlative + alias + 2nd metric) --
        for period in [periods[-1]]:
            byp = [f for f in pool_a if f.period == period]
            if not byp:
                continue
            top = max(byp, key=lambda x: x.value)   # actual-scope maximum
            if (top.entity, period) in missing:
                # fall back to a non-missing top
                nonmiss = [f for f in byp if (f.entity, f.period) not in missing]
                if not nonmiss:
                    continue
                top = max(nonmiss, key=lambda x: x.value)
            second = _find(facts, dom_of, domain, top.entity, period, mb)
            if second is None:
                continue
            tasks.append(_new(
                domain, nid(), "role_chain",
                f"在{domain}《运营数据综合台账》的实际口径中，先找出 {period} "
                f"{names[ma]}最高的业务单元（表中以代号记载），"
                f"再通过代号对照表还原其主体名称，"
                f"最后给出该主体在 {period} 的{names[mb]}（{unit_b}）。",
                second.value, unit_b,
                [f"mixed_ledger 实际口径 {period} 最高代号={ent2code[top.entity]}（{top.value}）",
                 f"alias_map: {ent2code[top.entity]} → {top.entity}",
                 f"table_{mb}: {top.entity}/{period}={second.value}"],
                [f"{domain}_mixed_ledger", f"{domain}_alias_map", f"{domain}_table_{mb}"],
                4,
                [f"{domain}|{top.entity}|{period}|{ma}",
                 f"{domain}|{top.entity}|{period}|{mb}"],
                "no entity name in stem; superlative over codes then cross-metric",
            ))

        # ---------- 6. version_verdict (evidence misidentification trap) --
        # Three ledgers share identical entity/metric/period but carry DIFFERENT
        # numbers; only the canonical (latest verified) table is authoritative.
        cand4 = [f for f in pool_a
                 if (verdict_all_periods or f.period == periods[-1])
                 and (f.entity, f.period) not in missing]
        rng.shuffle(cand4)
        for f in cand4[:verdict_quota]:
            code = ent2code[f.entity]
            stale_lo = round(f.value * 0.83, 2)
            stale_hi = round(f.value * 1.09, 2)
            tasks.append(_new(
                domain, nid(), "version_verdict",
                f"{domain}档案中有多份{names[ma]}台账，"
                f"历史存档版本与最新核验版的数值并不相同。"
                f"请以**最新核验版**为准，给出业务单元「{code}」在 {f.period} 的"
                f"{names[ma]}（{unit_a}），不要采用历史存档 v1/v2 的数值。",
                f.value, unit_a,
                [f"alias_map: {code} → {f.entity}",
                 f"发现三处候选：核验版={f.value} / 存档v1={stale_lo} / 存档v2={stale_hi}",
                 "policy: 若冲突，以最新核验版为准",
                 f"取核验版 {f.value}"],
                [f"{domain}_table_{ma}", f"{domain}_stale_archive_v1",
                 f"{domain}_stale_archive_v2", f"{domain}_alias_map"], 4,
                [f"{domain}|{f.entity}|{f.period}|{ma}"],
                "three near-identical ledgers; evidence misidentification trap",
            ))

        # ---------- 5. gap_growth (missing cell forces fallback) ----------
        if len(periods) >= 2:
            p0, p1 = periods[-2], periods[-1]
            for f in pool_a:
                if f.period != p1 or (f.entity, p1) in missing:
                    continue
                prev = _find(facts, dom_of, domain, f.entity, p0, ma)
                if prev is None or prev.value == 0:
                    continue
                # (p1) is present in mixed ledger actual; (p0) may be missing there
                # if so the agent must fall back to the clean ledger for p0
                growth = (f.value - prev.value) / prev.value * 100
                if (f.entity, p0) in missing:
                    tasks.append(_new(
                        domain, nid(), "gap_growth",
                        f"在{domain}中，代号「{ent2code[f.entity]}」所对应主体的"
                        f"{names[ma]}从 {p0} 到 {p1} 的增长率是多少（百分比，保留两位小数）？"
                        f"注意早期月份在综合台账中可能未填报。",
                        growth, "%",
                        [f"alias_map: {ent2code[f.entity]} → {f.entity}",
                         f"综合台账 {p0} 为「—」，回退到明细台账得 {prev.value}",
                         f"综合台账/明细台账 {p1}={f.value}",
                         "增长率=(本期-上期)/上期×100"],
                        [f"{domain}_mixed_ledger", f"{domain}_alias_map",
                         f"{domain}_table_{ma}"], 4,
                        [f"{domain}|{f.entity}|{p0}|{ma}",
                         f"{domain}|{f.entity}|{p1}|{ma}"],
                        "missing cell in mixed ledger punishes naive extraction",
                    ))

    return tasks


def _find(facts, dom_of, domain, ent, period, metric) -> Optional[Fact]:
    for f in facts:
        if dom_of(f) == domain and f.entity == ent and f.period == period and f.metric == metric:
            return f
    return None
