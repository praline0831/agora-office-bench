"""Mine facts over the FULL AGORA corpus (streaming, no text kept in memory)."""
from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from pathlib import Path

from .common import ROOT, SMOKE_DOCS_DIR, read_jsonl
from .mine_facts import dedupe, _regex_facts, extract_table_facts
from .rules import CUSTOM_FACTS, PROSE_RULES

OUT = ROOT / "data" / "aca_full"


def main() -> None:
    t0 = time.time()
    docs = read_jsonl(OUT / "docs.jsonl")
    prose_by_doc = defaultdict(list)
    for r in PROSE_RULES:
        prose_by_doc[r["doc_id"]].append(r)
    custom_by_doc = defaultdict(list)
    for r in CUSTOM_FACTS:
        custom_by_doc[r["doc_id"]].append(r)

    n_facts = 0
    src_count, dom_count = Counter(), Counter()
    skipped = []
    facts_path = OUT / "facts.jsonl"
    with facts_path.open("w", encoding="utf-8", newline="\n") as fh:
        for i, d in enumerate(docs, 1):
            try:
                text = (SMOKE_DOCS_DIR / d["source_file"]).read_text(encoding="utf-8", errors="replace")
            except Exception as e:  # noqa: BLE001
                skipped.append(f"{d['doc_id']}: {e}")
                continue
            doc = {"doc_id": d["doc_id"], "entity": d["entity"], "language": d["language"], "text": text}
            facts = extract_table_facts(doc)
            if d["doc_id"] in prose_by_doc:
                facts += _regex_facts(doc, prose_by_doc[d["doc_id"]], "prose", "P")
            if d["doc_id"] in custom_by_doc:
                facts += _regex_facts(doc, custom_by_doc[d["doc_id"]], "custom", "C")
            facts, _ = dedupe(facts)
            for f in facts:
                fh.write(json.dumps(f, ensure_ascii=False) + "\n")
                src_count[f["source"]] += 1
                dom_count[d["domain"]] += 1
            n_facts += len(facts)
            if i % 1000 == 0:
                print(f"  {i}/{len(docs)} docs, {n_facts} facts, {time.time()-t0:.0f}s", flush=True)
    stats = {
        "n_docs": len(docs), "n_facts": n_facts, "by_source": dict(src_count),
        "by_domain": dict(dom_count), "skipped": skipped[:50], "seconds": round(time.time() - t0, 1),
    }
    (OUT / "mine_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print("full mine done:", n_facts, "facts in", round(time.time() - t0, 1), "s")
    print("  by source:", dict(src_count))
    print("  by domain:", dict(dom_count))


if __name__ == "__main__":
    main()
