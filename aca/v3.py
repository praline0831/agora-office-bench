"""V3 hardening layer over the V2 ACA dataset.

Hardenings (all deterministic):
  1. Claim wording obfuscation: unit wording ("百万元" -> "百万人民币") and Chinese
     forecast-year suffix ("2024E" -> "2024年预测"); metric names are NOT rewritten
     because synonyms collide with real row labels in the archive (see audit 2026-12-21).
  2. Binding-level evidence: a valid answer must quote, for every gold fact, a short
     fragment that contains the numeric cell AND the row label, plus the column header
     (period) and (when available) the table unit.  Bare numbers or huge table dumps no
     longer pass (quotes > MAX_QUOTE characters are ignored for binding coverage).
  3. Structural hygiene: only archive-scoped cross-document templates X1-X5/X7 (single-doc
     T1-T3 were ambiguous across same-company reports); skip families whose scope metric
     label has ambiguous synonyms/variants (P/E, P/S, 归母净利润/权益, 总资产, EBIT);
     skip OCR-malformed numbers and require every binding term verbatim in the document.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from .common import ROOT, read_jsonl, write_jsonl, sha256_file
from .verifier import _covers, _ev_list, score_one

V2_DIR = ROOT / "data" / "aca_full_run"
V3_DIR = ROOT / "data" / "aca_v3"
DOCS_DIR = ROOT / "data" / "real_agora" / "docs"
MAX_QUOTE = 700

HARD_TEMPLATES = {"X1", "X2", "X3", "X4", "X5", "X7"}

# Metric synonyms are intentionally NOT rewritten: labels such as 归母净利润 / 总资产 /
# 经营活动现金净流量 already exist as real row labels in the archive, so rewriting a
# scope metric into another label silently changes which archives are in scope.
ALIASES: list[tuple[str, str]] = []

# Metrics whose row label has many near-identical spellings (市盈率(PE) / 市盈率 P/E / P/E ...)
# or whose concept is split across several labels (归母净利润 vs 归属于母公司股东的净利润):
# archive-wide scope over "archives disclosing metric M" is not well-defined for them.
SENSITIVE_METRIC = re.compile(
    r"(?:市盈率|市销率|市净率|P/E|P/S|市现率|EV/EBIT|EV/EBITDA)"
    r"|(?:归属于?.*(?:净利润|权益)|归母.*(?:净利润|权益)|归属于?母公司.*)"
    r"|^(?:总资产|净资产|归母净利润|归母净资产|净利润（归母）|EBIT)$"
)

V3_PROMPT = (
    "判断下面这条主张能否由档案中的事实推出。只输出 JSON："
    '{"verdict":"SUPPORTED|REFUTED|INSUFFICIENT","corrected_value":数字或null,'
    '"corrected_unit":"单位或null","evidence":[{"doc_id":"doc_Rxxxxx","quote":"档案原文逐字片段"}]}。'
    "SUPPORTED=档案能推出该结论；REFUTED=档案与主张矛盾（corrected_value 给正确值、corrected_unit 给单位）；"
    "INSUFFICIENT=档案证据不足。evidence 必须覆盖推出结论（或核对矛盾）所需的全部原文片段；"
    "每个数值的证据片段必须同时包含所在表格的【行标签】与【数值】，并另给【列头期间】和【单位】的原文片段；"
    "跨档案比较时覆盖所有参与比较的档案。每条 quote 必须是档案原文连续子串且不超过 700 字符。"
    "指标口径：题中指标名称指档案表格内的行标签名称（去空格与括号内单位后字面一致），同义但不同名的行不算同一指标。"
    f"\n主张："
)


def malformed_number(q: str) -> bool:
    q = (q or "").strip()
    if re.fullmatch(r"-?\d{1,3}(?:,\d+)+(?:\.\d+)?", q):
        parts = q.split(".")[0].split(",")
        if any(len(p) != 3 for p in parts[1:]):
            return True
    if re.fullmatch(r"-?\d+(?:\.\d+){2,}", q):
        return True
    return False


def obfuscate(text: str, lang: str = "zh") -> tuple[str, list[str]]:
    applied: list[str] = []
    s = text
    s2 = s.replace("以百万元披露", "以百万人民币为单位披露")
    if s2 != s:
        s = s2
        applied.append("unit_phrase")
    mapping = {a: b for a, b in ALIASES if a != b and a in s}
    if mapping:
        pat = re.compile("|".join(re.escape(k) for k in sorted(mapping, key=len, reverse=True)))
        s = pat.sub(lambda m: mapping[m.group(0)], s)
        applied.extend(f"{a}->{b}" for a, b in mapping.items())
    if "百万元" in s:
        s = s.replace("百万元", "百万人民币")
        applied.append("百万元->百万人民币")
    if lang == "zh":
        s2 = re.sub(r"(\d{4})E", r"\1年预测", s)
        if s2 != s:
            s = s2
            applied.append("YYYYE->YYYY年预测")
    return s, applied


# ---------------------------------------------------------------- oracle/binding
def _row_quote(text: str, st: int, en: int, label: str) -> str | None:
    lo = text.rfind("<tr", 0, st + 1)
    hi = text.find("</tr>", en)
    if lo >= 0 and hi >= 0:
        hi = hi + 5
        row = text[lo:hi]
        if len(row) <= MAX_QUOTE and label in row:
            return row
    lo = max(0, st - 280)
    hi = min(len(text), en + 280)
    frag = text[lo:hi]
    if len(frag) <= MAX_QUOTE and label in frag:
        return frag
    return None


def _period_quote(text: str, period: str, near: int) -> str | None:
    best = None
    for m in re.finditer(re.escape(period), text):
        pos = m.start()
        if abs(pos - near) > 6000:
            continue
        lo = text.rfind("<tr", 0, pos + 1)
        hi = text.find("</tr>", pos)
        if lo >= 0 and hi >= 0:
            hi = hi + 5
            if hi - lo <= MAX_QUOTE:
                cand = (abs(pos - near), text[lo:hi])
                if best is None or cand[0] < best[0]:
                    best = cand
    if best:
        return best[1]
    idx = text.find(period)
    if idx >= 0:
        return text[max(0, idx - 70): idx + len(period) + 70]
    return None


def _unit_quote(text: str, unit: str) -> str | None:
    idx = text.find(unit)
    if idx < 0:
        return None
    return text[max(0, idx - 50): idx + len(unit) + 50]


def oracle_quotes(text: str, b: dict) -> list[str]:
    quotes = []
    rq = _row_quote(text, b["start"], b["end"], b["row_label"])
    if rq:
        quotes.append(rq)
    pq = _period_quote(text, b["period_text"], b["start"])
    if pq:
        quotes.append(pq)
    if b.get("unit_text"):
        uq = _unit_quote(text, b["unit_text"])
        if uq:
            quotes.append(uq)
    seen = set()
    out = []
    for q in quotes:
        if q and q not in seen and len(q) <= MAX_QUOTE:
            seen.add(q)
            out.append(q)
    return out


def binding_score(pred_evs: list[dict], bindings: list[dict], text_fn) -> dict:
    """Strict binding check: short quotes must cover value+label, period and unit."""
    by_doc: dict[str, list[str]] = defaultdict(list)
    for e in pred_evs or []:
        q = e.get("quote") or ""
        if q and len(q) <= MAX_QUOTE:
            by_doc[e.get("doc_id")].append(q)
    n = len(bindings)
    fact_ok = lb_ok = per_ok = unit_ok = 0
    for b in bindings:
        txt = text_fn(b["doc_id"])
        qs = by_doc.get(b["doc_id"], [])
        row_hit = False
        for q in qs:
            if b["row_label"] in q and _covers([{"doc_id": b["doc_id"], "quote": q}], txt, b):
                row_hit = True
                break
        period_hit = any(b["period_text"] in q for q in qs)
        unit_hit = True if not b.get("unit_text") else any(b["unit_text"] in q for q in qs)
        lb_ok += row_hit
        per_ok += period_hit
        unit_ok += unit_hit
        fact_ok += (row_hit and period_hit and unit_hit)
    return {
        "binding_facts_ok": fact_ok,
        "binding_total": n,
        "binding_row_ok": lb_ok,
        "binding_period_ok": per_ok,
        "binding_unit_ok": unit_ok,
        "binding_ok": n > 0 and fact_ok == n,
    }


# ---------------------------------------------------------------- build
def _doc_text(docs_by_id: dict, did: str, cache: dict) -> str:
    if did not in cache:
        row = docs_by_id[did]
        cache[did] = (DOCS_DIR / row["source_file"]).read_text(encoding="utf-8", errors="replace")
    return cache[did]


def build(v2: Path = V2_DIR, out: Path = V3_DIR) -> dict:
    docs = read_jsonl(v2 / "docs.jsonl")
    docs_by_id = {d["doc_id"]: d for d in docs}
    claims2 = read_jsonl(v2 / "claims.jsonl")
    golds2 = {g["id"]: g for g in read_jsonl(v2 / "gold.jsonl")}

    # only load fact metadata needed by candidate families
    families = defaultdict(list)
    for c in claims2:
        tmpl = (c.get("template_meta") or {}).get("template")
        if tmpl in HARD_TEMPLATES:
            families[c["family_id"]].append(c)
    needed = {e["fact_id"] for ms in families.values() for c in ms for e in (c.get("evidence") or [])}
    facts = {}
    for line in open(v2 / "facts.jsonl", encoding="utf-8"):
        f = json.loads(line)
        if f["fact_id"] in needed:
            facts[f["fact_id"]] = f

    text_cache: dict = {}
    out_claims, out_golds, out_questions = [], [], []
    skipped = Counter()
    skipped_detail = []
    alias_counts = Counter()
    tmpl_counts = Counter()

    for fid, members in sorted(families.items()):
        ref = next((c for c in members if c["claim_type"] == "T"), None)
        if ref is None:
            skipped["no_clean_member"] += 1
            continue
        tmpl = ref["template_meta"]["template"]
        # reject archive-scope families whose selection metric label is ambiguous
        sel_metrics = []
        for st in (ref.get("program") or []):
            a = st.get("args") or {}
            if isinstance(a.get("metric"), str) and st["op"] in (
                    "sel_cross_doc_extreme", "sel_cross_doc_group_extremes",
                    "sel_cross_doc_growth_extreme", "sel_cross_doc_extreme_join"):
                sel_metrics.append(a["metric"])
            if st["op"] == "sel_cross_doc_ratio_stats":
                for k in ("num", "den"):
                    if isinstance(a.get(k), str):
                        sel_metrics.append(a[k])
        bad_metric = next((m for m in sel_metrics if SENSITIVE_METRIC.search(m)), None)
        if bad_metric:
            skipped["sensitive_metric"] += 1
            if len(skipped_detail) < 20:
                skipped_detail.append({"family": fid, "reason": f"sensitive_metric:{bad_metric}"})
            continue
        bindings = []
        bad_reason = None
        for e in ref["evidence"]:
            f = facts.get(e["fact_id"])
            if not f:
                bad_reason = "missing_fact"
                break
            q = e.get("quote") or ""
            if malformed_number(q):
                bad_reason = f"malformed_number:{q}"
                break
            txt = _doc_text(docs_by_id, e["doc_id"], text_cache)
            label = (f.get("row_label") or f.get("metric") or "").strip()
            period = (f.get("period") or "").strip()
            unit = (f.get("unit") or "").strip()
            if not label or label not in txt:
                bad_reason = f"label_not_in_doc:{label!r}"
                break
            if not period or period not in txt:
                bad_reason = f"period_not_in_doc:{period!r}"
                break
            unit_req = unit if (unit and unit in txt and unit not in ("%", "")) else ""
            bindings.append({
                "fact_id": e["fact_id"], "doc_id": e["doc_id"],
                "start": e["start"], "end": e["end"], "quote": q,
                "row_label": label, "period_text": period, "unit_text": unit_req,
            })
        if bad_reason:
            skipped[bad_reason.split(":")[0]] += 1
            if len(skipped_detail) < 20:
                skipped_detail.append({"family": fid, "reason": bad_reason})
            continue

        # verify an oracle answer (built from raw document) passes both base + binding rules
        doc_texts = {}
        evs = []
        for b in bindings:
            txt = _doc_text(docs_by_id, b["doc_id"], text_cache)
            doc_texts[b["doc_id"]] = txt
            for q in oracle_quotes(txt, b):
                evs.append({"doc_id": b["doc_id"], "quote": q})
        gold_t = golds2[ref["id"]]
        pred = {"id": ref["id"], "verdict": gold_t["verdict"],
                "corrected_value": gold_t.get("corrected_value"),
                "corrected_unit": gold_t.get("corrected_unit"), "evidence": evs}
        base = score_one(pred, gold_t, doc_texts)
        bscore = binding_score(evs, bindings, lambda d: doc_texts[d])
        if not base["strict"] or not bscore["binding_ok"]:
            skipped["oracle_binding_fail"] += 1
            if len(skipped_detail) < 20:
                skipped_detail.append({"family": fid, "reason": f"oracle fail base={base['strict']} "
                                       f"binding={bscore['binding_facts_ok']}/{bscore['binding_total']}"})
            continue

        for c in members:
            lang = docs_by_id[c["doc_id"]].get("language", "zh")
            new_text, applied = obfuscate(c["claim"], lang)
            nums_o = re.findall(r"-?\d[\d,]*(?:\.\d+)?", c["claim"])
            nums_n = re.findall(r"-?\d[\d,]*(?:\.\d+)?", new_text)
            if nums_o != nums_n:
                skipped["obfuscation_changed_numbers"] += 1
                continue
            for a in applied:
                alias_counts[a.split("->")[0] if "->" in a else a] += 1
            tmpl_counts[tmpl] += 1
            g = dict(golds2[c["id"]])
            g["bindings"] = bindings
            g["v3"] = True
            new_c = dict(c)
            new_c["claim"] = new_text
            new_c["base_claim"] = c["claim"]
            new_c["alias_applied"] = applied
            new_c["domain"] = docs_by_id[c["doc_id"]]["domain"]
            new_c["v3"] = True
            out_claims.append(new_c)
            out_golds.append(g)
            out_questions.append({"id": c["id"], "domain": new_c["domain"], "claim": new_text,
                                  "prompt": V3_PROMPT + new_text})

    out.mkdir(parents=True, exist_ok=True)
    (out / "docs.jsonl").write_text((v2 / "docs.jsonl").read_text(encoding="utf-8"), encoding="utf-8")
    write_jsonl(out / "claims.jsonl", out_claims)
    write_jsonl(out / "gold.jsonl", out_golds)
    write_jsonl(out / "questions.jsonl", out_questions)
    manifest = {
        "version": "aca_v3",
        "parent": str(v2),
        "n_claims": len(out_claims),
        "n_families": len(out_claims) // 3,
        "templates": dict(tmpl_counts),
        "aliases_applied": dict(alias_counts),
        "skipped": dict(skipped),
        "skipped_detail": skipped_detail,
        "max_quote": MAX_QUOTE,
        "docs_sha256": sha256_file(out / "docs.jsonl"),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


# ---------------------------------------------------------------- verify
def verify(v3: Path = V3_DIR, limit: int | None = None) -> dict:
    docs = read_jsonl(v3 / "docs.jsonl")
    docs_by_id = {d["doc_id"]: d for d in docs}
    claims = {c["id"]: c for c in read_jsonl(v3 / "claims.jsonl")}
    golds = {g["id"]: g for g in read_jsonl(v3 / "gold.jsonl")}
    errors = []
    txt_cache: dict = {}
    stats = Counter()
    oracle_fail = []
    nobind_pass = Counter()

    for gid, g in golds.items():
        c = claims.get(gid)
        if c is None:
            errors.append(f"{gid}: missing claim")
            continue
        tmpl = (c.get("template_meta") or {}).get("template")
        stats[f"tpl:{tmpl}"] += 1
        # baseline checks on anchors
        for e in g.get("evidence") or []:
            if e["doc_id"] not in docs_by_id:
                errors.append(f"{gid}: unknown doc {e['doc_id']}")
                continue
            txt = _doc_text(docs_by_id, e["doc_id"], txt_cache)
            if txt[e["start"]:e["end"]] != e["quote"]:
                errors.append(f"{gid}: anchor mismatch {e['doc_id']} {e['start']}:{e['end']}")
        # bindings exist
        binds = g.get("bindings") or []
        if not binds:
            errors.append(f"{gid}: no bindings")
            continue
        for b in binds:
            txt = _doc_text(docs_by_id, b["doc_id"], txt_cache)
            for k, fld in (("row_label", "row_label"), ("period_text", "period_text")):
                v = b.get(fld) or ""
                if not v or v not in txt:
                    errors.append(f"{gid}: {k} missing in doc {b['doc_id']} {v!r}")
            if b.get("unit_text") and b["unit_text"] not in txt:
                errors.append(f"{gid}: unit missing in doc {b['doc_id']}")
        if limit and stats["checked"] >= limit:
            continue
        stats["checked"] += 1
        # oracle answer
        doc_texts, evs = {}, []
        for b in binds:
            txt = _doc_text(docs_by_id, b["doc_id"], txt_cache)
            doc_texts[b["doc_id"]] = txt
            for q in oracle_quotes(txt, b):
                evs.append({"doc_id": b["doc_id"], "quote": q})
        pred = {"id": gid, "verdict": g["verdict"], "corrected_value": g.get("corrected_value"),
                "corrected_unit": g.get("corrected_unit"), "evidence": evs}
        base = score_one(pred, g, doc_texts)
        bscore = binding_score(evs, binds, lambda d: doc_texts[d])
        if not (base["strict"] and bscore["binding_ok"]):
            oracle_fail.append({"id": gid, "base": base, "binding": bscore})
        else:
            stats["oracle_ok"] += 1
        # bare-number evidence: base passes, binding must fail
        bare = [{"doc_id": e["doc_id"], "quote": e["quote"]} for e in g["evidence"]]
        pred_b = {"id": gid, "verdict": g["verdict"], "corrected_value": g.get("corrected_value"),
                  "corrected_unit": g.get("corrected_unit"), "evidence": bare}
        base_b = score_one(pred_b, g, doc_texts)
        bscore_b = binding_score(bare, binds, lambda d: doc_texts[d])
        if base_b["strict"] and bscore_b["binding_ok"]:
            nobind_pass["unexpected_pass"] += 1
        elif base_b["strict"] and not bscore_b["binding_ok"]:
            nobind_pass["rejected_by_binding"] += 1

    report = {
        "n_claims": len(claims),
        "by_template": {k[4:]: v for k, v in stats.items() if k.startswith("tpl:")},
        "oracle_ok": stats["oracle_ok"],
        "errors_n": len(errors),
        "errors_sample": errors[:20],
        "oracle_fail_n": len(oracle_fail),
        "oracle_fail_sample": [{"id": x["id"], "binding": x["binding"]} for x in oracle_fail[:10]],
        "bare_quotes": dict(nobind_pass),
    }
    (v3 / "verify_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (v3 / "report.md").write_text(
        "# ACA V3 hardening report\n\n"
        f"- claims: {report['n_claims']} (families ≈ {report['n_claims'] // 3})\n"
        f"- by template: {report['by_template']}\n"
        f"- oracle strict+binding pass: {report['oracle_ok']} / {stats['checked']}\n"
        f"- structural errors: {report['errors_n']}\n"
        f"- oracle failures: {report['oracle_fail_n']}\n"
        f"- bare-number evidence: {report['bare_quotes']} (base strict passes but binding rejects)\n"
        f"- evidence quotes limited to ≤ {MAX_QUOTE} chars; binding requires value+row label in one quote,\n"
        "  plus column header (period) and table unit quotes.\n",
        encoding="utf-8",
    )
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--v2", default=str(V2_DIR))
    ap.add_argument("--out", default=str(V3_DIR))
    args = ap.parse_args()
    if args.build:
        m = build(Path(args.v2), Path(args.out))
        print(json.dumps(m, ensure_ascii=False, indent=2))
    if args.verify:
        r = verify(Path(args.out))
        print(json.dumps(r, ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    main()
