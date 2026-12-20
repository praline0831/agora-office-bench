"""Stage 3 build_claims: assemble claims + gold from the mined facts.

Gold is never typed in: every value/anchor is looked up from facts.jsonl, and `text`
is asserted to agree with the looked-up claim value / unit.  Outputs:
  claims.jsonl    full internal records
  questions.jsonl agent-visible records (id, domain, claim, prompt) - no gold fields
  gold.jsonl      judge-side records (verdict, corrected value/unit, character-span evidence)
"""
from __future__ import annotations

import re

from .common import OUT_DIR, fmt_num, read_jsonl, write_jsonl
from .rules import CLAIM_SPECS

SENTENCE_UNITS = {"亿元", "万元", "百万元", "元", "GW", "MW", "%", "days", "weeks"}


def _lookup(facts: list[dict], doc_id: str, metric: str, period: str, unit: str | None) -> dict:
    c = [f for f in facts if f["doc_id"] == doc_id and f["metric"] == metric and f["period"] == period
         and (unit is None or f["unit"] == unit)]
    if len(c) != 1:
        raise ValueError(f"fact lookup not unique: {(doc_id, metric, period, unit)} -> "
                         f"{[(x['fact_id'], x['value'], x['unit']) for x in c[:6]]}")
    return c[0]


def _decimals(printed: str) -> int:
    m = re.search(r"\.(\d+)", printed.replace(",", "").replace(" ", ""))
    return len(m.group(1)) if m else 0


def _round_like(value: float, printed: str) -> float:
    return round(value, _decimals(printed))


def _numbers_in_text(text: str) -> list[float]:
    out = []
    for m in re.finditer(r"-?\d[\d,]*(?:\.\d+)?", text):
        try:
            out.append(float(m.group(0).replace(",", "")))
        except ValueError:
            pass
    return out


def _assert_text_matches(text: str, claim_value: float, claim_unit: str | None) -> None:
    nums = _numbers_in_text(text)
    if not any(abs(n - claim_value) <= max(1e-6, abs(claim_value) * 1e-9) for n in nums):
        raise ValueError(f"claim text value mismatch: expected {claim_value}, numbers in {text!r} = {nums}")
    if claim_unit in SENTENCE_UNITS and claim_unit not in text:
        raise ValueError(f"claim text unit {claim_unit!r} missing from {text!r}")


def _evidence(f: dict) -> dict:
    return {
        "doc_id": f["doc_id"], "start": f["start"], "end": f["end"], "quote": f["quote"],
        "context": f.get("context", ""), "fact_id": f["fact_id"],
    }


