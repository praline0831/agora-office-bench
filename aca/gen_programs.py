"""Generate claims from synthesized reasoning programs (fact-graph query chains).

Each family carries an executable program (selection -> lookup -> arithmetic).
Gold = program execution; evidence = every fact scanned/read.  Twins:
  T   clean (executed program value)
  E1  value (x ladder factor)
  E2  formula (alt expression over the same intermediate variables)
  E3  magnitude (x10 / x100, amount-like units only)
U claims come unchanged from rules.CLAIM_SPECS kind=U.
"""
from __future__ import annotations

import os
import re
import zlib
from collections import Counter

from .build_claims import build as build_from_spec
from .common import OUT_DIR, read_jsonl, write_jsonl
from .derived_ops import fmt_value
from .docstore import LazyDocs
from .factgraph import FactGraph
from .rules import CLAIM_SPECS
from .synth_chains import FULL_CAPS, _phrase_present, synthesize

VALUE_FACTORS = [0.80, 0.85, 0.90, 1.10, 1.15, 1.25]
MAGNITUDES = [10, 100]
MAG_UNITS = {"百万元", "元", "GW"}


def _crc(s: str) -> int:
    return zlib.crc32(s.encode("utf-8"))


def _ev(fact: dict) -> dict:
    return {k: fact[k] for k in ("doc_id", "start", "end", "quote", "context")} | {"fact_id": fact["fact_id"]}


def fmt_claim(v: float, dec: int, unit: str, lang: str) -> str:
    num = f"{v:,.{dec}f}"
    if lang == "en":
        if unit == "%":
            return f"{num}%"
        disp = {"个百分点": "percentage points", "倍": "times"}.get(unit, unit)
        return f"{num} {disp}"
    disp = {"days": "天", "years": "年"}.get(unit, unit)
    return f"{num}{disp}"


def _assert_text(text: str, value: float, unit: str, dec: int, lang: str) -> None:
    s = fmt_claim(value, dec, unit, lang)
    if s not in text:
        raise ValueError(f"formatted value {s!r} missing from {text!r}")
    nums = [float(m.group(0).replace(",", "")) for m in re.finditer(r"-?\d[\d,]*(?:\.\d+)?", text)]
    if not any(abs(n - value) <= max(1e-9, abs(value) * 1e-9) for n in nums):
        raise ValueError(f"claim value {value} not parsed from {text!r}")


def question_of(c: dict, domain: str) -> dict:
    prompt = (
        "判断下面这条主张能否由档案中的事实推出。只输出 JSON："
        '{"verdict":"SUPPORTED|REFUTED|INSUFFICIENT","corrected_value":数字或null,'
        '"corrected_unit":"单位或null","evidence":[{"doc_id":"doc_Rxxxxx","quote":"档案原文逐字片段"}]}。'
        "SUPPORTED=档案能推出该结论；REFUTED=档案与主张矛盾（corrected_value 给正确值、corrected_unit 给单位）；"
        "INSUFFICIENT=档案证据不足。evidence 需列出推出结论（或核对矛盾）所需的全部原文片段；"
        "若主张涉及多份档案的比较，需覆盖所有参与比较的档案中用于比较与计算的原文片段。"
        f"\n主张：{c['claim']}"
    )
    return {"id": c["id"], "domain": domain, "claim": c["claim"], "prompt": prompt}


def gold_of(c: dict) -> dict:
    keys = ("id", "claim_type", "subtype", "verdict", "claim_value", "claim_unit",
            "corrected_value", "corrected_unit", "binding", "evidence", "seed_fact_id",
            "template_id", "absent_patterns")
    return {k: c.get(k) for k in keys}


