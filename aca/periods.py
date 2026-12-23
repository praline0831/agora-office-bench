"""Canonical period handling across the corpus.

The same reporting period is spelled differently in different documents
("2023", "2023年", "2023年度"; "2024Q1", "2024年第一季度").  Cross-document
grouping must compare canonical periods, while SQL lookups must match every
spelling variant.  This module is the single source of truth for both.
"""
from __future__ import annotations

import re

CN_NUM = "一二三四"
_YEAR = re.compile(r"^((?:19|20)\d{2})(?:年|年度)?$")
_YEAR_A = re.compile(r"^((?:19|20)\d{2})(?:年|年度)?\s*A$")
_YEAR_E = re.compile(r"^((?:19|20)\d{2})(?:年)?E(?:年度)?$")
_QUARTER = re.compile(r"^((?:19|20)\d{2})(?:年)?(?:Q([1-4])|第?([一二三四])季度?)$")


def canon_period(p: str | None) -> str | None:
    """Return canonical label: '2023', '2024E', '2024Q1'; None if not a standard period."""
    if not p:
        return None
    p = p.strip()
    m = _YEAR.match(p)
    if m:
        return m.group(1)
    m = _YEAR_E.match(p)
    if m:
        return m.group(1) + "E"
    m = _QUARTER.match(p)
    if m:
        q = m.group(2) or str(CN_NUM.index(m.group(3)) + 1)
        return f"{m.group(1)}Q{q}"
    return None


def canon_period_actual(p: str | None) -> str | None:
    """Like canon_period, but also maps historical-actual column labels ('2023A') to '2023'.

    Used for U absence proofs: a plain '2023年' claim is contradicted by a 2023A
    actual column just as much as by a 2023 or 2023E column.
    """
    if not p:
        return None
    p = p.strip()
    m = _YEAR_A.match(p)
    if m:
        return m.group(1)
    return canon_period(p)


def period_variants(canon: str) -> list[str]:
    """All spellings that canonicalise to `canon` (used in SQL IN clauses)."""
    if canon.endswith("E"):
        y = canon[:-1]
        return [f"{y}E", f"{y}年E", f"{y}年度E", f"{y}E年"]
    if "Q" in canon:
        y, q = canon.split("Q", 1)
        cn = CN_NUM[int(q) - 1]
        return [canon, f"{y}年{q}季度", f"{y}年第{q}季度", f"{y}年{cn}季度", f"{y}年第{cn}季度"]
    return [canon, f"{canon}年", f"{canon}年度"]


def is_year_like(canon: str | None) -> bool:
    return bool(canon and re.fullmatch(r"(?:19|20)\d{2}E?", canon))


def year_of(canon: str | None) -> int | None:
    if not canon:
        return None
    m = re.match(r"((?:19|20)\d{2})", canon)
    return int(m.group(1)) if m else None


def is_forecast(canon: str | None) -> bool:
    return bool(canon and canon.endswith("E"))


def disp_period(canon: str, lang: str = "zh") -> str:
    """Readable period for claim text."""
    if re.fullmatch(r"(?:19|20)\d{2}", canon):
        return f"{canon}年" if lang == "zh" else canon
    if re.fullmatch(r"(?:19|20)\d{2}E", canon):
        return canon
    if "Q" in canon:
        y, q = canon.split("Q", 1)
        return f"{y}Q{q}"
    return canon


def consecutive_pair(c0: str, c1: str) -> bool:
    """True when c0 -> c1 are consecutive comparable year-like periods."""
    if not (is_year_like(c0) and is_year_like(c1)):
        return False
    y0, y1 = year_of(c0), year_of(c1)
    if y0 is None or y1 is None or y1 != y0 + 1:
        return False
    if is_forecast(c0) and not is_forecast(c1):
        return False
    return True
