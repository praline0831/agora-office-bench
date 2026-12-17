"""Data schemas for the AGORA-Lite pipeline.

Design principle (inherited from AGORA, EMNLP 2026):
    Gold answers are GUARANTEED BY CONSTRUCTION. A structured FactStore is the
    single source of truth. Documents and questions are both derived from it,
    so the verifier never needs a model to judge an answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Fact:
    """One atomic, machine-known fact in the structured ground-truth store.

    `value` is always stored in the canonical unit. Documents may render the
    same fact in a different unit / period convention to create reconciliation
    difficulty (the core ability AGORA tests).
    """

    entity: str          # company / department / product id
    metric: str          # e.g. "revenue", "headcount", "operating_cost"
    period: str          # e.g. "FY2023", "2024Q2", "CY2024"
    value: float         # canonical value
    unit: str            # canonical unit, e.g. "CNY", "person"
    source_doc: str      # doc_id where this fact is rendered (the ledger table)
    rendered_unit: str = ""   # unit as written in the ledger table
    note: str = ""
    aliases: List[str] = field(default_factory=list)  # term variants / obfuscated names
    # --- rendering bookkeeping (kept so questions quote DOCUMENTS faithfully) ---
    table_period_label: str = ""     # period label as written in the ledger table
    report_doc: str = ""             # doc_id of the narrative report restating this fact
    report_value: Optional[float] = None   # value as actually written in the report
    report_unit: str = ""            # unit as actually written in the report


@dataclass
class Document:
    """An archived workplace document (Markdown text)."""

    doc_id: str
    domain: str
    title: str
    content: str
    tags: List[str] = field(default_factory=list)


@dataclass
class Task:
    """A single archive-grounded question with a verifiable numeric answer."""

    task_id: str
    domain: str
    task_type: str
    question: str
    gold_answer: float
    answer_unit: str
    reasoning_path: List[str] = field(default_factory=list)
    reference_files: List[str] = field(default_factory=list)
    hop_count: int = 1
    gold_source_facts: List[str] = field(default_factory=list)
    qc: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "domain": self.domain,
            "task_type": self.task_type,
            "question": self.question,
            "gold_answer": self.gold_answer,
            "answer_unit": self.answer_unit,
            "reasoning_path": self.reasoning_path,
            "reference_files": self.reference_files,
            "hop_count": self.hop_count,
            "gold_source_facts": self.gold_source_facts,
            "qc": self.qc,
            "metadata": self.metadata,
        }