def build(spec: dict, facts: list[dict]) -> tuple[dict, dict, dict]:
    doc_id = spec["doc_id"]
    kind = spec["kind"]
    unit = spec.get("unit")
    text = spec["text"]

    if kind == "T":
        g = _lookup(facts, doc_id, spec["metric"], spec["period"], unit)
        claim_value, claim_unit = g["value"], g["unit"]
        verdict, corrected_value, corrected_unit = "SUPPORTED", None, None
        gold_fact, binding = g, {"metric": g["metric"], "period": g["period"], "unit": g["unit"]}
        absent = None
    elif kind == "E1":
        g = _lookup(facts, doc_id, spec["metric"], spec["period"], unit)
        claim_value = _round_like(g["value"] * spec["factor"], g["printed"])
        claim_unit = g["unit"]
        verdict, corrected_value, corrected_unit = "REFUTED", g["value"], g["unit"]
        gold_fact, binding = g, {"metric": g["metric"], "period": g["period"], "unit": g["unit"]}
        absent = None
    elif kind == "E2":
        value_fact = _lookup(facts, doc_id, spec["metric"], spec["value_from_period"], unit)
        g = _lookup(facts, doc_id, spec["metric"], spec["claim_period"], unit)
        claim_value, claim_unit = value_fact["value"], value_fact["unit"]
        verdict, corrected_value, corrected_unit = "REFUTED", g["value"], g["unit"]
        gold_fact, binding = g, {"metric": g["metric"], "period": g["period"], "unit": g["unit"]}
        absent = None
    elif kind == "E2M":
        value_fact = _lookup(facts, doc_id, spec["value_from_metric"], spec["value_from_period"], unit)
        g = _lookup(facts, doc_id, spec["metric"], spec["period"], unit)
        claim_value, claim_unit = value_fact["value"], value_fact["unit"]
        verdict, corrected_value, corrected_unit = "REFUTED", g["value"], g["unit"]
        gold_fact, binding = g, {"metric": g["metric"], "period": g["period"], "unit": g["unit"]}
        absent = None
    elif kind == "E3":
        g = _lookup(facts, doc_id, spec["metric"], spec["period"], unit)
        claim_value, claim_unit = g["value"], spec["claim_unit"]
        verdict, corrected_value, corrected_unit = "REFUTED", g["value"], g["unit"]
        gold_fact, binding = g, {"metric": g["metric"], "period": g["period"], "unit": g["unit"]}
        absent = None
    elif kind == "U":
        g = None
        claim_value = None
        claim_unit = None
        verdict, corrected_value, corrected_unit = "INSUFFICIENT", None, None
        gold_fact, binding = None, None
        absent = spec.get("absent_patterns", [])
    else:
        raise ValueError(f"unknown claim kind: {kind}")

    if claim_value is not None:
        _assert_text_matches(text, claim_value, claim_unit)

    claim = {
        "id": spec["id"], "doc_id": doc_id, "claim_type": kind,
        "claim": text, "claim_value": claim_value, "claim_unit": claim_unit,
        "verdict": verdict,
        "corrected_value": corrected_value, "corrected_unit": corrected_unit,
        "binding": binding, "evidence": _evidence(gold_fact) if gold_fact else None,
        "source_fact_id": gold_fact["fact_id"] if gold_fact else None,
        "absent_patterns": absent,
    }
    prompt = (
        "判断下面这条主张是否能在档案中找到依据。只输出 JSON："
        '{"verdict":"SUPPORTED|REFUTED|INSUFFICIENT","corrected_value":数字或null,'
        '"corrected_unit":"单位或null","evidence":[{"doc_id":"doc_Rxxxxx","quote":"档案原文逐字片段"}]}。'
        f"\n主张：{text}"
    )
    question = {"id": spec["id"], "domain": spec.get("domain"), "claim": text, "prompt": prompt}
    gold = {
        "id": spec["id"], "claim_type": kind, "verdict": verdict,
        "claim_value": claim_value, "claim_unit": claim_unit,
        "corrected_value": corrected_value, "corrected_unit": corrected_unit,
        "binding": binding, "evidence": claim["evidence"],
        "source_fact_id": claim["source_fact_id"], "absent_patterns": absent,
    }
    return claim, question, gold


def main() -> None:
    docs = read_jsonl(OUT_DIR / "docs.jsonl")
    facts = read_jsonl(OUT_DIR / "facts.jsonl")
    if not docs or not facts:
        raise SystemExit("run freeze + mine_facts first")
    dom = {d["doc_id"]: d["domain"] for d in docs}
    claims, questions, gold = [], [], []
    for spec in CLAIM_SPECS:
        spec = {**spec, "domain": dom[spec["doc_id"]]}
        c, q, g = build(spec, facts)
        claims.append(c)
        questions.append(q)
        gold.append(g)
    write_jsonl(OUT_DIR / "claims.jsonl", claims)
    write_jsonl(OUT_DIR / "questions.jsonl", questions)
    write_jsonl(OUT_DIR / "gold.jsonl", gold)

    from collections import Counter
    print(f"build_claims: {len(claims)} claims -> claims.jsonl / questions.jsonl / gold.jsonl")
    print("  verdicts:", dict(Counter(c["verdict"] for c in claims)))
    print("  types:   ", dict(Counter(c["claim_type"] for c in claims)))
    print()
    for c in claims:
        ev = c["evidence"]
        loc = f"{ev['doc_id']}[{ev['start']}:{ev['end']}] {ev['quote'][:28]!r}" if ev else "-"
        corr = (f" -> {fmt_num(c['corrected_value'])} {c['corrected_unit']}" if c["corrected_value"] is not None else "")
        corr = corr.replace(f"{int(c['corrected_value']):,}", str(int(c["corrected_value"]))) if c["corrected_value"] is not None and c["corrected_unit"] == "year" else corr
        print(f"  {c['id']} {c['claim_type']:<3} {c['verdict']:<12} {c['claim'][:44]:<46}{corr}  {loc}")


if __name__ == "__main__":
    main()
