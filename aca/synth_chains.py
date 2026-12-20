"""Chain synthesis over the FULL filtered fact graph.

Single-document templates (T1-T6) + cross-document templates (X1-X7, in synth_cross.py).
Every family records an executable `program`; gold = executing the program on the fact
graph; evidence = every fact scanned/read during execution.

Template selection is deterministic: for each template, candidates are ordered per domain
by crc32(seed|key), domains are visited round-robin, and candidates are evaluated until the
per-template cap is filled.  No model is involved.
"""
from __future__ import annotations

import re
import zlib
from collections import defaultdict

from .chain_utils import (
    ACCOUNTING_METRIC, ALLOWED_T6_UNITS, BAD_LABEL, DENOM_RE, GENERIC_ENTITY, GROUP_PATTERNS,
    MONEY_UNITS, PERIOD_STD, YEARISH, _phrase_present, disp_period, display_unit, label_ok,
    make_family as _make_family, metric_ok, metric_ok_generic, tables as build_tabs,
)
from .factgraph import FactGraph, eval_expr, execute_program
from .periods import canon_period, consecutive_pair
from .synth_cross import CROSS_TEMPLATES, CrossIndex

__all__ = ["synthesize", "_phrase_present", "display_unit", "T_REGISTRY", "FULL_CAPS", "MAG_LIMITS"]


def entity_ok(name: str) -> bool:
    name = (name or "").strip()
    if not (2 <= len(name) <= 24):
        return False
    if GENERIC_ENTITY.match(name) or BAD_LABEL.match(name):
        return False
    if re.search(r"[<>|/\\]", name):
        return False
    return True


def _metric_unit(mm: dict) -> str:
    return next(iter(mm.values()))["unit"]


# --------------------------------------------------------------------------- #
# T1: period where D is max -> ratio N/D at that period vs earliest period
# --------------------------------------------------------------------------- #
def gen_t1(ctx):
    out, counts = [], defaultdict(int)
    tabs, docs, ok = ctx["tabs"], ctx["docs"], ctx["entity_ok"]
    for (doc_id, t), mm in sorted(tabs.items()):
        if counts[doc_id] >= 2 or doc_id not in ok:
            continue
        doc = docs[doc_id]
        cands = []
        for m, pm in mm.items():
            if _metric_unit(pm) not in MONEY_UNITS or len(pm) < 3:
                continue
            if not metric_ok(m) or not DENOM_RE.search(m):
                continue
            if not all(PERIOD_STD.match(p) for p in pm) or not all(YEARISH.match(p) for p in pm):
                continue
            latest = max(pm, key=lambda p: canon_period(p) or p)
            cands.append((float(pm[latest]["value"]), m))
        if not cands:
            continue
        cands.sort(reverse=True)
        D = cands[0][1]
        dpm = mm[D]
        unit = _metric_unit(dpm)
        periods = sorted(dpm, key=lambda p: canon_period(p) or p)
        p0 = periods[0]
        partners = []
        for m, pm in mm.items():
            if m == D or _metric_unit(pm) != unit or not metric_ok(m):
                continue
            shared = [p for p in periods if p in pm]
            if len(shared) < 3 or p0 not in shared:
                continue
            last_shared = max(shared, key=lambda p: canon_period(p) or p)
            pv = float(pm[last_shared]["value"])
            dv = float(dpm[last_shared]["value"])
            if abs(pv) < 1e-9 or pv == dv:
                continue
            partners.append((abs(pv), m))
        partners.sort(reverse=True)
        for _, N in partners[:2]:
            key = f"T1|{doc_id}|{t}|{N}"
            program = [
                {"op": "sel_period_extreme", "out": "pstar",
                 "args": {"doc_id": doc_id, "metric": D, "unit": unit, "mode": "max", "table_idx": t}},
                {"op": "lookup", "out": "n_star",
                 "args": {"doc_id": doc_id, "metric": N, "unit": unit, "period": {"state": "pstar"}, "table_idx": t}},
                {"op": "lookup", "out": "d_star",
                 "args": {"doc_id": doc_id, "metric": D, "unit": unit, "period": {"state": "pstar"}, "table_idx": t}},
                {"op": "lookup", "out": "n_base",
                 "args": {"doc_id": doc_id, "metric": N, "unit": unit, "period": p0, "table_idx": t}},
                {"op": "lookup", "out": "d_base",
                 "args": {"doc_id": doc_id, "metric": D, "unit": unit, "period": p0, "table_idx": t}},
                {"op": "arith", "out": "r_star", "expr": {"op": "ratio_pct", "num": "n_star", "den": "d_star"}},
                {"op": "arith", "out": "r_base", "expr": {"op": "ratio_pct", "num": "n_base", "den": "d_base"}},
                {"op": "arith", "out": "diff", "expr": {"op": "sub", "a": "r_star", "b": "r_base"}},
            ]
            text = (f"{doc['entity']}在{D}最高的报告期，{N}占{D}的比重与"
                    f"{disp_period(canon_period(p0) or p0)}相比的差约为{{v}}。")
            fam = _make_family(doc, "T1", "个百分点",
                               f"{N}占{D}比重变化（{D}最高报告期 vs {p0}）", "selected vs base",
                               text, program, {"op": "rel_change_pct", "a": "r_star", "b": "r_base"},
                               uses_entity=True)
            fam["key"] = key
            out.append(fam)
            counts[doc_id] += 1
    return out


