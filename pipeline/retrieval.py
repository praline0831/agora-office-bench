"""Agentic retrieval harness (AGORA-style mini-swe-agent, lightweight).

Instead of dumping all documents into the prompt (oracle retrieval), the agent
only sees an INDEX of (doc_id, title, tags, short preview). It must issue tool
calls to read files / search for a keyword, over multiple turns, then submit
<answer>...</answer>. This is the core AGORA difficulty: deliberate exploration
over a large messy archive rather than exhaustive scanning.

Tools exposed to the agent (JSON action per turn):
  {"action": "list"}                       -> list docs (id | title | tags)
  {"action": "read", "doc_id": "..."}      -> full text of one doc
  {"action": "search", "q": "keyword"}     -> doc ids + matching lines
  {"action": "answer", "value": "..."}     -> finish with final numeric answer
"""
from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Tuple


def build_index(docs_dir: str, anon: bool = False) -> Tuple[List[Dict], Dict[str, str]]:
    """Build a lightweight index: id, title, tags, first content line preview.

    anon=True -> document ids are neutralized (doc_0001...) and titles/tags are
    generic, so the agent cannot navigate by semantic filenames; it MUST search
    document contents. Mirrors AGORA's obfuscation of leaked structure.
    Returns (index, anon_to_real mapping).
    """
    index = []
    anon_map: Dict[str, str] = {}
    files = [f for f in sorted(os.listdir(docs_dir)) if f.endswith(".md") and not f.startswith("_")]
    for i, fn in enumerate(files):
        path = os.path.join(docs_dir, fn)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        first = next((l for l in text.splitlines() if l.strip()), "")
        real_id = fn[:-3]
        shown_id = f"doc_{i:04d}" if anon else real_id
        anon_map[shown_id] = real_id
        if anon:
            tags, title, preview = ["archive_doc"], f"档案文档 {i+1}", "（内容需检索）"
        else:
            tags = []
            if "_table_" in fn:
                tags.append("ledger_table")
            elif "noise_" in fn:
                tags.append("unrelated")
            elif "report" in fn:
                tags.append("summary_report")
            title, preview = first.lstrip("# ")[:40], first[:50]
        index.append({"doc_id": shown_id, "title": title, "tags": tags, "preview": preview})
    return index, anon_map


def tool_read(docs_dir: str, doc_id: str, anon_map: Dict[str, str] | None = None) -> str:
    real = (anon_map or {}).get(doc_id, doc_id)
    path = os.path.join(docs_dir, real + ".md")
    if not os.path.isfile(path):
        return f"ERROR: no such document '{doc_id}'."
    with open(path, encoding="utf-8") as fh:
        return fh.read()[:6000]  # cap per-doc size


def tool_search(docs_dir: str, q: str, index: List[Dict],
                anon_map: Dict[str, str] | None = None) -> str:
    reverse = {v: k for k, v in (anon_map or {}).items()}
    hits = []
    for doc in index:
        shown = doc["doc_id"]
        real = (anon_map or {}).get(shown, shown)
        path = os.path.join(docs_dir, real + ".md")
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        matched = [l.strip() for l in lines if q in l]
        if matched:
            hits.append(f"[{shown}] " + " | ".join(matched[:6]))
    return "\n".join(hits[:30]) if hits else f"No document contains '{q}'."


AGENT_SYSTEM = (
    "You are an agent exploring an archive of workplace documents to answer a question.\n"
    "You can only interact via JSON actions, one per turn. Available actions:\n"
    '  {"action":"list"}                       - list all documents (id | title | tags)\n'
    '  {"action":"read","doc_id":"..."}        - read a document in full\n'
    '  {"action":"search","q":"keyword"}       - find documents/lines containing a keyword\n'
    '  {"action":"answer","value":"NUMBER"}    - submit the final numeric answer and finish\n'
    "Rules: output ONLY ONE JSON action per turn, no prose, no markdown fences.\n"
    "Evidence may be scattered across documents with different units, period labels, "
    "and terminology. Reconcile them, compute carefully, then submit.\n"
    "Read/search as many times as you need BEFORE answering. The answer must be a single number."
)


def parse_action(text: str) -> Dict:
    """Extract the first JSON object from the model's reply."""
    text = text.strip()
    # strip markdown fences if present
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    m = re.search(r"\{.*?\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    return {"action": "invalid", "raw": text[:200]}
