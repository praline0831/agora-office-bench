#!/usr/bin/env python
"""Inspect the downloaded REAL AGORA corpus before wiring it into the pipeline.

Run this right after fetch_agora.py. It reports:
  - how many documents, total tokens (approx), per-domain breakdown
  - file formats (md / pdf / xlsx / csv)
  - a few sample headings so we can decide how to mix our synthetic evidence
    documents into the real haystack
  - manifest structure (fields) for later indexing

No token needed; operates entirely on locally cached files.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path

from huggingface_hub import hf_hub_download

HERE = Path(__file__).resolve().parent
CACHE = Path.home() / ".cache" / "huggingface" / "hub"


def locate(filename: str) -> Path | None:
    """Find a file either in data/real_agora/ or in the HF hub cache."""
    local = HERE / "data" / "real_agora" / filename
    if local.exists():
        return local
    token = os.getenv("HF_TOKEN", "")
    try:
        return Path(hf_hub_download(
            repo_id="KYLN24/Agora", filename=filename,
            repo_type="dataset", token=token or None,
        ))
    except Exception:  # noqa: BLE001
        return None


def main() -> None:
    manifest = locate("documents.manifest.jsonl")
    zipf = locate("documents.zip")

    print("=== cached files ===")
    print(f"  manifest: {manifest}")
    print(f"  zip     : {zipf}")

    if manifest:
        rows = []
        with open(manifest, encoding="utf-8") as fh:
            for i, line in enumerate(fh):
                if i >= 5 and len(rows) >= 3:
                    break
                try:
                    rows.append(json.loads(line))
                except Exception:  # noqa: BLE001
                    pass
        print(f"\n=== manifest sample ({len(rows)} rows) ===")
        for r in rows[:3]:
            print("  keys:", list(r.keys()))
            print("  ", {k: (str(v)[:80]) for k, v in r.items()})

    if zipf:
        import zipfile
        with zipfile.ZipFile(zipf) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
        print(f"\n=== documents.zip: {len(names)} entries ===")
        ext = Counter(Path(n).suffix.lower() for n in names)
        print("  by extension:", dict(ext))
        print("  first 12 paths:")
        for n in names[:12]:
            print("   ", n)
        # Per-domain guess from top-level directory
        top = Counter(n.split("/")[0] for n in names if "/" in n)
        print("  by top-level dir:", dict(top.most_common(12)))

        # Approx token count from markdown files (sample 200)
        total_bytes = sum(z.getinfo(n).file_size for n in names
                          if n.lower().endswith((".md", ".txt")))
        print(f"  total md/txt bytes: {total_bytes/1e6:.1f} MB "
              f"(~{total_bytes/4/1e6:.1f}M tokens rough)")
    else:
        print("\n(no zip cached yet -- run fetch_agora.py after authorization)")


if __name__ == "__main__":
    main()
