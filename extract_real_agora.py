#!/usr/bin/env python
"""Flatten the downloaded AGORA documents.zip into data/real_agora/docs/.

The official archive stores docs at depth ~300 chars:
    documents/<Domain>/<long title>.md
Windows hit MAX_PATH on those paths, so we flatten to short ASCII names:
    R00000_<slug60>.md
This matches the layout used to build the shipped haystacks.

Run this ONCE after fetch_agora.py, before make_real_haystack.py / run_scaling.py.
No token needed; it reads the zip from the HF cache (or data/real_agora/).
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

from huggingface_hub import hf_hub_download

HERE = Path(__file__).resolve().parent
OUT = HERE / "data" / "real_agora" / "docs"


def locate_zip() -> Path:
    local = HERE / "data" / "real_agora" / "documents.zip"
    if local.exists():
        return local
    return Path(hf_hub_download(
        repo_id="KYLN24/Agora", filename="documents.zip", repo_type="dataset",
        token=None,  # already cached after fetch_agora.py; no token needed for cache hit
    ))


def slug(name: str, limit: int = 60) -> str:
    # drop extension, transliterate to ASCII-ish, collapse separators
    s = name.rsplit(".", 1)[0]
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")
    return s[:limit] or "doc"


def main() -> None:
    zip_path = locate_zip()
    print(f"zip: {zip_path}")
    OUT.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        # zip native order is deterministic and matches the shipped docs' R#### ids
        names = [n for n in z.namelist()
                 if not n.endswith("/") and n.lower().endswith((".md", ".txt"))]
        print(f"entries: {len(names)}")
        for i, n in enumerate(names):
            dst = OUT / f"R{i:05d}_{slug(n.rsplit('/', 1)[-1])}.md"
            with z.open(n) as src, open(dst, "wb") as fh:
                fh.write(src.read())
    print(f"extracted {len(names)} docs -> {OUT}")


if __name__ == "__main__":
    main()
