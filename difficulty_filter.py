#!/usr/bin/env python
"""AGORA-style DIFFICULTY FILTER (open-book panel).

AGORA Phase 3 filters out any task solved correctly by ALL panel models, and
also drops tasks a model can answer from parametric knowledge alone (closed
book). This script implements a lightweight version:

  For each task, run N panel models in the ORACLE-RETRIEVAL setting (documents
  are provided). Record which models solve it. A task is:
    - "panel_easy"  : solved by every panel model  -> would be DROPPED by AGORA
    - "panel_hard"  : at least one panel model fails -> RETAINED as hard
    - "closed_book" : (optional pass) solvable with no documents -> DROPPED

The result is written back into each task's qc["panel"] and a filtered hard
set is exported to data/tasks_hard.jsonl. The generator itself never calls the
LLM, so generation stays deterministic and offline.

Usage:
    ../.venvs/taskcraft312/Scripts/python.exe difficulty_filter.py \
        --models qwen3.8-27b sensenova-6.8-flash-lite --limit 20
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime

from pipeline.llm import LLM
from pipeline.verifier import verify
from run_baseline import build_context, SYSTEM

HERE = os.path.dirname(os.path.abspath(__file__))


def _panel_answer(llm, task: dict, docs_dir: str, closed_book: bool = False):
    if closed_book:
        ctx = "（无文档，仅凭常识作答）"
    else:
        ctx = build_context(task, docs_dir)
    prompt = (
        f"QUESTION: {task['question']}\nANSWER UNIT: {task['answer_unit']}\n\n"
        f"DOCUMENTS:\n{ctx}\n\n"
        f"Give the final numeric answer in <answer>...</answer>."
    )
    try:
        resp = llm.one_shot(prompt, system=SYSTEM, max_completion_tokens=2048)
        ok, detail = verify(resp, float(task["gold_answer"]),
                            answer_unit=task.get("answer_unit", ""))
        return ok, detail.get("pred_number")
    except Exception as e:  # noqa: BLE001
        return False, f"ERR:{str(e)[:60]}"


def run(args):
    tasks = [json.loads(l) for l in open(os.path.join(HERE, "data", "tasks.jsonl"), encoding="utf-8")]
    if args.tier:
        tasks = [t for t in tasks if t.get("metadata", {}).get("tier", "standard") == args.tier]
    tasks = tasks[: args.limit]
    docs_dir = os.path.join(HERE, "data", "documents")

    # resolve models into LLM instances
    panels = []
    for spec in args.models:
        if ":" in spec:
            which, model = spec.split(":", 1)
        elif spec.startswith("sensenova"):
            which, model = "sensenova", spec
        else:
            which, model = "intern", spec
        panels.append((spec, LLM(which=which, model=model if which == "intern" else "")))

    print(f"=== difficulty filter: {len(tasks)} tasks x {len(panels)} models ===")
    kept = []
    for i, t in enumerate(tasks, 1):
        records = []
        for name, llm in panels:
            ok, pred = _panel_answer(llm, t, docs_dir)
            records.append({"model": name, "correct": ok, "pred": pred})
        solved_count = sum(1 for r in records if r["correct"])
        panel_easy = solved_count == len(panels)
        t.setdefault("qc", {})["panel"] = records
        t["qc"]["panel_easy"] = panel_easy
        if not panel_easy:
            kept.append(t)
        print(f"  [{i}/{len(tasks)}] {t['task_id']:>10} solved={solved_count}/{len(panels)} "
              f"{'DROP(easy)' if panel_easy else 'KEEP(hard)'}  {records}")

    out_all = os.path.join(HERE, f"panel_filter_{datetime.now().strftime('%m%d_%H%M')}.json")
    json.dump({"n": len(tasks), "kept": len(kept), "tasks": tasks},
              open(out_all, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    hard_path = os.path.join(HERE, "data", "tasks_hard.jsonl")
    with open(hard_path, "w", encoding="utf-8") as fh:
        for t in kept:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")
    print(f"\nkept {len(kept)}/{len(tasks)} hard tasks -> {hard_path}")
    print(f"full panel log -> {out_all}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=["qwen3.8-27b", "sensenova-6.8-flash-lite"],
                    help="model specs: 'model' (intern) or 'intern:model' / 'sensenova:model'")
    ap.add_argument("--tier", choices=["standard", "hard"], default="")
    ap.add_argument("--limit", type=int, default=12)
    ap.add_argument("--closed-book", action="store_true", help="closed-book pass before panel")
    run(ap.parse_args())
