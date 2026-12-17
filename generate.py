#!/usr/bin/env python
"""AGORA-Lite: one-command benchmark generation.

Usage (use the preconfigured venv):
    ../.venvs/taskcraft312/Scripts/python.exe generate.py --seed 42

Pipeline:
    Phase 1  build_corpus()      -> documents + FactStore (gold source of truth)
    Phase 2  synth_tasks()       -> 8 task types, answers by construction
    Phase 3  obfuscate + QC      -> de-leak rewrite + deterministic checks
    Export   data/documents/*.md, data/tasks.jsonl, data/report.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

from pipeline.phase1_corpus import build_corpus, build_distractors, save_corpus
from pipeline.phase1_hard import build_hard_documents
from pipeline.phase2_synth import synth_tasks
from pipeline.phase2_hard import synth_hard_tasks
from pipeline.phase3_qc import (
    obfuscate_tasks, deterministic_qc, funnel_summary,
)
from pipeline.leakage import run_attack_tests, attack_summary
from pipeline.verifier import verify_task

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--task-seed", type=int, default=7)
    ap.add_argument("--per-type", type=int, default=3, help="target tasks per type per domain")
    ap.add_argument("--obfuscate", action="store_true", help="LLM de-leak rewrite (needs gateway)")
    ap.add_argument("--llm", default="custom",
                    choices=["custom", "intern", "sensenova", "modelscope"],
                    help="endpoint preset for optional LLM de-leak rewrite")
    ap.add_argument("--base-url", default="", help="override endpoint base URL (optional)")
    ap.add_argument("--api-key", default="", help="override API key (optional; prefer .env)")
    ap.add_argument("--obfuscate-limit", type=int, default=12)
    ap.add_argument("--distractors", type=int, default=40, help="irrelevant docs for haystack setting")
    ap.add_argument("--hard", action="store_true", help="include hard-tier tasks (alias/scope/gap traps)")
    ap.add_argument("--hard-per-domain", type=int, default=4)
    ap.add_argument("--out", default=os.path.join(HERE, "data"))
    args = ap.parse_args()

    print("=== AGORA-Lite benchmark generation ===")
    # Phase 1
    facts, docs = build_corpus(seed=args.seed)
    hard_meta = {}
    if args.hard:
        hard_docs, hard_meta = build_hard_documents(facts, docs, seed=args.seed + 81)
        docs = docs + hard_docs
        print(f"[Phase 1.5] +hard documents={len(hard_docs)} (alias/mixed-ledger/policy)")
    distractors = build_distractors(seed=args.seed + 57, n=args.distractors)
    save_corpus(facts, docs + distractors, os.path.join(args.out, "documents"))
    print(f"[Phase 1] documents={len(docs)} + distractors={len(distractors)}  facts={len(facts)}")

    # Phase 2
    tasks = synth_tasks(facts, docs, seed=args.task_seed, target_per_type=args.per_type)
    if args.hard:
        hard_tasks = synth_hard_tasks(facts, docs, hard_meta, seed=args.task_seed + 24,
                                      per_domain=args.hard_per_domain)
        tasks = tasks + hard_tasks
        print(f"[Phase 2.5] +hard tasks={len(hard_tasks)}  "
              f"types={dict(Counter(t.task_type for t in hard_tasks))}")
    print(f"[Phase 2] tasks={len(tasks)}  types={dict(Counter(t.task_type for t in tasks))}")

    # Phase 3: obfuscation (optional)
    if args.obfuscate:
        from pipeline.llm import make_llm
        # attach retrieval anchors (entity / period label / table title) that the
        # obfuscation guard must preserve, derived from facts used by each task
        fact_by_key = {(f.entity, f.period): f for f in facts}
        all_entities = {f.entity for f in facts}
        all_period_labels = {f.table_period_label for f in facts if f.table_period_label}
        for t in tasks:
            anchors = {"entity": [], "period_label": [], "table_title": []}
            for ent in all_entities:
                if ent in t.question:
                    anchors["entity"].append(ent)
            for lab in all_period_labels:
                if lab in t.question:
                    anchors["period_label"].append(lab)
            # table title as it appears in the question, e.g. 《营业收入明细表》
            import re
            for m in re.findall(r"《([^》]+)》", t.question):
                anchors["table_title"].append("《" + m + "》")
            t.metadata["anchors"] = anchors

        llm = make_llm(which=args.llm, model="", base_url=args.base_url, api_key=args.api_key)
        print(f"[Phase 3] obfuscating up to {args.obfuscate_limit} tasks via "
              f"{llm.cfg.model} ...")
        obfuscate_tasks(tasks, llm, limit=args.obfuscate_limit)
    else:
        print("[Phase 3] obfuscation skipped (use --obfuscate to enable LLM de-leak)")
    deterministic_qc(tasks)

    # Phase 3b: anti-leakage attack tests (lexical / structural leakage)
    run_attack_tests(tasks, [d.__dict__ for d in docs], [f.__dict__ for f in facts])
    leak_hard = [t.task_id for t in tasks
                 if t.metadata.get("tier") == "hard" and not all(t.qc.get("attack_tests", {}).values())]
    print(f"[Phase 3b] attack tests: hard-tier leaks flagged = {len(leak_hard)} {leak_hard[:5]}")

    # self-verify every reasoning path leads to the gold (sanity; use oracle answer)
    for t in tasks:
        oracle = f"<answer>{t.gold_answer}</answer>"
        ok, _ = verify_task(oracle, t.to_dict())
        t.qc["oracle_self_verify"] = ok

    # Export
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "tasks.jsonl"), "w", encoding="utf-8") as fh:
        for t in tasks:
            fh.write(json.dumps(t.to_dict(), ensure_ascii=False) + "\n")

    report = {
        "seed": args.seed,
        "task_seed": args.task_seed,
        "documents": len(docs),
        "distractors": len(distractors),
        "facts": len(facts),
        "tasks": len(tasks),
        "by_type": dict(Counter(t.task_type for t in tasks)),
        "by_domain": dict(Counter(t.domain for t in tasks)),
        "by_hops": dict(Counter(t.hop_count for t in tasks)),
        "by_tier": dict(Counter(t.metadata.get("tier", "standard") for t in tasks)),
        "funnel": funnel_summary(tasks),
        "attack_tests": attack_summary(tasks),
        "oracle_self_verify_all": all(t.qc.get("oracle_self_verify") for t in tasks),
        "deterministic_qc_all": all(t.qc.get("passed") for t in tasks),
        "files": ["documents/*.md", "tasks.jsonl", "report.json"],
    }
    with open(os.path.join(args.out, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)

    print("\n=== Report ===")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