# --------------------------------------------------------------------------- #
# T2: max-growth adjacent period pair -> growth gap between N and D
# --------------------------------------------------------------------------- #
def gen_t2(ctx):
    out, counts = [], defaultdict(int)
    tabs, docs, ok = ctx["tabs"], ctx["docs"], ctx["entity_ok"]
    for (doc_id, t), mm in sorted(tabs.items()):
        if counts[doc_id] >= 2 or doc_id not in ok:
            continue
        doc = docs[doc_id]
        cands = []
        for m, pm in mm.items():
            if _metric_unit(pm) not in MONEY_UNITS or len(pm) < 4:
                continue
            if not metric_ok(m) or not DENOM_RE.search(m):
                continue
            if not all(YEARISH.match(p) for p in pm):
                continue
            latest = max(pm, key=lambda p: canon_period(p) or p)
            cands.append((float(pm[latest]["value"]), m))
        if not cands:
            continue
        cands.sort(reverse=True)
        D = cands[0][1]
        dpm = mm[D]
        unit = _metric_unit(dpm)
        periods = sorted(dpm, key=lambda p: canon_period(p) or p)
        partners = []
        for m, pm in mm.items():
            if m == D or _metric_unit(pm) != unit or not metric_ok(m):
                continue
            if not all(p in pm for p in periods):
                continue
            latest = max(pm, key=lambda p: canon_period(p) or p)
            if abs(float(pm[latest]["value"])) < 1e-9:
                continue
            partners.append((abs(float(pm[latest]["value"])), m))
        partners.sort(reverse=True)
        for _, N in partners[:2]:
            key = f"T2|{doc_id}|{t}|{N}"
            program = [
                {"op": "sel_growth_pair", "out": ["pair_c", "pair_p"],
                 "args": {"doc_id": doc_id, "metric": D, "unit": unit, "mode": "max", "table_idx": t}},
                {"op": "lookup", "out": "n_c",
                 "args": {"doc_id": doc_id, "metric": N, "unit": unit, "period": {"state": "pair_c"}, "table_idx": t}},
                {"op": "lookup", "out": "n_p",
                 "args": {"doc_id": doc_id, "metric": N, "unit": unit, "period": {"state": "pair_p"}, "table_idx": t}},
                {"op": "lookup", "out": "d_c",
                 "args": {"doc_id": doc_id, "metric": D, "unit": unit, "period": {"state": "pair_c"}, "table_idx": t}},
                {"op": "lookup", "out": "d_p",
                 "args": {"doc_id": doc_id, "metric": D, "unit": unit, "period": {"state": "pair_p"}, "table_idx": t}},
                {"op": "arith", "out": "g_n", "expr": {"op": "growth_pct", "cur": "n_c", "prev": "n_p"}},
                {"op": "arith", "out": "g_d", "expr": {"op": "growth_pct", "cur": "d_c", "prev": "d_p"}},
                {"op": "arith", "out": "gap", "expr": {"op": "sub", "a": "g_n", "b": "g_d"}},
            ]
            text = f"{doc['entity']}在{D}同比增速最高的相邻报告期，{N}增速与{D}增速之差约为{{v}}。"
            fam = _make_family(doc, "T2", "个百分点",
                               f"{N}与{D}增速差（{D}增速最高报告期）", "selected pair",
                               text, program, {"op": "growth_pct", "cur": "n_c", "prev": "n_p"},
                               uses_entity=True)
            fam["key"] = key
            out.append(fam)
            counts[doc_id] += 1
    return out


