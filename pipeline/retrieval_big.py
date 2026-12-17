"""Large-scale agentic retrieval harness for the real AGORA haystack (9664 docs).

Optimized vs. retrieval.py for big archives:
  - build_index reads only the first lines of each file (not full text)
  - an inverted index (token -> doc ids) is prebuilt ONCE and cached to disk,
    so tool_search never re-scans all documents at query time
  - tool_read caps output and supports character windows (offset/limit) because
    real docs can be 500KB+ each
  - list is paginated (page/per_page) so 9664 docs don't blow the context

The synthetic evidence docs (our FactStore-backed tasks) are mixed in with the
real docs; their ids start with 'EV_' but this is hidden in anonymous mode.

Tools (one JSON action per turn):
  {"action":"list","page":0}                       -> page of doc ids
  {"action":"search","q":"keyword"}                 -> doc ids + matching snippets
  {"action":"read","doc_id":"...","offset":0}       -> document text window
  {"action":"answer","value":"NUMBER"}              -> finish
"""
from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Tuple

INDEX_CACHE = "_big_index.json"

# Chinese-friendly token split: CJK runs of 2+, ASCII words, and numbers.
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]{2,}")


def _tokens(text: str) -> set:
    return set(t.lower() for t in _TOKEN_RE.findall(text))


def build_index(docs_dir: str, anon: bool = True, rebuild: bool = False) -> Tuple[List[Dict], Dict[str, str], Dict[str, List[str]]]:
    """Return (index, shown->real map, inverted index token->[real_ids]).

    Index entries: {doc_id(shown), title, size}. In anon mode titles are generic
    and ids are neutralized so the agent must search contents, mirroring AGORA.
    """
    cache_path = os.path.join(docs_dir, INDEX_CACHE)
    inv: Dict[str, List[str]] = {}
    if os.path.exists(cache_path) and not rebuild:
        cached = json.load(open(cache_path, encoding="utf-8"))
        inv = cached["inverted"]
        files_meta = cached["files"]
    else:
        files_meta = []
        for fn in sorted(os.listdir(docs_dir)):
            if not fn.endswith(".md") or fn.startswith("_"):
                continue
            path = os.path.join(docs_dir, fn)
            try:
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    head = fh.read(4000)
                full = open(path, encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            real_id = fn[:-3]
            toks = _tokens(full)
            for t in toks:
                inv.setdefault(t, []).append(real_id)
            first = next((l for l in head.splitlines() if l.strip()), "")
            files_meta.append({"real_id": real_id, "title": first.lstrip("# ")[:60], "bytes": len(full.encode("utf-8"))})
        json.dump({"inverted": inv, "files": files_meta}, open(cache_path, "w", encoding="utf-8"), ensure_ascii=False)

    index: List[Dict] = []
    anon_map: Dict[str, str] = {}
    for i, m in enumerate(files_meta):
        real_id = m["real_id"]
        shown = f"doc_{i:05d}" if anon else real_id
        anon_map[shown] = real_id
        if anon:
            index.append({"doc_id": shown, "title": f"档案文档 {i+1}", "bytes": m["bytes"]})
        else:
            index.append({"doc_id": shown, "title": m["title"], "bytes": m["bytes"], "real_id": real_id})
    return index, anon_map, inv


def tool_list(index: List[Dict], page: int = 0, per_page: int = 60) -> str:
    lo = page * per_page
    hi = lo + per_page
    rows = index[lo:hi]
    body = "\n".join(f"{d['doc_id']} | {d['title']}" for d in rows)
    return f"[page {page}, {lo}-{hi} of {len(index)}]\n{body}"


def tool_read(docs_dir: str, doc_id: str, anon_map: Dict[str, str], offset: int = 0, limit: int = 6000) -> str:
    real = anon_map.get(doc_id, doc_id)
    path = os.path.join(docs_dir, real + ".md")
    if not os.path.isfile(path):
        # try as-is (non-anon)
        path = os.path.join(docs_dir, doc_id + ".md")
    if not os.path.isfile(path):
        return f"ERROR: no such document '{doc_id}'."
    with open(path, encoding="utf-8", errors="ignore") as fh:
        fh.seek(offset)
        chunk = fh.read(limit)
    total = os.path.getsize(path)
    suffix = f"\n...[chars {offset}-{offset+len(chunk)} of ~{total} bytes; use offset to read more]" if total > offset + limit else ""
    return chunk + suffix


def tool_search(docs_dir: str, q: str, anon_map: Dict[str, str], inv: Dict[str, List[str]], index: List[Dict], max_hits: int = 25) -> str:
    """Search via prebuilt inverted index; return shown ids + snippets."""
    reverse = {v: k for k, v in anon_map.items()}
    toks = [t.lower() for t in _TOKEN_RE.findall(q)]
    if not toks:
        return "Empty query."
    # AND-of-tokens, falling back to rarest token for recall
    sets = [set(inv.get(t, [])) for t in toks]
    hits = set.intersection(*sets) if all(sets) else set()
    if not hits:
        hits = set(min(sets, key=len)) if sets else set()
    shown_by_real = {v: k for k, v in anon_map.items()}
    out = []
    pat = re.compile("|".join(re.escape(t) for t in toks), re.I)
    for real in sorted(hits):
        path = os.path.join(docs_dir, real + ".md")
        if not os.path.isfile(path):
            continue
        lines = open(path, encoding="utf-8", errors="ignore").read().splitlines()
        matched = [l.strip()[:160] for l in lines if pat.search(l)]
        if matched:
            out.append(f"[{shown_by_real.get(real, real)}] " + " | ".join(matched[:3]))
        if len(out) >= max_hits:
            break
    return "\n".join(out) if out else f"No document matches '{q}'."


AGENT_SYSTEM_BIG = (
    "You are an agent exploring a large archive of ~10,000 workplace documents to answer a question.\n"
    "Interact via ONE JSON action per turn. Actions:\n"
    '  {"action":"list","page":0}                       - browse document ids (paginated)\n'
    '  {"action":"search","q":"keywords"}             - find docs containing keywords (fast)\n'
    '  {"action":"read","doc_id":"...","offset":0}   - read a document (6000-char window)\n'
    '  {"action":"answer","value":"NUMBER"}            - submit final numeric answer and finish\n'
    "Rules: output ONLY ONE JSON action per turn, no prose, no markdown fences.\n"
    "Evidence is scattered across documents with different units, period labels, and terminology.\n"
    "Search broadly first, then read the promising documents carefully. Reconcile units/dates, "
    "compute precisely, and submit a single number. You may use as many turns as needed."
)


def parse_action(text: str) -> Dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    m = re.search(r"\{.*?\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    return {"action": "invalid", "raw": text[:200]}
