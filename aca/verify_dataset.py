"""Stage 4 verify_dataset: replay every gold answer against the frozen archive.

Checks (all deterministic, no model calls):
  1 sources     manifest / docs sha256 match; all doc_ids resolve
  2 facts       every fact anchor is an exact substring at its character offsets, and the
                printed quote re-parses to the stored value
  3 claims      per claim: anchor replay, verdict <-> gold consistency, corrected value,
                E3 unit mismatch, U supports nothing (absent patterns & number not in doc)
  4 leakage     questions contain no doc_id / source filename and no judge-side fields
  5 determinism file hashes equal the baseline recorded on the previous run
  6 quotas      verdict / claim-type counts

Writes report.json and report.md; exit code 1 if any check fails.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from .common import OUT_DIR, ROOT, parse_cell, read_jsonl, sha256_file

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

    # 1 sources ---------------------------------------------------------------
    manifest = json.loads((OUT_DIR / "manifest.json").read_text(encoding="utf-8"))
    if sha256_file(OUT_DIR / "docs.jsonl") != manifest["docs_sha256"]:
        errors.append("manifest docs_sha256 != docs.jsonl")
    for d in docs:
        p = ROOT / "data" / "real_agora" / "docs" / d["source_file"]
        if not p.exists() or sha256_file(p) != d["source_sha256"]:
            errors.append(f"source file changed/missing: {d['doc_id']}")

    # 2 facts -----------------------------------------------------------------
    bad_anchor = bad_value = 0
    for f in facts:
        d = doc_by_id.get(f["doc_id"])
        if d is None:
            errors.append(f"fact {f['fact_id']} bad doc_id"); continue
        if d["text"][f["start"]:f["end"]] != f["quote"]:
            bad_anchor += 1
            errors.append(f"fact anchor mismatch {f['fact_id']}")
            continue
        parsed = parse_cell(f["quote"])
        if parsed is None or abs(parsed[0] - float(f["value"])) > max(1e-6, abs(float(f["value"])) * 1e-9):
            bad_value += 1
            errors.append(f"fact value replay failed {f['fact_id']}: quote={f['quote']!r} stored={f['value']} parsed={parsed}")
    if bad_anchor:
        errors.append(f"{bad_anchor} fact anchors fail replay")
    if bad_value:
        errors.append(f"{bad_value} fact values fail replay")

    # 3 claims ----------------------------------------------------------------
    for c in claims:
        g = next((x for x in gold if x["id"] == c["id"]), None)
        if g is None:
            errors.append(f"claim {c['id']} missing gold"); continue
        d = doc_by_id[c["doc_id"]]
        ev = c["evidence"]
        if c["verdict"] in ("SUPPORTED", "REFUTED"):
            if not ev:
                errors.append(f"{c['id']} has no evidence"); continue
            if d["text"][ev["start"]:ev["end"]] != ev["quote"]:
                errors.append(f"{c['id']} gold anchor mismatch")
            src = fact_by_id.get(c["source_fact_id"])
            if src is None:
                errors.append(f"{c['id']} source fact missing")
            else:
                if src["start"] != ev["start"] or src["end"] != ev["end"]:
                    errors.append(f"{c['id']} gold anchor != source fact anchor")
                if abs(src["value"] - float(c["corrected_value"] if c["verdict"] == "REFUTED" else c["claim_value"])) > 1e-9:
                    errors.append(f"{c['id']} gold value != source fact value")
                b = c["binding"]
                if (b["metric"], b["period"], b["unit"]) != (src["metric"], src["period"], src["unit"]):
                    errors.append(f"{c['id']} binding != source fact")
            if c["claim_type"] == "T":
                if c["claim_value"] != src["value"] or c["claim_unit"] != src["unit"]:
                    errors.append(f"{c['id']} T claim value/unit != fact")
            else:  # REFUTED
                if not (c["claim_value"] != c["corrected_value"] or c["claim_unit"] != c["corrected_unit"]):
                    errors.append(f"{c['id']} REFUTED claim is identical to gold")
                if c.get("seed_fact_id"):
                    if c["claim_type"] in ("E1", "E3"):
                        if c["source_fact_id"] != c["seed_fact_id"]:
                            errors.append(f"{c['id']} {c['claim_type']} gold must be the seed fact")
                        if c.get("claim_binding") != c["binding"]:
                            errors.append(f"{c['id']} {c['claim_type']} claim binding should equal gold binding")
                    elif c["claim_type"] == "E2":
                        seed = fact_by_id.get(c["seed_fact_id"])
                        if seed is None:
                            errors.append(f"{c['id']} E2 seed fact missing")
                        else:
                            if abs(float(seed["value"]) - float(c["claim_value"])) > 1e-9:
                                errors.append(f"{c['id']} E2 claim value != seed fact value")
                            if c["source_fact_id"] == c["seed_fact_id"]:
                                errors.append(f"{c['id']} E2 gold must be the neighbour fact, not the seed")
                            # the value was taken from a DIFFERENT binding than the one the claim names
                            if (seed["metric"], seed["period"]) == (c["binding"]["metric"], c["binding"]["period"]):
                                errors.append(f"{c['id']} E2 seed has the same binding as gold")
                        if c.get("claim_binding") != c["binding"]:
                            errors.append(f"{c['id']} E2 claim names a different binding from gold")
        else:  # INSUFFICIENT
            if ev is not None:
                errors.append(f"{c['id']} U has evidence")
            for pat in c["absent_patterns"] or []:
                if re.search(pat, d["text"]):
                    errors.append(f"{c['id']} U absent pattern {pat!r} matched doc")
            # the number we put in the claim must itself not occur in the doc
            for num in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", c["claim"]):
                if re.fullmatch(r"(?:19|20)\d{2}", num):
                    continue  # a year is context, not the claimed quantity
                if len(num) >= 4 and num in d["text"]:
                    errors.append(f"{c['id']} U number {num!r} occurs in doc")

    # 3b twin pairing ---------------------------------------------------------
    families = defaultdict(list)
    for c in claims:
        if c.get("seed_fact_id"):
            families[c["seed_fact_id"]].append(c)
    twin_stats = {}
    for fid, members in families.items():
        clean = [c for c in members if c["claim_type"] == "T"]
        pert = [c for c in members if c["claim_type"] != "T"]
        if len(clean) != 1:
            errors.append(f"family {fid} should have exactly 1 clean twin, has {len(clean)}")
        if not pert:
            errors.append(f"family {fid} has no perturbed twin")
        tpls = {c.get("template_id") for c in members}
        if len(tpls) != 1:
            errors.append(f"family {fid} mixes templates {sorted(str(x) for x in tpls)}")
        if clean and pert and all(c["claim"] == clean[0]["claim"] for c in pert):
            errors.append(f"family {fid} perturbed twin text is identical to clean")
        sub = "+".join(sorted(c["claim_type"] for c in pert))
        twin_stats[sub] = twin_stats.get(sub, 0) + 1

    # 4 leakage ---------------------------------------------------------------
    for q, c in zip(questions, claims):
        d = doc_by_id[c["doc_id"]]
        blob = q["prompt"]
        for tok in (d["doc_id"], d["source_file"], d["source_file"].split("_")[0]):
            if tok in blob:
                errors.append(f"{q['id']} prompt leaks {tok!r}")
        leak_keys = JUDGE_KEYS & set(q)
        if leak_keys:
            errors.append(f"{q['id']} question contains judge keys {sorted(leak_keys)}")
    for c in claims:
        pass  # claims.jsonl is internal by design

    # 5 determinism -----------------------------------------------------------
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

    # 6 quotas ----------------------------------------------------------------
    verdicts = Counter(c["verdict"] for c in claims)
    types = Counter(c["claim_type"] for c in claims)
    per_doc = Counter(c["doc_id"] for c in claims)
    fact_src = Counter(f["source"] for f in facts)

    report = {
        "ok": not errors,
        "snapshot": read_manifest_snapshot(),
        "n_docs": len(docs),
        "n_facts": len(facts),
        "facts_by_source": dict(fact_src),
        "n_claims": len(claims),
        "verdicts": dict(verdicts),
        "claim_types": dict(types),
        "claims_per_doc": dict(per_doc),
        "twin_families": len(families),
        "family_shapes": twin_stats,
        "determinism": determinism,
        "hashes": hashes,
        "errors": errors,
        "fact_stats": _fact_stats(facts, docs),
    }
    return report


def read_manifest_snapshot() -> str:
    try:
        return json.loads((OUT_DIR / "manifest.json").read_text(encoding="utf-8"))["snapshot_id"]
    except Exception:
        return ""


def _fact_stats(facts: list[dict], docs: list[dict]) -> list[dict]:
    rows = []
    for d in docs:
        fs = [f for f in facts if f["doc_id"] == d["doc_id"]]
        rows.append({
            "doc_id": d["doc_id"], "domain": d["domain"], "chars": d["n_chars"],
            "facts": len(fs),
            "table": sum(1 for f in fs if f["source"] == "table"),
            "prose": sum(1 for f in fs if f["source"] == "prose"),
            "custom": sum(1 for f in fs if f["source"] == "custom"),
        })
    return rows


def write_report(report: dict) -> None:
    (OUT_DIR / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# ACA smoke build report", "",
        f"- snapshot: `{report['snapshot']}`",
        f"- docs: **{report['n_docs']}** ｜ facts: **{report['n_facts']}** {report['facts_by_source']} ｜ claims: **{report['n_claims']}**",
        f"- verdicts: {report['verdicts']} ｜ types: {report['claim_types']}",
        f"- claims per doc: {report['claims_per_doc']}",
        f"- twin families: {report.get('twin_families')} ｜ family shapes: {report.get('family_shapes')}",
        f"- checks: **{'ALL PASS' if report['ok'] else 'FAILED'}** ｜ determinism: {report['determinism']}",
        "", "## Mined facts per doc", "",
        "| doc | domain | chars | facts | table | prose | custom |", "|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in report["fact_stats"]:
        lines.append(f"| {r['doc_id']} | {r['domain']} | {r['chars']:,} | {r['facts']} | {r['table']} | {r['prose']} | {r['custom']} |")
    lines += ["", "## Checks", ""]
    if report["ok"]:
        lines += [
            "1. **sources** — docs.jsonl sha256 与源文档 sha256 全部一致",
            "2. **facts** — 每条事实的 `text[start:end] == quote`，且 quote 重新解析等于存的值",
            "3. **claims** — gold 锚点逐一重放；T 的值/单位等于事实；REFUTED 与 gold 不同（值或单位）；U 的 absent 正则全库 0 命中、且主张里的数字不在文档中",
            "4. **leakage** — 题面不含 doc_id / 源文件名 / 文件名前缀，不含任何判分字段",
            "**3b. pairing** — 每个 seed 事实恰好 1 条 clean T、至少 1 条扰动孪生，同 family 同一模板；E1/E3 gold=seed 事实；E2 说法绑定=gold 绑定、但值取自另一个绑定的事实",
            f"5. **determinism** — {report['determinism']}",
            "6. **quotas** — 见上",
        ]
    else:
        lines += [f"- {e}" for e in report["errors"]]
    (OUT_DIR / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    # Legacy V2/smoke checker: needs facts.jsonl, which the V3.2 benchmark does not ship.
    if not (OUT_DIR / "facts.jsonl").exists():
        raise SystemExit(
            f"verify_dataset is the legacy V2 checker and requires {OUT_DIR / 'facts.jsonl'}.\n"
            "For the V3.2 hard-65 benchmark use:\n"
            "  python -m aca.v3 --verify --no-determinism\n"
            "  python -m aca.verifier --self-test\n"
            "Or run this legacy checker on data/aca_smoke via ACA_OUT_DIR=data/aca_smoke."
        )
    report = check_all()
    write_report(report)
    print(f"verify_dataset: {'ALL PASS' if report['ok'] else 'FAILED'}")
    print(f"  docs={report['n_docs']} facts={report['n_facts']} claims={report['n_claims']}")
    print(f"  verdicts={report['verdicts']} types={report['claim_types']}")
    print(f"  determinism: {report['determinism']}")
    for e in report["errors"][:25]:
        print("  ERROR:", e)
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