# --------------------------------------------------------------------------- #
# T3: largest 费用 item at p1 -> its share of revenue vs p0
# --------------------------------------------------------------------------- #
def gen_t3(ctx):
    out = []
    tabs, docs, ok = ctx["tabs"], ctx["docs"], ctx["entity_ok"]
    for (doc_id, t), mm in sorted(tabs.items()):
        if doc_id not in ok:
            continue
        doc = docs[doc_id]
        for pattern, group_word in GROUP_PATTERNS:
            group_metrics = [m for m in mm if re.search(pattern, m) and metric_ok(m)]
            if len(group_metrics) < 2:
                continue
            units = {_metric_unit(mm[m]) for m in group_metrics}
            if len(units) != 1:
                continue
            unit = next(iter(units))
            if unit not in MONEY_UNITS:
                continue
            shared = set(mm[group_metrics[0]])
            for m in group_metrics[1:]:
                shared &= set(mm[m])
            if len(shared) < 2:
                continue
            den_cands = []
            for m, pm in mm.items():
                if m in group_metrics or _metric_unit(pm) != unit or not metric_ok(m) or not DENOM_RE.search(m):
                    continue
                if not all(PERIOD_STD.match(p) for p in shared):
                    continue
                if not shared <= set(pm):
                    continue
                score = (1 if re.search(r"营业总?收入|营业收入", m) else 0,
                         max(float(pm[p]["value"]) for p in shared))
                den_cands.append((score, m))
            if not den_cands:
                continue
            den_cands.sort(reverse=True)
            D = den_cands[0][1]
            periods = sorted(shared, key=lambda p: canon_period(p) or p)
            if len(periods) < 2:
                continue
            forecast = [i for i, p in enumerate(periods) if p.endswith("E")]
            if forecast and forecast[0] > 0:
                p1, p0 = periods[forecast[0]], periods[forecast[0] - 1]
            else:
                p1, p0 = periods[-1], periods[-2]
            key = f"T3|{doc_id}|{t}|{group_word}"
            program = [
                {"op": "sel_group_extreme", "out": "mstar",
                 "args": {"doc_id": doc_id, "pattern": pattern, "period": p1, "unit": unit, "mode": "max", "table_idx": t}},
                {"op": "lookup", "out": "m1",
                 "args": {"doc_id": doc_id, "metric": {"state": "mstar"}, "unit": unit, "period": p1, "table_idx": t}},
                {"op": "lookup", "out": "m0",
                 "args": {"doc_id": doc_id, "metric": {"state": "mstar"}, "unit": unit, "period": p0, "table_idx": t}},
                {"op": "lookup", "out": "d1", "args": {"doc_id": doc_id, "metric": D, "unit": unit, "period": p1, "table_idx": t}},
                {"op": "lookup", "out": "d0", "args": {"doc_id": doc_id, "metric": D, "unit": unit, "period": p0, "table_idx": t}},
                {"op": "arith", "out": "r1", "expr": {"op": "ratio_pct", "num": "m1", "den": "d1"}},
                {"op": "arith", "out": "r0", "expr": {"op": "ratio_pct", "num": "m0", "den": "d0"}},
                {"op": "arith", "out": "diff", "expr": {"op": "sub", "a": "r1", "b": "r0"}},
            ]
            text = (f"{doc['entity']}{p1}各项{group_word}中金额最大的一项，占{D}的比重较"
                    f"{disp_period(canon_period(p0) or p0)}的差约为{{v}}。")
            fam = _make_family(doc, "T3", "个百分点",
                               f"{group_word}中最大一项占{D}比重变化", f"{p1} vs {p0}",
                               text, program, {"op": "ratio_pct", "num": "m1", "den": "d1"},
                               uses_entity=True)
            fam["key"] = key
            out.append(fam)
    return out


