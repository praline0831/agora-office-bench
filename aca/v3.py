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
import copy
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from .common import ROOT, read_jsonl, write_jsonl, sha256_file
from .factgraph import FactGraph, execute_program
from .periods import canon_period
from .verifier import _covers, _ev_list, _num_ok, score_one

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



# ---------------------------------------------------------------- deep invariant check
def _verify_semantics(claims, golds, docs_by_id, txt_cache, v2: Path) -> list[str]:
    """Replay every program and independently re-derive cross-doc scopes/twins/bindings."""
    facts = read_jsonl(v2 / "facts.jsonl")
    fg = FactGraph(facts)
    fact_by_id = {f["fact_id"]: f for f in facts}
    errors: list[str] = []
    fams = defaultdict(list)
    for c in claims:
        fams[c["family_id"]].append(c)
    by_mpu = defaultdict(list)
    by_tab = defaultdict(lambda: defaultdict(list))
    for f in facts:
        if f.get("source") != "table":
            continue
        cp = canon_period(f.get("period"))
        if not cp:
            continue
        by_mpu[(f.get("metric"), cp, f.get("unit"))].append(f)
        by_tab[(f.get("doc_id"), f.get("table_idx"))][(f.get("metric"), cp)].append(f)

    def text_of(did: str) -> str:
        if did not in txt_cache:
            row = docs_by_id[did]
            txt_cache[did] = (DOCS_DIR / row["source_file"]).read_text(encoding="utf-8", errors="replace")
        return txt_cache[did]

    for fid, ms in sorted(fams.items()):
        types = {c["claim_type"]: c for c in ms}
        if set(types) != {"T", "E1", "E2"} or len(ms) != 3:
            errors.append(f"family {fid}: expected T/E1/E2, got {sorted(types)}")
            continue
        T = types["T"]
        dec = int(T["template_meta"]["decimals"])
        tmpl = T["template_meta"]["template"]
        prog = T.get("program")
        if not prog:
            errors.append(f"family {fid}: T has no program")
            continue
        try:
            _env, trace_ids, val = execute_program(copy.deepcopy(prog), fg, fill=False)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{T['id']}: program replay failed: {str(e)[:80]}")
            continue
        if abs(round(float(val), dec) - float(T["claim_value"])) > 0.0051:
            errors.append(f"{T['id']}: replay {val} != claim {T['claim_value']}")
        ev_ids = [e["fact_id"] for e in T.get("evidence") or []]
        if ev_ids != trace_ids:
            errors.append(f"{T['id']}: evidence != program trace")
        if len(ev_ids) != len(set(ev_ids)):
            errors.append(f"{T['id']}: duplicate evidence facts")
        # numeric wording obfuscation invariance + no doc id leakage
        if re.findall(r"-?\d[\d,]*(?:\.\d+)?", T["claim"]) != \
                re.findall(r"-?\d[\d,]*(?:\.\d+)?", T.get("base_claim", "")):
            errors.append(f"{T['id']}: obfuscation changed numbers")
        if "doc_R" in T["claim"] or "doc_R" in types["E1"]["claim"] or "doc_R" in types["E2"]["claim"]:
            errors.append(f"{T['id']}: claim leaks doc_id")
        # twins
        for ct in ("E1", "E2"):
            E = types[ct]
            if E.get("evidence") != T.get("evidence"):
                errors.append(f"{E['id']}: twin evidence differs")
            if E.get("program_ref") != T.get("template_id"):
                errors.append(f"{E['id']}: twin program_ref differs")
            if (E.get("verdict") != "REFUTED" or float(E["corrected_value"]) != float(T["claim_value"])
                    or E.get("corrected_unit") != T.get("claim_unit")):
                errors.append(f"{E['id']}: twin gold inconsistent")
            if E["claim_value"] == T["claim_value"]:
                errors.append(f"{E['id']}: twin value equals clean value")
            elif _num_ok(float(E["claim_value"]), float(T["claim_value"]), unit=T["claim_unit"]):
                errors.append(f"{E['id']}: twin within verifier tolerance ({E['claim_value']} vs {T['claim_value']})")
        # bindings vs evidence
        g = golds[T["id"]]
        binds = g.get("bindings") or []
        if len(binds) != len(T.get("evidence") or []):
            errors.append(f"{T['id']}: bindings {len(binds)} != evidence {len(T.get('evidence') or [])}")
        ev_by_fid = {e["fact_id"]: e for e in (T.get("evidence") or [])}
        for b in binds:
            e = ev_by_fid.get(b.get("fact_id"))
            f = fact_by_id.get(b.get("fact_id"))
            if e is None or f is None:
                errors.append(f"{T['id']}: binding fact not in evidence")
                continue
            if (b["doc_id"], b["start"], b["end"], b["quote"]) != \
                    (e["doc_id"], e["start"], e["end"], e["quote"]):
                errors.append(f"{T['id']}: binding anchor differs from evidence fact")
            txt = text_of(b["doc_id"])
            if txt[b["start"]:b["end"]] != b["quote"]:
                errors.append(f"{T['id']}: binding quote mismatch in doc")
            if b["row_label"] not in txt or b["period_text"] not in txt:
                errors.append(f"{T['id']}: binding label/period missing in doc")
            if b.get("unit_text") and b["unit_text"] not in txt:
                errors.append(f"{T['id']}: binding unit missing in doc")

        # independent cross-doc scope check (filtered V2 facts)
        a = prog[0].get("args", {})
        ev_docs = {e["doc_id"] for e in (T.get("evidence") or [])}
        ev_tabs = {(e["doc_id"], fact_by_id[e["fact_id"]].get("table_idx"))
                   for e in (T.get("evidence") or []) if e["fact_id"] in fact_by_id}
        if tmpl in ("X1", "X3", "X4"):
            M, unit = a["metric"], a["unit"]
            p1 = canon_period(a.get("p1") or a.get("period"))
            p0 = canon_period(a.get("p0") or a.get("require_period"))
            f0 = by_mpu.get((M, p0, unit), [])
            f1 = by_mpu.get((M, p1, unit), [])
            c0 = Counter(f["doc_id"] for f in f0)
            c1 = Counter(f["doc_id"] for f in f1)
            scope = set(c0) & set(c1)
            if any(c0[d] != 1 or c1[d] != 1 for d in scope):
                errors.append(f"{T['id']}: duplicate facts in paired scope")
            t0 = {f["doc_id"]: f.get("table_idx") for f in f0}
            t1 = {f["doc_id"]: f.get("table_idx") for f in f1}
            if any(t0[d] != t1[d] for d in scope):
                errors.append(f"{T['id']}: paired scope crosses tables")
            if any(float(f["value"]) <= 0 for f in f0 + f1 if f["doc_id"] in scope):
                errors.append(f"{T['id']}: non-positive facts in paired scope")
            if ev_docs != scope:
                errors.append(f"{T['id']}: evidence docs != paired scope ({len(ev_docs)} vs {len(scope)})")
            if tmpl == "X4":
                gs = [round((float(t1v) - float(t0v)) / float(t0v) * 100, 9)
                      for t0v, t1v in [(next(f["value"] for f in f0 if f["doc_id"] == d),
                                        next(f["value"] for f in f1 if f["doc_id"] == d)) for d in scope]]
                if len(set(gs)) < len(gs):
                    errors.append(f"{T['id']}: tie in X4 growth scope")
        elif tmpl in ("X2", "X7"):
            M, unit = a["metric"], a["unit"]
            p = canon_period(a.get("period"))
            fs = by_mpu.get((M, p, unit), [])
            scope = {f["doc_id"] for f in fs}
            cnt = Counter(f["doc_id"] for f in fs)
            if any(v != 1 for v in cnt.values()):
                errors.append(f"{T['id']}: duplicate facts in single scope")
            if any(float(f["value"]) <= 0 for f in fs) and tmpl == "X2":
                errors.append(f"{T['id']}: non-positive facts in X2 scope")
            if ev_docs != scope:
                errors.append(f"{T['id']}: evidence docs != single scope ({len(ev_docs)} vs {len(scope)})")
            vals = [float(f["value"]) for f in fs]
            if len(set(vals)) < len(vals):
                errors.append(f"{T['id']}: tie in single scope")
        elif tmpl == "X5":
            N, D = a["num"], a["den"]
            p = canon_period(a.get("p1"))
            qual = []
            for (doc, tab), mv in by_tab.items():
                fn_l, fd_l = mv.get((N, p), []), mv.get((D, p), [])
                if len(fn_l) == 1 and len(fd_l) == 1:
                    fn, fd = fn_l[0], fd_l[0]
                    if (fn.get("unit") in ("元", "万元", "百万元", "亿元")
                            and fn.get("unit") == fd.get("unit")
                            and float(fn["value"]) > 0 and float(fd["value"]) > 0):
                        qual.append((doc, tab))
            if len({d for d, _ in qual}) != len(qual):
                errors.append(f"{T['id']}: multiple qualifying tables per doc in ratio scope")
            if set(qual) != ev_tabs:
                errors.append(f"{T['id']}: evidence tables != ratio scope ({len(ev_tabs)} vs {len(qual)})")
        else:
            errors.append(f"{T['id']}: unexpected template {tmpl}")
    return errors


# ---------------------------------------------------------------- verify
def verify(v3: Path = V3_DIR, limit: int | None = None, v2: Path = V2_DIR) -> dict:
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

    sem_errors = _verify_semantics(list(claims.values()), golds, docs_by_id, txt_cache, v2)
    errors.extend(sem_errors)
    report = {
        "n_claims": len(claims),
        "by_template": {k[4:]: v for k, v in stats.items() if k.startswith("tpl:")},
        "oracle_ok": stats["oracle_ok"],
        "semantic_errors_n": len(sem_errors),
        "semantic_errors_sample": sem_errors[:20],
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
        f"- program replay / twin / binding / scope errors: {report['semantic_errors_n']}\n"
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
        r = verify(Path(args.out), v2=Path(args.v2))
        print(json.dumps(r, ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    main()
