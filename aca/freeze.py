"""Stage 1 freeze: freeze a tiny real-archive snapshot for the smoke test.

Reads the flattened AGORA docs (data/real_agora/docs/<prefix>_*.md), writes:
  data/aca_smoke/docs.jsonl    one record per doc: id, domain, entity, language, sha256, text
  data/aca_smoke/manifest.json snapshot manifest (doc sha256s)
No rewriting of the document text: offsets in anchors are offsets into `text` exactly as stored.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .common import (
    OUT_DIR, SNAPSHOT_ID, find_doc_file, sha256_file, write_jsonl,
)
from .rules import SMOKE_DOCS


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    docs = []
    for spec in SMOKE_DOCS:
        path = find_doc_file(spec["prefix"])
        text = path.read_text(encoding="utf-8")
        first = next((ln.strip("# ").strip() for ln in text.splitlines() if ln.strip()), "")
        docs.append({
            "doc_id": spec["doc_id"],
            "source_file": path.name,
            "domain": spec["domain"],
            "entity": spec["entity"],
            "language": spec["language"],
            "title": first[:160],
            "n_chars": len(text),
            "source_sha256": sha256_file(path),
            "text": text,
        })
    docs_path = OUT_DIR / "docs.jsonl"
    write_jsonl(docs_path, docs)
    manifest = {
        "snapshot_id": SNAPSHOT_ID,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "n_docs": len(docs),
        "docs_sha256": sha256_file(docs_path),
        "files": {d["doc_id"]: d["source_sha256"] for d in docs},
    }
    (OUT_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"freeze: {len(docs)} docs -> {docs_path.relative_to(OUT_DIR.parents[0])}")
    for d in docs:
        print(f"  {d['doc_id']:<11} {d['domain']:<22} {d['n_chars']:>7} chars  {d['source_file'][:58]}")


if __name__ == "__main__":
    main()