# --------------------------------------------------------------------------- #
# T4: same-unit group (>=3 metrics) max - min
# --------------------------------------------------------------------------- #
def gen_t4(ctx):
    out = []
    fg, docs, ok = ctx["fg"], ctx["docs"], ctx["entity_ok"]
    for doc_id in ctx["docs_with_facts"]:
        if doc_id not in ok:
            continue
        doc = docs[doc_id]
        rows = fg.q("SELECT unit, COUNT(*) n, COUNT(DISTINCT metric) w FROM facts WHERE doc_id=? "
                    "AND source='table' GROUP BY unit", (doc_id,))
        for r in rows:
            unit = r["unit"]
            if unit not in ("days", "year") or not (3 <= r["n"] <= 6) or r["w"] < 3:
                continue
            canonical = "days" if unit == "days" else "years"
            disp = display_unit(canonical, doc["language"])
            key = f"T4|{doc_id}|{unit}"
            program = [
                {"op": "sel_unit_extremes", "out": ["vmax", "vmin"],
                 "args": {"doc_id": doc_id, "unit": unit}},
                {"op": "arith", "out": "span", "expr": {"op": "sub", "a": "vmax", "b": "vmin"}},
            ]
            if doc["language"] == "en":
                text = (f"In the archive {doc['entity']}, among the metrics reported in {disp}, the "
                        f"highest value exceeds the lowest by about {{v}}.")
            else:
                text = f"{doc['entity']}的档案中，以{disp}为单位记录的若干指标里，最高值与最低值相差约{{v}}。"
            fam = _make_family(doc, "T4", canonical, f"same-unit ({unit}) extremes", "all reported",
                               text, program, {"op": "var", "var": "vmax"}, uses_entity=True)
            fam["key"] = key
            out.append(fam)
    return out


# --------------------------------------------------------------------------- #
# T5: two-period ratio change (tables with exactly 2 periods, revenue/asset-like D)
# --------------------------------------------------------------------------- #
def gen_t5(ctx):
    out = []
    tabs, docs, ok = ctx["tabs"], ctx["docs"], ctx["entity_ok"]
    by_doc = defaultdict(list)
    for (doc_id, t), mm in tabs.items():
        if doc_id not in ok:
            continue
        units = {_metric_unit(pm) for pm in mm.values()}
        if len(units) != 1 or next(iter(units)) not in MONEY_UNITS:
            continue
        two = [m for m in mm if len(mm[m]) == 2]
        if len(two) < 2:
            continue
        common = set(mm[two[0]])
        for m in two[1:]:
            common &= set(mm[m])
        if len(common) != 2:
            continue
        pers = sorted(common, key=lambda p: canon_period(p) or p)
        p0, p1 = pers[0], pers[1]
        if not consecutive_pair(canon_period(p0) or "", canon_period(p1) or ""):
            continue
        ds = [(m, float(pm[p1]["value"])) for m, pm in mm.items()
              if m in two and set(mm[m]) == common and re.search(r"营业总?收入|总资产|资产总计", m)]
        ds = [x for x in ds if metric_ok(x[0]) and all(PERIOD_STD.match(p) for p in common)]
        if not ds:
            continue
        ds.sort(key=lambda x: (x[1], x[0]), reverse=True)
        D = ds[0][0]
        dpm = mm[D]
        Ns = []
        for m in two:
            if m == D or set(mm[m]) != common or not metric_ok(m):
                continue
            if abs(float(mm[m][p1]["value"]) - float(dpm[p1]["value"])) < 1e-9:
                continue
            Ns.append((abs(float(mm[m][p1]["value"])), m))
        Ns.sort(reverse=True)
        by_doc[doc_id].append((float(dpm[p1]["value"]), t, D, p0, p1, Ns[:2], mm))
    for doc_id, tables_ in by_doc.items():
        doc = docs[doc_id]
        tables_.sort(key=lambda x: x[0], reverse=True)
        for _, t, D, p0, p1, Ns, mm in tables_[:2]:
            unit = _metric_unit(mm[D])
            for _, N in Ns[:1]:
                key = f"T5|{doc_id}|{t}|{N}"
                program = [
                    {"op": "lookup", "out": "n1", "args": {"doc_id": doc_id, "metric": N, "unit": unit, "period": p1, "table_idx": t}},
                    {"op": "lookup", "out": "d1", "args": {"doc_id": doc_id, "metric": D, "unit": unit, "period": p1, "table_idx": t}},
                    {"op": "lookup", "out": "n0", "args": {"doc_id": doc_id, "metric": N, "unit": unit, "period": p0, "table_idx": t}},
                    {"op": "lookup", "out": "d0", "args": {"doc_id": doc_id, "metric": D, "unit": unit, "period": p0, "table_idx": t}},
                    {"op": "arith", "out": "r1", "expr": {"op": "ratio_pct", "num": "n1", "den": "d1"}},
                    {"op": "arith", "out": "r0", "expr": {"op": "ratio_pct", "num": "n0", "den": "d0"}},
                    {"op": "arith", "out": "diff", "expr": {"op": "sub", "a": "r1", "b": "r0"}},
                ]
                text = (f"{doc['entity']}{N}占{D}的比重，{p1}与"
                        f"{disp_period(canon_period(p0) or p0)}相比的差约为{{v}}。")
                fam = _make_family(doc, "T5", "个百分点",
                                   f"{N}占{D}比重变化", f"{p1} vs {p0}",
                                   text, program, {"op": "ratio_pct", "num": "n1", "den": "d1"},
                                   uses_entity=True)
                fam["key"] = key
                out.append(fam)
    return out


