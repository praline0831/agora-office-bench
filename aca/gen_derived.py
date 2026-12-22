"""Build derived (multi-step reasoning) claims + paired twins.

One family = one derived conclusion computed from 2–5 real archive facts (inputs).
Twins share the family template (same template_id) and differ only in the asserted value:
  T  clean        -> computed value
  E1 value        -> computed value x ladder factor
  E2 formula      -> value from a plausible wrong formula
  E2 binding_*    -> value from a neighbouring period pair (wrong period)
  E3 magnitude    -> computed value x10 / x100
U claims come unchanged from rules.CLAIM_SPECS kind=U.

Outputs (OUT_DIR = ACA_OUT_DIR): claims.jsonl / questions.jsonl / gold.jsonl.
"""
from __future__ import annotations

import re
import zlib
from collections import Counter, defaultdict

from .build_claims import build as build_from_spec
from .common import OUT_DIR, read_jsonl, write_jsonl
from .derived_ops import FAMILIES, MAGNITUDE_UNITS, OPS, fmt_value, fnum
from .rules import CLAIM_SPECS

VALUE_FACTORS = [0.80, 0.85, 0.90, 1.10, 1.15, 1.25]
MAGNITUDES = [10, 100]
UNIT_TOKEN = {"%": "%", "个百分点": "个百分点", "倍": "倍", "年": "年", "天": "天",
              "GW": "GW", "百万元": "百万元", "days": "days", "year": "year"}


def _crc(s: str) -> int:
    return zlib.crc32(s.encode("utf-8"))


def _lookup(facts: list[dict], doc_id: str, metric: str, period: str, unit: str) -> dict:
    c = [f for f in facts if f["doc_id"] == doc_id and f["metric"] == metric
         and f["period"] == period and f["unit"] == unit]
    if len(c) != 1:
        raise ValueError(f"fact lookup not unique: {(doc_id, metric, period, unit)} -> {len(c)} "
                         f"{[(x['fact_id'], x['value']) for x in c[:5]]}")
    return c[0]


def _phrase_present(doc_text: str, num_raw: str, unit: str) -> bool:
    """Is '<number><unit>' printed in the doc (so the conclusion would be a lookup)?"""
    tok = UNIT_TOKEN.get(unit, unit)
    variants = {num_raw, num_raw.replace(",", "")}
    for v in variants:
        pat = r"(?<![\d.,])" + re.escape(v) + r"\s*" + re.escape(tok)
        if re.search(pat, doc_text):
            return True
        if unit == "days":
            pat = r"(?<![\d.,])" + re.escape(v) + r"\s*days?"
            if re.search(pat, doc_text, re.I):
                return True
        if unit == "year":
            pat = r"(?<![\d.,])" + re.escape(v) + r"\s*years?"
            if re.search(pat, doc_text, re.I):
                return True
    return False


def _ev(fact: dict) -> dict:
    return {k: fact[k] for k in ("doc_id", "start", "end", "quote", "context")} | {"fact_id": fact["fact_id"]}


def _assert_claim_text(text: str, value: float, unit: str, decimals: int) -> None:
    s = fmt_value(value, decimals, unit)
    if s not in text:
        raise ValueError(f"formatted value {s!r} missing from claim text {text!r}")
    nums = [float(m.group(0).replace(",", "")) for m in re.finditer(r"-?\d[\d,]*(?:\.\d+)?", text)]
    if not any(abs(n - value) <= max(1e-9, abs(value) * 1e-9) for n in nums):
        raise ValueError(f"claim value {value} not parsed from {text!r}")


def build_family(fam: dict, facts: list[dict], doc: dict) -> list[dict]:
    unit, dec = fam["unit"], fam["decimals"]
    fmap = {}
    vals = {}
    for var, metric, period, u in fam["inputs"]:
        f = _lookup(facts, fam["doc_id"], metric, period, u)
        fmap[var] = f
        vals[var] = float(f["value"])
    true = round(OPS[fam["op"]](vals, fam["params"]), dec)
    true_str = fmt_value(true, dec, unit)
    if _phrase_present(doc["text"], fnum(true, dec), unit):
        raise ValueError(f"derived value {true_str} is printed in the doc (anti-lookup)")

    binding = {"metric": fam["metric"], "period": fam["period"], "unit": unit}
    evidence = [_ev(fmap[v]) for v in fam["evidence_vars"]]
    inputs_map = {var: fmap[var]["fact_id"] for var in fmap}

    def rec(subtype: str, claim_value: float, *, claim_type: str, verdict: str, corr, derivation: dict) -> dict:
        text = fam["text"](vals, fmt_value(claim_value, dec, unit))
        _assert_claim_text(text, claim_value, unit, dec)
        return {
            "family_id": fam["key"], "doc_id": fam["doc_id"], "claim_type": claim_type,
            "subtype": subtype, "claim": text, "claim_value": claim_value, "claim_unit": unit,
            "claim_binding": binding, "verdict": verdict,
            "corrected_value": corr[0] if corr else None, "corrected_unit": corr[1] if corr else None,
            "binding": binding, "evidence": evidence, "inputs": inputs_map,
            "evidence_vars": fam["evidence_vars"], "derivation": derivation,
            "seed_fact_id": fam["key"], "template_id": fam["key"],
            "perturbation": None if subtype == "clean" else {"kind": subtype, **derivation},
            "absent_patterns": None,
        }

    out = [rec("clean", true, claim_type="T", verdict="SUPPORTED", corr=None,
               derivation={"op": fam["op"], "params": fam["params"], "true": true, "true_unit": unit})]

    # E1 value twin
    k = _crc(fam["key"]) % len(VALUE_FACTORS)
    for kk in range(len(VALUE_FACTORS)):
        fac = VALUE_FACTORS[(k + kk) % len(VALUE_FACTORS)]
        nv = round(true * fac, dec)
        if abs(nv - true) > 10 ** (-dec) and fnum(nv, dec) != fnum(true, dec):
            out.append(rec("value", nv, claim_type="E1", verdict="REFUTED", corr=(true, unit),
                           derivation={"kind": "value", "factor": fac}))
            break

    # E2 formula / binding twins
    for alt in fam["alts"]:
        av = round(OPS[alt["op"]](vals, alt["params"]), dec)
        if fnum(av, dec) == fnum(true, dec):
            continue
        out.append(rec(alt["subtype"], av, claim_type="E2", verdict="REFUTED", corr=(true, unit),
                       derivation={"kind": alt["subtype"], "op": alt["op"], "params": alt["params"]}))

    # E3 magnitude twin
    if fam.get("magnitude") and unit in MAGNITUDE_UNITS and true != 0:
        mult = MAGNITUDES[_crc(fam["key"] + "|mag") % len(MAGNITUDES)]
        mv = round(true * mult, dec)
        if fnum(mv, dec) != fnum(true, dec):
            out.append(rec("magnitude", mv, claim_type="E3", verdict="REFUTED", corr=(true, unit),
                           derivation={"kind": "magnitude", "multiplier": mult}))
    return out


