"""Stage 2 mine_facts: deterministic fact extraction from frozen real docs.

Three fact sources, all anchored to exact character offsets in `doc.text`:
  * table  - generic HTML table parser: matrix tables (row label x period/column header)
             and key-value tables; value/unit derived from row-label / header parentheticals
             or the table's "单位：..." line.
  * prose  - explicit regex rules in rules.py (named group `v` = printed value).
  * custom - explicit record-table regex rules for tables a generic parser cannot label.

Writes data/aca_smoke/facts.jsonl.  No model is called; every number comes from the doc text.
"""
from __future__ import annotations

import re
from pathlib import Path

from .common import (
    CANON_UNITS, OUT_DIR, canon_unit, clean_cell, fmt_num, norm_unit, parse_cell, read_jsonl,
    unit_from_parens, write_jsonl,
)
from .rules import CUSTOM_FACTS, PROSE_RULES

TABLE_RE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.S | re.I)
ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
CELL_RE = re.compile(r"<t([dh])\b[^>]*>(.*?)</t[dh]>", re.S | re.I)
UNIT_LINE_RE = re.compile(r"单位\s*[：:]\s*([^\s，,。；;|（(（）)\[\]【】<>]{1,12})")
PERIOD_HINT = re.compile(
    r"(?:19|20)\d{2}[A-Za-z]?|期末|期初|本期|上期|上年|同比|金额|比例|占比|增长率|年度|季度|Q[1-4]"
)


def _clean_metric(metric: str) -> str:
    metric = re.sub(r"^[（(]?[一二三四五六七八九十]+[）)、.．]\s*", "", metric).strip()
    metric = re.sub(r"^其中[：:]\s*", "", metric).strip()
    return metric.strip("：: ")


def _table_unit(text: str, table_start: int, doc_unit: str) -> str:
    window = clean_cell(text[max(0, table_start - 800):table_start])
    ms = list(UNIT_LINE_RE.finditer(window))
    if ms:
        u = canon_unit(ms[-1].group(1))
        if u:
            return u
    return doc_unit


def _doc_unit(text: str) -> str:
    t = clean_cell(text[:5000])
    m = UNIT_LINE_RE.search(t)
    return canon_unit(m.group(1)) if m else ""


def _plain_span(doc_text: str, raw: str, start: int, end: int):
    """Plain-text quote and its character span inside the document (tags stripped)."""
    plain = clean_cell(raw)
    if not plain:
        return None
    i = raw.find(plain)
    if i >= 0:
        return plain, start + i, start + i + len(plain)
    lo, hi = max(0, start - 100), min(len(doc_text), end + 100)
    j = doc_text.find(plain, lo, hi)
    if j >= 0:
        return plain, j, j + len(plain)
    return None


def _rows(table_inner: str, base: int):
    rows = []
    for rm in ROW_RE.finditer(table_inner):
        cells = []
        for cm in CELL_RE.finditer(rm.group(1)):
            start = base + rm.start(1) + cm.start(2)
            raw = cm.group(2)
            cells.append({
                "tag": cm.group(1).lower(), "raw": raw, "text": clean_cell(raw),
                "start": start, "end": start + len(raw),
            })
        if cells:
            rows.append(cells)
    return rows