# --------------------------------------------------------------------------- #
# T6: metric series range (max - min over its disclosed values)
# --------------------------------------------------------------------------- #
def gen_t6(ctx):
    cand = defaultdict(list)
    docs, ok = ctx["docs"], ctx["entity_ok"]
    for (doc_id, metric, unit), (table_idx, fs) in ctx["series"].items():
        if doc_id not in ok:
            continue
        if metric in ("合计", "小计", "其他", "增长率") or len(fs) < 2 or len(fs) > 6:
            continue
        if not metric_ok_generic(metric) or unit not in ALLOWED_T6_UNITS:
            continue
        if not all(PERIOD_STD.match(x["period"] or "") for x in fs):
            continue
        vals = [float(x["value"]) for x in fs]
        if len(set(vals)) < 2 or any(v <= 0 for v in vals):
            continue
        span = max(vals) - min(vals)
        cand[doc_id].append((abs(span), metric, unit, span, table_idx))
    out = []
    for doc_id, items in sorted(cand.items()):
        doc = docs[doc_id]
        items.sort(key=lambda x: (-x[0], x[1]))
        for _, metric, unit, span, table_idx in items[:2]:
            key = f"T6|{doc_id}|{metric}|{unit}|{table_idx}"
            if unit == "year":
                canonical = "years"
                program = [
                    {"op": "sel_metric_extremes", "out": ["vmax", "vmin"],
                     "args": {"doc_id": doc_id, "metric": metric, "unit": unit, "table_idx": table_idx}},
                    {"op": "arith", "out": "span", "expr": {"op": "sub", "a": "vmax", "b": "vmin"}},
                ]
                if doc["language"] == "en":
                    text = f"Among the reported {metric} values for {doc['entity']}, the highest and lowest differ by about {{v}}."
                else:
                    text = f"{doc['entity']}的{metric}在档案披露的数值中，最高值与最低值相差约{{v}}。"
                fam = _make_family(doc, "T6", canonical, f"{metric} 极差", "all periods reported",
                                   text, program, {"op": "var", "var": "vmax"}, uses_entity=True)
            elif unit == "%":
                canonical = "个百分点"
                program = [
                    {"op": "sel_metric_extremes", "out": ["vmax", "vmin"],
                     "args": {"doc_id": doc_id, "metric": metric, "unit": unit, "table_idx": table_idx}},
                    {"op": "arith", "out": "span", "expr": {"op": "sub", "a": "vmax", "b": "vmin"}},
                ]
                if doc["language"] == "en":
                    text = f"Among the reported {metric} values for {doc['entity']}, the highest and lowest differ by about {{v}}."
                else:
                    text = f"{doc['entity']}的{metric}在档案披露的数值中，最高值与最低值相差约{{v}}。"
                fam = _make_family(doc, "T6", canonical, f"{metric} 极差(百分点)", "all periods reported",
                                   text, program, {"op": "ratio_pct", "num": "span", "den": "vmin"},
                                   uses_entity=True)
            else:
                canonical = "%"
                program = [
                    {"op": "sel_metric_extremes", "out": ["vmax", "vmin"],
                     "args": {"doc_id": doc_id, "metric": metric, "unit": unit, "table_idx": table_idx}},
                    {"op": "arith", "out": "span", "expr": {"op": "sub", "a": "vmax", "b": "vmin"}},
                    {"op": "arith", "out": "gap_pct", "expr": {"op": "ratio_pct", "num": "span", "den": "vmin"}},
                ]
                if doc["language"] == "en":
                    text = f"Among the reported {metric} values for {doc['entity']}, the highest exceeds the lowest by about {{v}}."
                else:
                    text = f"{doc['entity']}的{metric}在档案披露的数值中，最高值比最低值高约{{v}}。"
                fam = _make_family(doc, "T6", canonical, f"{metric} 最高相对最低增幅", "all periods reported",
                                   text, program, {"op": "ratio_pct", "num": "vmax", "den": "vmin"},
                                   uses_entity=True)
            fam["key"] = key
            out.append(fam)
    return out