def question_of(c: dict, domain: str) -> dict:
    prompt = (
        "判断下面这条主张能否由档案中的事实推出。只输出 JSON："
        '{"verdict":"SUPPORTED|REFUTED|INSUFFICIENT","corrected_value":数字或null,'
        '"corrected_unit":"单位或null","evidence":[{"doc_id":"doc_Rxxxxx","quote":"档案原文逐字片段"}]}。'
        "SUPPORTED=档案能推出该结论；REFUTED=档案与主张矛盾（corrected_value 给正确值、corrected_unit 给单位）；"
        "INSUFFICIENT=档案证据不足。evidence 需列出推出结论（或核对矛盾）所需的全部原文片段。"
        f"\n主张：{c['claim']}"
    )
    return {"id": c["id"], "domain": domain, "claim": c["claim"], "prompt": prompt}


def gold_of(c: dict) -> dict:
    keys = ("id", "claim_type", "subtype", "verdict", "claim_value", "claim_unit",
            "corrected_value", "corrected_unit", "binding", "evidence", "evidence_vars",
            "seed_fact_id", "template_id", "absent_patterns")
    return {k: c.get(k) for k in keys}


def main() -> None:
    docs_list = read_jsonl(OUT_DIR / "docs.jsonl")
    facts = read_jsonl(OUT_DIR / "facts.jsonl")
    docs = {d["doc_id"]: d for d in docs_list}
    claims: list[dict] = []
    skipped = []
    for fam in FAMILIES:
        try:
            claims.extend(build_family(fam, facts, docs[fam["doc_id"]]))
        except Exception as e:  # noqa: BLE001
            skipped.append(f"{fam['key']}: {e}")
    for spec in [s for s in CLAIM_SPECS if s.get("kind") == "U"]:
        full = {**spec, "domain": docs[spec["doc_id"]]["domain"]}
        c, _, _ = build_from_spec(full, facts)
        c.update({"family_id": None, "seed_fact_id": None, "template_id": None, "subtype": "absent",
                  "claim_binding": None, "perturbation": None, "evidence": [], "inputs": {},
                  "evidence_vars": [], "derivation": None})
        claims.append(c)
    for i, c in enumerate(claims, start=1):
        c["id"] = f"Q{i:03d}"

    questions = [question_of(c, docs[c["doc_id"]]["domain"]) for c in claims]
    golds = [gold_of(c) for c in claims]
    write_jsonl(OUT_DIR / "claims.jsonl", claims)
    write_jsonl(OUT_DIR / "questions.jsonl", questions)
    write_jsonl(OUT_DIR / "gold.jsonl", golds)

    fams = defaultdict(list)
    for c in claims:
        if c.get("seed_fact_id"):
            fams[c["seed_fact_id"]].append(c)
    print(f"gen_derived: {len(fams)} families -> {len(claims)} claims"
          + (f"  (skipped {len(skipped)})" if skipped else ""))
    for s in skipped:
        print("  SKIP", s)
    print("  types:   ", dict(Counter(c["claim_type"] for c in claims)))
    print("  subtypes:", dict(Counter(c["subtype"] for c in claims)))
    print("  verdicts:", dict(Counter(c["verdict"] for c in claims)))
    print("  families per doc:", dict(Counter(c["doc_id"] for c in claims if c["claim_type"] == "T")))
    print()
    for c in claims:
        corr = f" -> {c['corrected_value']} {c['corrected_unit']}" if c["verdict"] == "REFUTED" else ""
        print(f"  {c['id']} {c['claim_type']:<3}{c['subtype']:<16}{c['verdict']:<12}{c['claim'][:58]:<60}{corr}")


if __name__ == "__main__":
    main()
