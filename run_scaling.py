#!/usr/bin/env python
"""Scaling experiment: find the document-count boundary where a model stops
solving the 20 version_verdict tasks.

Design (single variable = number of documents):
  - same 20 questions, same model, same 22-turn budget
  - evidence docs are ALWAYS kept (otherwise tasks become unsolvable)
  - only the number of REAL haystack docs changes
  - evidence scattered, filenames anonymous

Scans from large to small; STOPS at the first scale where all 20 are correct.
9711 docs already measured in result_big_verdict_scatter20.json (5/20), so we
start from 4096 downward. To avoid mixing models in one curve, results and the
summary report are namespaced by a `--tag` (defaults to a slug of the model id).

Robustness:
  - a gateway failure (LLM error) is retried up to 3 times for that task; it is
    NOT counted as a wrong answer (that would corrupt the scaling curve)
  - every completed task is flushed to disk so an interruption never loses data
  - --resume skips scales already finished in this model's summary report

Model-agnostic: any OpenAI-compatible endpoint works. Fill `.env` (see
.env.example) with your own token and use:
    python run_scaling.py --llm custom --model <your-model-id> --tag <name>
Or override inline (no .env edit):
    python run_scaling.py --llm custom --model gpt-4o \\
        --base-url https://api.openai.com/v1 --api-key sk-... --tag gpt4o

Usage (resume a run after token top-up):
    python run_scaling.py --llm custom --model <id> --tag <name> --resume
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import time
from datetime import datetime
from pathlib import Path

import re

from pipeline.llm import make_llm
from pipeline import retrieval_big as RB
from run_agentic_big import run_task

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
REAL = DATA / "real_agora" / "docs"
SYNTH = DATA / "documents"


def model_slug(model: str) -> str:
    """URL-safe short tag from a model id, e.g. Qwen/Qwen3.8-27B -> qwen3.8-27b."""
    s = model.strip().split("/")[-1].lower()
    s = re.sub(r"[^a-z0-9._-]+", "-", s).strip("-")
    return s or "model"


def build_haystack(size: int, seed: int = 2026) -> Path:
    """Keep ALL evidence docs; fill the rest with real docs; scatter."""
    refs = set()
    for line in open(DATA / "tasks.jsonl", encoding="utf-8"):
        refs.update(json.loads(line).get("reference_files", []))
    ev = [SYNTH / (r + ".md") for r in sorted(refs)]
    ev = [p for p in ev if p.exists()]
    real = sorted(p for p in REAL.glob("*.md"))

    rng = random.Random(seed)
    rng.shuffle(real)
    n_real = min(size - len(ev), len(real))
    items = [(p, True) for p in ev] + [(p, False) for p in real[:n_real]]
    rng.shuffle(items)

    out = DATA / f"haystack_s{size}"
    out.mkdir(parents=True, exist_ok=True)
    # Force index rebuild without bulk-deleting the directory (safety guard).
    cache = out / "_big_index.json"
    if cache.exists():
        cache.unlink()
    for i, (src, is_ev) in enumerate(items):
        shutil.copy2(src, out / f"{'E' if is_ev else 'D'}{i:05d}.md")
    return out


def gateway_ok(llm: LLM) -> bool:
    """Cheap health probe so we don't run 20 tasks into a dead gateway."""
    try:
        r = llm.chat([{"role": "user", "content": "Reply with exactly: OK"}],
                     max_completion_tokens=32)
        return "OK" in r.upper()
    except Exception:
        return False