T_REGISTRY = {"T1": gen_t1, "T2": gen_t2, "T3": gen_t3, "T4": gen_t4, "T5": gen_t5, "T6": gen_t6}
TEMPLATES = {**T_REGISTRY, **CROSS_TEMPLATES}

FULL_CAPS = {
    "T1": 14, "T2": 14, "T3": 12, "T4": 2, "T5": 8, "T6": 10,
    "X1": 12, "X2": 16, "X3": 6, "X4": 16, "X5": 18, "X6": 18, "X7": 14,
    "_doc_cap": 1, "_doc_cap_X": 6,
}
MAG_LIMITS = {"T1": 200, "T2": 200, "T3": 200, "T4": 1000, "T5": 200, "T6": 500,
              "X1": 300, "X2": 500, "X3": 100, "X4": 200, "X5": 500, "X6": 100, "X7": 20}


def build_ctx(fg: FactGraph, docs) -> dict:
    meta = docs.meta if hasattr(docs, "meta") else docs
    ok = {d["doc_id"] for d in meta.values() if entity_ok(d.get("entity", ""))}
    tabs = build_tabs(fg)
    raw = defaultdict(lambda: defaultdict(list))
    for f in fg.facts:
        if f.get("source") != "table" or not f.get("unit"):
            continue
        if canon_period(f.get("period") or "") is None:
            continue
        raw[(f["doc_id"], f["metric"], f["unit"])][f.get("table_idx")].append(f)
    series = {}
    for k, by in raw.items():
        table_idx, fs = max(by.items(), key=lambda kv: (len(kv[1]), -(kv[0] if kv[0] is not None else -1)))
        series[k] = (table_idx, fs)
    docs_with_facts = sorted({f["doc_id"] for f in fg.facts})
    return {
        "fg": fg, "docs": docs, "tabs": tabs, "series": series,
        "entity_ok": ok, "docs_with_facts": docs_with_facts,
        "doc_bucket": {d["doc_id"]: (d.get("domain", "unknown"), d.get("language", "zh"))
                       for d in meta.values()},
        "xi": CrossIndex(fg),
    }


