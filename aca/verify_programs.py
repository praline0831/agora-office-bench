"""Verify the program-synthesized chain dataset.

For every family:
  * re-execute its program from the FactGraph (facts.jsonl in SQLite), compare every recorded
    step result / scanned fact list, recompute the final value -> gold;
  * evidence list must equal the facts scanned/read by the program, with exact spans;
  * clean claim text must equal the family template rendered with the computed value;
  * E1/E2/E3 twins must reproduce true*factor / alt-expression / true*multiplier;
  * anti-lookup: the clean value+unit phrase must not occur in the source doc;
  * pairing: exactly one T and >=1 twin per family, all sharing template_id / binding.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
from collections import Counter, defaultdict

from .common import OUT_DIR, ROOT, parse_cell, read_jsonl, sha256_file
from .docstore import LazyDocs
from .factgraph import FactGraph, eval_expr, execute_program
from .periods import canon_period
from .gen_programs import fmt_claim
from .synth_chains import _phrase_present, display_unit

HASH_FILES = ["docs.jsonl", "facts.jsonl", "claims.jsonl", "questions.jsonl", "gold.jsonl"]
JUDGE_KEYS = {"verdict", "corrected_value", "corrected_unit", "binding", "evidence",
              "claim_value", "claim_unit", "source_fact_id", "absent_patterns"}


def _close(a, b) -> bool:
    if isinstance(a, str) or isinstance(b, str):
        return a == b
    a, b = float(a), float(b)
    return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))


def _compare_steps(recorded: list[dict], replayed: list[dict]) -> list[str]:
    errs = []
    if len(recorded) != len(replayed):
        return [f"program has {len(recorded)} steps, replay {len(replayed)}"]
    for i, (r, p) in enumerate(zip(recorded, replayed)):
        r_res, p_res = r.get("result", {}), p.get("result", {})
        if set(r_res) != set(p_res):
            errs.append(f"step {i} result keys {sorted(r_res)} != {sorted(p_res)}"); continue
        for k in r_res:
            if not _close(r_res[k], p_res[k]):
                errs.append(f"step {i} {k}: {r_res[k]!r} != {p_res[k]!r}")
        if r.get("scanned") != p.get("scanned"):
            errs.append(f"step {i} scanned list differs")
    return errs


def check_all() -> dict:
    errors: list[str] = []
    docs_list = read_jsonl(OUT_DIR / "docs.jsonl")
    facts = read_jsonl(OUT_DIR / "facts.jsonl")
    claims = read_jsonl(OUT_DIR / "claims.jsonl")
    questions = read_jsonl(OUT_DIR / "questions.jsonl")
    full = os.environ.get("ACA_FULL") == "1"
    docs = LazyDocs(OUT_DIR) if full else {d["doc_id"]: d for d in docs_list}
    fact_by_id = {f["fact_id"]: f for f in facts}
    fg = FactGraph(facts)

    manifest = json.loads((OUT_DIR / "manifest.json").read_text(encoding="utf-8"))
    if sha256_file(OUT_DIR / "docs.jsonl") != manifest["docs_sha256"]:
        errors.append("manifest docs_sha256 != docs.jsonl")
    if manifest.get("facts_sha256") and sha256_file(OUT_DIR / "facts.jsonl") != manifest["facts_sha256"]:
        errors.append("manifest facts_sha256 != facts.jsonl")
    used_docs = {c["doc_id"] for c in claims}
    for c in claims:
        for e in (c.get("evidence") or []):
            if e.get("doc_id"):
                used_docs.add(e["doc_id"])
    for d in docs_list:
        if full and d["doc_id"] not in used_docs:
            continue  # full mode: hash-check docs referenced by claims/evidence
        p = ROOT / "data" / "real_agora" / "docs" / d["source_file"]
        if not p.exists() or sha256_file(p) != d["source_sha256"]:
            errors.append(f"source changed/missing: {d['doc_id']}")
    for f in facts:
        d = docs.get(f["doc_id"])
        if d is None or d["text"][f["start"]:f["end"]] != f["quote"]:
            errors.append(f"fact anchor mismatch {f['fact_id']}"); continue
        parsed = parse_cell(f["quote"])
        if parsed is None or abs(parsed[0] - float(f["value"])) > max(1e-6, abs(float(f["value"])) * 1e-9):
            errors.append(f"fact value replay failed {f['fact_id']}")

    # duplicate claim texts
    seen_txt = Counter(c["claim"] for c in claims if c["claim_type"] != "U")
    for txt, n in seen_txt.items():
        if n > 1:
            errors.append(f"duplicate claim text x{n}: {txt[:70]}")

    # single-document claims: referenced metric must be unique to one table; T3 fee group scope
    for c in claims:
        if c["claim_type"] != "T":
            continue
        tmpl = (c.get("template_meta") or {}).get("template", "")
        if not tmpl.startswith("T"):
            continue
        evf = [fact_by_id[e["fact_id"]] for e in (c.get("evidence") or [])]
        for m in sorted({f["metric"] for f in evf}):
            rows = fg.q("SELECT COUNT(DISTINCT table_idx) n FROM facts WHERE doc_id=? AND metric=? "
                        "AND source='table'", (c["doc_id"], m))
            if not rows or rows[0]["n"] != 1:
                errors.append(f"{c['id']} T metric {m!r} appears in {rows[0]['n'] if rows else 0} tables")
        if tmpl == "T3" and c.get("program"):
            scanned = [fact_by_id[i] for i in c["program"][0].get("scanned", [])]
            if scanned:
                unit = scanned[0]["unit"]
                cp = canon_period(scanned[0]["period"])
                rows = fg.q("SELECT DISTINCT metric, period FROM facts WHERE doc_id=? AND unit=? "
                            "AND metric LIKE '%费用' AND source='table'", (c["doc_id"], unit))
                other = {r["metric"] for r in rows if canon_period(r["period"]) == cp}
                if other != {f["metric"] for f in scanned}:
                    errors.append(f"{c['id']} T3 fee-group scope differs from table group")

    families = defaultdict(list)
    for c in claims:
        if c.get("seed_fact_id"):
            families[c["seed_fact_id"]].append(c)

    # U claims
    for c in claims:
        if c["verdict"] != "INSUFFICIENT":
            continue
        if c.get("evidence") not in ([], None):
            errors.append(f"{c['id']} U has evidence")
        scope = c.get("u_scope_docs") or [c["doc_id"]]
        if c.get("u_scope_docs") and c["doc_id"] not in c["u_scope_docs"]:
            errors.append(f"{c['id']} U scope does not include the anchor doc")
        if not c.get("absent_patterns"):
            errors.append(f"{c['id']} U has no absence patterns")
        for did in scope:
            d = docs[did]
            for pat in c.get("absent_patterns") or []:
                if re.search(pat, d["text"]):
                    errors.append(f"{c['id']} U absent pattern {pat!r} matched in {did}")
            if not c.get("u_scope_docs"):
                for num in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", c["claim"]):
                    if re.fullmatch(r"(?:19|20)\d{2}", num):
                        continue
                    if len(num) >= 4 and num in d["text"]:
                        errors.append(f"{c['id']} U number {num!r} occurs in doc")

    # families
    for key, members in families.items():
        clean = [c for c in members if c["claim_type"] == "T"]
        twins = [c for c in members if c["claim_type"] != "T"]
        if len(clean) != 1:
            errors.append(f"family {key}: {len(clean)} clean claims")
            continue
        T = clean[0]
        meta = T.get("template_meta") or {}
        if "program" not in T:
            errors.append(f"family {key}: clean claim has no program"); continue
        unit, dec, lang = meta.get("unit"), meta.get("decimals"), meta.get("lang")
        prog = copy.deepcopy(T["program"])
        try:
            env, ev_ids, val = execute_program(prog, fg, fill=True)
        except Exception as e:  # noqa: BLE001
            errors.append(f"family {key}: program replay failed: {e}"); continue
        errors += [f"family {key}: {e}" for e in _compare_steps(T["program"], prog)]
        true = round(float(val), dec)
        if abs(float(T["claim_value"]) - true) > 1e-9:
            errors.append(f"family {key}: clean value {T['claim_value']} != recomputed {true}")
        if abs(float(T["corrected_value"] or 0)) > 1e-12:
            errors.append(f"family {key}: clean has corrected value")
        # evidence
        ev_ids_claim = [e.get("fact_id") for e in (T.get("evidence") or [])]
        if ev_ids_claim != ev_ids:
            errors.append(f"family {key}: evidence ids {ev_ids_claim[:4]}... != program {ev_ids[:4]}...")
        for e in T.get("evidence") or []:
            de = docs[e["doc_id"]]
            if de["text"][e["start"]:e["end"]] != e["quote"]:
                errors.append(f"family {key}: evidence span mismatch {e.get('fact_id')}")
            f = fact_by_id.get(e.get("fact_id"))
            if not f or (f["start"], f["end"], f["quote"]) != (e["start"], e["end"], e["quote"]):
                errors.append(f"family {key}: evidence differs from fact {e.get('fact_id')}")
        # text
        rendered = meta["text_template"].replace("{v}", fmt_claim(T["claim_value"], dec, unit, lang))
        if T["claim"] != rendered:
            errors.append(f"family {key}: clean text != template render")
        ev_doc_ids = sorted({e["doc_id"] for e in (T.get("evidence") or [])})
        if any(_phrase_present(docs[x]["text"], f"{T['claim_value']:,.{dec}f}", display_unit(unit, lang))
               for x in ev_doc_ids):
            errors.append(f"family {key}: clean value+unit phrase occurs in doc (lookup shortcut)")
        # twins
        for c in twins:
            if c["template_id"] != key:
                errors.append(f"{c['id']} template_id mismatch")
            if [e.get("fact_id") for e in c.get("evidence") or []] != ev_ids:
                errors.append(f"{c['id']} evidence != family evidence")
            if c["binding"] != T["binding"]:
                errors.append(f"{c['id']} binding mismatch")
            exp_text = meta["text_template"].replace("{v}", fmt_claim(c["claim_value"], dec, unit, lang))
            if c["claim"] != exp_text:
                errors.append(f"{c['id']} text != template render")
            der = c.get("perturbation") or {}
            if c["subtype"] == "value":
                fac = der.get("factor")
                pred = round(true * float(fac), dec)
                if not _close(c["claim_value"], pred) or _close(c["claim_value"], true):
                    errors.append(f"{c['id']} value twin mismatch (got {c['claim_value']}, want {pred})")
            elif c["subtype"] == "magnitude":
                mult = der.get("multiplier")
                pred = round(true * float(mult), dec)
                if not _close(c["claim_value"], pred) or _close(c["claim_value"], true):
                    errors.append(f"{c['id']} magnitude twin mismatch")
            elif c["subtype"] == "formula":
                pred = round(float(eval_expr(meta["alt_expr"], env)), dec)
                if not _close(c["claim_value"], pred) or _close(c["claim_value"], true):
                    errors.append(f"{c['id']} formula twin mismatch (got {c['claim_value']}, want {pred})")
            else:
                errors.append(f"{c['id']} unknown twin subtype {c['subtype']}")
            if c["verdict"] != "REFUTED" or not _close(c["corrected_value"], true) or c["corrected_unit"] != unit:
                errors.append(f"{c['id']} corrected value/unit wrong")
            if _close(c["claim_value"], true) and c["claim_unit"] == unit:
                errors.append(f"{c['id']} twin equals clean")
        if not twins:
            errors.append(f"family {key}: no twin")

    # leakage
    for q, c in zip(questions, claims):
        d = docs[c["doc_id"]]
        for tok in (d["doc_id"], d["source_file"], d["source_file"].split("_")[0]):
            if tok in q["prompt"]:
                errors.append(f"{q['id']} prompt leaks {tok!r}")
        lk = JUDGE_KEYS & set(q)
        if lk:
            errors.append(f"{q['id']} question contains judge keys {sorted(lk)}")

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

    templates = Counter(c.get("template_meta", {}).get("template") for c in claims
                        if c["claim_type"] == "T")
    ev_docs = {}
    for c in claims:
        if c["claim_type"] == "T":
            ev_docs[c["id"]] = sorted({e["doc_id"] for e in (c.get("evidence") or [])})
    ev_doc_counts = Counter(len(v) for v in ev_docs.values())
    cross_by_tmpl = Counter(c.get("template_meta", {}).get("template") for c in claims
                            if c["claim_type"] == "T" and len(ev_docs.get(c["id"], [])) > 1)
    all_docs_used = sorted({d for v in ev_docs.values() for d in v})
    all_domains = Counter(docs[d]["domain"] for d in all_docs_used)
    report = {
        "ok": not errors,
        "snapshot": manifest.get("snapshot_id", ""),
        "n_docs": len(docs_list), "n_facts": len(facts),
        "n_claims": len(claims), "n_families": len(families),
        "verdicts": dict(Counter(c["verdict"] for c in claims)),
        "claim_types": dict(Counter(c["claim_type"] for c in claims)),
        "subtypes": dict(Counter(c["subtype"] for c in claims)),
        "templates": dict(templates),
        "used_docs_total": len(all_docs_used),
        "used_docs_by_domain": dict(all_domains),
        "evidence_docs_per_family": {str(k): v for k, v in sorted(ev_doc_counts.items())},
        "cross_doc_families": sum(cross_by_tmpl.values()),
        "cross_doc_by_template": dict(cross_by_tmpl),
        "families_per_doc": dict(Counter(c["doc_id"] for c in claims if c["claim_type"] == "T")),
        "program_steps": dict(Counter(len(c["program"]) for c in claims if c["claim_type"] == "T")),
        "evidence_sizes": dict(Counter(len(c["evidence"]) for c in claims if c["claim_type"] == "T")),
        "determinism": determinism, "hashes": hashes, "errors": errors,
    }
    return report


def write_reports(report: dict) -> None:
    (OUT_DIR / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# ACA program-synthesized chain build report", "",
        f"- snapshot: `{report['snapshot']}` ｜ docs **{report['n_docs']}** ｜ facts **{report['n_facts']}** ｜ "
        f"families **{report['n_families']}** ｜ claims **{report['n_claims']}**",
        f"- templates: {report['templates']} ｜ program steps: {report['program_steps']} ｜ "
        f"evidence sizes: {report['evidence_sizes']}",
        f"- evidence docs per family: {report['evidence_docs_per_family']} ｜ cross-doc families: "
        f"{report['cross_doc_families']} ｜ docs used: {report['used_docs_total']} "
        f"{report['used_docs_by_domain']}",
        f"- families per doc: {report['families_per_doc']}",
        f"- verdicts: {report['verdicts']}",
        f"- types: {report['claim_types']} ｜ subtypes: {report['subtypes']}",
        f"- checks: **{'ALL PASS' if report['ok'] else 'FAILED'}** ｜ determinism: {report['determinism']}",
        "", "## Checks", "",
        "- sources / facts: sha256 + span replay + value reparse",
        "- program replay: 每 family 的 program 在 FactGraph(SQLite) 上逐步重放，逐步 result/scanned 一致，终值 = clean gold",
        "- evidence: 家族证据列表 == program 执行时的 scanned/read facts（含所有先决选择扫描的候选）",
        "- twins: E1 = clean×factor；E2 = alt 表达式在同一 env 上重算；E3 = clean×multiplier；全部 corrected = clean",
        "- text: claim == 家族模板按 claim_value 渲染；语言相关单位格式",
        "- anti-lookup: clean 结论的数值+单位短语不在源文档中",
        "- pairing / leakage / determinism 同上",
        "",
    ]
    if report["errors"]:
        lines += ["## Errors"] + [f"- {e}" for e in report["errors"][:60]]
    (OUT_DIR / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # review sheet
    docs = {d["doc_id"]: d for d in read_jsonl(OUT_DIR / "docs.jsonl")}
    claims = read_jsonl(OUT_DIR / "claims.jsonl")
    needed = {e["fact_id"] for c in claims for e in (c.get("evidence") or [])}
    facts = {}
    with open(OUT_DIR / "facts.jsonl", encoding="utf-8") as fh:
        for line in fh:
            fid = json.loads(line).get("fact_id")
            if fid in needed:
                facts[fid] = json.loads(line)
    by_fam = defaultdict(list)
    for c in claims:
        if c.get("seed_fact_id"):
            by_fam[c["seed_fact_id"]].append(c)
    out = ["# Gold 复核单（程序合成推理链）", ""]
    for key, members in by_fam.items():
        T = next(c for c in members if c["claim_type"] == "T")
        meta = T["template_meta"]
        evd = sorted({e["doc_id"] for e in T["evidence"]})
        out.append(f"## {key} ｜ template={meta['template']} ｜ {len(T['evidence'])} facts ｜ "
                   f"{len(evd)} docs" + (f" {evd}" if len(evd) > 1 else ""))
        out.append(f"- 主张：{T['claim']}")
        out.append(f"- 结论：**{fmt_claim(T['claim_value'], meta['decimals'], meta['unit'], meta['lang'])}**")
        out.append("- 程序执行轨迹：")
        for i, st in enumerate(T["program"]):
            op, res = st["op"], st.get("result", {})
            if op == "sel_period_extreme":
                d = f"选定 {st['out']}={res['period']}（value={res['value']}，扫描 {len(st.get('scanned', []))} 条）"
            elif op == "sel_growth_pair":
                d = f"选定 {st['out'][0]}={res['p_cur']}, {st['out'][1]}={res['p_prev']}（最大增速 {res['growth']:.4f}%）"
            elif op == "sel_group_extreme":
                d = f"选定 {st['out']}={res['metric']}（{res['n_candidates']} 个候选中最大，值 {res['value']}）"
            elif op == "sel_unit_extremes":
                d = f"{st['out']}=({res['max']}, {res['min']})"
            elif op == "sel_metric_extremes":
                d = f"{st['out']}=({res['max']}, {res['min']})"
            elif op == "sel_cross_doc_extreme":
                d = (f"跨档案扫描 {res['n_docs']} 份 -> 选定 {res['doc_id']} (table {res['table_idx']}) "
                     f"value={res['value']}")
            elif op == "sel_cross_doc_group_extremes":
                d = f"跨档案扫描 {res['n_docs']} 份 -> max={res['max']} min={res['min']}"
            elif op == "sel_cross_doc_growth_extreme":
                d = (f"跨档案扫描 {res['n_docs']} 份 -> 选定 {res['doc_id']} "
                     f"growth={res['growth']:.4f}%")
            elif op == "sel_cross_doc_ratio_stats":
                d = (f"跨档案 {res['n_groups']} 组：rmax={res['rmax']:.2f} rmin={res['rmin']:.2f} "
                     f"rmean1={res['rmean1']:.2f} w1={res['rweighted1']:.2f}"
                     + (f" meandiff={res['rmeandiff']:.2f} wdiff={res['rweighted_diff']:.2f}"
                        if "rmeandiff" in res else ""))
            elif op == "sel_cross_doc_extreme_join":
                d = (f"跨档案扫描 {res['n_docs']} 份 -> hi={res['hi_doc']} lo={res['lo_doc']} "
                     f"N_hi={res['n_hi']} N_lo={res['n_lo']}")
            elif op == "lookup":
                d = f"{st['out']} = {res.get('metric')}[{res.get('period')}] = {res['value']}"
            else:
                d = f"{st['out']} = {res.get('value')}"
            out.append(f"  {i+1}. `{op}` → {d}")
        evs = [f"{e['fact_id']} {facts[e['fact_id']]['metric']}[{facts[e['fact_id']]['period']}]={facts[e['fact_id']]['value']}" for e in T["evidence"]]
        out.append("- 证据：" + "；".join(evs[:8]))
        for c in members:
            if c["claim_type"] != "T":
                out.append(f"- 孪生 {c['claim_type']}/{c['subtype']}：{c['claim']} → 应为 {fmt_claim(c['corrected_value'], meta['decimals'], meta['unit'], meta['lang'])}")
        out.append("")
    (OUT_DIR / "gold_review.md").write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> None:
    report = check_all()
    write_reports(report)
    print(f"verify_programs: {'ALL PASS' if report['ok'] else 'FAILED'}")
    print(f"  docs={report['n_docs']} facts={report['n_facts']} families={report['n_families']} claims={report['n_claims']}")
    print(f"  templates={report['templates']}  program_steps={report['program_steps']}  evidence_sizes={report['evidence_sizes']}")
    print(f"  evidence_docs_per_family={report['evidence_docs_per_family']}  cross_doc_families={report['cross_doc_families']}")
    print(f"  used_docs={report['used_docs_total']}  by_domain={report['used_docs_by_domain']}")
    print(f"  verdicts={report['verdicts']}")
    print(f"  determinism: {report['determinism']}")
    for e in report["errors"][:25]:
        print("  ERROR:", e)
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
