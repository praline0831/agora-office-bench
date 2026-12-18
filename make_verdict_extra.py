#!/usr/bin/env python
"""Generate 30 extra version_verdict tasks with the same method as demo20.

demo20 only covers each domain's primary metric (revenue/gmv/output). This
script extends the same evidence-misidentification template to the remaining
metrics: it adds the same two stale archive decoys (v1 = -17%, v2 = +9%) for
those metrics as new documents, then emits 30 new tasks (agora-H059..H088).

Outputs:
  data/documents/<domain>_stale_archive_<metric>_v{1,2}.md  (new decoy docs)
  data/verdict_extra30.jsonl   (30 new tasks)
  data/hard_demo50.jsonl       (shipped demo20 + 30 new = 50)
  data/hard_demo50_report.json

Deterministic, no token. Run generate.py first (base archive + 100 tasks), then
this script. Shipped demo20 is read from data/hard_demo20.jsonl and untouched.
"""
from __future__ import annotations

import json
import os
from collections import Counter

from pipeline.phase1_corpus import build_corpus, DOMAINS
from pipeline.phase1_hard import build_hard_documents
from pipeline.phase2_hard import METRIC_NAMES
from pipeline.phase3_qc import deterministic_qc
from pipeline.leakage import run_attack_tests
from pipeline.schemas import Document, Task
from pipeline.verifier import verify_task

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
DOCS_DIR = os.path.join(DATA, "documents")
SEED = 42

# demo20 currently has finance 7 / retail 7 / manufacturing 6; adding 10 per
# domain -> 17 / 17 / 16, covering all 10 metrics of the three domains.
QUOTA = {
    "finance": {"revenue": 3, "operating_cost": 3, "rd_spend": 2, "headcount": 2},
    "retail": {"gmv": 3, "orders": 4, "refund": 3},
    "manufacturing": {"output": 2, "defects": 4, "downtime": 4},
}


def _pick_spread(cands, n, periods):
    """Round-robin across periods (then by entity) to spread evidence."""
    by_p = {p: sorted([f for f in cands if f.period == p], key=lambda x: x.entity)
            for p in periods}
    idx = {p: 0 for p in periods}
    picked = []
    while len(picked) < n:
        progressed = False
        for p in periods:
            if len(picked) >= n:
                break
            if idx[p] < len(by_p[p]):
                picked.append(by_p[p][idx[p]])
                idx[p] += 1
                progressed = True
        if not progressed:
            break
    return picked


