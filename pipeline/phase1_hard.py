"""Phase 1.5: HARD corpus augmentation (AGORA-style structural traps).

The original lite corpus was too easy because:
  1. every ledger was a clean, fully-populated table (no missing cells / no
     inherited headers / no mixed scopes);
  2. every entity had one canonical name stated verbatim in the question;
  3. no document required resolving an alias before locating the evidence.

AGORA (EMNLP 2026) stresses that real archives have "inconsistent terminology,
units and time conventions", and its hardest task q0020 required a *stateful*
table parser tracking document type, sector and inherited headers while
dropping incomplete years. This module reproduces those traps in a compact,
fully deterministic way.

Added document types (all facts are derived from the SAME FactStore, so the
gold answers stay verifiable by construction):
  - alias_map      : entity <-> neutral business-role code (terminology bridge)
  - mixed_ledger   : multi-section table with INHERITED headers, two scopes
                     ("actual"/"budget") and deliberately MISSING cells
  - policy_note    : states which scope is authoritative and how to treat gaps
"""

from __future__ import annotations

import random
from collections import defaultdict
from typing import Dict, List, Tuple

from .schemas import Document, Fact
from .phase1_corpus import DOMAINS

# Neutral business-role codes: no lexical overlap with the original entity name.
ROLE_CODES = ["甲业务单元", "乙业务单元", "丙业务单元", "丁业务单元", "戊业务单元"]

# Which metric keys get a "budget" scope with INFLATED values (a decoy scope).
SCOPE_INFLATE = 1.18


def _canonical_map(facts: List[Fact]) -> Dict[Tuple[str, str, str], Fact]:
    return {(f.entity, f.period, f.metric): f for f in facts}


