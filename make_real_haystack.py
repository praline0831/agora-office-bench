#!/usr/bin/env python
"""Assemble the full-scale archive: 9,643 REAL AGORA docs + our synthetic
FactStore evidence docs. Tasks/answers stay ours (gold guaranteed by
construction); the real docs act as a massive haystack that makes retrieval the
bottleneck -- exactly AGORA's core difficulty at paper scale.

Output: data/haystack/  (all .md flat), plus manifest mapping task->evidence ids.
"""
from __future__ import annotations

import json
import os
import random
import shutil
from pathlib import Path

import argparse

HERE = Path(__file__).resolve().parent
REAL = HERE / "data" / "real_agora" / "docs"
SYNTH = HERE / "data" / "documents"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="haystack", help="output dir name under data/")
    ap.add_argument("--scatter", action="store_true",
                    help="randomly interleave evidence docs among real docs so "
                         "they are NOT clustered at the front")
    args = ap.parse_args()
    OUT = HERE / "data" / args.out
    rng = random.Random(2026)

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    # collect (source_path, logical_ref, is_evidence) triples
    items = []
    n_real = 0
    for fn in sorted(os.listdir(REAL)):
        if fn.endswith(".md"):
            items.append((REAL / fn, "real", False))
            n_real += 1

    refs = set()
    for line in open(HERE / "data" / "tasks.jsonl", encoding="utf-8"):
        t = json.loads(line)
        refs.update(t.get("reference_files", []))
    ev_map: dict = {}
    n_ev = 0
    for ref in sorted(refs):
        src = SYNTH / (ref + ".md")
        if src.exists():
            items.append((src, ref, True))
            n_ev += 1

    n_extra = 0
    for fn in sorted(os.listdir(SYNTH)):
        if not fn.endswith(".md"):
            continue
        stem = fn[:-3]
        if stem.startswith("_") or stem in refs:
            continue
        items.append((SYNTH / fn, "extra", False))
        n_extra += 1

    if args.scatter:
        rng.shuffle(items)

    # uniform names; retrieval_big assigns anonymous ids by sorted filename, so
    # scatter is reflected in physical order -> anonymous ids are unpredictable.
    for i, (src, logical, is_ev) in enumerate(items):
        prefix = "E" if is_ev else "D"
        dst = OUT / f"{prefix}{i:05d}.md"
        shutil.copy2(src, dst)
        if is_ev:
            ev_map[logical] = dst.stem

    json.dump({"real_docs": n_real, "evidence_docs": n_ev, "extra_synth": n_extra,
               "scatter": args.scatter, "ev_map": ev_map},
              open(OUT / "_manifest.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)

    print(f"haystack[{args.out}] assembled: real={n_real} evidence={n_ev} "
          f"extra_synth={n_extra} scatter={args.scatter} total={len(items)}")


if __name__ == "__main__":
    main()
