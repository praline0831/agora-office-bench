"""AGORA-Lite: a small, reproducible archive-grounded document-reasoning benchmark builder.

Inspired by AGORA (Guo et al., EMNLP 2026 Oral, arXiv:2606.24526).
"""

from .schemas import Fact, Document, Task

__all__ = ["Fact", "Document", "Task"]
