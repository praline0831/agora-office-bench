"""Freeze the FULL AGORA corpus (9,643 real docs) into metadata + lazy doc store.

docs.jsonl here is metadata-only (no text); text is read on demand from
data/real_agora/docs/<source_file>.  Domain comes from the official manifest index
(R#### == manifest row, verified by slug match on 97% of sampled docs).
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone

from .common import ROOT, SMOKE_DOCS_DIR, sha256_file, write_jsonl

OUT = ROOT / "data" / "aca_full"
MANIFEST_PATH = ROOT / "data" / "real_agora" / "official" / "documents.manifest.jsonl"


def _title(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("<!--")]
    title = ""
    for ln in lines[:12]:
        if ln.startswith("# "):
            title = ln[2:].strip()
            break
    if not title:
        title = lines[0] if lines else ""
    title = re.sub(r"[*_`]", "", title).strip()
    title = re.split(r"\s*[|｜]\s*|——|\s+——\s+", title)[0].strip()
    return title[:42] or "untitled"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    man = [json.loads(l) for l in MANIFEST_PATH.read_text(encoding="utf-8").splitlines() if l.strip()]
    files = sorted(p for p in SMOKE_DOCS_DIR.iterdir() if p.name.endswith(".md"))
    rows = []
    for p in files:
        idx = int(p.name.split("_")[0][1:])
        domain = man[idx]["domain"] if idx < len(man) else "unknown"
        text = p.read_text(encoding="utf-8", errors="replace")
        cjk = len(re.findall(r"[\u4e00-\u9fff]", text)) / max(1, len(text))
        rows.append({
            "doc_id": "doc_" + p.name.split("_")[0],
            "source_file": p.name,
            "domain": domain,
            "language": "zh" if cjk > 0.10 else "en",
            "entity": _title(text),
            "n_chars": len(text),
            "source_sha256": sha256_file(p),
        })
    meta_path = OUT / "docs.jsonl"
    write_jsonl(meta_path, rows)
    from collections import Counter
    print("full freeze:", len(rows), "docs")
    print("  domains:", dict(Counter(r["domain"] for r in rows)))
    print("  languages:", dict(Counter(r["language"] for r in rows)))
    manifest = {
        "snapshot_id": "aca-full-v1",
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "n_docs": len(rows),
        "docs_sha256": sha256_file(meta_path),
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    for r in rows[:6]:
        print("  ", r["doc_id"], r["domain"][:18], r["language"], r["entity"][:40])


if __name__ == "__main__":
    main()
