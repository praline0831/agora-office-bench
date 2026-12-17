#!/usr/bin/env python
"""AGORA-scale agentic baseline: agent explores a ~9700-doc haystack via
list/search/read tools to find our synthetic evidence and answer the question.

Protocol differences vs run_agentic.py (68 docs):
  - 9,711 docs, ~1.2GB, anonymous ids (no semantic filename navigation)
  - inverted-index search (fast), paginated list, windowed read
  - up to --max-turns interactions, then forced answer
  - measures both accuracy AND process cost (turns, seconds, tool calls)
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime

from pipeline.llm import make_llm
from pipeline.verifier import verify
from pipeline import retrieval_big as RB

HERE = os.path.dirname(os.path.abspath(__file__))
HAY = os.path.join(HERE, "data", "haystack")


def build_prompt(task: dict) -> str:
    units = task.get("answer_unit", "")
    return (
        f"QUESTION: {task['question']}\n"
        f"ANSWER UNIT: {units}\n\n"
        "Explore the archive with list/search/read actions. When confident, "
        "submit the final number via {\"action\":\"answer\",\"value\":NUMBER}."
    )


def run_task(llm, task, index, anon_map, inv, max_turns, max_tokens, hay=HAY):
    prompt = build_prompt(task)
    messages = [
        {"role": "system", "content": RB.AGENT_SYSTEM_BIG},
        {"role": "user", "content": prompt},
    ]
    trace = []
    t0 = time.time()
    for turn in range(1, max_turns + 1):
        resp = llm.chat(messages, max_completion_tokens=max_tokens)
        action = RB.parse_action(resp)
        act = action.get("action")
        if act == "search":
            obs = RB.tool_search(hay, action.get("q", ""), anon_map, inv, index)
        elif act == "read":
            obs = RB.tool_read(hay, action.get("doc_id", ""), anon_map,
                               int(action.get("offset", 0)))
        elif act == "list":
            obs = RB.tool_list(index, int(action.get("page", 0)))
        elif act == "answer":
            answer_raw = str(action.get("value", ""))
            pred_wrapped = f"<answer>{answer_raw}</answer>"
            ok, detail = verify(pred_wrapped, float(task["gold_answer"]),
                                answer_unit=task.get("answer_unit", ""))
            trace.append({"turn": turn, "action": action, "resp_preview": resp[:300]})
            seconds = time.time() - t0
            return {
                "task_id": task["task_id"], "task_type": task["task_type"],
                "domain": task["domain"], "gold": float(task["gold_answer"]),
                "pred_number": detail.get("pred_number"), "correct": bool(ok),
                "turns": len(trace), "seconds": round(seconds, 1), "trace": trace,
            }
        else:
            obs = "Invalid action. Output one JSON action: list/search/read/answer."
        trace.append({"turn": turn, "action": action, "obs_len": len(obs),
                      "obs_preview": obs[:300]})
        messages.append({"role": "assistant", "content": resp})
        messages.append({"role": "user", "content": f"OBSERVATION:\n{obs[:8000]}"})
    seconds = time.time() - t0
    return {
        "task_id": task["task_id"], "task_type": task["task_type"],
        "domain": task["domain"], "gold": float(task["gold_answer"]),
        "pred_number": None, "correct": False, "turns": len(trace),
        "seconds": round(seconds, 1), "trace": trace, "exhausted": True,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="", help="model id; empty -> preset default from .env")
    ap.add_argument("--llm", choices=["custom", "intern", "sensenova", "modelscope"],
                    default="custom", help="endpoint preset; 'custom' uses LLM_* in .env")
    ap.add_argument("--base-url", default="", help="override endpoint base URL (optional)")
    ap.add_argument("--api-key", default="", help="override API key (optional; prefer .env)")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--type", default="")
    ap.add_argument("--tier", default="")
    ap.add_argument("--max-turns", type=int, default=30)
    ap.add_argument("--max-tokens", type=int, default=4096)
    ap.add_argument("--rebuild-index", action="store_true")
    ap.add_argument("--haystack", default="haystack", help="dir name under data/")
    ap.add_argument("--tasks", default="tasks.jsonl",
                    help="task file name under data/ (default: tasks.jsonl)")
    ap.add_argument("--out", default="", help="result file name (default: auto)")
    args = ap.parse_args()

    hay = os.path.join(HERE, "data", args.haystack)
    print(f"[big] building index from {args.haystack} (first run caches to disk)...")
    index, anon_map, inv = RB.build_index(hay, anon=True, rebuild=args.rebuild_index)
    print(f"[big] docs={len(index)} indexed tokens={len(inv)}")

    tasks = [json.loads(l) for l in open(os.path.join(HERE, "data", args.tasks), encoding="utf-8")]
    if args.type:
        tasks = [t for t in tasks if t["task_type"] == args.type]
    if args.tier:
        tasks = [t for t in tasks
                 if t.get("metadata", {}).get("tier", "standard") == args.tier]
    tasks = tasks[: args.limit]

    llm = make_llm(which=args.llm, model=args.model,
                   base_url=args.base_url, api_key=args.api_key)
    print(f"[model] {llm.cfg.model} @ {llm.cfg.base_url}")
    results = []
    for i, t in enumerate(tasks, 1):
        try:
            r = run_task(llm, t, index, anon_map, inv, args.max_turns, args.max_tokens, hay=hay)
        except Exception as e:  # noqa: BLE001 - keep the batch alive on gateway errors
            r = {"task_id": t["task_id"], "task_type": t["task_type"],
                 "domain": t["domain"], "gold": float(t["gold_answer"]),
                 "pred_number": None, "correct": False, "turns": 0,
                 "seconds": 0, "trace": [], "error": str(e)[:200]}
        results.append(r)
        tag = r.get("error", "")[:30] if r.get("error") else ("OK" if r["correct"] else "WRONG")
        print(f"[{i}/{len(tasks)}] {r['task_id']} {r['task_type']:16} "
              f"gold={r['gold']:.4g} pred={r['pred_number']} "
              f"{tag} turns={r['turns']} {r['seconds']}s")
        time.sleep(2.0)  # be gentle with req/min limits

    acc = sum(r["correct"] for r in results) / len(results) if results else 0
    out = {
        "model": llm.cfg.model, "endpoint": args.llm, "base_url": llm.cfg.base_url,
        "n": len(results), "acc": round(acc, 4),
        "setting": "agentic_big_anon", "docs": len(index), "max_turns": args.max_turns,
        "timestamp": datetime.now().isoformat(), "results": results,
    }
    fn = args.out or (
        f"result_big_{args.haystack}_{args.model}_{datetime.now().strftime('%m%d_%H%M')}.json"
    )
    json.dump(out, open(os.path.join(HERE, fn), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n=== acc={acc:.1%} ({sum(r['correct'] for r in results)}/{len(results)}) -> {fn} ===")


if __name__ == "__main__":
    main()