def _eval_family(fam: dict, fg: FactGraph, docs):
    env, ev, val = execute_program(fam["program"], fg, fill=True)
    true = round(float(val), fam["decimals"])
    alt = round(float(eval_expr(fam["alt_expr"], env)), fam["decimals"])
    if abs(alt - true) < 10 ** (-fam["decimals"] - 2):
        return False, "alt equals true"
    check_ids = fam.get("check_doc_ids") or [fam["doc_id"]]
    for d in check_ids:
        if _phrase_present(docs[d]["text"], f"{true:,.{fam['decimals']}f}", fam["disp_unit"]):
            return False, f"true value {true} printed in doc"
    if abs(true) > MAG_LIMITS.get(fam["template"], 1e9):
        return False, f"implausible magnitude {true}"
    if fam["decimals"] == 2 and fam["unit"] in ("个百分点", "%", "倍") and abs(true) < 0.05:
        return False, f"tiny magnitude {true}"
    if fam.get("uses_entity"):
        # single-document claim: every metric it relies on must be unique to one table
        # in the document (otherwise "the archive's metric" is ambiguous across tables)
        ev_facts = [fg.by_id[i] for i in ev]
        for m in sorted({f["metric"] for f in ev_facts}):
            rows = fg.q("SELECT COUNT(DISTINCT table_idx) n FROM facts WHERE doc_id=? AND metric=? "
                        "AND source='table'", (fam["doc_id"], m))
            if not rows or rows[0]["n"] != 1:
                return False, f"metric {m} in {rows[0]['n'] if rows else 0} tables in doc"
        if fam["template"] == "T3":
            st0 = fam["program"][0]
            scanned = [fg.by_id[i] for i in st0.get("scanned", [])]
            if not scanned:
                return False, "T3 has no scanned group"
            unit = scanned[0]["unit"]
            p1 = canon_period(scanned[0]["period"])
            rows = fg.q("SELECT DISTINCT metric, period FROM facts WHERE doc_id=? AND unit=? "
                        "AND metric LIKE '%费用' AND source='table'", (fam["doc_id"], unit))
            group_set = {f["metric"] for f in scanned}
            other = {r["metric"] for r in rows if canon_period(r["period"]) == p1}
            if other != group_set:
                return False, "费用 group scope in doc differs from table group"
    fam.update({"true": true, "alt": alt, "evidence_ids": ev})
    return True, fam


def synthesize(fg: FactGraph, docs, caps: dict | None = None, seed: str = "aca-full"):
    ctx = build_ctx(fg, docs)
    caps = caps if caps is not None else FULL_CAPS
    fams, skipped = [], []
    global_use = defaultdict(int)
    for name, fn in TEMPLATES.items():
        cands = fn(ctx)
        cands = [f for f in cands if (not f.get("uses_entity")) or f["doc_id"] in ctx["entity_ok"]]
        if not cands:
            continue
        cap = caps.get(name, 10 ** 9)
        doc_cap = caps.get("_doc_cap_X", 2) if name.startswith("X") else caps.get("_doc_cap", 1)
        by_dom = defaultdict(list)
        for f in cands:
            by_dom[ctx["doc_bucket"].get(f["doc_id"], ("unknown", "zh"))].append(f)
        for dom in by_dom:
            by_dom[dom].sort(key=lambda f: (global_use[f["doc_id"]], zlib.crc32(f"{seed}|{f['key']}".encode())))
        doms = sorted(by_dom, key=lambda x: (str(x[0]), str(x[1])))
        idx = {d: 0 for d in doms}
        doc_use = defaultdict(int)
        accepted = 0
        active = list(doms)
        while active and accepted < cap:
            nxt = []
            for dom in active:
                items = by_dom[dom]
                picked = None
                while idx[dom] < len(items):
                    f = items[idx[dom]]
                    idx[dom] += 1
                    if doc_use[f["doc_id"]] >= doc_cap:
                        continue
                    picked = f
                    break
                if picked is None:
                    continue
                nxt.append(dom)
                try:
                    ok, res = _eval_family(picked, fg, docs)
                except Exception as e:  # noqa: BLE001
                    skipped.append(f"{picked['key']}: {e}")
                    continue
                if not ok:
                    skipped.append(f"{picked['key']}: {res}")
                    continue
                doc_use[picked["doc_id"]] += 1
                global_use[picked["doc_id"]] += 1
                accepted += 1
                fams.append(res)
                if accepted >= cap:
                    break
            active = nxt
    seen, uniq = set(), []
    for fam in fams:
        sig = (fam["template"], round(fam["true"], 6), tuple(sorted(fam["evidence_ids"])))
        if sig in seen:
            continue
        seen.add(sig)
        uniq.append(fam)
    return uniq, skipped
