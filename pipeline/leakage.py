"""Anti-leakage attack tests (AGORA Phase 2 obfuscation audit).

AGORA runs a suite of attack tests that flag two leakage types:
  - lexical leakage : stem terms retrieve the evidence within 1-2 searches, or
                      the gold value is written verbatim in the stem
  - structural leakage : an entity the solver is supposed to INFER is instead
                      stated outright in the stem

This module implements deterministic versions of those attacks:
  1. answer-in-stem   : gold number appears in the question string
  2. entity-in-stem   : for hard-tier tasks the REAL entity name must not appear
                        (only its neutral business code may be used)
  3. min-hop / cross-file coverage : hard tier requires hop>=3 and >=2 docs
  4. alias-reachable : every business code in the stem must be resolvable from
                       a shipped alias_map document (so the task stays solvable)

Tasks failing any attack are flagged in task.qc["attack_tests"]; the generator
can keep them for the funnel report but they are excluded from the hard set.
"""

from __future__ import annotations

import re
from typing import Dict, List

from .schemas import Document, Task


def _nums(s: str) -> List[str]:
    return re.findall(r"\d[\d,]*(?:\.\d+)?", s)


def run_attack_tests(tasks: List[Task], docs: List[Dict],
                     facts: List[Dict]) -> List[Task]:
    """Populate task.qc['attack_tests']; does NOT delete tasks."""
    doc_ids = {d["doc_id"] if isinstance(d, dict) else d.doc_id for d in docs}
    # real entity names present in the archive
    entities = sorted({f["entity"] if isinstance(f, dict) else f.entity for f in facts},
                      key=len, reverse=True)
    # alias maps: code -> entity per domain
    code_to_ent: Dict[str, str] = {}
    for d in docs:
        did = d["doc_id"] if isinstance(d, dict) else d.doc_id
        content = d["content"] if isinstance(d, dict) else d.content
        if did.endswith("_alias_map"):
            for m in re.finditer(r"\|\s*(\S+?业务单元)\s*\|\s*(\S+?)\s*\|", content):
                code_to_ent[m.group(1)] = m.group(2)

    for t in tasks:
        q = t.question
        gold_tokens = set(_nums(f"{t.gold_answer}"))
        q_tokens = set(_nums(q))
        checks = {
            # gold value must not be stated verbatim in the stem
            "no_answer_in_stem": not (gold_tokens & q_tokens),
            # hard tier must keep the real entity name out of the stem
            "no_entity_in_stem": (
                t.metadata.get("tier") != "hard"
                or not any(e in q for e in entities)
            ),
        }
        if t.metadata.get("tier") == "hard":
            checks["min_hop_3"] = t.hop_count >= 3
            checks["cross_file_coverage"] = len(t.reference_files) >= 2
            codes_in_stem = set(re.findall(r"[甲乙丙丁戊己庚辛]业务单元", q))
            checks["alias_reachable"] = all(c in code_to_ent for c in codes_in_stem)
        else:
            checks["min_hop_3"] = True
            checks["cross_file coverage".replace(" ", "_")] = True
            checks["alias_reachable"] = True
        t.qc["attack_tests"] = checks
        t.qc["attack_passed"] = all(checks.values())
    return tasks


def attack_summary(tasks: List[Task]) -> Dict:
    hard = [t for t in tasks if t.metadata.get("tier") == "hard"]
    return {
        "hard_tasks": len(hard),
        "hard_attack_passed": sum(1 for t in hard if t.qc.get("attack_passed")),
        "failed_examples": [
            {"id": t.task_id, "failed": [k for k, v in t.qc.get("attack_tests", {}).items() if not v]}
            for t in tasks if not t.qc.get("attack_passed", True)
        ][:10],
    }
