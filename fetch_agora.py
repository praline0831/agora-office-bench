#!/usr/bin/env python
"""Fetch the REAL AGORA document archive from HuggingFace (gated dataset).

The dataset KYLN24/Agora is public but gated ('auto'): you must log in to your
HuggingFace account and click "Agree and access repository" once, then supply a
read token. This script NEVER hard-codes a token. It reads it from, in order:

  1. environment variable HF_TOKEN (recommended)
  2. ~/.cache/huggingface/token  (written by `hf auth login`)
  3. agora_lite/.env key HF_TOKEN

What it downloads (all public once gated access is granted):
  - documents.zip            (~324 MB, 9,664 real workplace documents)
  - documents.manifest.jsonl (~3 MB, manifest of the documents)
  - tasks/*.jsonl            (362 gold tasks / 8 domains; for reference only)

Usage:
  HF_TOKEN=hf_xxx ../.venvs/taskcraft312/Scripts/python.exe fetch_agora.py
  # or after `hf auth login`:
  ../.venvs/taskcraft312/Scripts/python.exe fetch_agora.py

Mirror: set HF_ENDPOINT=https://hf-mirror.com if huggingface.co is unreachable.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "data" / "real_agora"


def resolve_token() -> str:
    tok = os.getenv("HF_TOKEN", "").strip()
    if tok:
        return tok
    for p in [Path.home() / ".cache" / "huggingface" / "token",
              Path.home() / ".huggingface" / "token",
              HERE / ".env"]:
        if not p.exists():
            continue
        if p.name == ".env":
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.startswith("HF_TOKEN="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        else:
            t = p.read_text(encoding="utf-8").strip()
            if t:
                return t
    return ""


def main() -> None:
    from huggingface_hub import hf_hub_download

    token = resolve_token()
    if not token:
        print("ERROR: no HF token found. Do ONE of the following:")
        print("  1) set env var:  HF_TOKEN=hf_xxx  (recommended)")
        print("  2) run `hf auth login` and paste a read token")
        print("  3) add HF_TOKEN=hf_xxx to agora_lite/.env")
        print("\nAlso make sure you have clicked 'Agree and access repository' at:")
        print("  https://huggingface.co/datasets/KYLN24/Agora")
        sys.exit(2)

    # Use mirror endpoint automatically if the official host is unreachable
    endpoint = os.getenv("HF_ENDPOINT", "").strip()
    if not endpoint:
        os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
        endpoint = "https://hf-mirror.com (auto mirror)"
    print(f"HF endpoint: {endpoint}")
    print(f"Token: {token[:4]}...{token[-4:]} (len={len(token)})")

    OUT.mkdir(parents=True, exist_ok=True)
    files = [
        "documents.manifest.jsonl",
        "documents.zip",
        "README.md",
    ]
    task_names = [
        "Agriculture, Resources & Energy",
        "Architecture, Construction, Real Estate & Facilities",
        "Business, Management, Marketing & Sales",
        "Education, Science & Academia",
        "Finance & Economics",
        "Healthcare & Medicine",
        "Law",
        "Technology, Software & Manufacturing",
    ]
    files += [f"tasks/{n}.jsonl" for n in task_names]

    for fn in files:
        print(f"\n>>> downloading {fn} ...")
        try:
            cached = hf_hub_download(
                repo_id="KYLN24/Agora",
                filename=fn,
                repo_type="dataset",
                token=token,
            )
            print(f"    cached at: {cached}")
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "401" in msg or "403" in msg or "gated" in msg.lower():
                print("    ACCESS DENIED. Did you click 'Agree and access repository'?")
                print("    Open https://huggingface.co/datasets/KYLN24/Agora while logged in.")
            raise

    print(f"\n=== Done. Files cached under HF cache; manifest at {OUT} ===")
    print("Next: run make_real_haystack.py to build the full-scale archive.")


if __name__ == "__main__":
    main()
