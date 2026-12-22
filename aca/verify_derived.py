"""Verify the derived-claim dataset: replay operands, recompute every gold value.

Checks
  1 sources / facts anchors + value replay (same as smoke)
  2 derivation  for each claim: inputs resolve to facts; recompute the true value from
                evidence_vars via derived_ops.OPS; T claim_value == recomputed;
                REFUTED corrected == recomputed and claim_value matches the declared
                perturbation (factor / magnitude / alt formula)
  3 evidence    gold evidence list covers all evidence_vars facts; anchors replay
  4 template    claim text equals family template rendered with claim value; twins share template_id
  5 anti-lookup the clean derived value+unit phrase does not occur in the doc
  6 pairing     each family has exactly 1 clean T and >=1 twin
  7 U           absent patterns 0 hit, evidence empty
  8 leakage / determinism / counts

Writes report.json, report.md, gold_review.md. Exit 1 on any error.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from .common import OUT_DIR, ROOT, parse_cell, read_jsonl, sha256_file
from .derived_ops import FAMILIES, OPS, fmt_value, fnum
from .gen_derived import _assert_claim_text, _phrase_present

FAM = {f["key"]: f for f in FAMILIES}
HASH_FILES = ["docs.jsonl", "facts.jsonl", "claims.jsonl", "questions.jsonl", "gold.jsonl"]
JUDGE_KEYS = {"verdict", "corrected_value", "corrected_unit", "binding", "evidence",
              "claim_value", "claim_unit", "source_fact_id", "absent_patterns"}


def check_all() -> dict:
    errors: list[str] = []
    docs = read_jsonl(OUT_DIR / "docs.jsonl")
    facts = read_jsonl(OUT_DIR / "facts.jsonl")
    claims = read_jsonl(OUT_DIR / "claims.jsonl")
    questions = read_jsonl(OUT_DIR / "questions.jsonl")
    gold = read_jsonl(OUT_DIR / "gold.jsonl")
    doc_by_id = {d["doc_id"]: d for d in docs}
    fact_by_id = {f["fact_id"]: f for f in facts}

    # 1 sources + facts --------------------------------------------------------
    manifest = json.loads((OUT_DIR / "manifest.json").read_text(encoding="utf-8"))
    if sha256_file(OUT_DIR / "docs.jsonl") != manifest["docs_sha256"]:
        errors.append("manifest docs_sha256 != docs.jsonl")
    for d in docs:
        p = ROOT / "data" / "real_agora" / "docs" / d["source_file"]
        if not p.exists() or sha256_file(p) != d["source_sha256"]:
            errors.append(f"source changed/missing: {d['doc_id']}")
    for f in facts:
        d = doc_by_id.get(f["doc_id"])
        if d is None or d["text"][f["start"]:f["end"]] != f["quote"]:
            errors.append(f"fact anchor mismatch {f['fact_id']}"); continue
        parsed = parse_cell(f["quote"])
        if parsed is None or abs(parsed[0] - float(f["value"])) > max(1e-6, abs(float(f["value"])) * 1e-9):
            errors.append(f"fact value replay failed {f['fact_id']}")

    # 2/3/4/5 claims -----------------------------------------------------------
    fam_members: dict[str, list[dict]] = defaultdict(list)
    for c in claims:
        if c["verdict"] == "INSUFFICIENT":
            # 7 U
            d = doc_by_id[c["doc_id"]]
            if c.get("evidence") not in ([], None):
                errors.append(f"{c['id']} U has evidence")
            for pat in c.get("absent_patterns") or []:
                if re.search(pat, d["text"]):
                    errors.append(f"{c['id']} U absent pattern {pat!r} matched")
            for num in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", c["claim"]):
                if re.fullmatch(r"(?:19|20)\d{2}", num):
                    continue
                if len(num) >= 4 and num in d["text"]:
                    errors.append(f"{c['id']} U number {num!r} occurs in doc")
            continue

        key = c["template_id"]
        fam = FAM.get(key)
        if fam is None:
            errors.append(f"{c['id']} unknown template_id {key}"); continue
        fam_members[key].append(c)
        d = doc_by_id[c["doc_id"]]
        unit, dec = fam["unit"], fam["decimals"]
        # inputs -> vals
        try:
            vals = {}
            for var, fid in c["inputs"].items():
                f = fact_by_id[fid]
                vals[var] = float(f["value"])
                if f["doc_id"] != c["doc_id"]:
                    errors.append(f"{c['id']} input {var} from other doc")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{c['id']} inputs resolve failed: {e}"); continue
        true = round(OPS[fam["op"]](vals, fam["params"]), dec)
        # evidence list must be exactly the evidence_vars facts
        ev = c.get("evidence") or []
        exp_ids = [c["inputs"][v] for v in fam["evidence_vars"]]
        got_ids = [e.get("fact_id") for e in ev]
        if got_ids != exp_ids:
            errors.append(f"{c['id']} evidence fact ids {got_ids} != {exp_ids}")
        for e in ev:
            if d["text"][e["start"]:e["end"]] != e["quote"]:
                errors.append(f"{c['id']} evidence anchor mismatch {e.get('fact_id')}")
            f = fact_by_id.get(e.get("fact_id"))
            if f and (f["start"], f["end"], f["quote"]) != (e["start"], e["end"], e["quote"]):
                errors.append(f"{c['id']} evidence != fact record {e.get('fact_id')}")
        # binding
        exp_bind = {"metric": fam["metric"], "period": fam["period"], "unit": unit}
        if c["binding"] != exp_bind or c["claim_binding"] != exp_bind:
            errors.append(f"{c['id']} binding mismatch")
        # expected claim text + assertion
        text = fam["text"](vals, fmt_value(float(c["claim_value"]), dec, unit))
        if text != c["claim"]:
            errors.append(f"{c['id']} text != family template render")
        try:
            _assert_claim_text(c["claim"], float(c["claim_value"]), unit, dec)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{c['id']} text/value inconsistent: {e}")
        # clean anti-lookup
        if c["subtype"] == "clean" and _phrase_present(d["text"], fnum(true, dec), unit):
            errors.append(f"{c['id']} clean value+unit phrase occurs in doc")
        # value / perturbation replay
        if c["claim_type"] == "T":
            if c["subtype"] != "clean" or abs(float(c["claim_value"]) - true) > 1e-9:
                errors.append(f"{c['id']} T value != recomputed {true}")
            if c["corrected_value"] is not None:
                errors.append(f"{c['id']} T should not carry corrected value")
        else:
            if c["verdict"] != "REFUTED":
                errors.append(f"{c['id']} twin verdict != REFUTED")
            if abs(float(c["corrected_value"]) - true) > 1e-9 or c["corrected_unit"] != unit:
                errors.append(f"{c['id']} corrected != recomputed {true}{unit}")
            der = c.get("derivation") or {}
            if c["subtype"] == "value":
                pred = round(true * float(der["factor"]), dec)
                if abs(float(c["claim_value"]) - pred) > 1e-9 or fnum(float(c["claim_value"]), dec) == fnum(true, dec):
                    errors.append(f"{c['id']} value twin not true*factor")
            elif c["subtype"] == "magnitude":
                pred = round(true * float(der["multiplier"]), dec)
                if abs(float(c["claim_value"]) - pred) > 1e-9 or fnum(float(c["claim_value"]), dec) == fnum(true, dec):
                    errors.append(f"{c['id']} magnitude twin not true*multiplier")
            elif c["subtype"] in ("formula", "binding_period", "binding_metric"):
                pred = round(OPS[der["op"]](vals, der["params"]), dec)
                if abs(float(c["claim_value"]) - pred) > 1e-9:
                    errors.append(f"{c['id']} {c['subtype']} twin != alt formula ({pred} vs {c['claim_value']})")
                if fnum(float(c["claim_value"]), dec) == fnum(true, dec):
                    errors.append(f"{c['id']} alt twin equals clean value")
            else:
                errors.append(f"{c['id']} unknown subtype {c['subtype']}")

    # 6 pairing ----------------------------------------------------------------
    shapes = Counter()
    for key, members in fam_members.items():
        clean = [c for c in members if c["claim_type"] == "T"]
        twins = [c for c in members if c["claim_type"] != "T"]
        if len(clean) != 1:
            errors.append(f"family {key}: {len(clean)} clean claims (want 1)")
        if not twins:
            errors.append(f"family {key}: no twin")
        if any(c["template_id"] != key for c in members):
            errors.append(f"family {key}: template_id mismatch")
        if len({json.dumps(c["claim_binding"], sort_keys=True) for c in members}) != 1:
            errors.append(f"family {key}: twins bind differently")
        if clean and any(c["claim"] == clean[0]["claim"] for c in twins):
            errors.append(f"family {key}: twin text identical to clean")
        shapes["+".join(sorted(c["claim_type"] for c in twins))] += 1

    # 8 leakage ----------------------------------------------------------------
    for q, c in zip(questions, claims):
        d = doc_by_id[c["doc_id"]]
        for tok in (d["doc_id"], d["source_file"], d["source_file"].split("_")[0]):
            if tok in q["prompt"]:
                errors.append(f"{q['id']} prompt leaks {tok!r}")
        lk = JUDGE_KEYS & set(q)
        if lk:
            errors.append(f"{q['id']} question contains judge keys {sorted(lk)}")

    # determinism --------------------------------------------------------------
    hashes = {f: sha256_file(OUT_DIR / f) for f in HASH_FILES}
    base_path = OUT_DIR / "hashes.json"
    if base_path.exists():
        base = json.loads(base_path.read_text(encoding="utf-8"))
        for f, h in hashes.items():
            if base.get(f) != h:
                errors.append(f"determinism: {f} hash differs from previous build")
        determinism = "identical to previous build"
    else:
        base_path.write_text(json.dumps(hashes, indent=2), encoding="utf-8")
        determinism = "baseline recorded (re-run to compare)"

    report = {
        "ok": not errors,
        "snapshot": manifest.get("snapshot_id", ""),
        "n_docs": len(docs), "n_facts": len(facts),
        "facts_by_source": dict(Counter(f["source"] for f in facts)),
        "n_claims": len(claims), "n_families": len(fam_members),
        "verdicts": dict(Counter(c["verdict"] for c in claims)),
        "claim_types": dict(Counter(c["claim_type"] for c in claims)),
        "subtypes": dict(Counter(c["subtype"] for c in claims)),
        "family_shapes": dict(shapes),
        "families_per_doc": dict(Counter(c["doc_id"] for c in claims if c["claim_type"] == "T")),
        "determinism": determinism, "hashes": hashes, "errors": errors,
    }
    return report


def write_reports(report: dict) -> None:
    (OUT_DIR / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# ACA derived-claim build report", "",
        f"- snapshot: `{report['snapshot']}` ｜ docs **{report['n_docs']}** ｜ facts **{report['n_facts']}** ｜ "
        f"claims **{report['n_claims']}** ｜ families **{report['n_families']}**",
        f"- verdicts: {report['verdicts']}",
        f"- types: {report['claim_types']} ｜ subtypes: {report['subtypes']}",
        f"- family shapes: {report['family_shapes']} ｜ families per doc: {report['families_per_doc']}",
        f"- checks: **{'ALL PASS' if report['ok'] else 'FAILED'}** ｜ determinism: {report['determinism']}",
        "",
        "## Checks", "",
        "- sources / facts: doc sha256 一致；每条 fact 的 `text[start:end]==quote` 且 quote 重解析等于存值",
        "- derivation: 每个 family 的 clean 值由 `derived_ops.OPS` 从 operand facts 重算；所有 twin 的 claim_value "
        "重放为 clean×factor / clean×multiplier / 备选公式值；corrected 永远等于重算真值",
        "- evidence: gold evidence 列表 == evidence_vars 所需 facts；每条 span 重放",
        "- template: 文本 == family 模板按 claim_value 渲染；同 family 共享 template_id 与 binding",
        "- anti-lookup: clean 结论的「数值+单位」短语不在文档中（否则是直接可查）",
        "- pairing: 每 family 恰好 1 clean T + ≥1 twin",
        "- U: absent 正则 0 命中、无 evidence",
        "- leakage: 题面无 doc_id/源文件名/判分字段；determinism: 重跑哈希一致",
        "",
    ]
    if report["errors"]:
        lines += ["## Errors"] + [f"- {e}" for e in report["errors"][:50]]
    (OUT_DIR / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # human review sheet
    docs = {d["doc_id"]: d for d in read_jsonl(OUT_DIR / "docs.jsonl")}
    facts = {f["fact_id"]: f for f in read_jsonl(OUT_DIR / "facts.jsonl")}
    claims = read_jsonl(OUT_DIR / "claims.jsonl")
    by_fam = defaultdict(list)
    for c in claims:
        if c.get("seed_fact_id"):
            by_fam[c["seed_fact_id"]].append(c)
    out = ["# Gold 复核单（派生多步主张）", ""]
    for key, members in by_fam.items():
        fam = FAM[key]
        clean = next(c for c in members if c["claim_type"] == "T")
        out.append(f"## {key} · {clean['claim']}")
        out.append(f"- 公式：`{fam['op']}` params={fam['params']} ｜ 结论：**{fmt_value(clean['claim_value'], fam['decimals'], fam['unit'])}**")
        for var in fam["evidence_vars"]:
            f = facts[clean["inputs"][var]]
            ctx = re.sub(r"\s+", " ", docs[f["doc_id"]]["text"][max(0, f["start"] - 55): f["end"] + 55])
            out.append(f"- 输入 `{var}` = {f['metric']} [{f['period']}] {f['value']} {f['unit']} · 锚点 {f['doc_id']}[{f['start']}:{f['end']}] `{f['quote']}` · …{ctx}…")
        for c in members:
            if c["claim_type"] == "T":
                continue
            out.append(f"- 孪生 {c['claim_type']}/{c['subtype']}：{c['claim']} → 应为 {c['corrected_value']} {c['corrected_unit']}")
        out.append("")
    out_dir = OUT_DIR / "gold_review.md"
    out_dir.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> None:
    report = check_all()
    write_reports(report)
    print(f"verify_derived: {'ALL PASS' if report['ok'] else 'FAILED'}")
    print(f"  docs={report['n_docs']} facts={report['n_facts']} families={report['n_families']} claims={report['n_claims']}")
    print(f"  verdicts={report['verdicts']}")
    print(f"  types={report['claim_types']} subtypes={report['subtypes']}")
    print(f"  determinism: {report['determinism']}")
    for e in report["errors"][:25]:
        print("  ERROR:", e)
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
