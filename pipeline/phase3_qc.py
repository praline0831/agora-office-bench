"""Phase 3: Quality control + obfuscation.

Mirrors AGORA Phase 2 obfuscation (remove lexical leakage by rewriting exposed
terms into business-role descriptions) and Phase 3 quality control:
  - closed-book filter: drop tasks answerable from parametric knowledge alone
  - multi-model panel: drop tasks ALL panel models solve (too easy)
  - consistency check: re-derive the gold from the reasoning path / verifier

In this lite build the closed-book and panel filters are OPTIONAL (they call the
LLM gateway). By default we run the deterministic checks + an optional LLM
obfuscation pass. Panels are recorded in task.qc for the report.
"""

from __future__ import annotations

import math
from typing import List, Optional

from .schemas import Task
from .verifier import verify

OBFUS_SYSTEM = (
    "你在编辑一个'档案接地推理'基准的题目。请对题干做轻微的同义改写以降低词汇泄露，"
    "但这是严格受限的改写：\n"
    "- 必须原样保留：所有实体名（公司/大区/产线名）、文档标题（《…明细表》）、"
    "期间标签（如 2024财年、FY2024、2023H1）、所有数值、所有单位、问题意图与答案格式。\n"
    "- 只允许改写：描述性的动词/句式/连接词（例如把'是多少'改为'为多少'、调整语序）。\n"
    "- 绝对不要把具体实体名改成'某企业/某公司/某大区'这类泛称——文档是按原名索引的，"
    "泛称会导致题目无法定位证据。\n"
    "- 不要揭示或计算答案。只输出改写后的中文题干一段。"
)


def _anchors(task: Task) -> list:
    """Strings that MUST survive obfuscation, else the task becomes unsolvable."""
    anchors = []
    # entity names, period labels, referenced table titles are the retrieval keys
    for key in ("entity", "period_label", "table_title"):
        for v in task.metadata.get("anchors", {}).get(key, []):
            if v:
                anchors.append(str(v))
    return anchors


def _preserves_anchors(original: str, rewritten: str, task: Task) -> bool:
    """Guard: rewritten question must keep every numeric token and every anchor."""
    import re
    nums_o = re.findall(r"\d[\d,]*(?:\.\d+)?", original)
    nums_r = re.findall(r"\d[\d,]*(?:\.\d+)?", rewritten)
    if nums_o != nums_r:
        return False
    for a in _anchors(task):
        if a not in rewritten:
            return False
    return True


def obfuscate_tasks(tasks: List[Task], llm, limit: Optional[int] = None) -> List[Task]:
    """LLM pass that reduces lexical leakage. Fails safe: keeps original text.

    A strict anchor guard reverts any rewrite that drops entity/period/unit
    tokens or numbers, because such a rewrite would make the gold unreachable.
    """
    targets = tasks[:limit] if limit else tasks
    for t in targets:
        prompt = f"题目类型：{t.task_type}\n原题：{t.question}\n\n请做轻微同义改写（严格遵守上述保留项）："
        try:
            rewritten = llm.one_shot(prompt, system=OBFUS_SYSTEM, max_completion_tokens=400)
            rewritten = rewritten.strip() if rewritten else ""
            if rewritten and len(rewritten) > 10 and _preserves_anchors(t.question, rewritten, t):
                t.metadata["question_original"] = t.question
                t.question = rewritten
                t.qc["obfuscated"] = True
            else:
                t.qc["obfuscated"] = False
                t.qc["obfuscation_reverted"] = "anchor_guard"
        except Exception as e:  # noqa: BLE001
            t.qc["obfuscated"] = False
            t.qc["obfuscation_error"] = str(e)[:120]
    return tasks


def deterministic_qc(tasks: List[Task]) -> List[Task]:
    """Non-LLM checks: numeric gold validity, reference files exist-by-name, hop>=1."""
    for t in tasks:
        checks = {
            "gold_finite": math.isfinite(t.gold_answer),
            "has_question": bool(t.question and t.question.strip()),
            "has_reasoning": len(t.reasoning_path) >= 2,
            "has_reference": len(t.reference_files) >= 1,
            "multi_or_reconcile": (t.hop_count >= 2 or t.task_type in
                                   ("unit_convert", "time_align", "lookup")),
        }
        t.qc["checks"] = checks
        t.qc["passed"] = all(checks.values())
    return tasks


def panel_filter(tasks: List[Task], llm, docs_by_id: dict, panel_endpoints=("intern",),
                 attempt_per_task: int = 1) -> List[Task]:
    """Optional closed-book / panel difficulty filter.

    For each task, ask the configured panel model(s) WITHOUT documents (closed
    book). If a model answers correctly, flag `closed_book_solved`. Tasks solved
    by the whole panel are marked for removal (AGORA drops them).

    We don't delete here; we annotate so the report can show the funnel.
    """
    for t in tasks:
        prompt = (
            "Answer with ONLY a number inside <answer></answer> tags.\n"
            f"Question: {t.question}\n"
            f"Answer unit: {t.answer_unit}"
        )
        solved = []
        for ep in panel_endpoints:
            try:
                from .llm import LLM
                resp = LLM(which=ep).one_shot(prompt, max_completion_tokens=256)
                ok, _ = verify(resp, t.gold_answer, answer_unit=t.answer_unit)
                solved.append({"endpoint": ep, "correct": ok})
            except Exception as e:  # noqa: BLE001
                solved.append({"endpoint": ep, "correct": False, "error": str(e)[:80]})
        t.qc["panel"] = solved
        t.qc["closed_book_solved"] = all(s.get("correct") for s in solved) if solved else False
    return tasks


def funnel_summary(tasks: List[Task]) -> dict:
    total = len(tasks)
    det_ok = sum(1 for t in tasks if t.qc.get("passed"))
    obf_ok = sum(1 for t in tasks if t.qc.get("obfuscated"))
    cb_hard = sum(1 for t in tasks if not t.qc.get("closed_book_solved", False))
    return {
        "drafted": total,
        "deterministic_qc_passed": det_ok,
        "obfuscated": obf_ok,
        "closed_book_hard": cb_hard,
        "note": "closed_book_hard counts tasks NOT solved closed-book; =total means panel filter was not run",
    }