def run_scale(size, llm, tasks, args, index, anon_map, inv, hay, result_path) -> dict:
    results = []
    for i, t in enumerate(tasks, 1):
        r = None
        for attempt in range(1, 4):  # retry ONLY gateway faults
            if not gateway_ok(llm):
                print(f"  gateway down, wait 30s ({attempt}/3)", flush=True)
                time.sleep(30)
                continue
            try:
                r = run_task(llm, t, index, anon_map, inv, args.max_turns,
                             args.max_tokens, hay=hay)
                break
            except Exception as e:  # noqa: BLE001
                msg = str(e)[:120]
                print(f"  [{i}/20] gateway err attempt {attempt}: {msg}", flush=True)
                time.sleep(10 * attempt)
        if r is None:
            r = {"task_id": t["task_id"], "task_type": t["task_type"],
                 "domain": t["domain"], "gold": float(t["gold_answer"]),
                 "pred_number": None, "correct": False, "turns": 0,
                 "seconds": 0, "trace": [], "error": "gateway_failed_3x"}
        results.append(r)
        tag = "ERR" if r.get("error") else ("OK" if r["correct"] else "WRONG")
        print(f"[{i:2d}/{len(tasks)}] {r['task_id']} {tag:5s} turns={r['turns']:2d} "
              f"{r['seconds']}s", flush=True)
        # flush partial results after every task (namespaced by --tag)
        json.dump({"model": llm.cfg.model, "endpoint": args.llm, "base_url": llm.cfg.base_url,
                   "docs": size, "n": len(results), "max_turns": args.max_turns,
                   "setting": "agentic_big_anon_scatter", "results": results},
                  open(result_path, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        time.sleep(1.5)

    acc = sum(r["correct"] for r in results) / len(results)
    avg_turns = sum(r["turns"] for r in results) / len(results)
    exhausted = sum(1 for r in results if r.get("exhausted"))
    errors = sum(1 for r in results if r.get("error"))
    return {"docs": size, "n": len(results),
            "correct": sum(r["correct"] for r in results),
            "acc": round(acc, 4), "avg_turns": round(avg_turns, 2),
            "exhausted": exhausted, "gateway_errors": errors, "results": results}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="4096,2048,1024,512,256,128")
    ap.add_argument("--model", default="", help="model id (e.g. Qwen/Qwen3.8-27B, gpt-4o). "
                                               "Empty -> preset's default from .env")
    ap.add_argument("--llm", choices=["custom", "intern", "sensenova", "modelscope"],
                    default="custom", help="endpoint preset; 'custom' uses LLM_* in .env")
    ap.add_argument("--base-url", default="", help="override endpoint base URL (optional)")
    ap.add_argument("--api-key", default="", help="override API key (optional; prefer .env)")
    ap.add_argument("--tag", default="", help="result-file namespace; default = model slug. "
                                              "Use distinct tags for different models.")
    ap.add_argument("--tasks", default="hard_demo20.jsonl",
                    help="task file name under data/ (default: hard_demo20.jsonl)")
    ap.add_argument("--max-turns", type=int, default=22)
    ap.add_argument("--max-tokens", type=int, default=4096)
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    llm = make_llm(which=args.llm, model=args.model,
                   base_url=args.base_url, api_key=args.api_key)
    tag = args.tag or model_slug(llm.cfg.model)
    report_path = HERE / f"scaling_report_{tag}.json"

    tasks = [json.loads(l) for l in open(DATA / args.tasks, encoding="utf-8")]
    tasks = [t for t in tasks if t["task_type"] == "version_verdict"]
    if not tasks:
        raise SystemExit(f"no version_verdict tasks in data/{args.tasks}")
    print(f"model={llm.cfg.model}  endpoint={args.llm}  tag={tag}  tasks={len(tasks)}", flush=True)

    report = {"model": llm.cfg.model, "endpoint": args.llm, "base_url": llm.cfg.base_url,
              "n_tasks": len(tasks), "max_turns": args.max_turns,
              "protocol": "agentic_big_anon_scatter",
              "timestamp": datetime.now().isoformat(), "points": []}
    if args.resume and report_path.exists():
        report = json.load(open(report_path, encoding="utf-8"))
        report["model"] = llm.cfg.model
    done = {p["docs"] for p in report["points"]}

    for size in [int(s) for s in args.sizes.split(",")]:
        if size in done:
            print(f"=== scale={size} already done, skipping ===", flush=True)
            continue
        hay = build_haystack(size)
        print(f"\n=== scale={size} docs={len(list(hay.glob('*.md')))} ===", flush=True)
        index, anon_map, inv = RB.build_index(str(hay), anon=True)
        result_path = HERE / f"result_scaling_{tag}_{size}.json"
        point = run_scale(size, llm, tasks, args, index, anon_map, inv, str(hay), result_path)
        report["points"].append(point)
        json.dump(report, open(report_path, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        print(f">>> scale={size}: {point['correct']}/20 = {point['acc']:.1%}, "
              f"turns={point['avg_turns']:.1f}, exhausted={point['exhausted']}, "
              f"gw_err={point['gateway_errors']}", flush=True)
        if point["acc"] >= 1.0 and point["gateway_errors"] == 0:
            print(f"=== BOUNDARY: all {len(tasks)} correct at {size} docs; stop ===", flush=True)
            break

    print(f"\n=== scaling summary (tag={tag}) ===")
    for p in sorted(report["points"], key=lambda x: -x["docs"]):
        print(f"{p['docs']:>6d} docs  {p['correct']:>2d}/{len(tasks)}  {p['acc']:>6.1%}  "
              f"turns={p['avg_turns']:>5.1f}  exhausted={p['exhausted']}  "
              f"gw_err={p.get('gateway_errors', 0)}")
    print(f"report -> {report_path.name}")


if __name__ == "__main__":
    main()
