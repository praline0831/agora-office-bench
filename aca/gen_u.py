"""Archive-verified INSUFFICIENT (U) claims.

A U claim says a plausible value for a (company, metric, period) that is NOT disclosed
anywhere in the archive.  To make the gold trustworthy over the full 9,643-doc archive we
verify absence on every document that mentions the company:
  * the claimed value phrase does not occur in any of them;
  * the metric never occurs within +/-120 chars of the claimed period in any of them.
The set of checked documents is stored on the claim (`u_scope_docs`) and re-checked by
verify_programs.  No model calls; deterministic.
"""
from __future__ import annotations

import re
import zlib
from collections import defaultdict
from pathlib import Path

from .chain_utils import CORE_METRIC_RE, MONEY_UNITS
from .common import OUT_DIR, ROOT, read_jsonl, write_jsonl
from .periods import canon_period, disp_period, is_year_like, year_of

DOCS_DIR = ROOT / "data" / "real_agora" / "docs"
CORE = ["营业收入", "净利润", "总资产", "研发费用", "营业成本", "货币资金",
        "经营活动产生的现金流量净额", "毛利率", "资产负债率"]
TARGET_PERIODS = ["2019", "2020", "2025E", "2026E", "2018", "2017"]


def _fmt(v: float, dec: int, unit: str) -> str:
    num = f"{v:,.{dec}f}"
    if unit == "%":
        return f"{num}%"
    if unit in ("days", "years"):
        return f"{num}{'天' if unit == 'days' else '年'}"
    return f"{num}{unit}"


def _period_pat(canon: str) -> str:
    y = canon[:4]
    if canon.endswith("E"):
        return rf"(?:{y}\s*年?\s*E|{y}\s*年度\s*E)"
    return rf"(?:{y}\s*年(?:度)?|(?<!\d){y}(?!\d))"


SYNONYMS = {
    "营业收入": ["营业收入", "营业总收入"],
    "营业成本": ["营业成本", "营业总成本"],
    "总资产": ["总资产", "资产总计"],
    "净利润": ["净利润", "归母净利润", "归属于上市公司股东的净利润", "归属于母公司股东的净利润"],
    "研发费用": ["研发费用", "研发投入"],
    "货币资金": ["货币资金"],
    "经营活动产生的现金流量净额": ["经营活动产生的现金流量净额", "经营活动现金流量净额"],
    "毛利率": ["毛利率", "销售毛利率"],
    "资产负债率": ["资产负债率"],
}


def _near(metric: str, canon: str, text: str) -> bool:
    pp = re.compile(_period_pat(canon))
    for name in SYNONYMS.get(metric, [metric]):
        for m in re.finditer(re.escape(name), text):
            seg = text[max(0, m.start() - 120): m.end() + 120]
            if pp.search(seg):
                return True
    return False


def main() -> None:
    docs = read_jsonl(OUT_DIR / "docs.jsonl")
    facts = read_jsonl(OUT_DIR / "facts.jsonl")
    meta = {d["doc_id"]: d for d in docs}
    by_doc = defaultdict(list)
    for f in facts:
        if f.get("source") != "table":
            continue
        c = canon_period(f["period"])
        if not c or not is_year_like(c):
            continue
        if f["unit"] not in MONEY_UNITS and f["unit"] != "%":
            continue
        if f["metric"] not in CORE:
            continue
        by_doc[f["doc_id"]].append((f["metric"], c, float(f["value"]), f["unit"]))

    # candidate anchors: docs with a clean entity and a usable core fact
    anchors = []
    for did, fl in sorted(by_doc.items()):
        e = meta[did].get("entity", "")
        if not (4 <= len(e) <= 8):
            continue
        anchors.append((did, e, fl))
    title_freq = {}
    for did, e, fl in anchors:
        title_freq[e] = sum(1 for d in docs if e in (d.get("title") or "") or e in (d.get("entity") or ""))
    anchors.sort(key=lambda x: (title_freq.get(x[1], 999), -len(x[2]), x[0]))
    # pick a deterministic batch of distinct entities (prefer rarely-mentioned names)
    cands, seen_e = [], set()
    for did, e, fl in anchors:
        if e in seen_e:
            continue
        seen_e.add(e)
        cands.append((did, e, fl))
        if len(cands) >= 30:
            break

    # one corpus scan: which docs mention each candidate entity
    names = sorted({e for _, e, _ in cands})
    pat = re.compile("|".join(re.escape(e) for e in names))
    d_of = {e: [] for e in names}
    for d in docs:
        text = (DOCS_DIR / d["source_file"]).read_text(encoding="utf-8", errors="replace")
        found = set(m.group(0) for m in pat.finditer(text))
        for e in found:
            if e in d_of:
                d_of[e].append(d["doc_id"])

    claims = []
    for did, e, fl in cands:
        if len(claims) >= 5:
            break
        scope = sorted(d_of.get(e, []))
        if not (1 <= len(scope) <= 12):
            continue
        texts = {d: (DOCS_DIR / meta[d]["source_file"]).read_text(encoding="utf-8", errors="replace")
                 for d in scope}
        made_this_entity = 0
        # existing periods disclosed for this entity's core metrics in the anchor facts
        for metric in CORE:
            if len(claims) >= 5 or made_this_entity >= 1:
                break
            rows = [(c, v, u) for (m, c, v, u) in fl if m == metric and v > 0]
            if not rows:
                continue
            rows.sort(key=lambda x: (year_of(x[0]) or 0, x[0]))
            base_c, base_v, unit = rows[0]
            for pt in TARGET_PERIODS:
                if pt == base_c:
                    continue
                if any(c == pt for (m2, c, v, u) in fl if m2 == metric):
                    continue
                fac = [0.83, 0.87, 1.13, 1.21, 0.76][zlib.crc32(f"{did}|{metric}|{pt}".encode()) % 5]
                v = round(base_v * fac, 2)
                if v <= 0:
                    continue
                vphrase = _fmt(v, 2, unit)
                vplain = f"{v:,.2f}"
                ok = True
                for t in texts.values():
                    if _near(metric, pt, t) or vphrase in t or vplain in t or f"{v:.2f}" in t:
                        ok = False
                        break
                if not ok:
                    continue
                pp = _period_pat(pt)
                near_re = (rf"{re.escape(metric)}[\s\S]{{0,120}}(?:{pp})|"
                           rf"(?:{pp})[\s\S]{{0,120}}{re.escape(metric)}")
                text = f"{e}{disp_period(pt, 'zh')}{metric}为{vphrase}。"
                claims.append({
                    "id": f"U{len(claims) + 1:02d}", "doc_id": did, "claim_type": "U",
                    "verdict": "INSUFFICIENT", "claim": text, "claim_value": None,
                    "claim_unit": None, "corrected_value": None, "corrected_unit": None,
                    "binding": None, "evidence": [], "absent_patterns": [near_re, re.escape(vphrase)],
                    "u_scope_docs": scope, "u_metric": metric, "u_period": pt,
                })
                made_this_entity += 1
                break

    write_jsonl(OUT_DIR / "u_claims.json", claims)
    print(f"gen_u: {len(claims)} verified INSUFFICIENT claims")
    for c in claims:
        print(f"  {c['id']} {c['doc_id']} scope={len(c['u_scope_docs'])} | {c['claim']}")
    if len(claims) < 5:
        raise SystemExit(f"only generated {len(claims)} U claims")


if __name__ == "__main__":
    main()
