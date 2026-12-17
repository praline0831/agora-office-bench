#!/usr/bin/env python
"""Baseline runner: agent answers archive-grounded questions using ONLY documents.

Protocol (lightweight AGORA):
  - agent sees the question + the list of document paths, NOT the gold answer
  - agent gets a simple tool loop: it can ask to read/search any document
    (here implemented as a retrieve-then-answer single pass to keep it cheap)
  - final answer must be inside <answer>...</answer>
  - scored by the deterministic verifier

Usage:
    ../.venvs/taskcraft312/Scripts/python.exe run_baseline.py --llm intern --limit 10
    ../.venvs/taskcraft312/Scripts/python.exe run_baseline.py --llm sensenova --limit 10
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from datetime import datetime

from pipeline.llm import make_llm
from pipeline.verifier import verify

HERE = os.path.dirname(os.path.abspath(__file__))

SYSTEM = (
    "You are an agent answering questions over an archive of workplace documents. "
    "Relevant document contents are provided below. Read them carefully, reconcile "
    "different units/period labels across documents, do the arithmetic, and give a "
    "single numeric answer. Output ONLY one line: <answer>NUMBER</answer>. "
    "Do not include explanation. Never guess if the documents do not contain the fact."
)


def build_context(task: dict, docs_dir: str, noise: int = 0, seed: int = 0) -> str:
    """Build the document context the agent sees.

    noise=0 : oracle retrieval (only relevant docs) -- easy, for sanity checks.
    noise>0 : mix in N irrelevant distractor docs (needle-in-haystack), and
              SHUFFLE everything so the model must find evidence itself.
    """
    import random
    parts = []
    ref_paths = set()
    for ref in task["reference_files"]:
        path = os.path.join(docs_dir, ref + ".md")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                parts.append((ref, fh.read()))
                ref_paths.add(ref)
    # sibling table docs of the same domain
    domain = task["domain"]
    for fn in sorted(os.listdir(docs_dir)):
        if fn.startswith(domain + "_table_") and fn.endswith(".md"):
            rid = fn[:-3]
            if rid not in ref_paths:
                with open(os.path.join(docs_dir, fn), encoding="utf-8") as fh:
                    parts.append((rid, fh.read()))
    # distractors
    if noise > 0:
        rng = random.Random(seed)
        noise_files = [f for f in os.listdir(docs_dir) if f.startswith("noise_") and f.endswith(".md")]
        rng.shuffle(noise_files)
        for fn in noise_files[:noise]:
            with open(os.path.join(docs_dir, fn), encoding="utf-8") as fh:
                parts.append((fn[:-3], fh.read()))
    rng = random.Random(seed + 1)
    rng.shuffle(parts)
    return "\n\n".join(f"--- {name} ---\n{text}" for name, text in parts)


def run(args):
    docs_dir = os.path.join(HERE, "data", "documents")
    tasks = [json.loads(l) for l in open(os.path.join(HERE, "data", "tasks.jsonl"), encoding="utf-8")]
    if args.type:
        tasks = [t for t in tasks if t["task_type"] == args.type]
    tasks = tasks[: args.limit]

    llm = make_llm(which=args.llm, model=args.model,
                   base_url=args.base_url, api_key=args.api_key)
    # reasoning models (custom --model) need room to think and emit <answer>;
    # small non-reasoning defaults (Sage/SenseNova) are fine with 64.
    max_tokens = args.max_tokens or (4096 if args.model else 64)
    results = []
    correct = 0
    print(f"=== baseline llm={args.llm} model={llm.cfg.model} n={len(tasks)} ===")
    for i, t in enumerate(tasks, 1):
        ctx = build_context(t, docs_dir, noise=args.noise, seed=i + args.seed)
        prompt = (
            f"QUESTION: {t['question']}\nANSWER UNIT: {t['answer_unit']}\n\n"
            f"DOCUMENTS:\n{ctx}\n\n"
            f"Give the final numeric answer in <answer>...</answer>."
        )
        t0 = time.time()
        try:
            resp = llm.one_shot(prompt, system=SYSTEM, max_completion_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            resp = ""
            print(f"  [{i}/{len(tasks)}] {t['task_id']} LLM ERROR {str(e)[:80]}")
        ok, detail = verify(resp, float(t["gold_answer"]),
                            answer_unit=t.get("answer_unit", ""))
        correct += ok
        sec = time.time() - t0
        results.append({
            "task_id": t["task_id"],
            "task_type": t["task_type"],
            "domain": t["domain"],
            "gold": t["gold_answer"],
            "unit": t["answer_unit"],
            "response": resp[:200],
            "pred_number": detail["pred_number"],
            "correct": ok,
            "seconds": round(sec, 2),
        })
        mark = "OK " if ok else "BAD"
        print(f"  [{i}/{len(tasks)}] {mark} {t['task_id']:>10} {t['task_type']:<13} "
              f"gold={t['gold_answer']:<12} pred={detail['pred_number']} ({sec:.1f}s)")

    acc = correct / len(tasks) if tasks else 0.0
    print(f"\n=== accuracy {correct}/{len(tasks)} = {acc:.1%} ===")
    out = os.path.join(HERE, f"baseline_{args.llm}_{datetime.now().strftime('%m%d_%H%M')}.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"model": llm.cfg.model, "acc": acc, "n": len(tasks), "results": results},
                  fh, ensure_ascii=False, indent=2)
    print(f"saved -> {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", choices=["custom", "intern", "sensenova", "modelscope"],
                    default="custom", help="endpoint preset; 'custom' uses LLM_* in .env")
    ap.add_argument("--base-url", default="", help="override endpoint base URL (optional)")
    ap.add_argument("--api-key", default="", help="override API key (optional; prefer .env)")
    ap.add_argument("--model", default="", help="override model id, e.g. qwen3.8-27b")
    ap.add_argument("--max-tokens", type=int, default=0, help="completion budget (0=auto)")
    ap.add_argument("--noise", type=int, default=0, help="mix in N distractor docs (haystack)")
    ap.add_argument("--seed", type=int, default=0, help="noise shuffle seed")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--type", default="", help="filter by task_type")
    run(ap.parse_args())
