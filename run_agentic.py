#!/usr/bin/env python
"""Agentic baseline: multi-turn tool-use over the archive (AGORA-style).

The model does NOT receive the documents up front. Each turn it emits one JSON
action (list / read / search / answer); the harness executes it and returns the
observation. Final answer is scored by the deterministic verifier.

Usage:
    ../.venvs/taskcraft312/Scripts/python.exe run_agentic.py --model qwen3.8-27b --limit 10
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime

from pipeline.llm import make_llm
from pipeline.verifier import verify
from pipeline.retrieval import (
    AGENT_SYSTEM, build_index, parse_action, tool_read, tool_search,
)

HERE = os.path.dirname(os.path.abspath(__file__))


def run_task(llm, task: dict, index, anon_map: dict, docs_dir: str, max_turns: int, max_tokens: int):
    index_text = "\n".join(
        f"{d['doc_id']} | {d['title']} | {','.join(d['tags'])} | {d['preview']}"
        for d in index
    )
    history = [
        {"role": "system", "content": AGENT_SYSTEM},
        {"role": "user", "content": (
            f"QUESTION: {task['question']}\nANSWER UNIT: {task['answer_unit']}\n\n"
            f"DOCUMENT INDEX (id | title | tags | preview):\n{index_text}\n\n"
            f"Start exploring. Output one JSON action."
        )},
    ]
    trace = []
    t0 = time.time()
    for turn in range(max_turns):
        try:
            resp = llm.chat(history, max_completion_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            return False, {"trace": trace, "error": str(e)[:120], "seconds": round(time.time()-t0,1)}
        action = parse_action(resp)
        act = action.get("action")

        if act == "answer":
            value = str(action.get("value", ""))
            pred = f"<answer>{value}</answer>"
            ok, detail = verify(pred, float(task["gold_answer"]),
                                answer_unit=task.get("answer_unit", ""))
            trace.append({"turn": turn, "action": action, "resp_preview": resp[:300]})
            return ok, {"trace": trace, "pred_number": detail["pred_number"],
                        "seconds": round(time.time()-t0,1)}
        elif act == "list":
            obs = index_text
        elif act == "read":
            obs = tool_read(docs_dir, action.get("doc_id", ""), anon_map)
        elif act == "search":
            obs = tool_search(docs_dir, action.get("q", ""), index, anon_map)
        else:
            obs = "INVALID ACTION. Output one JSON action: list / read / search / answer."

        trace.append({"turn": turn, "action": action, "obs_len": len(obs),
                      "obs_preview": obs[:300]})
        history.append({"role": "assistant", "content": resp})
        history.append({"role": "user", "content": f"OBSERVATION:\n{obs[:6000]}\n\nNext JSON action:"})
    return False, {"trace": trace, "error": "max_turns_exceeded", "seconds": round(time.time()-t0,1)}


def run(args):
    docs_dir = args.docs_dir
    index, anon_map = build_index(docs_dir, anon=args.anon)
    tasks = [json.loads(l) for l in open(os.path.join(HERE, "data", args.tasks), encoding="utf-8")]
    if args.type:
        tasks = [t for t in tasks if t["task_type"] == args.type]
    if args.tier:
        tasks = [t for t in tasks if t.get("metadata", {}).get("tier", "standard") == args.tier]
    tasks = tasks[: args.limit]

    llm = make_llm(which=args.llm, model=args.model,
                   base_url=args.base_url, api_key=args.api_key)
    max_tokens = args.max_tokens or (2048 if args.model else 256)
    correct = 0
    results = []
    print(f"=== agentic llm={args.llm} model={llm.cfg.model} n={len(tasks)} max_turns={args.max_turns} ===")
    print(f"    archive docs={len(index)}")
    for i, t in enumerate(tasks, 1):
        ok, info = run_task(llm, t, index, anon_map, docs_dir, args.max_turns, max_tokens)
        correct += ok
        results.append({
            "task_id": t["task_id"], "task_type": t["task_type"], "domain": t["domain"],
            "gold": t["gold_answer"], "correct": ok,
            "pred_number": info.get("pred_number"),
            "turns": len(info.get("trace", [])),
            "seconds": info.get("seconds"),
            "error": info.get("error"),
            "trace": info.get("trace", []),
        })
        mark = "OK " if ok else "BAD"
        print(f"  [{i}/{len(tasks)}] {mark} {t['task_id']:>10} {t['task_type']:<13} "
              f"gold={t['gold_answer']:<12} pred={info.get('pred_number')} "
              f"turns={len(info.get('trace',[]))} ({info.get('seconds')}s)")

    acc = correct / len(tasks) if tasks else 0.0
    print(f"\n=== agentic accuracy {correct}/{len(tasks)} = {acc:.1%} ===")
    out = os.path.join(HERE, f"agentic_{args.llm}_{datetime.now().strftime('%m%d_%H%M')}.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"model": llm.cfg.model, "acc": acc, "n": len(tasks),
                   "max_turns": args.max_turns, "results": results}, fh, ensure_ascii=False, indent=2)
    print(f"saved -> {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", choices=["custom", "intern", "sensenova", "modelscope"],
                    default="custom", help="endpoint preset; 'custom' uses LLM_* in .env")
    ap.add_argument("--model", default="", help="model id; empty -> preset default from .env")
    ap.add_argument("--base-url", default="", help="override endpoint base URL (optional)")
    ap.add_argument("--api-key", default="", help="override API key (optional; prefer .env)")
    ap.add_argument("--max-tokens", type=int, default=0)
    ap.add_argument("--max-turns", type=int, default=8)
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--type", default="", help="filter by task_type")
    ap.add_argument("--tier", choices=["standard", "hard"], default="", help="filter by difficulty tier")
    ap.add_argument("--anon", action="store_true", help="anonymize doc ids/titles (obfuscation)")
    ap.add_argument("--tasks", default="tasks.jsonl",
                    help="task file name under data/ (default: tasks.jsonl)")
    ap.add_argument("--docs-dir", default=os.path.join(HERE, "data", "documents"),
                    help="document archive directory (default: data/documents)")
    run(ap.parse_args())