def _is_header(cells: list[dict]) -> bool:
    if any(c["tag"] == "th" for c in cells):
        return True
    if len(cells) < 2:
        return False
    hints = sum(1 for c in cells[1:] if PERIOD_HINT.search(c["text"]))
    return hints >= max(1, len(cells[1:]) // 2)


def extract_table_facts(doc: dict) -> list[dict]:
    text = doc["text"]
    doc_unit = _doc_unit(text)
    prefix = doc["doc_id"].removeprefix("doc_")
    facts: list[dict] = []
    seq = 0
    for ti, tm in enumerate(TABLE_RE.finditer(text)):
        table_inner, inner_base = tm.group(1), tm.start(1)
        rows = _rows(table_inner, inner_base)
        if len(rows) < 2:
            continue
        table_unit = _table_unit(text, tm.start(), doc_unit)
        header = rows[0] if _is_header(rows[0]) else None
        data_rows = rows[1:] if header else rows
        header_unit = unit_from_parens(header[0]["text"])[1] if header else ""

        # ---- matrix table: row label x column header ----
        if header and len(header) >= 2:
            ncol = len(header)
            for ri, cells in enumerate(data_rows, start=1):
                if len(cells) != ncol:
                    continue
                label = cells[0]["text"]
                if not label or len(label) > 40:
                    continue
                metric, row_unit = unit_from_parens(label)
                metric = _clean_metric(metric)
                if not metric:
                    continue
                for ci in range(1, ncol):
                    cell = cells[ci]
                    parsed = parse_cell(cell["raw"])
                    if parsed is None:
                        continue
                    value, suffix_unit = parsed
                    _, col_unit = unit_from_parens(header[ci]["text"])
                    unit = row_unit or col_unit or suffix_unit or header_unit or table_unit
                    if not unit:
                        continue
                    sp = _plain_span(text, cell["raw"], cell["start"], cell["end"])
                    if sp is None:
                        continue
                    seq += 1
                    facts.append({
                        "fact_id": f"{prefix}-T{ti:02d}-{seq:04d}",
                        "doc_id": doc["doc_id"], "source": "table", "table_idx": ti,
                        "row_idx": ri, "col_idx": ci,
                        "metric": metric, "entity": doc["entity"], "period": header[ci]["text"],
                        "unit": unit, "value": value, "printed": cell["text"],
                        "quote": sp[0], "start": sp[1], "end": sp[2],
                        "row_label": label, "col_header": header[ci]["text"],
                        "context": f"{label} | {header[ci]['text']} | {cell['text']}",
                    })
            continue

        # ---- key-value table: 2 columns, label | value ----
        for ri, cells in enumerate(data_rows):
            if len(cells) != 2:
                continue
            label = cells[0]["text"]
            if not label or len(label) > 40:
                continue
            parsed = parse_cell(cells[1]["raw"])
            if parsed is None:
                continue
            value, suffix_unit = parsed
            metric, row_unit = unit_from_parens(label)
            metric = _clean_metric(metric)
            if not metric:
                continue
            unit = row_unit or suffix_unit or table_unit
            if not unit:
                continue
            sp = _plain_span(text, cells[1]["raw"], cells[1]["start"], cells[1]["end"])
            if sp is None:
                continue
            seq += 1
            facts.append({
                "fact_id": f"{prefix}-T{ti:02d}-{seq:04d}",
                "doc_id": doc["doc_id"], "source": "table", "table_idx": ti,
                "row_idx": ri, "col_idx": 1,
                "metric": metric, "entity": doc["entity"], "period": "报告期",
                "unit": unit, "value": value, "printed": cells[1]["text"],
                "quote": sp[0], "start": sp[1], "end": sp[2],
                "row_label": label, "col_header": None,
                "context": f"{label} | {cells[1]['text']}",
            })
    return facts


def _regex_facts(doc: dict, rules: list[dict], source: str, id_tag: str) -> list[dict]:
    text = doc["text"]
    out = []
    for i, rule in enumerate(rules):
        if rule["doc_id"] != doc["doc_id"]:
            continue
        ms = list(re.finditer(rule["pattern"], text))
        if not ms:
            raise ValueError(f"rule {rule['name']} matched nothing in {doc['doc_id']}")
        vals = {float(m.group("v")) for m in ms}
        if len(vals) != 1:
            raise ValueError(f"rule {rule['name']} ambiguous in {doc['doc_id']}: {sorted(vals)}")
        m = ms[0]
        s, e = m.span("v")
        quote = text[s:e]
        out.append({
            "fact_id": f"{doc['doc_id'].removeprefix('doc_')}-{id_tag}{i:02d}",
            "doc_id": doc["doc_id"], "source": source, "rule": rule["name"],
            "metric": rule["metric"], "entity": rule["entity"], "period": rule["period"],
            "unit": rule["unit"], "value": float(m.group("v")), "printed": quote,
            "quote": quote, "start": s, "end": e,
            "context": m.group(0) if len(m.group(0)) <= 300 else m.group(0)[:300],
            "n_matches": len(ms),
        })
    return out


def dedupe(facts: list[dict]) -> tuple[list[dict], int]:
    seen = set()
    kept = []
    for f in facts:
        key = (f["doc_id"], f["metric"], f["period"], round(float(f["value"]), 6), f["unit"], f.get("table_idx"))
        if key in seen:
            continue
        seen.add(key)
        kept.append(f)
    return kept, len(facts) - len(kept)


def mine(docs: list[dict]) -> tuple[list[dict], dict]:
    all_facts = []
    stats = {}
    for doc in docs:
        tf = extract_table_facts(doc)
        pf = _regex_facts(doc, PROSE_RULES, "prose", "P")
        cf = _regex_facts(doc, CUSTOM_FACTS, "custom", "C")
        facts = tf + pf + cf
        facts, n_dup = dedupe(facts)
        facts.sort(key=lambda f: (f["start"], f["fact_id"]))
        stats[doc["doc_id"]] = {"table": len(tf), "prose": len(pf), "custom": len(cf),
                                "dupes_removed": n_dup, "total": len(facts)}
        all_facts.extend(facts)
    return all_facts, stats


def main() -> None:
    docs = read_jsonl(OUT_DIR / "docs.jsonl")
    if not docs:
        raise SystemExit("run `python -m aca.freeze` first")
    facts, stats = mine(docs)
    write_jsonl(OUT_DIR / "facts.jsonl", facts)
    print(f"mine_facts: {len(facts)} facts")
    for doc_id, st in stats.items():
        print(f"  {doc_id}: table={st['table']} prose={st['prose']} custom={st['custom']} "
              f"dupes={st['dupes_removed']} total={st['total']}")
    from .rules import CLAIM_SPECS
    wanted = {(s["doc_id"], s["metric"], s.get("period") or s.get("claim_period"))
              for s in CLAIM_SPECS if s.get("kind") != "U"}
    print("\nselected facts used by claims:")
    for f in facts:
        if (f["doc_id"], f["metric"], f["period"]) in wanted:
            print(f"  {f['fact_id']:<16} {f['doc_id']} [{f['metric']} | {f['period']}] = "
                  f"{fmt_num(f['value'])} {f['unit']}  span={f['start']}:{f['end']} quote={f['quote'][:48]!r}")


if __name__ == "__main__":
    main()