def build_claims_for_family(fam: dict, facts_by_id: dict, doc: dict) -> list[dict]:
    unit, dec, lang = fam["unit"], fam["decimals"], fam["lang"]
    key = fam["key"]
    true = float(fam["true"])
    evidence = [_ev(facts_by_id[fid]) for fid in fam["evidence_ids"]]
    binding = {"metric": fam["metric"], "period": fam["period"], "unit": unit}
    template = fam["text_template"]

    def render(val: float) -> str:
        return template.replace("{v}", fmt_claim(val, dec, unit, lang))

    def rec(subtype: str, claim_value: float, claim_type: str, verdict: str, corr, derivation: dict,
            program=None) -> dict:
        text = render(claim_value)
        _assert_text(text, claim_value, unit, dec, lang)
        r = {
            "family_id": key, "doc_id": fam["doc_id"], "claim_type": claim_type, "subtype": subtype,
            "claim": text, "claim_value": claim_value, "claim_unit": unit, "claim_binding": binding,
            "verdict": verdict,
            "corrected_value": corr[0] if corr else None, "corrected_unit": corr[1] if corr else None,
            "binding": binding, "evidence": evidence, "seed_fact_id": key, "template_id": key,
            "template_meta": {"template": fam["template"], "unit": unit, "decimals": dec,
                              "lang": lang, "alt_expr": fam["alt_expr"], "text_template": template},
            "perturbation": None if subtype == "clean" else {"kind": subtype, **derivation},
            "absent_patterns": None,
        }
        if program is not None:
            r["program"] = program
        else:
            r["program_ref"] = key
        return r

    out = [rec("clean", true, "T", "SUPPORTED", None,
               {"kind": "clean", "value": true}, program=fam["program"])]

    # E1 value twin
    k0 = _crc(key) % len(VALUE_FACTORS)
    for kk in range(len(VALUE_FACTORS)):
        fac = VALUE_FACTORS[(k0 + kk) % len(VALUE_FACTORS)]
        nv = round(true * fac, dec)
        if f"{nv:,.{dec}f}" != f"{true:,.{dec}f}":
            out.append(rec("value", nv, "E1", "REFUTED", (true, unit),
                           {"kind": "value", "factor": fac}))
            break

    # E2 formula twin from alt expression
    alt = round(float(fam["alt"]), dec)
    if f"{alt:,.{dec}f}" != f"{true:,.{dec}f}":
        out.append(rec("formula", alt, "E2", "REFUTED", (true, unit),
                       {"kind": "formula", "expr": fam["alt_expr"]}))

    # E3 magnitude twin
    if unit in MAG_UNITS and true != 0:
        mult = MAGNITUDES[_crc(key + "|mag") % len(MAGNITUDES)]
        mv = round(true * mult, dec)
        if f"{mv:,.{dec}f}" != f"{true:,.{dec}f}":
            out.append(rec("magnitude", mv, "E3", "REFUTED", (true, unit),
                           {"kind": "magnitude", "multiplier": mult}))
    return out


def main() -> None:
    full = os.environ.get("ACA_FULL") == "1"
    docs_list = read_jsonl(OUT_DIR / "docs.jsonl")
    facts = read_jsonl(OUT_DIR / "facts.jsonl")
    docs = LazyDocs(OUT_DIR) if full else {d["doc_id"]: d for d in docs_list}
    facts_by_id = {f["fact_id"]: f for f in facts}
    fg = FactGraph(facts)
    fams, skipped = synthesize(fg, docs, caps=FULL_CAPS if full else None,
                               seed="aca-full-v1" if full else "aca-smoke")

    claims = []
    for fam in fams:
        claims.extend(build_claims_for_family(fam, facts_by_id, docs[fam["doc_id"]]))

    # U claims: archive-verified set (gen_u.py) in full mode; legacy specs otherwise
    u_path = OUT_DIR / "u_claims.json"
    if full and u_path.exists():
        for u in read_jsonl(u_path):
            claims.append({
                "id": u["id"], "doc_id": u["doc_id"], "domain": docs[u["doc_id"]]["domain"],
                "claim_type": "U", "subtype": "absent", "claim": u["claim"],
                "claim_value": None, "claim_unit": None, "claim_binding": None,
                "verdict": "INSUFFICIENT", "corrected_value": None, "corrected_unit": None,
                "binding": None, "evidence": [], "seed_fact_id": None, "template_id": None,
                "template_meta": None, "perturbation": None, "family_id": None,
                "absent_patterns": u.get("absent_patterns"),
                "u_scope_docs": u.get("u_scope_docs"),
            })
    else:
        for spec in [s for s in CLAIM_SPECS if s.get("kind") == "U"]:
            full_spec = {**spec, "domain": docs[spec["doc_id"]]["domain"]}
            c, _, _ = build_from_spec(full_spec, facts)
            c.update({"family_id": None, "seed_fact_id": None, "template_id": None,
                      "template_meta": None, "subtype": "absent", "claim_binding": None,
                      "perturbation": None, "evidence": [], "absent_patterns": spec.get("absent_patterns")})
            claims.append(c)

    for i, c in enumerate(claims, start=1):
        c["id"] = f"Q{i:03d}"

    questions = [question_of(c, docs[c["doc_id"]]["domain"]) for c in claims]
    golds = [gold_of(c) for c in claims]
    write_jsonl(OUT_DIR / "claims.jsonl", claims)
    write_jsonl(OUT_DIR / "questions.jsonl", questions)
    write_jsonl(OUT_DIR / "gold.jsonl", golds)

    print(f"gen_programs: {len(fams)} families -> {len(claims)} claims"
          + (f" (skipped {len(skipped)} candidates)" if skipped else ""))
    print("  by template:", dict(Counter(f["template"] for f in fams)))
    print("  types:   ", dict(Counter(c["claim_type"] for c in claims)))
    print("  verdicts:", dict(Counter(c["verdict"] for c in claims)))
    print("  families per doc:", dict(Counter(f["doc_id"] for f in fams)))
    print("  hop depth (program steps):", dict(Counter(len(f["program"]) for f in fams)))
    print()
    for c in claims:
        if c["claim_type"] == "T":
            print(f"  {c['id']} T  {c['claim'][:120]}")
            print(f"        program steps={len(c['program'])} evidence={len(c['evidence'])} | unit={c['claim_unit']}")


if __name__ == "__main__":
    main()