def main() -> None:
    demo_path = os.path.join(DATA, "hard_demo20.jsonl")
    demo = [json.loads(l) for l in open(demo_path, encoding="utf-8") if l.strip()]
    assert len(demo) == 20, f"expected shipped demo20, got {len(demo)}"
    used = {tuple(t["gold_source_facts"][0].split("|")[:4]) for t in demo}

    facts, docs = build_corpus(seed=SEED)
    hard_docs, hard_meta = build_hard_documents(facts, docs, seed=SEED + 81)
    doc_dom = {d.doc_id: d.domain for d in docs}
    by_dom = {}
    for f in facts:
        by_dom.setdefault(doc_dom.get(f.source_doc, ""), []).append(f)

    # --- new stale archive decoys for secondary metrics (same format as primary)
    extra_docs = []
    for domain, spec in DOMAINS.items():
        dfacts = by_dom[domain]
        ent_names = sorted({f.entity for f in dfacts})
        periods = spec["periods"]
        ent2code = hard_meta[domain]["ent2code"]
        primary = list(spec["metrics"].keys())[0]
        for mk in spec["metrics"]:
            if mk == primary:
                continue
            mname = METRIC_NAMES[domain][mk]
            unit = spec["metrics"][mk][1]
            for v, bias in ((1, 0.83), (2, 1.09)):
                lines = [
                    f"# {domain} {mname}台账（历史存档 v{v}）",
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
                                  and x.metric == mk), None)
                        if f:
                            lines.append(
                                f"| {ent2code.get(e, e)}（{e}） | {p} | {round(f.value * bias, 2)} |"
                            )
                doc_id = f"{domain}_stale_archive_{mk}_v{v}"
                extra_docs.append(Document(
                    doc_id=doc_id, domain=domain,
                    title=f"{domain} {mname}台账（历史存档 v{v}）",
                    content="\n".join(lines),
                    tags=[domain, "stale", "decoy", "archive"],
                ))

    os.makedirs(DOCS_DIR, exist_ok=True)
    for d in extra_docs:
        with open(os.path.join(DOCS_DIR, d.doc_id + ".md"), "w", encoding="utf-8") as fh:
            fh.write(d.content)

    docs_all = docs + hard_docs + extra_docs

    # --- build 30 new version_verdict tasks ------------------------------
    max_id = max(int(t["task_id"].split("H")[-1]) for t in demo if t["task_id"].startswith("agora-H"))
    new_tasks = []
    nid = max_id
    for domain, spec in DOMAINS.items():
        primary = list(spec["metrics"].keys())[0]
        missing = hard_meta[domain]["missing"]
        ent2code = hard_meta[domain]["ent2code"]
        for mk, n in QUOTA[domain].items():
            mname = METRIC_NAMES[domain][mk]
            unit = spec["metrics"][mk][1]
            cands = [f for f in by_dom[domain]
                     if f.metric == mk
                     and (f.entity, f.period) not in missing
                     and (domain, f.entity, f.period, mk) not in used]
            picked = _pick_spread(cands, n, spec["periods"])
            assert len(picked) == n, (domain, mk, len(picked), n)
            if mk == primary:
                stale_refs = [f"{domain}_stale_archive_v1", f"{domain}_stale_archive_v2"]
            else:
                stale_refs = [f"{domain}_stale_archive_{mk}_v1",
                              f"{domain}_stale_archive_{mk}_v2"]
            for f in picked:
                nid += 1
                code = ent2code[f.entity]
                stale_lo = round(f.value * 0.83, 2)
                stale_hi = round(f.value * 1.09, 2)
                new_tasks.append(Task(
                    task_id=f"agora-H{nid:03d}",
                    domain=domain,
                    task_type="version_verdict",
                    question=(
                        f"{domain}档案中有多份{mname}台账，"
                        "历史存档版本与最新核验版的数值并不相同。"
                        f"请以**最新核验版**为准，给出业务单元「{code}」在 {f.period} 的"
                        f"{mname}（{unit}），不要采用历史存档 v1/v2 的数值。"
                    ),
                    gold_answer=round(f.value, 2),
                    answer_unit=unit,
                    reasoning_path=[
                        f"alias_map: {code} → {f.entity}",
                        f"发现三处候选：核验版={f.value} / 存档v1={stale_lo} / 存档v2={stale_hi}",
                        "policy: 若冲突，以最新核验版为准",
                        f"取核验版 {f.value}",
                    ],
                    reference_files=sorted(set(
                        [f"{domain}_table_{mk}"] + stale_refs + [f"{domain}_alias_map"]
                    )),
                    hop_count=4,
                    gold_source_facts=[f"{domain}|{f.entity}|{f.period}|{mk}"],
                    metadata={"tier": "hard",
                              "anti_shortcut": "three near-identical ledgers; evidence misidentification trap",
                              "verdict_extra": True},
                ))
                used.add((domain, f.entity, f.period, mk))

    assert len(new_tasks) == 30 and len({t.task_id for t in new_tasks}) == 30

    deterministic_qc(new_tasks)
    run_attack_tests(new_tasks, [d.__dict__ for d in docs_all],
                     [f.__dict__ for f in facts])
    for t in new_tasks:
        ok, _ = verify_task(f"<answer>{t.gold_answer}</answer>", t.to_dict())
        t.qc["oracle_self_verify"] = ok

    extra_dicts = [t.to_dict() for t in new_tasks]
    combined = demo + extra_dicts
    assert len(combined) == 50 and len({t["task_id"] for t in combined}) == 50
    assert all(t["qc"].get("passed") and t["qc"].get("attack_passed")
               and t["qc"].get("oracle_self_verify") for t in extra_dicts)

    def dump(path, rows):
        with open(path, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    dump(os.path.join(DATA, "verdict_extra30.jsonl"), extra_dicts)
    dump(os.path.join(DATA, "hard_demo50.jsonl"), combined)

    report = {
        "n": len(combined),
        "new_tasks": len(extra_dicts),
        "extra_ids": [t["task_id"] for t in extra_dicts],
        "by_domain": dict(Counter(t["domain"] for t in combined)),
        "by_metric": dict(Counter(t["gold_source_facts"][0].split("|")[3] for t in combined)),
        "by_period": dict(Counter(t["gold_source_facts"][0].split("|")[2] for t in combined)),
        "new_stale_docs": [d.doc_id for d in extra_docs],
        "qc_passed_all": all(t.get("qc", {}).get("passed") for t in combined),
        "attack_passed_all": all(t.get("qc", {}).get("attack_passed") for t in combined),
        "oracle_self_verify_all": all(t.get("qc", {}).get("oracle_self_verify") for t in combined),
    }
    with open(os.path.join(DATA, "hard_demo50_report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)

    print("=== verdict_extra30 / hard_demo50 built ===")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
