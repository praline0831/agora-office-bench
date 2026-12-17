#!/usr/bin/env python
"""Build a 20-question version_verdict demo set for other group members.

The main 100-question dataset stays untouched. This script keeps the existing
11 big-library demo questions (agora-H013..H016 / H030..H033 / H046..H048)
and adds 9 new version_verdict questions from earlier periods, so teammates get
a balanced 20-question set that runs with the exact same agentic protocol.

Usage:
    ../.venvs/taskcraft312/Scripts/python.exe make_hard_demo20.py
"""
from __future__ import annotations

import json
import os
from collections import Counter

from pipeline.phase1_corpus import build_corpus, DOMAINS
from pipeline.phase1_hard import build_hard_documents
from pipeline.phase2_hard import synth_hard_tasks
from pipeline.phase3_qc import deterministic_qc
from pipeline.leakage import run_attack_tests
from pipeline.schemas import Task
from pipeline.verifier import verify_task

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
SEED, TASK_SEED = 42, 7


def _task_from_dict(d: dict) -> Task:
    return Task(
        task_id=d["task_id"], domain=d["domain"], task_type=d["task_type"],
        question=d["question"], gold_answer=d["gold_answer"],
        answer_unit=d["answer_unit"], reasoning_path=d.get("reasoning_path", []),
        reference_files=d.get("reference_files", []),
        hop_count=d.get("hop_count", 1),
        gold_source_facts=d.get("gold_source_facts", []),
        qc=d.get("qc", {}), metadata=d.get("metadata", {}),
    )


def _key(t) -> tuple:
    """(domain, entity, period, metric) from the gold source fact."""
    return tuple(t.gold_source_facts[0].split("|")[:4])


def main() -> None:
    rows = [json.loads(l) for l in open(os.path.join(DATA, "tasks.jsonl"), encoding="utf-8")]
    existing_rows = [t for t in rows if t["task_type"] == "version_verdict"]
    assert len(existing_rows) == 11, (
        f"expected 11 existing version_verdict tasks, got {len(existing_rows)}"
    )
    used_keys = {tuple(t["gold_source_facts"][0].split("|")[:4]) for t in existing_rows}

    # Rebuild the SAME FactStore / hard corpus as the shipped 100-question build.
    facts, docs = build_corpus(seed=SEED)
    hard_docs, hard_meta = build_hard_documents(facts, docs, seed=SEED + 81)
    docs_all = docs + hard_docs

    # Expanded version_verdict candidates across all periods (same deterministic seeds).
    pool = synth_hard_tasks(
        facts, docs_all, hard_meta, seed=TASK_SEED + 24,
        per_domain=4, verdict_per_domain=9, verdict_all_periods=True,
    )
    pool = [t for t in pool if t.task_type == "version_verdict" and _key(t) not in used_keys]

    # Balanced 3 new questions per domain; prefer the earliest periods so the demo
    # covers the full archive rather than only the latest ledger.
    new_tasks = []
    for domain in DOMAINS:
        order = {p: i for i, p in enumerate(DOMAINS[domain]["periods"])}
        cand = sorted(
            [t for t in pool if t.domain == domain],
            key=lambda t: (order.get(t.gold_source_facts[0].split("|")[2], 99),
                           t.gold_source_facts[0].split("|")[1]),
        )
        new_tasks.extend(cand[:3])
    assert len(new_tasks) == 9, f"expected 9 new tasks, got {len(new_tasks)}"

    # Fresh IDs after the shipped H001..H049 (never overwrite an existing ID).
    max_id = max(
        int(t["task_id"].split("H")[-1]) for t in rows if t["task_id"].startswith("agora-H")
    )
    for i, t in enumerate(new_tasks, start=max_id + 1):
        t.task_id = f"agora-H{i:03d}"
        t.metadata["demo_added"] = True

    # Same QC / attack / self-verify gates as generate.py.
    deterministic_qc(new_tasks)
    run_attack_tests(new_tasks, [d.__dict__ for d in docs_all], [f.__dict__ for f in facts])
    for t in new_tasks:
        ok, _ = verify_task(f"<answer>{t.gold_answer}</answer>", t.to_dict())
        t.qc["oracle_self_verify"] = ok

    demo = existing_rows + [t.to_dict() for t in new_tasks]
    assert len(demo) == 20 and len({t["task_id"] for t in demo}) == 20

    out_path = os.path.join(DATA, "hard_demo20.jsonl")
    with open(out_path, "w", encoding="utf-8") as fh:
        for t in demo:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")

    report = {
        "source": "11 shipped big-library demo tasks + 9 newly constructed tasks",
        "n": len(demo),
        "by_domain": dict(Counter(t["domain"] for t in demo)),
        "by_period": dict(Counter(t["gold_source_facts"][0].split("|")[2] for t in demo)),
        "reused_ids": [t["task_id"] for t in existing_rows],
        "added_ids": [t.task_id for t in new_tasks],
        "qc_passed_all": all(t.get("qc", {}).get("passed") for t in demo),
        "attack_passed_all": all(t.get("qc", {}).get("attack_passed") for t in demo),
        "oracle_self_verify_all": all(
            t.get("qc", {}).get("oracle_self_verify") for t in demo
        ),
        "all_hard_tier": all(
            t.get("metadata", {}).get("tier") == "hard" for t in demo
        ),
    }
    # Pointer to already-published demo runs (only attach files that exist, so
    # the script is safe to re-run before/after the baselines).
    report["demo_runs"] = []
    for name, fn in (
        ("small_68docs_14turns", "result_small_verdict_demo20_max14.json"),
        ("small_68docs_22turns", "result_small_verdict_demo20_max22.json"),
        ("big_9711docs_scatter_22turns", "result_big_verdict_scatter20.json"),
    ):
        path = os.path.join(HERE, fn)
        if os.path.exists(path):
            d = json.load(open(path, encoding="utf-8"))
            report["demo_runs"].append({
                "setting": name, "file": fn,
                "n": d.get("n"), "acc": d.get("acc"),
            })

    with open(os.path.join(DATA, "hard_demo20_report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)

    print("=== 20-question version_verdict demo built ===")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
