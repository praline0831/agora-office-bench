"""Independent literal table reader used by the V4 scope audit.

The benchmark's gold scope is produced by fact mining (`mine_facts.extract_table_facts`).
This module re-derives "which documents satisfy the prompt's scope wording" directly
from raw document text with a separate (simpler) HTML-table reader, so that the scope
written in the prompt can be checked against the gold scope without trusting the
fact table that produced the gold.

It deliberately implements only what the prompt promises:
  * a table is a <table>...</table> block; its first row is the header row when it
    contains <th> cells or a majority of period-like headers;
  * the row label is the first cell, cleaned (leading enumeration / "其中：" removed,
    trailing unit parentheses stripped) and compared literally with the metric;
  * a cell's period is the header text of the same column (canonicalised: 2019 /
    2019年 / 2019年度 -> 2019; 2024E / 2024年E -> 2024E);
  * a cell's unit is row-label unit, else column-header unit, else cell suffix,
    else header-row unit, else the "单位：X" caption before the table, else doc unit;
  * a numeric cell is parsed by the shared numeric convention (parse_cell).

No model is involved.  These functions are only used for auditing candidates and
final questions; they never generate gold.
"""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from .common import canon_unit, clean_cell, parse_cell, unit_from_parens
from .periods import canon_period

TABLE_RE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.S | re.I)
ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
CELL_RE = re.compile(r"<t([dh])\b[^>]*>(.*?)</t[dh]\s*>", re.S | re.I)
UNIT_LINE_RE = re.compile(r"单位\s*[：:]\s*([^\s，,。；;|（(（）)\[\]【】<>]{1,12})")
PERIOD_HINT = re.compile(
    r"(?:19|20)\d{2}[A-Za-z]?|期末|期初|本期|上期|上年|同比|金额|比例|占比|增长率|年度|季度|Q[1-4]"
)
ENUM_PREFIX = re.compile(r"^(?:[（(]?[一二三四五六七八九十]+[）)、.．]|\d+[、.．)）])\s*")
MONEY_UNITS = {"元", "万元", "百万元", "亿元", "千元", "千万元"}


def _clean_metric(label: str) -> str:
    s = clean_cell(label)
    s = ENUM_PREFIX.sub("", s).strip()
    s = re.sub(r"^其中\s*[：:]\s*", "", s).strip()
    s = s.strip("：: ")
    # same normalisation as full_index._norm_metric: spaces between CJK characters
    # are typography inside HTML cells, not part of the row label
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    return s


def _doc_unit(text: str) -> str:
    m = UNIT_LINE_RE.search(clean_cell(text[:5000]))
    return canon_unit(m.group(1)) if m else ""


def _table_unit(text: str, table_start: int, doc_unit: str) -> str:
    # A caption like "单位：万元" can sit thousands of characters before its <table>
    # when an earlier table in between is huge (e.g. doc_R01087's cash-flow table).
    # Look back far enough and use the *last* unit line before this table, which is
    # the one belonging to it (earlier captions are superseded).
    window = clean_cell(text[max(0, table_start - 6000):table_start])
    ms = list(UNIT_LINE_RE.finditer(window))
    if ms:
        u = canon_unit(ms[-1].group(1))
        if u:
            return u
    return doc_unit


def _rows(table_inner: str):
    rows = []
    for rm in ROW_RE.finditer(table_inner):
        cells = [(cm.group(1).lower(), cm.group(2)) for cm in CELL_RE.finditer(rm.group(1))]
        if cells:
            rows.append(cells)
    return rows


