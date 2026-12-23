"""V3.2 hardening layer: 65 distinct, hard archive-audit questions.

Design (2026-12-22 revision after the question-design audit):
  * 65 QUESTIONS TOTAL (not 65 families x 3 near-identical claims).  Every question is
    one standalone claim with its own gold; no two questions share the same underlying
    data group (docs+metric+period(s)) and E1/E2 "wrong number twins" are never shipped
    alongside their clean twin.
      47 cross-document questions sampled from templates X1-X11 (one per data group,
         balanced across templates/domains, hardest scopes first)
      18 INSUFFICIENT questions with a corpus-wide absence proof (all docs mentioning
         the entity are checked with an independent raw table parser)
    Verdict mix target: 22 SUPPORTED / 25 REFUTED / 18 INSUFFICIENT.
  * Scope wording is made literal: "same table" means one <table>, ratio scopes name the
    unit rule, single-period scopes say "表格中以 U 为单位给出 P 期 M 正值".  Every cross
    question is re-audited against raw document text by an independent reader
    (`rawtables.py`) and must match its gold scope exactly.
  * Layered binding evidence:
      - essential (must pass): for every gold fact, one <=700-char quote containing the
        row label AND covering the numeric anchor (bare numbers or blind table dumps fail);
      - context: for each distinct period header and each distinct unit in the bindings,
        at least one quote contains it (shared headers may be quoted once).
    Bare-number answers still pass the base score (they cover spans) but must fail
    binding; the oracle answer must pass both.
  * All checks are deterministic: program replay, twin/value verifier mutations,
    raw-scope audit, absence re-proof, leakage/anti-collision and build determinism.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import tempfile
import zlib
from collections import Counter, defaultdict
from pathlib import Path

from .chain_utils import MONEY_UNITS, _phrase_present, disp_period
from .common import ROOT, read_jsonl, sha256_file, write_jsonl
from .factgraph import FactGraph, execute_program
from .gen_u2 import build_candidates as build_u_candidates
from .gen_u2 import scan_entity_docs, select_u_questions
from .gen_u import SYNONYMS, _near, _period_pat
from .periods import canon_period, canon_period_actual, year_of
from .rawtables import doc_table_facts
from .synth_chains import MAG_LIMITS, _eval_family
from .synth_cross import CROSS_TEMPLATES, CrossIndex
from .verifier import _covers, _ev_list, _num_ok, evaluate, norm_unit, score_one

V2_DIR = ROOT / "data" / "aca_full_run"
V3_DIR = ROOT / "data" / "aca_v3"
QID_PINS = V3_DIR / "qid_pins.json"
DOCS_DIR = ROOT / "data" / "real_agora" / "docs"
MAX_QUOTE = 700
SEED = "aca-v3.2-hard65-20261222"
N_QUESTIONS = 65
N_CROSS = 47
N_U = 18
MAX_SCOPE_REUSE = 4  # max questions sharing the exact same cross-doc scope signature
VALUE_FACTORS = [0.80, 0.85, 0.90, 1.10, 1.15, 1.25]

CROSS_ORDER = ["X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8", "X9", "X10", "X11"]
# X1/X3/X4 share the same 8 paired data groups (core metrics x consecutive forecast years),
# so their quotas together use all 8 groups once (3+2+3) without duplicating any group.
CROSS_QUOTAS = {"X1": 3, "X2": 5, "X3": 2, "X4": 3, "X5": 7, "X6": 3,
                "X7": 5, "X8": 5, "X9": 5, "X10": 5, "X11": 4}
FINANCE = "Finance & Economics"
NONFIN_QUOTAS = {
    "Business, Management, Marketing & Sales": 3,
    "Healthcare & Medicine": 5,
    "Agriculture, Resources & Energy": 3,
    "Architecture, Construction, Real Estate & Facilities": 4,
    "Technology, Software & Manufacturing": 2,
}
N_SUPPORTED = 22
N_REFUTED = 25
N_FORMULA = 12  # of the 25 REFUTED, up to 12 use the formula/scope error; rest value error

# Metrics whose row label has many near-identical spellings or whose concept is split
# across several labels: archive-wide scope over "archives disclosing M" is ambiguous.
SENSITIVE_METRIC = re.compile(
    r"(?:市盈率|市销率|市净率|P/E|P/S|市现率|EV/EBIT|EV/EBITDA)"
    r"|(?:归属于?.*(?:净利润|权益)|归母.*(?:净利润|权益)|归属于?母公司.*)"
    r"|^(?:总资产|净资产|归母净利润|归母净资产|净利润（归母）|EBIT)$"
)

ALIASES: list[tuple[str, str]] = []

V3_PROMPT = (
    "判断下面这条主张能否由档案中的事实推出。只输出 JSON："
    '{"verdict":"SUPPORTED|REFUTED|INSUFFICIENT","corrected_value":数字或null,'
    '"corrected_unit":"单位或null","evidence":[{"doc_id":"doc_Rxxxxx","quote":"档案原文逐字片段"}]}。'
    "SUPPORTED=档案能推出该结论；REFUTED=档案与主张矛盾（corrected_value 给正确值、corrected_unit 给单位）；"
    "INSUFFICIENT=档案证据不足（此时 corrected_value=null、corrected_unit=null、"
    "evidence=[]，不要附任何引用片段，否则不算通过）。"
    "evidence 必须覆盖推出结论（或核对矛盾）所需的全部原文片段；"
    "跨档案比较时覆盖所有参与比较的档案。"
    "每个数值必须有一条不超过 700 字符的原文片段同时包含所在表格的【行标签】与【数值】；"
    "并至少给出覆盖所涉【列头期间】与【单位】的原文片段（同一期间/单位可共用一条）。"
    "指标口径：题中指标名称指档案表格内的行标签名称（去空格与括号内单位后字面一致），同义但不同名的行不算同一指标。"
    "\n主张："
)


# ---------------------------------------------------------------- docs view
class DocsView:
    """Lazy document text store; bounded cache so a full-corpus scan cannot blow memory."""

    def __init__(self, docs_by_id: dict, docs_dir: Path = DOCS_DIR, cache_size: int = 300):
        self.meta = docs_by_id
        self.dir = docs_dir
        self.cache_size = cache_size
        self.cache: dict[str, str] = {}
        self.reads = 0

    def raw_text(self, did: str) -> str:
        self.reads += 1
        return (self.dir / self.meta[did]["source_file"]).read_text(encoding="utf-8", errors="replace")

    def text(self, did: str) -> str:
        if did in self.cache:
            return self.cache[did]
        txt = self.raw_text(did)
        if len(self.cache) >= self.cache_size:
            self.cache.clear()
        self.cache[did] = txt
        return txt

    def __getitem__(self, did: str) -> dict:
        return {**self.meta[did], "text": self.text(did)}


# ---------------------------------------------------------------- text helpers
def fmt_claim(v: float, dec: int, unit: str, lang: str) -> str:
    num = f"{v:,.{dec}f}"
    if lang == "en":
        if unit == "%":
            return f"{num}%"
        disp = {"个百分点": "percentage points", "倍": "times"}.get(unit, unit)
        return f"{num} {disp}"
    disp = {"days": "天", "years": "年"}.get(unit, unit)
    return f"{num}{disp}"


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


def _numbers(text: str) -> list[str]:
    return re.findall(r"-?\d[\d,]*(?:\.\d+)?", text or "")


# ---------------------------------------------------------------- binding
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
    seen, out = set(), []
    for q in quotes:
        if q and q not in seen and len(q) <= MAX_QUOTE:
            seen.add(q)
            out.append(q)
    return out


def binding_score(pred_evs: list[dict], bindings: list[dict], text_fn) -> dict:
    """Layered binding check.

    essential: every gold fact needs one <=700-char quote (same doc) that contains its
               row label and covers its numeric anchor;
    context:   each distinct period header and each distinct unit (if present in the doc)
               must appear in at least one <=700-char quote of the answer.
    """
    by_doc: dict[str, list[str]] = defaultdict(list)
    for e in pred_evs or []:
        q = e.get("quote") or ""
        if q and len(q) <= MAX_QUOTE:
            by_doc[e.get("doc_id")].append(q)
    n = len(bindings)
    row_ok = 0
    for b in bindings:
        txt = text_fn(b["doc_id"])
        hit = False
        for q in by_doc.get(b["doc_id"], []):
            if b["row_label"] in q and _covers([{"doc_id": b["doc_id"], "quote": q}], txt, b):
                hit = True
                break
        row_ok += hit
    periods = sorted({b["period_text"] for b in bindings if b.get("period_text")})
    units = sorted({b["unit_text"] for b in bindings if b.get("unit_text")})
    all_quotes = [q for qs in by_doc.values() for q in qs]
    p_hit = [p for p in periods if any(p in q for q in all_quotes)]
    u_hit = [u for u in units if any(u in q for q in all_quotes)]
    essential_ok = n > 0 and row_ok == n
    context_ok = len(p_hit) == len(periods) and len(u_hit) == len(units)
    return {
        "binding_facts_ok": row_ok,
        "binding_total": n,
        "binding_row_ok": row_ok,
        "binding_period_ok": len(p_hit),
        "binding_period_total": len(periods),
        "binding_unit_ok": len(u_hit),
        "binding_unit_total": len(units),
        "binding_essential_ok": essential_ok,
        "binding_context_ok": context_ok,
        "binding_ok": bool(essential_ok and context_ok),
    }


def _bindings_for(res: dict, facts_by_id: dict, view: DocsView):
    binds = []
    for fid in res["evidence_ids"]:
        f = facts_by_id[fid]
        txt = view.text(f["doc_id"])
        label = (f.get("row_label") or f.get("metric") or "").strip()
        period = (f.get("period") or "").strip()
        unit = (f.get("unit") or "").strip()
        if not label or label not in txt:
            return None, f"label_not_in_doc:{label!r}"
        if not period or period not in txt:
            return None, f"period_not_in_doc:{period!r}"
        unit_text = unit if (unit and unit != "%" and unit in txt) else ""
        binds.append({
            "fact_id": fid, "doc_id": f["doc_id"], "start": f["start"], "end": f["end"],
            "quote": f["quote"], "row_label": label, "period_text": period,
            "unit_text": unit_text, "metric": f.get("metric"), "unit": f.get("unit"),
        })
    return binds, None


def _evidence_of(res: dict, facts_by_id: dict) -> list[dict]:
    out = []
    for fid in res["evidence_ids"]:
        f = facts_by_id[fid]
        out.append({"doc_id": f["doc_id"], "start": f["start"], "end": f["end"],
                    "quote": f["quote"], "context": f.get("context", ""), "fact_id": fid})
    return out


def _oracle_evidence(binds: list[dict], view: DocsView) -> list[dict]:
    evs, seen = [], set()
    for b in binds:
        txt = view.text(b["doc_id"])
        for q in oracle_quotes(txt, b):
            k = (b["doc_id"], q)
            if k not in seen:
                seen.add(k)
                evs.append({"doc_id": b["doc_id"], "quote": q})
    return evs


# ---------------------------------------------------------------- candidate eval
def _sel_metrics(prog) -> list[str]:
    out = []
    for st in prog or []:
        a = st.get("args") or {}
        if isinstance(a.get("metric"), str):
            out.append(a["metric"])
        for k in ("num", "den"):
            if isinstance(a.get(k), str):
                out.append(a[k])
    return out


def _group_key(fam: dict) -> tuple:
    a = fam["program"][0]["args"]
    if "num" in a:
        return ("ratio", a["num"], a["den"], a.get("p0"), a.get("p1"))
    if fam["template"] in ("X2", "X7", "X8", "X9", "X10"):
        return ("single", a["metric"], a.get("period"), None, a.get("unit"))
    if fam["template"] == "X4":
        # X4 computes a different growth gap for each partner metric, so partner
        # belongs in the data-group identity (avoids false "same data group" blocks).
        return ("paired", a["metric"], a.get("p1"), a.get("p0"), a.get("unit"),
                fam["program"][1]["args"]["metric"])
    return ("paired", a["metric"], a.get("p1") or a.get("period"), a.get("p0") or a.get("require_period"),
            a.get("unit"))


def _eval_cross(fam: dict, fg: FactGraph, view: DocsView, facts_by_id: dict, docs_by_id: dict):
    try:
        ok, res = _eval_family(fam, fg, view)
    except Exception as e:  # noqa: BLE001
        return None, f"exc:{type(e).__name__}:{str(e)[:70]}"
    if not ok:
        return None, str(res)
    binds, err = _bindings_for(res, facts_by_id, view)
    if err:
        return None, err
    evs = _oracle_evidence(binds, view)
    anchors = _evidence_of(res, facts_by_id)
    gold_mock = {"id": res["key"], "claim_type": "T", "verdict": "SUPPORTED",
                 "claim_value": res["true"], "claim_unit": res["unit"], "evidence": anchors}
    pred = {"id": res["key"], "verdict": "SUPPORTED", "corrected_value": None,
            "corrected_unit": None, "evidence": evs}
    doc_texts = {d: view.text(d) for d in {b["doc_id"] for b in binds}}
    base = score_one(pred, gold_mock, doc_texts)
    bscore = binding_score(evs, binds, view.text)
    if not (base["strict"] and bscore["binding_ok"]):
        return None, f"oracle_fail base={base['strict']} bind={bscore['binding_ok']}"
    res["bindings"] = binds
    res["evidence"] = anchors
    res["scope"] = sorted({e["doc_id"] for e in anchors})
    res["group_key"] = _group_key(res)
    res["domain"] = docs_by_id[res["doc_id"]].get("domain", "")
    res["hard"] = round(2.0 * len(res["scope"]) + 1.0 * len(evs) + 0.5 * len(res["program"]), 3)
    return res, None


def _generate_pools(fg, view, facts, docs_by_id, skipped_detail):
    facts_by_id = {f["fact_id"]: f for f in facts}
    ctx = {"docs": view, "xi": CrossIndex(fg)}
    ctx["xi"]._build_ratio()
    pools: dict[str, list[dict]] = {}
    skipped = Counter()
    for name in CROSS_ORDER:
        cands = CROSS_TEMPLATES[name](ctx)
        kept = []
        for f in cands:
            bad = next((m for m in _sel_metrics(f["program"]) if SENSITIVE_METRIC.search(m)), None)
            if bad:
                skipped["sensitive_metric"] += 1
                continue
            res, reason = _eval_cross(f, fg, view, facts_by_id, docs_by_id)
            if res is None:
                skipped[reason.split(":")[0]] += 1
                if len(skipped_detail) < 40:
                    skipped_detail.append({"template": name, "key": f["key"], "reason": reason})
                continue
            kept.append(res)
        pools[name] = kept
    return pools, skipped


def norm_claim_text(t: str) -> str:
    """Strip numeric literals so near-duplicate templates collide under one key."""
    return re.sub(r"-?\d[\d,]*\.?\d*%?", "<N>", t)


def select_cross(pools: dict[str, list[dict]], n: int = N_CROSS,
                 blocked: set[str] | None = None, pin_keys: set[str] | None = None):
    if blocked:
        pools = {t: [f for f in v if f["group_key"] not in blocked]
                 for t, v in pools.items()}
    quotas = Counter(CROSS_QUOTAS)
    dom_quota = Counter(NONFIN_QUOTAS)
    used_groups: set = set()
    anchor_use: Counter = Counter()
    scope_use: Counter = Counter()
    norm_use: Counter = Counter()
    scope_sig_use: Counter = Counter()
    selected: list[dict] = []

    ordered = {
        t: sorted(pools.get(t, []),
                  key=lambda f: (-f["hard"], zlib.crc32(f"{SEED}|{f['key']}".encode())))
        for t in CROSS_ORDER
    }

    def eligible(f: dict, nonfin_only: bool) -> bool:
        if quotas[f["template"]] <= 0:
            return False
        if f["group_key"] in used_groups:
            return False
        if anchor_use[f["doc_id"]] >= 3:
            return False
        if any(scope_use[d] >= 12 for d in f["scope"]):
            return False
        # no two questions of the same template may share a number-stripped wording
        # (X3's corpus has only one viable data group, so a 2-question pair is unavoidable)
        lim = 2 if f["template"] == "X3" else 1
        if norm_use[(f["template"], norm_claim_text(f["text_template"]))] >= lim:
            return False
        if scope_sig_use[tuple(sorted(f["scope"]))] >= MAX_SCOPE_REUSE:
            return False
        if nonfin_only:
            if f["domain"] == FINANCE or dom_quota.get(f["domain"], 0) <= 0:
                return False
        return True

    def add(f: dict):
        selected.append(f)
        quotas[f["template"]] -= 1
        used_groups.add(f["group_key"])
        anchor_use[f["doc_id"]] += 1
        norm_use[(f["template"], norm_claim_text(f["text_template"]))] += 1
        scope_sig_use[tuple(sorted(f["scope"]))] += 1
        for d in f["scope"]:
            scope_use[d] += 1
        if f["domain"] in dom_quota:
            dom_quota[f["domain"]] -= 1

    def fill(nonfin_only: bool):
        """Most-constrained-template-first greedy: scarce templates pick before abundant ones."""
        while len(selected) < n:
            if nonfin_only and not any(v > 0 for v in dom_quota.values()):
                break
            opts = {}
            for t in CROSS_ORDER:
                if quotas[t] <= 0:
                    continue
                avail = [f for f in ordered[t] if eligible(f, nonfin_only)]
                if avail:
                    opts[t] = avail
            if not opts:
                break
            t = min(opts, key=lambda x: (len(opts[x]), CROSS_ORDER.index(x)))
            add(opts[t][0])

    # Pinned questions are added first, in template-scarcity order, so targeted
    # repairs keep existing QIDs for everything that is not replaced.
    if pin_keys:
        for t in CROSS_ORDER:
            for f in ordered.get(t, []):
                if f["key"] in pin_keys and eligible(f, nonfin_only=False):
                    add(f)

    # reserve 2 English questions (X2 %-spread template) for language diversity
    en_left = 2
    for f in ordered.get("X2", []):
        if en_left <= 0:
            break
        if f["lang"] == "en" and eligible(f, nonfin_only=False):
            add(f)
            en_left -= 1
    fill(nonfin_only=True)
    fill(nonfin_only=False)
    return selected


def _variant_info(fam: dict):
    dec, unit, true = int(fam["decimals"]), fam["unit"], float(fam["true"])
    alt = float(fam["alt"])
    e1 = None
    base_idx = zlib.crc32(fam["key"].encode()) % len(VALUE_FACTORS)
    for kk in range(len(VALUE_FACTORS)):
        fac = VALUE_FACTORS[(base_idx + kk) % len(VALUE_FACTORS)]
        nv = round(true * fac, dec)
        if f"{nv:,.{dec}f}" == f"{true:,.{dec}f}":
            continue
        if _num_ok(nv, true, unit=unit):
            continue
        e1 = (nv, fac)
        break
    e2_ok = f"{alt:,.{dec}f}" != f"{true:,.{dec}f}" and not _num_ok(alt, true, unit=unit)
    return e1, e2_ok


def assign_variants(selected: list[dict]):
    ordered = sorted(selected, key=lambda f: zlib.crc32(f"{SEED}|{f['key']}".encode()))
    out = []
    for f in ordered[:N_SUPPORTED]:
        out.append((f, "T", None))
    formula_left = N_FORMULA
    for f in ordered[N_SUPPORTED:]:
        e1, e2_ok = _variant_info(f)
        if formula_left > 0 and e2_ok:
            out.append((f, "E2", None))
            formula_left -= 1
        elif e1 is not None:
            out.append((f, "E1", e1))
        elif e2_ok:
            out.append((f, "E2", None))
        else:
            raise RuntimeError(f"no valid refuted variant for {f['key']}")
    return out


def _build_cross_question(fam: dict, vtype: str, e1, docs_by_id: dict) -> dict:
    dec, unit, lang = int(fam["decimals"]), fam["unit"], fam["lang"]
    true = round(float(fam["true"]), dec)
    alt = round(float(fam["alt"]), dec)
    if vtype == "T":
        claim_value, verdict, corrected = true, "SUPPORTED", None
        claim_type, subtype, perturbation = "T", "clean", {"kind": "clean", "value": true}
    elif vtype == "E1":
        claim_value, verdict, corrected = round(e1[0], dec), "REFUTED", true
        claim_type, subtype = "E1", "value"
        perturbation = {"kind": "value", "factor": e1[1]}
    else:
        claim_value, verdict, corrected = alt, "REFUTED", true
        claim_type, subtype, perturbation = "E2", "formula", {"kind": "formula", "expr": fam["alt_expr"]}
    if verdict == "REFUTED":
        assert f"{claim_value:,.{dec}f}" != f"{true:,.{dec}f}", fam["key"]
        assert not _num_ok(claim_value, true, unit=unit), f"{fam['key']} claim within tolerance"
        assert not malformed_number(f"{claim_value:,.{dec}f}")
    text_template = fam["text_template"]
    base_claim = text_template.replace("{v}", fmt_claim(claim_value, dec, unit, lang))
    if fmt_claim(claim_value, dec, unit, lang) not in base_claim:
        raise ValueError(f"render failed {fam['key']}")
    claim_text, applied = obfuscate(base_claim, lang)
    if _numbers(claim_text) != _numbers(base_claim):
        raise ValueError(f"obfuscation changed numbers {fam['key']}")
    dom = docs_by_id[fam["doc_id"]]
    meta = {
        "template": fam["template"], "unit": unit, "decimals": dec, "lang": lang,
        "alt_expr": fam["alt_expr"], "text_template": text_template,
    }
    binding = {"metric": fam["metric"], "period": fam["period"], "unit": unit}
    return {
        "key": fam["key"], "kind": "cross", "template": fam["template"],
        "doc_id": fam["doc_id"], "domain": dom.get("domain", ""), "lang": lang,
        "claim_type": claim_type, "subtype": subtype, "family_id": fam["key"],
        "claim": claim_text, "base_claim": base_claim, "alias_applied": applied,
        "claim_value": claim_value, "claim_unit": unit, "verdict": verdict,
        "corrected_value": corrected, "corrected_unit": unit if corrected is not None else None,
        "binding": binding, "bindings": fam["bindings"], "evidence": fam["evidence"],
        "program": fam["program"], "template_meta": meta, "perturbation": perturbation,
        "scope_docs": fam["scope"], "hardness": fam["hard"],
        "absent_patterns": None, "u_scope_docs": None,
    }


def _build_u_question(cand: dict) -> dict:
    base_claim = cand["claim"]
    claim_text, applied = obfuscate(base_claim, "zh")
    if _numbers(claim_text) != _numbers(base_claim):
        raise ValueError(f"obfuscation changed numbers in U {cand['entity']}")
    key = f"U|{cand['entity']}|{cand['metric']}|{cand['period']}"
    return {
        "key": key, "kind": "u", "template": "U", "doc_id": cand["base_doc"],
        "domain": cand["domain"], "lang": "zh", "claim_type": "U", "subtype": "absent",
        "family_id": key, "claim": claim_text, "base_claim": base_claim,
        "alias_applied": applied, "claim_value": None, "claim_unit": None,
        "verdict": "INSUFFICIENT", "corrected_value": None, "corrected_unit": None,
        "binding": None, "bindings": [], "evidence": [],
        "program": None, "template_meta": {"template": "U", "unit": None, "decimals": None,
                                           "lang": "zh", "alt_expr": None,
                                           "text_template": None},
        "perturbation": None, "scope_docs": list(cand["scope_docs"]), "hardness":
            round(2.0 * len(cand["scope_docs"]), 3),
        "absent_patterns": cand["absent_patterns"], "u_scope_docs": list(cand["scope_docs"]),
        "u_entity": cand["entity"], "u_metric": cand["metric"], "u_period": cand["period"],
        "u_value": cand["value"], "u_unit": cand["unit"], "u_base_period": cand["base_period"],
        "u_base_value": cand["base_value"],
    }


def _raw_audit_items(items: list[dict], docs_list: list[dict], view: DocsView):
    """Re-derive scope of already-built cross items with the independent raw reader."""
    mock = []
    for it in items:
        if it["claim_type"] == "U":
            continue
        mock.append({
            "id": it["key"], "claim_type": "T",
            "template_meta": {"template": it["template"]},
            "program": it["program"],
            "evidence": [{"doc_id": d} for d in it["scope_docs"]],
        })
    return _raw_scope_audit(mock, docs_list, view)


# ---------------------------------------------------------------- build
def build(v2: Path = V2_DIR, out: Path = V3_DIR, pin_file: Path | None = None) -> dict:
    pin_path = QID_PINS if pin_file is None else pin_file
    pins: dict[str, str] = {}
    if pin_path.exists():
        pdata = json.loads(pin_path.read_text(encoding="utf-8"))
        pins = dict(pdata.get("pins", pdata))
    docs = read_jsonl(v2 / "docs.jsonl")
    docs_by_id = {d["doc_id"]: d for d in docs}
    facts = read_jsonl(v2 / "facts.jsonl")
    fg = FactGraph(facts)
    view = DocsView(docs_by_id)
    skipped_detail: list[dict] = []
    pools, skipped = _generate_pools(fg, view, facts, docs_by_id, skipped_detail)
    # A family whose scope is ambiguous under the independent raw-table reader is
    # dropped and replaced; otherwise --verify would catch it only after delivery.
    blocked: set[str] = set()
    cross_pins = {k for k in pins if not k.startswith("U|")}
    for attempt in range(10):
        selected = select_cross(pools, N_CROSS, blocked=blocked, pin_keys=cross_pins)
        if len(selected) != N_CROSS:
            raise RuntimeError(f"cross selection incomplete: {len(selected)}/{N_CROSS}")
        tpl_counts = Counter(f["template"] for f in selected)
        if dict(tpl_counts) != CROSS_QUOTAS:
            raise RuntimeError(f"template quotas not met: {dict(tpl_counts)} != {CROSS_QUOTAS}")
        assigned = assign_variants(selected)
        items = [_build_cross_question(f, vt, e1, docs_by_id) for f, vt, e1 in assigned]
        raw_errors, _ = _raw_audit_items(items, docs, view)
        if not raw_errors:
            break
        bad_keys = sorted({e.split()[0] for e in raw_errors})
        group_of = {f["key"]: f["group_key"] for f in selected}
        for k in bad_keys:
            if k in group_of:
                blocked.add(group_of[k])
        skipped["raw_scope_ambiguous"] = skipped.get("raw_scope_ambiguous", 0) + len(bad_keys)
        if len(skipped_detail) < 40:
            skipped_detail.append({"template": "raw_audit", "key": ",".join(bad_keys),
                                   "reason": raw_errors[0][:200]})
    else:
        raise RuntimeError("raw scope audit could not be satisfied after replacements")

    u_cands = build_u_candidates(fg, docs, docs_by_id, view, seed=SEED, pool_size=220)
    prefer_u = sorted(k for k in pins if k.startswith("U|"))
    u_sel = select_u_questions(u_cands, N_U, seed=SEED, prefer_keys=prefer_u)
    if len(u_sel) != N_U:
        raise RuntimeError(f"U selection incomplete: {len(u_sel)}/{N_U}")
    items.extend(_build_u_question(c) for c in u_sel)

    if len(items) != N_QUESTIONS:
        raise RuntimeError(f"expected {N_QUESTIONS} questions, got {len(items)}")

    # deterministic id assignment with optional QID pins: unchanged questions keep
    # their QIDs, replacement questions take the freed slots in crc32 order.
    items.sort(key=lambda it: zlib.crc32(f"{SEED}|{it['key']}|{it['kind']}".encode()))
    all_qids = {f"Q{i:03d}" for i in range(1, N_QUESTIONS + 1)}
    qid_by_key: dict[str, str] = {}
    used = set()
    for it in items:
        q = pins.get(it["key"])
        if q in all_qids and q not in used:
            qid_by_key[it["key"]] = q
            used.add(q)
    free = sorted(all_qids - used)
    for it in items:
        if it["key"] not in qid_by_key:
            q = free.pop(0)
            qid_by_key[it["key"]] = q
            used.add(q)
    if len(qid_by_key) != len(items) or used != all_qids:
        raise RuntimeError(f"QID assignment failed: {len(qid_by_key)}/{len(items)}")
    for it in items:
        it["id"] = qid_by_key[it["key"]]
    items.sort(key=lambda it: it["id"])
    claims, golds, questions = [], [], []
    for it in items:
        qid = it["id"]
        claim_rec = {
            "id": qid, "family_id": it["family_id"], "doc_id": it["doc_id"],
            "domain": it["domain"], "claim_type": it["claim_type"], "subtype": it["subtype"],
            "template_meta": it["template_meta"], "claim": it["claim"],
            "base_claim": it["base_claim"], "alias_applied": it["alias_applied"],
            "claim_value": it["claim_value"], "claim_unit": it["claim_unit"],
            "verdict": it["verdict"], "corrected_value": it["corrected_value"],
            "corrected_unit": it["corrected_unit"], "binding": it["binding"],
            "evidence": it["evidence"], "bindings": it["bindings"],
            "program": it["program"], "perturbation": it["perturbation"],
            "absent_patterns": it["absent_patterns"], "u_scope_docs": it["u_scope_docs"],
            "u_entity": it.get("u_entity"), "u_metric": it.get("u_metric"),
            "u_period": it.get("u_period"), "u_value": it.get("u_value"),
            "u_unit": it.get("u_unit"), "v3": True,
        }
        claim_rec["template_id"] = it["family_id"]
        claim_rec["seed_fact_id"] = it["family_id"]
        gold_rec = {
            "id": qid, "claim_type": it["claim_type"], "subtype": it["subtype"],
            "template": it["template"], "verdict": it["verdict"],
            "claim_value": it["claim_value"], "claim_unit": it["claim_unit"],
            "corrected_value": it["corrected_value"], "corrected_unit": it["corrected_unit"],
            "binding": it["binding"], "evidence": it["evidence"],
            "bindings": it["bindings"], "absent_patterns": it["absent_patterns"],
            "u_scope_docs": it["u_scope_docs"], "u_entity": it.get("u_entity"),
            "u_metric": it.get("u_metric"), "u_period": it.get("u_period"),
            "u_value": it.get("u_value"), "u_unit": it.get("u_unit"),
            "scope_docs": it["scope_docs"], "v3": True,
        }
        claims.append(claim_rec)
        golds.append(gold_rec)
        questions.append({"id": qid, "domain": it["domain"], "claim": it["claim"],
                          "prompt": V3_PROMPT + it["claim"]})

    out.mkdir(parents=True, exist_ok=True)
    (out / "docs.jsonl").write_text((v2 / "docs.jsonl").read_text(encoding="utf-8"), encoding="utf-8")
    write_jsonl(out / "claims.jsonl", claims)
    write_jsonl(out / "gold.jsonl", golds)
    write_jsonl(out / "questions.jsonl", questions)

    by_tpl = Counter(c["template_meta"]["template"] for c in claims)
    by_dom = Counter(c["domain"] for c in claims)
    by_lang = Counter(c["template_meta"]["lang"] for c in claims)
    manifest = {
        "version": "aca_v3.2-hard65",
        "parent": str(v2),
        "seed": SEED,
        "n_questions": len(claims),
        "n_cross": N_CROSS,
        "n_insufficient": N_U,
        "by_verdict": dict(Counter(c["verdict"] for c in claims)),
        "by_claim_type": dict(Counter(c["claim_type"] for c in claims)),
        "by_template": dict(by_tpl),
        "by_domain": dict(by_dom),
        "by_lang": dict(by_lang),
        "template_quotas": CROSS_QUOTAS,
        "nonfinance_domain_quotas": NONFIN_QUOTAS,
        "candidate_pools": {t: len(v) for t, v in pools.items()},
        "u_candidates": len(u_cands),
        "skipped": dict(skipped),
        "skipped_detail": skipped_detail,
        "max_quote": MAX_QUOTE,
        "binding_spec": "essential: row_label+numeric anchor per gold fact; context: each distinct period/unit once",
        "docs_sha256": sha256_file(out / "docs.jsonl"),
        "claims_sha256": sha256_file(out / "claims.jsonl"),
        "gold_sha256": sha256_file(out / "gold.jsonl"),
        "questions_sha256": sha256_file(out / "questions.jsonl"),
        "qid_pins_sha256": sha256_file(pin_path) if pin_path.exists() else None,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


# ---------------------------------------------------------------- verify helpers
MONEY_RATIO_UNITS = {"元", "万元", "百万元", "亿元"}


def _status_single(facts, r) -> str | None:
    hits = [f for f in facts if f["metric"] == r["m"] and f["period"] == r["P"]]
    if not hits:
        return None
    if any(f["unit"] != r["U"] for f in hits):
        return "unit_mismatch"
    if len(hits) != 1:
        return "duplicate"
    if r["positive"] and hits[0]["value"] <= 0:
        return "nonpositive"
    return "member"


def _status_paired(facts, r) -> str | None:
    h0 = [f for f in facts if f["metric"] == r["m"] and f["period"] == r["p0"]]
    h1 = [f for f in facts if f["metric"] == r["m"] and f["period"] == r["p1"]]
    if not h0 and not h1:
        return None
    if any(f["unit"] != r["U"] for f in h0 + h1):
        return "unit_mismatch"
    if h0 and h1:
        if len(h0) != 1 or len(h1) != 1:
            return "duplicate"
        if h0[0]["table_idx"] != h1[0]["table_idx"]:
            return "cross_table"
        if r["positive"] and (h0[0]["value"] <= 0 or h1[0]["value"] <= 0):
            return "nonpositive"
        return "member"
    return None


def _status_ratio(facts, r) -> str | None:
    cells = {}
    for f in facts:
        if f["metric"] not in (r["N"], r["D"]) or f["period"] not in r["periods"]:
            continue
        if f["unit"] not in MONEY_RATIO_UNITS:
            continue
        k = (f["table_idx"], f["metric"], f["period"])
        if k in cells:
            return "duplicate_cell"
        cells[k] = f
    tabs = sorted({k[0] for k in cells})
    qual = []
    for t in tabs:
        ok = True
        for p in r["periods"]:
            fn, fd = cells.get((t, r["N"], p)), cells.get((t, r["D"], p))
            if fn is None or fd is None or fn["unit"] != fd["unit"]:
                ok = False
                break
            if fn["value"] <= 0 or fd["value"] <= 0:
                ok = False
                break
        if ok:
            qual.append(t)
    if len(qual) > 1:
        return "multi_table"
    if len(qual) == 1:
        return "member"
    return None


def _raw_scope_audit(claims: list[dict], docs_list: list[dict], view: DocsView):
    errors: list[str] = []
    rules = []
    for c in claims:
        if c["claim_type"] == "U":
            continue
        tmpl = c["template_meta"]["template"]
        prog = c.get("program") or []
        a = prog[0]["args"] if prog else {}
        gold = {e["doc_id"] for e in c["evidence"]}
        if tmpl in ("X2", "X7", "X8", "X9", "X10"):
            rules.append({"kind": "single", "tpl": tmpl, "id": c["id"], "m": a["metric"],
                          "P": a.get("period") or a.get("p1"), "U": a.get("unit"),
                          "positive": tmpl != "X7", "gold": gold})
        elif tmpl in ("X1", "X3", "X4", "X11"):
            p1 = a.get("p1") or a.get("period")
            p0 = a.get("p0") or a.get("require_period")
            rules.append({"kind": "paired", "tpl": tmpl, "id": c["id"], "m": a["metric"],
                          "p0": p0, "p1": p1, "U": a.get("unit"), "positive": True, "gold": gold})
        elif tmpl in ("X5", "X6"):
            periods = [a["p1"]] + ([a["p0"]] if a.get("p0") else [])
            rules.append({"kind": "ratio", "tpl": tmpl, "id": c["id"], "N": a["num"],
                          "D": a["den"], "periods": periods, "gold": gold})
        else:
            errors.append(f"{c['id']}: unknown template {tmpl}")
    needed = set()
    for r in rules:
        if r["kind"] == "ratio":
            needed.update([r["N"], r["D"]])
        else:
            needed.add(r["m"])
    pat = re.compile("|".join(re.escape(x) for x in sorted(needed, key=len, reverse=True))) if needed else None
    by_label = defaultdict(list)
    for i, r in enumerate(rules):
        labs = [r["N"], r["D"]] if r["kind"] == "ratio" else [r["m"]]
        for lab in set(labs):
            by_label[lab].append(i)
    member = {i: set() for i in range(len(rules))}
    invalid: dict[int, tuple] = {}
    for d in docs_list:
        did = d["doc_id"]
        txt = view.raw_text(did)
        if pat and not pat.search(txt):
            continue
        facts = doc_table_facts(txt)
        if not facts:
            continue
        present = {f["metric"] for f in facts}
        cand_idx = set()
        for lab in present:
            for i in by_label.get(lab, ()):
                cand_idx.add(i)
        for i in cand_idx:
            r = rules[i]
            if r["kind"] == "single":
                st = _status_single(facts, r)
            elif r["kind"] == "paired":
                st = _status_paired(facts, r)
            else:
                st = _status_ratio(facts, r)
            if st == "member":
                member[i].add(did)
            elif st is not None and i not in invalid:
                invalid[i] = (did, st)
    info = {}
    for i, r in enumerate(rules):
        ok = (i not in invalid) and member[i] == r["gold"]
        if not ok:
            errors.append(
                f"{r['id']} ({r['tpl']}): raw scope mismatch invalid={invalid.get(i)} "
                f"extra={sorted(member[i] - r['gold'])[:4]} missing={sorted(r['gold'] - member[i])[:4]}")
        info[r["id"]] = {"ok": ok, "raw": len(member[i]), "gold": len(r["gold"])}
    return errors, info


def _verify_u(claims: list[dict], docs_list: list[dict], view: DocsView):
    errors: list[str] = []
    us = [c for c in claims if c["claim_type"] == "U"]
    ents = sorted({c["u_entity"] for c in us})
    scan = scan_entity_docs(docs_list, view, ents)
    texts: dict[str, str] = {}
    for c in us:
        scope = set(c["u_scope_docs"])
        if scope != set(scan.get(c["u_entity"], [])):
            errors.append(f"{c['id']}: u_scope_docs differs from corpus mention scan")
        if c["doc_id"] not in scope:
            errors.append(f"{c['id']}: base doc not inside scope")
        if not c["absent_patterns"]:
            errors.append(f"{c['id']}: no absent_patterns")
            continue
        pats = [re.compile(p) for p in c["absent_patterns"]]
        syns = set(SYNONYMS.get(c["u_metric"], [c["u_metric"]]))
        v = float(c["u_value"])
        vtoks = {f"{v:,.2f}", f"{v:.2f}"}
        for d in sorted(scope):
            if d not in texts:
                texts[d] = view.raw_text(d)
            txt = texts[d]
            for p in pats:
                if p.search(txt):
                    errors.append(f"{c['id']}: absence pattern hit in {d}")
                    break
            if any(tok in txt for tok in vtoks):
                errors.append(f"{c['id']}: claimed value appears in {d}")
            u_y = year_of(c["u_period"])
            for rf in doc_table_facts(txt, canon=canon_period_actual):
                rf_y = year_of(rf["period"]) if rf["period"] else None
                if rf["metric"] in syns and rf["period"] and (
                        rf["period"] == c["u_period"] or (u_y is not None and rf_y == u_y)):
                    errors.append(f"{c['id']}: raw table discloses {rf['metric']} "
                                  f"{rf['period']} (same year as {c['u_period']}) in {d}")
                    break
            if _near(c["u_metric"], c["u_period"], txt):
                errors.append(f"{c['id']}: text mentions {c['u_metric']} near {c['u_period']} in {d}")
    return errors


def _oracle_pred(gold: dict, evs: list[dict]) -> dict:
    if gold["verdict"] == "INSUFFICIENT":
        return {"id": gold["id"], "verdict": "INSUFFICIENT", "corrected_value": None,
                "corrected_unit": None, "evidence": []}
    return {"id": gold["id"], "verdict": gold["verdict"],
            "corrected_value": gold.get("corrected_value"),
            "corrected_unit": gold.get("corrected_unit"), "evidence": evs}


def _mutation_checks(claims, golds, view) -> tuple[list[str], dict]:
    errors: list[str] = []
    stats = Counter()
    for c in claims:
        g = golds[c["id"]]
        if c["claim_type"] == "U":
            pred = _oracle_pred(g, [])
            ok = score_one(pred, g, {})["strict"]
            stats["u_oracle_ok"] += int(ok)
            if not ok:
                errors.append(f"{c['id']}: U oracle not strict")
            # false-support with some evidence
            scope_doc = next(iter(c["u_scope_docs"]))
            bad = {"id": c["id"], "verdict": "SUPPORTED", "corrected_value": None,
                   "corrected_unit": None,
                   "evidence": [{"doc_id": scope_doc, "quote": "x"}]}
            r = score_one(bad, g, {scope_doc: view.text(scope_doc)})
            stats["u_false_support_rejected"] += int(not r["strict"])
            if r["strict"]:
                errors.append(f"{c['id']}: false support accepted")
            bad2 = {"id": c["id"], "verdict": "INSUFFICIENT", "corrected_value": 1.0,
                    "corrected_unit": None, "evidence": []}
            r2 = score_one(bad2, g, {})
            stats["u_nonnull_rejected"] += int(not r2["strict"])
            if r2["strict"]:
                errors.append(f"{c['id']}: non-null correction accepted for U")
            bad3 = {"id": c["id"], "verdict": "INSUFFICIENT", "corrected_value": None,
                    "corrected_unit": None,
                    "evidence": [{"doc_id": scope_doc, "quote": "x"}]}
            r3 = score_one(bad3, g, {scope_doc: view.text(scope_doc)})
            stats["u_evidence_rejected"] += int(not r3["strict"])
            if r3["strict"]:
                errors.append(f"{c['id']}: evidence accepted for U")
            continue

        binds = c["bindings"]
        evs = _oracle_evidence(binds, view)
        doc_texts = {b["doc_id"]: view.text(b["doc_id"]) for b in binds}
        oracle = _oracle_pred(g, evs)
        r = score_one(oracle, g, doc_texts)
        b = binding_score(evs, binds, view.text)
        if not (r["strict"] and b["binding_ok"]):
            errors.append(f"{c['id']}: oracle fail strict={r['strict']} binding={b['binding_ok']}")
        stats["oracle_ok"] += int(r["strict"] and b["binding_ok"])
        # bare numeric evidence: base strict passes, binding must reject
        bare = [{"doc_id": e["doc_id"], "quote": e["quote"]} for e in c["evidence"]]
        rb = score_one(_oracle_pred(g, bare), g, doc_texts)
        bb = binding_score(bare, binds, view.text)
        stats["bare_base_pass"] += int(rb["strict"])
        stats["bare_binding_reject"] += int(rb["strict"] and not bb["binding_ok"])
        if rb["strict"] and bb["binding_ok"]:
            errors.append(f"{c['id']}: bare numeric evidence passed binding")
        # wrong corrected value / claim value
        wrong_val = oracle.copy()
        wrong_val["corrected_value"] = (g["corrected_value"] * 1.7 + 1.0) if g["verdict"] == "REFUTED" \
            else (g["claim_value"] * 1.7 + 1.0)
        rv = score_one(wrong_val, g, doc_texts)
        stats["wrong_value_reject"] += int(not rv["strict"])
        if rv["strict"]:
            errors.append(f"{c['id']}: wrong value accepted")
        # missing evidence
        noev = oracle.copy()
        noev["evidence"] = []
        rn = score_one(noev, g, doc_texts)
        stats["missing_evidence_reject"] += int(not rn["strict"])
        if rn["strict"]:
            errors.append(f"{c['id']}: missing evidence accepted")
        # wrong verdict
        wv = oracle.copy()
        wv["verdict"] = "REFUTED" if g["verdict"] == "SUPPORTED" else "SUPPORTED"
        rw = score_one(wv, g, doc_texts)
        stats["wrong_verdict_reject"] += int(not rw["strict"])
        if rw["strict"]:
            errors.append(f"{c['id']}: wrong verdict accepted")
    return errors, dict(stats)


def verify(v3_out: Path = V3_DIR, v2: Path = V2_DIR, check_determinism: bool = True,
           offline: bool = False) -> dict:
    docs = read_jsonl(v3_out / "docs.jsonl")
    docs_by_id = {d["doc_id"]: d for d in docs}
    claims_list = read_jsonl(v3_out / "claims.jsonl")
    golds_list = read_jsonl(v3_out / "gold.jsonl")
    questions = read_jsonl(v3_out / "questions.jsonl")
    claims = {c["id"]: c for c in claims_list}
    golds = {g["id"]: g for g in golds_list}
    view = DocsView(docs_by_id)
    errors: list[str] = []
    stats = Counter()

    # ---- structure / leakage / anti-collision
    if len(claims_list) != N_QUESTIONS:
        errors.append(f"expected {N_QUESTIONS} claims, got {len(claims_list)}")
    if set(claims) != set(golds) or set(claims) != {q["id"] for q in questions}:
        errors.append("id sets differ across claims/gold/questions")
    if len({c["claim"] for c in claims_list}) != len(claims_list):
        errors.append("duplicate claim texts")
    if len({c["family_id"] for c in claims_list}) != len(claims_list):
        errors.append("duplicate family ids")
    for q in questions:
        if set(q.keys()) != {"id", "domain", "claim", "prompt"}:
            errors.append(f"{q['id']}: questions.jsonl leaks extra fields {sorted(q.keys())}")
        if "doc_R" in q["claim"] or "doc_R" in q["domain"]:
            errors.append(f"{q['id']}: doc id leak")
        if q["prompt"] != V3_PROMPT + q["claim"]:
            errors.append(f"{q['id']}: prompt mismatch")
    for c in claims_list:
        if "doc_R" in c["claim"]:
            errors.append(f"{c['id']}: claim leaks doc id")
        if _numbers(c["claim"]) != _numbers(c["base_claim"]):
            errors.append(f"{c['id']}: obfuscation changed numbers")
        if c["template_meta"]["lang"] == "zh" and re.search(r"\d{4}E", c["claim"]):
            errors.append(f"{c['id']}: un-obfuscated forecast year suffix in zh claim")
        if re.search(r"(个百分点|百万元|百万人民币|万元|亿元)\1", c["claim"]):
            errors.append(f"{c['id']}: duplicated unit in claim")
    # verdict/template quotas
    if dict(Counter(c["verdict"] for c in claims_list)) != {
            "SUPPORTED": N_SUPPORTED, "REFUTED": N_REFUTED, "INSUFFICIENT": N_U}:
        errors.append(f"verdict mix mismatch: {dict(Counter(c['verdict'] for c in claims_list))}")
    tpl_counts = Counter(c["template_meta"]["template"] for c in claims_list if c["claim_type"] != "U")
    if dict(tpl_counts) != CROSS_QUOTAS:
        errors.append(f"template quotas mismatch: {dict(tpl_counts)}")

    # ---- near-duplicate wording, scope concentration, X7/X4 disambiguation
    norm_groups: dict[str, list[dict]] = defaultdict(list)
    for c in claims_list:
        norm_groups[norm_claim_text(c["claim"])].append(c)
    near_dups = {k: [x["id"] for x in v] for k, v in norm_groups.items()
                 if len(v) > 1 and not (len(v) == 2
                                        and all(x["template_meta"]["template"] == "X3" for x in v))}
    if near_dups:
        errors.append(f"near-duplicate wording groups: {list(near_dups.values())[:5]}")
    sc_groups: dict[tuple, list[str]] = defaultdict(list)
    for g in golds_list:
        if g["claim_type"] == "U":
            continue
        sc_groups[tuple(sorted(g.get("scope_docs") or []))].append(g["id"])
    max_scope_reuse = max((len(v) for v in sc_groups.values()), default=0)
    if max_scope_reuse > MAX_SCOPE_REUSE:
        errors.append(f"scope reuse {max_scope_reuse} exceeds {MAX_SCOPE_REUSE}")
    for c in claims_list:
        tm = c["template_meta"]["template"]
        cl = c["claim"]
        if tm == "X7":
            zh = c["template_meta"]["lang"] == "zh"
            if ("同一张表格" if zh else "same table") not in cl:
                errors.append(f"{c['id']}: X7 missing same-table qualifier")
            yrs = re.findall(r"(?:19|20)\d{2}", cl)
            if not yrs or cl.count(yrs[0]) < 2:
                errors.append(f"{c['id']}: X7 partner period not stated")
        if tm == "X4" and c["template_meta"]["lang"] == "zh" and "减" not in cl:
            errors.append(f"{c['id']}: X4 subtraction direction not stated")

    # ---- fact graph replay, evidence, binding for cross questions
    facts_by_id: dict = {}
    if offline:
        # Clean-repo mode: no v2 facts.jsonl / downloaded raw corpus needed for
        # structure, wording, anchor, raw-scope, U-absence, mutation and metric checks.
        check_determinism = False
    else:
        facts = read_jsonl(v2 / "facts.jsonl")
        facts_by_id = {f["fact_id"]: f for f in facts}
        fg = FactGraph(facts)
    for c in claims_list:
        if c["claim_type"] == "U":
            stats["u"] += 1
            continue
        stats["cross"] += 1
        tmpl = c["template_meta"]["template"]
        dec = int(c["template_meta"]["decimals"])
        unit = c["template_meta"]["unit"]
        prog = c["program"]
        if not offline:
            try:
                _env, trace_ids, val = execute_program(copy.deepcopy(prog), fg, fill=False)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{c['id']}: program replay failed: {str(e)[:80]}")
                continue
            true = round(float(val), dec)
            if true != round(float(c["corrected_value"] if c["verdict"] == "REFUTED" else c["claim_value"]), dec):
                errors.append(f"{c['id']}: replay {true} disagrees with gold")
            ev_ids = [e["fact_id"] for e in c["evidence"]]
            if ev_ids != trace_ids:
                errors.append(f"{c['id']}: evidence != program trace")
        else:
            ev_ids = [e["fact_id"] for e in c["evidence"]]
        if len(ev_ids) != len(set(ev_ids)):
            errors.append(f"{c['id']}: duplicate evidence facts")
        for e in c["evidence"]:
            txt = view.text(e["doc_id"])
            if txt[e["start"]:e["end"]] != e["quote"]:
                errors.append(f"{c['id']}: anchor mismatch {e['doc_id']}")
        binds = c["bindings"]
        if len(binds) != len(c["evidence"]):
            errors.append(f"{c['id']}: bindings/evidence count differ")
        ev_by_fid = {e["fact_id"]: e for e in c["evidence"]}
        for b in binds:
            e = ev_by_fid.get(b["fact_id"])
            f = facts_by_id.get(b["fact_id"]) if not offline else e
            if e is None or f is None:
                errors.append(f"{c['id']}: binding fact missing from evidence")
                continue
            if (b["doc_id"], b["start"], b["end"], b["quote"]) != \
                    (e["doc_id"], e["start"], e["end"], e["quote"]):
                errors.append(f"{c['id']}: binding anchor differs from evidence")
            txt = view.text(b["doc_id"])
            if b["row_label"] not in txt:
                errors.append(f"{c['id']}: row_label missing in doc {b['doc_id']}")
            if b["period_text"] not in txt:
                errors.append(f"{c['id']}: period_text missing in doc {b['doc_id']}")
            if b.get("unit_text") and b["unit_text"] not in txt:
                errors.append(f"{c['id']}: unit_text missing in doc {b['doc_id']}")
        if c["verdict"] == "REFUTED":
            if _num_ok(c["claim_value"], c["corrected_value"], unit=unit):
                errors.append(f"{c['id']}: refuted claim value within verifier tolerance")
            if fmt_claim(c["claim_value"], dec, unit, c["template_meta"]["lang"]) not in c["base_claim"]:
                errors.append(f"{c['id']}: claim value not rendered in base claim")
            if f"{c['corrected_value']:,.{dec}f}" == f"{c['claim_value']:,.{dec}f}":
                errors.append(f"{c['id']}: refuted claim equals corrected value")
        else:
            if fmt_claim(c["claim_value"], dec, unit, c["template_meta"]["lang"]) not in c["base_claim"]:
                errors.append(f"{c['id']}: claim value not rendered in base claim")

    # ---- U structure
    for c in claims_list:
        if c["claim_type"] != "U":
            continue
        g = golds[c["id"]]
        if g["verdict"] != "INSUFFICIENT" or g["corrected_value"] is not None:
            errors.append(f"{c['id']}: U gold malformed")
        if g["evidence"]:
            errors.append(f"{c['id']}: U gold has evidence")

    # ---- raw scope audit + U absence re-proof
    raw_errs, raw_info = _raw_scope_audit(claims_list, docs, view)
    errors.extend(raw_errs[:20])
    if len(raw_errs) > 20:
        errors.append(f"... {len(raw_errs) - 20} more raw scope errors")
    u_errs = _verify_u(claims_list, docs, view)
    errors.extend(u_errs[:20])
    if len(u_errs) > 20:
        errors.append(f"... {len(u_errs) - 20} more U absence errors")

    # ---- mutation tests
    mut_errs, mut_stats = _mutation_checks(claims_list, golds, view)
    errors.extend(mut_errs[:20])
    if len(mut_errs) > 20:
        errors.append(f"... {len(mut_errs) - 20} more mutation errors")

    # ---- verifier metric sanity (oracle vs naive all-SUPPORTED)
    oracle_preds = []
    for c in claims_list:
        g = golds[c["id"]]
        if c["claim_type"] == "U":
            oracle_preds.append(_oracle_pred(g, []))
        else:
            oracle_preds.append(_oracle_pred(g, _oracle_evidence(c["bindings"], view)))
    res_oracle = evaluate(oracle_preds, golds_list, docs)
    naive = [{"id": c["id"], "verdict": "SUPPORTED", "corrected_value": None,
              "corrected_unit": None, "evidence": []} for c in claims_list]
    res_naive = evaluate(naive, golds_list, docs)
    if res_oracle["strict_pass"] != 1.0 or res_oracle["verdict_macro_f1"] != 1.0:
        errors.append(f"oracle metrics not perfect: strict={res_oracle['strict_pass']} "
                      f"f1={res_oracle['verdict_macro_f1']}")
    if res_naive["false_support_rate"] != 1.0:
        errors.append(f"naive false_support_rate should be 1.0, got {res_naive['false_support_rate']}")

    # ---- determinism
    det = {"checked": False, "ok": None}
    if check_determinism:
        tmp = Path(tempfile.mkdtemp(prefix="aca_v3_det_"))
        try:
            build(v2, tmp)
            same = {}
            for fn in ("claims.jsonl", "gold.jsonl", "questions.jsonl"):
                same[fn] = sha256_file(tmp / fn) == sha256_file(v3_out / fn)
            det = {"checked": True, "ok": all(same.values()), "files": same}
            if not det["ok"]:
                errors.append(f"determinism check failed: {same}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ---- simulate binding on layered evidence
    report = {
        "n_questions": len(claims_list),
        "by_verdict": dict(Counter(c["verdict"] for c in claims_list)),
        "by_claim_type": dict(Counter(c["claim_type"] for c in claims_list)),
        "by_template": dict(Counter(c["template_meta"]["template"] for c in claims_list)),
        "by_domain": dict(Counter(c["domain"] for c in claims_list)),
        "by_lang": dict(Counter(c["template_meta"]["lang"] for c in claims_list)),
        "raw_scope_audit": {
            "ok": sum(1 for v in raw_info.values() if v["ok"]),
            "total": len(raw_info),
            "failures": {k: v for k, v in raw_info.items() if not v["ok"]},
        },
        "near_duplicate_wording_groups": near_dups,
        "scope_reuse": {
            "cap": MAX_SCOPE_REUSE,
            "max": max_scope_reuse,
            "distinct_scopes": len(sc_groups),
            "shared_scope_questions": sum(len(v) for v in sc_groups.values() if len(v) > 1),
        },
        "u_absence_errors": len(u_errs),
        "mutation": mut_stats,
        "verifier_metrics": {
            "oracle": {k: res_oracle[k] for k in ("verdict_accuracy", "verdict_macro_f1", "strict_pass",
                                                 "evidence_hit", "corrected_value_acc", "false_support_rate")},
            "naive_all_supported": {k: res_naive[k] for k in ("verdict_accuracy", "verdict_macro_f1",
                                                              "strict_pass", "false_support_rate")},
        },
        "determinism": det,
        "offline": offline,
        "errors_n": len(errors),
        "errors_sample": errors[:25],
        "stats": dict(stats),
    }
    (v3_out / "verify_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (v3_out / "report.md").write_text(
        "# ACA V3.2 hard-65 自检报告\n\n"
        f"- 题目数：{report['n_questions']}（跨档案 {stats['cross']} + 缺证 {stats['u']}）\n"
        f"- verdict 分布：{report['by_verdict']}\n"
        f"- 模板分布：{report['by_template']}\n"
        f"- 领域分布：{report['by_domain']}\n"
        f"- 语言分布：{report['by_lang']}\n"
        f"- 原始表白名单审计：{report['raw_scope_audit']['ok']}/{report['raw_scope_audit']['total']} 通过\n"
        f"- 近重复措辞组：{len(report['near_duplicate_wording_groups'])}；"
        f"scope 复用上限 {report['scope_reuse']['cap']}（实际最大 {report['scope_reuse']['max']}，"
        f"{report['scope_reuse']['distinct_scopes']} 组不同 scope）\n"
        f"- U 缺证复证错误：{report['u_absence_errors']}\n"
        f"- 变异测试：{report['mutation']}\n"
        f"- 度量自测：oracle strict={res_oracle['strict_pass']:.3f}, F1={res_oracle['verdict_macro_f1']:.3f}；"
        f"naive false_support={res_naive['false_support_rate']:.3f}\n"
        f"- 确定性重建：{report['determinism']}\n"
        f"- 错误数：{report['errors_n']}\n"
        + ("\n## 错误样例\n" + "\n".join(f"- {e}" for e in errors[:25]) + "\n" if errors else ""),
        encoding="utf-8",
    )
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--no-determinism", action="store_true")
    ap.add_argument("--offline", action="store_true",
                    help="verify without v2 facts.jsonl (skips program replay & determinism rebuild)")
    ap.add_argument("--v2", default=str(V2_DIR))
    ap.add_argument("--out", default=str(V3_DIR))
    args = ap.parse_args()
    if args.build:
        m = build(Path(args.v2), Path(args.out))
        print(json.dumps({k: v for k, v in m.items() if k != "skipped_detail"},
                         ensure_ascii=False, indent=2))
    if args.verify:
        r = verify(Path(args.out), v2=Path(args.v2),
                   check_determinism=not args.no_determinism, offline=args.offline)
        print(json.dumps(r, ensure_ascii=False, indent=2)[:5000])


if __name__ == "__main__":
    main()
