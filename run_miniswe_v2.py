#!/usr/bin/env python
"""mini-swe-agent (bash-only) small-library runner for benchmark v2.

Each task gets a fresh working directory containing an anonymized copy of the
v2 archive (66 markdown docs; _facts_v2.json is NOT copied). Every bash command
the model issues runs inside bubblewrap:
  - minimal read-only root (only /usr, /etc, /dev, /proc)
  - only the task workdir is bind-mounted (writable)
  - network namespace unshared (no internet)
  - environment cleared (no API keys visible)

Submission protocol: the agent finishes by running
  echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; echo '<answer>NUMBER</answer>'
which mini-swe-agent captures as `submission`; we then score it with the same
deterministic verifier (pipeline.verifier.verify_task).

Usage:
  python run_miniswe_v2.py --tasks benchmark_v2_50.jsonl --limit 50 \
      --model qwen3.8-27b --out miniswe_v2_qwen.json
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shlex
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(HERE / ".env")

from minisweagent.agents.default import DefaultAgent  # noqa: E402
from minisweagent.environments.local import LocalEnvironment  # noqa: E402
from minisweagent.models.litellm_model import LitellmModel  # noqa: E402
from pipeline.verifier import verify_task  # noqa: E402

SYSTEM_TEMPLATE = (
    "You are an assistant exploring a local archive of workplace documents to answer a question.\n"
    "You interact only through bash commands.\n"
    "The archive's Markdown documents are in the current working directory. "
    "Use `ls`, `grep -rn`, `cat`, etc. to locate evidence; read the archive's policy notes carefully "
    "when different documents disagree.\n"
    "When you are confident, submit the final numeric answer by running this exact command:\n"
    "    echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; echo '<answer>NUMBER</answer>'\n"
    "where NUMBER is a plain number (no units). Only use this submit command when you are done.\n"
)
INSTANCE_TEMPLATE = (
    "QUESTION: {{ task }}\n\n"
    "Work in the current directory (the archive). Explore with bash, compute the answer, then submit."
)


class BwrapEnvironment(LocalEnvironment):
    """LocalEnvironment restricted by bubblewrap (no network, clean env, minimal fs)."""

    def execute(self, action: dict, cwd: str = "", *, timeout=None):
        cmd = action.get("command", "")
        wd = cwd or self.config.cwd or os.getcwd()
        b = [
            "bwrap", "--tmpfs", "/",
            "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc",
            "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin",
            "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
            "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--bind", wd, wd, "--chdir", wd,
            "--unshare-net", "--die-with-parent",
            "--clearenv",
            "--setenv", "PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8", "--setenv", "LC_ALL", "C.UTF-8",
            "bash", "-c", cmd,
        ]
        wrapped = " ".join(shlex.quote(x) for x in b)
        return super().execute({"command": wrapped}, cwd=wd, timeout=timeout)


def make_anon_archive(src_dir: Path, dst_dir: Path, seed: int = 12345) -> None:
    files = sorted(p for p in src_dir.iterdir() if p.suffix == ".md")
    order = files[:]
    random.Random(seed).shuffle(order)
    dst_dir.mkdir(parents=True, exist_ok=True)
    for i, p in enumerate(order):
        shutil.copy2(p, dst_dir / f"doc_{i:04d}.md")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", default="benchmark_v2_50.jsonl", help="task file under data/")
    ap.add_argument("--docs", default="documents_v2", help="docs dir under data/")
    ap.add_argument("--workdir", default="swe_work_v2", help="per-task workdir root under data/")
    ap.add_argument("--traj-dir", default="swe_traj_v2", help="trajectory dir under HERE")
    ap.add_argument("--out", default="miniswe_v2_results.json", help="summary json under HERE")
    ap.add_argument("--model", default="qwen3.8-27b")
    ap.add_argument("--step-limit", type=int, default=22)
    ap.add_argument("--timeout", type=int, default=60, help="per-command timeout seconds")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--max-input-chars", type=int, default=0)
    args = ap.parse_args()

    tasks = [json.loads(l) for l in open(HERE / "data" / args.tasks, encoding="utf-8") if l.strip()]
    tasks = tasks[: args.limit]

    base = os.getenv("INTERN_BASE")
    key = os.getenv("INTERN_KEY")
    if not base or not key:
        raise SystemExit("INTERN_BASE / INTERN_KEY missing in .env")

    model = LitellmModel(
        model_name=f"openai/{args.model}",
        model_kwargs={"api_base": base, "api_key": key, "max_tokens": 2048},
        cost_tracking="ignore_errors",
    )

    src_docs = HERE / "data" / args.docs
    work_root = HERE / "data" / args.workdir
    traj_dir = HERE / args.traj_dir
    traj_dir.mkdir(parents=True, exist_ok=True)
    # single anonymized copy of the archive, reused for each task's workdir
    proto = HERE / "data" / "_swe_anon_archive"
    if proto.exists():
        shutil.rmtree(proto)
    make_anon_archive(src_docs, proto, seed=12345)

    out_path = HERE / args.out
    results = []
    correct = 0
    print(f"=== mini-swe-agent runner: model={args.model} n={len(tasks)} step_limit={args.step_limit} ===", flush=True)

    for i, t in enumerate(tasks, 1):
        wd = work_root / t["task_id"]
        if wd.exists():
            shutil.rmtree(wd)
        shutil.copytree(proto, wd)
        env = BwrapEnvironment(cwd=str(wd), timeout=args.timeout)
        agent = DefaultAgent(
            model, env,
            system_template=SYSTEM_TEMPLATE,
            instance_template=INSTANCE_TEMPLATE,
            step_limit=args.step_limit,
            cost_limit=0,
            output_path=traj_dir / f"{t['task_id']}.json",
        )
        t0 = time.time()
        err = None
        try:
            res = agent.run(task=t["question"])
            exit_status = res.get("exit_status", "") if isinstance(res, dict) else ""
            submission = res.get("submission", "") if isinstance(res, dict) else ""
        except Exception as e:  # noqa: BLE001
            exit_status, submission, err = "Exception", "", f"{type(e).__name__}: {e}"
            res = {}
        ok, detail = verify_task(submission or "", t)
        correct += int(bool(ok))
        secs = round(time.time() - t0, 1)
        row = {
            "task_id": t["task_id"], "task_type": t["task_type"], "domain": t["domain"],
            "gold": t["gold_answer"], "pred_number": detail.get("pred_number"),
            "correct": bool(ok), "exit_status": exit_status,
            "turns": agent.n_calls, "seconds": secs,
            "submission": (submission or "")[:300], "error": err,
        }
        results.append(row)
        print(f"[{i:2d}/{len(tasks)}] {t['task_id']} {t['task_type']:16s} "
              f"gold={t['gold_answer']} pred={row['pred_number']} "
              f"{'OK' if ok else 'BAD'} exit={exit_status} turns={row['turns']} {secs}s"
              + (f" ERR={err[:80]}" if err else ""), flush=True)
        json.dump({"model": args.model, "harness": "minisweagent-2.4.6-bwrap",
                   "n": len(results), "acc": correct / len(results), "results": results},
                  open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        try:
            shutil.rmtree(wd)
        except OSError:
            pass

    print(f"\n=== accuracy {correct}/{len(results)} = {correct/len(results):.1%} ===", flush=True)
    print(f"saved -> {out_path}", flush=True)


if __name__ == "__main__":
    main()