def build_hard_documents(facts: List[Fact], docs: List[Document], seed: int = 123,
                         missing_per_table: int = 2) -> Tuple[List[Document], Dict]:
    """Return (new_documents, hard_meta).

    hard_meta[domain] holds:
      - ent2code / code2ent : terminology bridge (also written to the archive)
      - missing             : set of (entity, period) cells rendered as "—"
                              in the authoritative "实际" scope
      - metric              : metric key used for the mixed ledger
    The alias maps are ALSO written into documents, so the agent can discover
    them from the archive rather than being told in the question.
    """
    rng = random.Random(seed)
    new_docs: List[Document] = []
    hard_meta: Dict[str, Dict] = {}

    domain_of: Dict[int, str] = {}
    doc_domain = {d.doc_id: d.domain for d in docs}
    for f in facts:
        domain_of[id(f)] = doc_domain.get(f.source_doc, "finance")

    def dom_of(f: Fact) -> str:
        return domain_of.get(id(f), "finance")

    domains = sorted({d.domain for d in docs if "_table_" in d.doc_id})
    by_domain: Dict[str, List[Fact]] = defaultdict(list)
    for f in facts:
        by_domain[dom_of(f)].append(f)

    for domain in domains:
        dfacts = by_domain[domain]
        entities = sorted({f.entity for f in dfacts})
        periods = sorted({f.period for f in dfacts})
        metrics = sorted({f.metric for f in dfacts})
        # use the domain's PRIMARY metric (revenue/gmv/output), matching the
        # main ledger that HARD questions will bridge from
        mkey = list(DOMAINS[domain]["metrics"].keys())[0]
        # deterministic alias assignment, shuffled so code order != entity order
        codes = ROLE_CODES[:len(entities)]
        rng.shuffle(codes)
        ent2code = {e: c for e, c in zip(entities, codes)}
        code2ent = {c: e for e, c in ent2code.items()}
        hard_meta[domain] = {"ent2code": ent2code, "code2ent": code2ent,
                             "missing": set(), "metric": mkey}

        # --- doc A: alias map (one neutral code per entity) ----------------
        lines = [
            f"# {domain} 内部主体代号对照表",
            "",
            "> 为保护商业敏感信息，经营台账中以业务代号指代各主体；",
            "> 本表给出代号与主体名称的对应关系。",
            "",
            "| 业务代号 | 主体名称 | 备注 |",
            "|---|---|---|",
        ]
        for e in entities:
            lines.append(f"| {ent2code[e]} | {e} | 代号仅在档案内使用 |")
        new_docs.append(Document(
            doc_id=f"{domain}_alias_map", domain=domain,
            title="内部主体代号对照表", content="\n".join(lines),
            tags=[domain, "alias", "terminology"],
        ))

        # guard: need at least two fully-present periods for growth tasks
        if len(periods) < 2:
            continue

        # --- doc B: mixed ledger (inherited headers + missing cells) ------
        canon = {(f.entity, f.period): f for f in dfacts if f.metric == mkey}
        mname_unit = next(
            (f.unit for f in dfacts if f.metric == mkey), ""
        )
        mname = {
            "revenue": "营业收入", "gmv": "成交额", "output": "产量",
            "operating_cost": "营业成本", "orders": "订单量",
        }.get(mkey, mkey)

        # choose a couple of (entity, period) cells to leave as "—" (unfilled)
        keys = [(e, p) for e in entities for p in periods if (e, p) in canon]
        rng.shuffle(keys)
        missing = set(keys[:min(missing_per_table, max(1, len(keys) // 6))])
        hard_meta[domain]["missing"] = missing

        mlines = [
            f"# {domain} 运营数据综合台账（分节拼接版）",
            "",
            "> 说明：本台账由多份月度/季度报表拼接而成。",
            "> 自「第二节」起沿用第一节的列头，不再重复书写。",
            "> 标「—」表示当期数据尚未填报，不得参与同比或求和。",
            "",
            "## 第一节（表头：主体 | 期间 | " + mname + f"（{mname_unit}） | 口径）",
            "",
            f"| 主体 | 期间 | {mname}（{mname_unit}） | 口径 |",
            "|---|---|---|---|",
        ]
        half = max(1, len(entities) // 2)
        for scope in ("实际", "预算"):
            for e in entities:
                for p in periods:
                    f = canon.get((e, p))
                    if f is None:
                        continue
                    v = "—" if (scope == "实际" and (e, p) in missing) else (
                        f.value if scope == "实际" else round(f.value * SCOPE_INFLATE, 2)
                    )
                    # code in section 1, name in section 2: forces alias resolution
                    who = ent2code[e] if scope == "实际" else e
                    mlines.append(f"| {who} | {p} | {v} | {scope} |")
        mlines += [
            "",
            "## 第二节（沿用上节列头；主体列改用全称）",
            "",
            "> 本节列头同第一节：主体 | 期间 | " + mname + f"（{mname_unit}） | 口径。",
            "> 以下行同样包含「实际」与「预算」两种口径，注意区分。",
        ]
        # repeat a compact block with inherited header (no table header row)
        for p in periods[:2]:
            for e in entities:
                f = canon.get((e, p))
                if f is None:
                    continue
                v = round(f.value * SCOPE_INFLATE, 2)
                mlines.append(f"| {e} | {p} | {v} | 预算 |")
        new_docs.append(Document(
            doc_id=f"{domain}_mixed_ledger", domain=domain,
            title=f"{domain}运营数据综合台账", content="\n".join(mlines),
            tags=[domain, "mixed-ledger", "inherited-header", "trap"],
        ))

        # --- doc C: policy note (scope authority + missing-cell rule) -----
        ptext = [
            f"# {domain} 经营数据口径说明（内部）",
            "",
            f"- 「{mname}」以**实际口径**为准；预算口径仅供对照，不得作为最终数值。",
            "- 标记「—」的单元格表示未填报，不参与同比、求和与占比计算。",
            "- 台账中的业务代号请对照《内部主体代号对照表》还原为主体全称。",
            "- 综合台账第二节沿用第一节列头；若两节主体写法不同，按代号对照表视为同一主体。",
            "- 同比一律使用 (本期-上期)/上期，不使用倍数直接作为增长率。",
        ]
        new_docs.append(Document(
            doc_id=f"{domain}_policy_note", domain=domain,
            title="经营数据口径说明", content="\n".join(ptext),
            tags=[domain, "policy", "rules"],
        ))

    # --- doc D: plausible-but-STALE ledger decoys -------------------------
    # AGORA's dominant failure mode is Evidence Misidentification: the agent
    # opens the right-looking file but extracts a value from the WRONG version.
    # These decoys reuse the exact same entity names / metric names / periods as
    # the authoritative ledger, but carry systematically shifted numbers and a
    # subtle "superseded" marker. In anon mode filenames give no hint.
    for domain in domains:
        dfacts = [f for f in facts if doc_domain.get(f.source_doc, "") == domain]
        mkey = list(DOMAINS[domain]["metrics"].keys())[0]
        ent_names = sorted({f.entity for f in dfacts})
        periods = sorted({f.period for f in dfacts})
        mname = {
            "revenue": "营业收入", "gmv": "成交额", "output": "产量",
        }.get(mkey, mkey)
        unit = DOMAINS[domain]["metrics"][mkey][1]
        ent2code = hard_meta[domain]["ent2code"]

        for v in (1, 2):
            # stale values are the canonical value with a fixed, unadvertised bias
            bias = 0.83 if v == 1 else 1.09
            lines = [
                f"# {domain} 经营台账（历史存档 v{v}）",
                "",
                f"> 归档说明：本表为系统迁移时的历史导出版本（v{v}）。",
                "> 数据可能已过时；若与最新核验版不一致，以最新核验版为准。",
                "",
                f"| 主体 | 期间 | {mname}（{unit}） |",
                "|---|---|---|",
            ]
            for e in ent_names:
                for p in periods:
                    f = next((x for x in dfacts if x.entity == e and x.period == p
                              and x.metric == mkey), None)
                    if f:
                        # include the business code so keyword search surfaces this
                        # decoy alongside the authoritative ledger (evidence trap)
                        lines.append(
                            f"| {ent2code.get(e, e)}（{e}） | {p} | {round(f.value * bias, 2)} |"
                        )
            new_docs.append(Document(
                doc_id=f"{domain}_stale_archive_v{v}", domain=domain,
                title=f"{domain}经营台账（历史存档 v{v}）",
                content="\n".join(lines),
                tags=[domain, "stale", "decoy", "archive"],
            ))

    return new_docs, hard_meta