def _is_header(cells) -> bool:
    if any(tag == "th" for tag, _ in cells):
        return True
    if len(cells) < 2:
        return False
    hints = sum(1 for _, raw in cells[1:] if PERIOD_HINT.search(clean_cell(raw)))
    return hints >= max(1, len(cells) // 2)


def doc_table_facts(text: str, *, canon=canon_period) -> list[dict]:
    """Matrix-table facts parsed from raw text (independent of facts.jsonl)."""
    doc_unit = _doc_unit(text)
    out: list[dict] = []
    for ti, tm in enumerate(TABLE_RE.finditer(text)):
        rows = _rows(tm.group(1))
        if len(rows) < 2:
            continue
        table_unit = _table_unit(text, tm.start(), doc_unit)
        header = rows[0] if _is_header(rows[0]) else None
        data = rows[1:] if header else rows
        if header is None or len(header) < 2:
            continue
        head_texts = [clean_cell(raw) for _, raw in header]
        header_unit = unit_from_parens(head_texts[0])[1] if head_texts else ""
        ncol = len(header)
        for ri, cells in enumerate(data, start=1):
            if len(cells) != ncol:
                continue
            label = clean_cell(cells[0][1])
            if not label or len(label) > 60:
                continue
            metric, row_unit = unit_from_parens(label)
            metric = _clean_metric(metric)
            if not metric:
                continue
            for ci in range(1, ncol):
                parsed = parse_cell(cells[ci][1])
                if parsed is None:
                    continue
                value, suffix_unit = parsed
                _, col_unit = unit_from_parens(head_texts[ci])
                unit = row_unit or col_unit or suffix_unit or header_unit or table_unit
                if not unit:
                    continue
                out.append({
                    "table_idx": ti, "row_idx": ri, "col_idx": ci,
                    "metric": metric, "period_raw": head_texts[ci],
                    "period": canon(head_texts[ci]),
                    "unit": unit, "value": float(value),
                })
    return out


# --------------------------------------------------------------------------- scope
def single_hits(facts: list[dict], metric: str, period: str, unit: str | None = None,
                positive: bool = False) -> list[dict]:
    hits = []
    for f in facts:
        if f["metric"] != metric or f["period"] != period:
            continue
        if unit is not None and f["unit"] != unit:
            continue
        if positive and f["value"] <= 0:
            continue
        hits.append(f)
    return hits


def paired_hits(facts: list[dict], metric: str, p0: str, p1: str, unit: str | None = None,
                positive: bool = False) -> list[dict]:
    """(doc, table) rows that give `metric` for both p0 and p1 in one table."""
    by_tab = defaultdict(dict)
    for f in facts:
        if f["metric"] != metric or f["period"] not in (p0, p1):
            continue
        if unit is not None and f["unit"] != unit:
            continue
        by_tab[f["table_idx"]][f["period"]] = f
    out = []
    for tab, d in sorted(by_tab.items()):
        if p0 in d and p1 in d:
            v0, v1 = d[p0]["value"], d[p1]["value"]
            if positive and (v0 <= 0 or v1 <= 0):
                continue
            out.append({"table_idx": tab, "v0": v0, "v1": v1, "f0": d[p0], "f1": d[p1]})
    return out


def ratio_hits(facts: list[dict], num: str, den: str, periods: list[str],
               positive: bool = True) -> list[dict]:
    """(doc, table) that in one table gives both `num` and `den` for every period in `periods`."""
    by_tab = defaultdict(dict)
    for f in facts:
        if f["metric"] not in (num, den):
            continue
        if f["period"] not in periods:
            continue
        if f["unit"] not in MONEY_UNITS:
            continue
        by_tab[f["table_idx"]][(f["metric"], f["period"])] = f
    out = []
    for tab, d in sorted(by_tab.items()):
        ok = True
        vals = {}
        units = set()
        for p in periods:
            fn, fd = d.get((num, p)), d.get((den, p))
            if fn is None or fd is None or fn["unit"] != fd["unit"]:
                ok = False
                break
            if positive and (fn["value"] <= 0 or fd["value"] <= 0):
                ok = False
                break
            units.add(fn["unit"])
            vals[p] = (fn["value"], fd["value"])
        if ok and len(units) == 1:
            out.append({"table_idx": tab, "vals": vals})
    return out


def raw_single_hits(text: str, metric: str, period: str, unit: str | None = None,
                    positive: bool = False) -> list[dict]:
    return single_hits(doc_table_facts(text), metric, period, unit, positive)


def raw_paired_hits(text: str, metric: str, p0: str, p1: str, unit: str | None = None,
                    positive: bool = False) -> list[dict]:
    return paired_hits(doc_table_facts(text), metric, p0, p1, unit, positive)


def raw_ratio_hits(text: str, num: str, den: str, periods: list[str],
                   positive: bool = True) -> list[dict]:
    return ratio_hits(doc_table_facts(text), num, den, periods, positive)


# --------------------------------------------------------------------------- index
def scan_label_docs(docs: list[dict], docs_dir: Path, labels: set[str]) -> dict[str, set[str]]:
    """doc_ids whose raw tables contain a row whose cleaned label equals a wanted label."""
    found: dict[str, set[str]] = defaultdict(set)
    pat = re.compile("|".join(re.escape(x) for x in sorted(labels, key=len, reverse=True))) if labels else None
    for d in docs:
        try:
            text = (docs_dir / d["source_file"]).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not pat or not pat.search(text):
            continue
        for f in doc_table_facts(text):
            if f["metric"] in labels:
                found[f["metric"]].add(d["doc_id"])
    return found
