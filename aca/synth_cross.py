"""Cross-document reasoning-chain templates (X1-X7) over the FULL filtered fact index.

A cross-document claim's comparison set is defined by the archive itself:
"among the archives disclosing M for period P, the one with the highest M ...".
The index below groups facts by canonical period across ALL docs, and enforces
strict scope: same unit across the whole scope, one fact per doc per period, no
ambiguous multi-table duplicates.  Anything that violates these rules is excluded
from candidate generation (and rejected by the execution engine).

Templates:
  X1  cross-doc level extreme (p1, requiring p0) -> growth of that doc
  X2  cross-doc single-period max vs min -> relative gap
  X3  cross-doc extreme of D at p1 -> in-doc N/D ratio change p0->p1
  X4  cross-doc max-growth doc of M -> in-doc growth gap N vs M
  X5  cross-doc single-period ratio N/D within the SAME <table> -> highest ratio
  X6  cross-doc two-period ratio N/D across docs -> mean ratio change
  X7  cross-doc extremes of M -> ratio of partner N between the two extreme docs
  X8  cross-doc single-period group -> highest value's share of group sum
  X9  cross-doc single-period group -> max minus min (same unit as metric)
  X10 cross-doc single-period group -> arithmetic mean
  X11 cross-doc paired group -> number of docs whose metric increased
"""
from __future__ import annotations

from collections import defaultdict

import re

from .chain_utils import (
    CORE_METRIC_RE, MONEY_UNITS, RATIO_DEN_RE, X3_DEN_RE, disp_period, display_unit,
    make_family, metric_ok, metric_ok_generic, ratio_metric_ok,
)
from .periods import (
    canon_period, consecutive_pair, disp_period as _dp, is_forecast, is_year_like, year_of,
)


def _unique_doc_fact(xi, metric: str, canon: str, doc: str):
    """The single fact for (metric, canon) in `doc`, or None if absent/duplicated."""
    fs = [f for f in xi.by_mp.get((metric, canon), []) if f["doc_id"] == doc]
    return fs[0] if len(fs) == 1 else None


def _unit_label(u: str, lang: str) -> str:
    if lang == "en":
        return {"百万元": "RMB million", "千万元": "RMB 10 million", "万元": "RMB 10k",
                "亿元": "RMB 100 million", "元": "RMB", "万美元": "USD 10k",
                "亿美元": "USD 100 million", "百万美元": "USD million", "万欧元": "EUR 10k",
                "亿欧元": "EUR 100 million"}.get(u, u)
    return u


class CrossIndex:
    """Canonical-period grouped view of the filtered fact graph."""

    def __init__(self, fg):
        self.fg = fg
        self.by_mp: dict[tuple, list[dict]] = defaultdict(list)
        self.tab: dict[tuple, dict] = defaultdict(dict)
        for f in fg.facts:
            if f.get("source") != "table":
                continue
            c = canon_period(f.get("period") or "")
            if not c:
                continue
            self.by_mp[(f["metric"], c)].append(f)
            k = (f["doc_id"], f["table_idx"])
            key = (f["metric"], c)
            if key not in self.tab[k]:
                self.tab[k][key] = f
        self.single = self._build_single()
        self.paired = self._build_paired()
        self._ratio_single = None
        self._ratio_paired = None

    # ---- single-period groups: docs disclosing (metric, period) uniquely at one unit ----
    def _build_single(self):
        groups = []
        for (m, c), fs in sorted(self.by_mp.items()):
            units = {f["unit"] for f in fs}
            if len(units) != 1:
                continue
            by = defaultdict(list)
            for f in fs:
                by[f["doc_id"]].append(f)
            if any(len(v) != 1 for v in by.values()):
                continue
            if not (3 <= len(by) <= 8):
                continue
            docs = sorted(by)
            groups.append({
                "metric": m, "period": c, "unit": next(iter(units)), "docs": docs,
                "by_doc": {d: by[d][0] for d in docs}, "facts": [by[d][0] for d in docs],
            })
        return groups

    # ---- paired consecutive-year groups: docs disclosing metric in both periods ----
    def _build_paired(self):
        by_m = defaultdict(lambda: defaultdict(list))
        for (m, c), fs in self.by_mp.items():
            if is_year_like(c):
                by_m[m][c].extend(fs)
        out = []
        for m, cm in sorted(by_m.items()):
            cs = sorted(cm, key=lambda c: (year_of(c), is_forecast(c)))
            for c0 in cs:
                for c1 in cs:
                    if not consecutive_pair(c0, c1):
                        continue
                    fs0, fs1 = cm[c0], cm[c1]
                    units = {f["unit"] for f in fs0 + fs1}
                    if len(units) != 1:
                        continue
                    d0, d1 = defaultdict(list), defaultdict(list)
                    for f in fs0:
                        d0[f["doc_id"]].append(f)
                    for f in fs1:
                        d1[f["doc_id"]].append(f)
                    scope = sorted(set(d0) & set(d1))
                    if not (3 <= len(scope) <= 8):
                        continue
                    if any(len(d0[x]) != 1 or len(d1[x]) != 1 for x in scope):
                        continue
                    if any(d0[x][0]["table_idx"] != d1[x][0]["table_idx"] for x in scope):
                        continue
                    by_doc = {}
                    for x in scope:
                        f0, f1 = d0[x][0], d1[x][0]
                        by_doc[x] = {"doc": x, "f0": f0, "f1": f1, "tab": f0["table_idx"]}
                    out.append({
                        "metric": m, "p0": c0, "p1": c1, "unit": next(iter(units)),
                        "docs": scope, "by_doc": by_doc,
                        "facts": [d0[x][0] for x in scope] + [d1[x][0] for x in scope],
                    })
        return out

    # ---- ratio groups: docs whose single qualifying table gives N and D at same period ----
    def _build_ratio(self):
        if self._ratio_single is not None:
            return
        single = defaultdict(list)
        paired = defaultdict(list)
        for (doc, tab), mv in self.tab.items():
            byp = defaultdict(list)
            for (m, c), f in mv.items():
                if f["unit"] in MONEY_UNITS and float(f["value"]) > 0 and ratio_metric_ok(m):
                    byp[c].append((m, f))
            for c, lst in byp.items():
                md = dict(lst)
                for D, fd in lst:
                    if not RATIO_DEN_RE.match(D):
                        continue
                    for N, fn in lst:
                        if N == D or fn["unit"] != fd["unit"]:
                            continue
                        single[(N, D, c)].append((doc, tab, fn, fd))
            cs = sorted(byp, key=lambda c: (year_of(c), is_forecast(c)))
            for c0 in cs:
                for c1 in cs:
                    if not consecutive_pair(c0, c1):
                        continue
                    m0, m1 = dict(byp[c0]), dict(byp[c1])
                    common = sorted(set(m0) & set(m1))
                    for D in common:
                        if not RATIO_DEN_RE.match(D):
                            continue
                        fd0, fd1 = m0[D], m1[D]
                        if fd0["value"] <= 0 or fd1["value"] <= 0:
                            continue
                        for N in common:
                            if N == D:
                                continue
                            fn0, fn1 = m0[N], m1[N]
                            if fn0["unit"] != fd0["unit"] or fn1["unit"] != fd1["unit"]:
                                continue
                            if fn0["value"] <= 0 or fn1["value"] <= 0:
                                continue
                            paired[(N, D, c0, c1)].append((doc, tab, fn0, fd0, fn1, fd1))
        rs, rp = [], []
        for key, items in sorted(single.items()):
            docs = [x[0] for x in items]
            if len(set(docs)) != len(items):
                continue
            if not (3 <= len(items) <= 6):
                continue
            ratios = [float(x[2]["value"]) / float(x[3]["value"]) * 100.0 for x in items]
            if any(r <= 0 or r > 500 for r in ratios):
                continue
            rs.append({"num": key[0], "den": key[1], "period": key[2], "items": items,
                       "docs": docs, "ratios": ratios})
        for key, items in sorted(paired.items()):
            docs = [x[0] for x in items]
            if len(set(docs)) != len(items):
                continue
            if not (3 <= len(items) <= 6):
                continue
            r0 = [float(x[2]["value"]) / float(x[3]["value"]) * 100.0 for x in items]
            r1 = [float(x[4]["value"]) / float(x[5]["value"]) * 100.0 for x in items]
            diffs = [a - b for a, b in zip(r1, r0)]
            if any(r <= 0 or r > 500 for r in r0 + r1):
                continue
            if any(abs(x) > 100 for x in diffs):
                continue
            rp.append({"num": key[0], "den": key[1], "p0": key[2], "p1": key[3],
                       "items": items, "docs": docs, "r0": r0, "r1": r1, "diffs": diffs})
        self._ratio_single, self._ratio_paired = rs, rp


# --------------------------------------------------------------------------- #
def gen_x1(ctx):
    """Cross-doc: among docs disclosing M at p0 & p1, the doc with highest M(p1) — its growth."""
    docs, xi = ctx["docs"], ctx["xi"]
    out = []
    for g in xi.paired:
        if g["unit"] not in MONEY_UNITS or not (3 <= len(g["docs"]) <= 6):
            continue
        if not CORE_METRIC_RE.match(g["metric"]):
            continue
        items = list(g["by_doc"].values())
        vals1 = [float(it["f1"]["value"]) for it in items]
        if any(v <= 0 for v in vals1) or len(set(vals1)) < len(vals1):
            continue
        if any(float(it["f0"]["value"]) <= 0 for it in items):
            continue
        ch = max(items, key=lambda it: float(it["f1"]["value"]))
        v0, v1 = float(ch["f0"]["value"]), float(ch["f1"]["value"])
        growth = (v1 - v0) / v0 * 100.0
        if not (-90 <= growth <= 300):
            continue
        doc = docs[ch["doc"]]
        lang = doc["language"]
        d0, d1 = disp_period(g["p0"], lang), disp_period(g["p1"], lang)
        key = f"X1|{g['metric']}|{g['p0']}|{g['p1']}|{g['unit']}"
        program = [
            {"op": "sel_cross_doc_extreme", "out": ["wdoc", "wtab", "wval"],
             "args": {"metric": g["metric"], "period": g["p1"], "unit": g["unit"], "mode": "max",
                      "min_docs": 3, "max_docs": 6, "require_period": g["p0"]}},
            {"op": "lookup", "out": "prev",
             "args": {"doc_id": {"state": "wdoc"}, "metric": g["metric"],
                      "period": ch["f0"]["period"], "unit": g["unit"],
                      "table_idx": {"state": "wtab"}}},
            {"op": "arith", "out": "growth", "expr": {"op": "growth_pct", "cur": "wval", "prev": "prev"}},
        ]
        ul = _unit_label(g["unit"], lang)
        if lang == "en":
            text = (f"Among the archives reporting {g['metric']} in {ul} for both {d0} and {d1} "
                    f"in the same table, the archive with the highest {d1} {g['metric']} grew by "
                    f"about {{v}} from {d0} to {d1}.")
        else:
            text = (f"在同一张表格中同时以{ul}披露{d0}与{d1}两期{g['metric']}的档案中，"
                    f"{d1}{g['metric']}最高的档案，其{g['metric']}较{d0}增长约{{v}}。")
        fam = make_family(doc, "X1", "%", f"跨档案{g['metric']}最高者增速", f"{g['p0']}→{g['p1']}",
                          text, program, {"op": "ratio_pct", "num": "wval", "den": "prev"},
                          uses_entity=False, check_doc_ids=list(g["docs"]))
        fam["key"] = key
        out.append(fam)
    return out


def gen_x2(ctx):
    """Cross-doc: single-period M across docs -> relative gap between max and min."""
    docs, xi = ctx["docs"], ctx["xi"]
    out = []
    for g in xi.single:
        if not (3 <= len(g["docs"]) <= 6) or not metric_ok_generic(g["metric"]):
            continue
        vals = [float(g["by_doc"][d]["value"]) for d in g["docs"]]
        if any(v <= 0 for v in vals) or len(set(vals)) < len(vals):
            continue
        span = max(vals) - min(vals)
        gap = span / min(vals) * 100.0
        if not (2 <= gap <= 500):
            continue
        hi_doc = max(g["docs"], key=lambda d: float(g["by_doc"][d]["value"]))
        doc = docs[hi_doc]
        lang = doc["language"]
        dp = disp_period(g["period"], lang)
        key = f"X2|{g['metric']}|{g['period']}|{g['unit']}"
        ul = _unit_label(g["unit"], lang)
        if g["unit"] == "%":
            # percentage metric: report the difference in percentage points
            program = [
                {"op": "sel_cross_doc_group_extremes", "out": ["vmax", "vmin"],
                 "args": {"metric": g["metric"], "period": g["period"], "unit": g["unit"],
                          "min_docs": 3, "max_docs": 6}},
                {"op": "arith", "out": "span", "expr": {"op": "sub", "a": "vmax", "b": "vmin"}},
            ]
            alt = {"op": "ratio_pct", "num": "span", "den": "vmin"}
            out_unit = "个百分点"
            if lang == "en":
                text = (f"Among the archives reporting {g['metric']} in % for {dp}, the highest and "
                        f"lowest values differ by about {{v}}.")
            else:
                text = f"在以百分数披露{dp}{g['metric']}数值的档案中，最高值与最低值相差约{{v}}。"
            label = f"跨档案{g['metric']}极差(百分点)"
        else:
            program = [
                {"op": "sel_cross_doc_group_extremes", "out": ["vmax", "vmin"],
                 "args": {"metric": g["metric"], "period": g["period"], "unit": g["unit"],
                          "min_docs": 3, "max_docs": 6}},
                {"op": "arith", "out": "span", "expr": {"op": "sub", "a": "vmax", "b": "vmin"}},
                {"op": "arith", "out": "gap", "expr": {"op": "ratio_pct", "num": "span", "den": "vmin"}},
            ]
            alt = {"op": "ratio_pct", "num": "vmax", "den": "vmin"}
            out_unit = "%"
            if lang == "en":
                text = (f"Among the archives reporting {g['metric']} in {ul} for {dp}, the highest value "
                        f"exceeds the lowest by about {{v}}.")
            else:
                text = f"在以{ul}披露{dp}{g['metric']}数值的档案中，最高值比最低值高约{{v}}。"
            label = f"跨档案{g['metric']}极差"
        fam = make_family(doc, "X2", out_unit, label, g["period"],
                          text, program, alt,
                          uses_entity=False, check_doc_ids=list(g["docs"]))
        fam["key"] = key
        out.append(fam)
    return out


def gen_x3(ctx):
    """Cross-doc extreme of D at p1 -> within that doc, N/D ratio change p0->p1."""
    docs, xi = ctx["docs"], ctx["xi"]
    out = []
    for g in xi.paired:
        if g["unit"] not in MONEY_UNITS or not X3_DEN_RE.match(g["metric"]):
            continue
        if not (3 <= len(g["docs"]) <= 6):
            continue
        items = list(g["by_doc"].values())
        if any(float(it["f0"]["value"]) <= 0 or float(it["f1"]["value"]) <= 0 for it in items):
            continue
        vals1 = [float(it["f1"]["value"]) for it in items]
        if len(set(vals1)) < len(vals1):
            continue
        ch = max(items, key=lambda it: float(it["f1"]["value"]))
        chdoc, chtab = ch["doc"], ch["tab"]
        mv = xi.tab[(chdoc, chtab)]
        D = g["metric"]
        d0f, d1f = ch["f0"], ch["f1"]
        partners = defaultdict(dict)
        for (m, c), f in mv.items():
            if c not in (g["p0"], g["p1"]) or m == D or f["unit"] != g["unit"]:
                continue
            if not ratio_metric_ok(m) or float(f["value"]) <= 0:
                continue
            partners[m][c] = f
        good = []
        for N in sorted(partners):
            cm = partners[N]
            if g["p0"] not in cm or g["p1"] not in cm:
                continue
            n1, n0 = cm[g["p1"]], cm[g["p0"]]
            if _unique_doc_fact(xi, N, g["p1"], chdoc) is not n1:
                continue
            if _unique_doc_fact(xi, N, g["p0"], chdoc) is not n0:
                continue
            r1 = float(n1["value"]) / float(d1f["value"]) * 100.0
            r0 = float(n0["value"]) / float(d0f["value"]) * 100.0
            diff = r1 - r0
            if abs(diff) < 0.05 or abs(diff) > 100:
                continue
            if abs(r1 - diff) < 0.05:
                continue
            good.append((abs(float(n1["value"])), N, n0, n1, diff))
        good.sort(key=lambda x: (-x[0], x[1]))
        for _, N, n0, n1, diff in good[:2]:
            doc = docs[chdoc]
            lang = doc["language"]
            d0, d1 = disp_period(g["p0"], lang), disp_period(g["p1"], lang)
            key = f"X3|{g['metric']}|{g['p0']}|{g['p1']}|{N}"
            program = [
                {"op": "sel_cross_doc_extreme", "out": ["wdoc", "wtab", "wval"],
                 "args": {"metric": D, "period": g["p1"], "unit": g["unit"], "mode": "max",
                          "min_docs": 3, "max_docs": 6, "require_period": g["p0"]}},
                {"op": "lookup", "out": "n1",
                 "args": {"doc_id": {"state": "wdoc"}, "metric": N, "period": n1["period"],
                          "unit": g["unit"], "table_idx": {"state": "wtab"}}},
                {"op": "lookup", "out": "d1",
                 "args": {"doc_id": {"state": "wdoc"}, "metric": D, "period": d1f["period"],
                          "unit": g["unit"], "table_idx": {"state": "wtab"}}},
                {"op": "lookup", "out": "n0",
                 "args": {"doc_id": {"state": "wdoc"}, "metric": N, "period": n0["period"],
                          "unit": g["unit"], "table_idx": {"state": "wtab"}}},
                {"op": "lookup", "out": "d0",
                 "args": {"doc_id": {"state": "wdoc"}, "metric": D, "period": d0f["period"],
                          "unit": g["unit"], "table_idx": {"state": "wtab"}}},
                {"op": "arith", "out": "r1", "expr": {"op": "ratio_pct", "num": "n1", "den": "d1"}},
                {"op": "arith", "out": "r0", "expr": {"op": "ratio_pct", "num": "n0", "den": "d0"}},
                {"op": "arith", "out": "diff", "expr": {"op": "sub", "a": "r1", "b": "r0"}},
            ]
            ul = _unit_label(g["unit"], lang)
            if lang == "en":
                text = (f"Among the archives reporting {D} in {ul} for both {d0} and {d1} in the "
                        f"same table, for the archive with the highest {d1} {D}, the change in "
                        f"{N} as a share of {D} from {d0} to {d1} is about {{v}}.")
            else:
                text = (f"在同一张表格中同时以{ul}披露{d0}与{d1}两期{D}的档案中，{d1}{D}最高的档案，"
                        f"其{N}占{D}的比重与{d0}相比的差约为{{v}}。")
            fam = make_family(doc, "X3", "个百分点", f"跨档案{D}最高者的{N}占比变化",
                              f"{g['p0']}→{g['p1']}", text, program,
                              {"op": "ratio_pct", "num": "n1", "den": "d1"},
                              uses_entity=False, check_doc_ids=list(g["docs"]))
            fam["key"] = key
            out.append(fam)
    return out


def gen_x4(ctx):
    """Cross-doc max-growth doc of M -> within that doc, growth gap of N vs M."""
    docs, xi = ctx["docs"], ctx["xi"]
    out = []
    for g in xi.paired:
        if g["unit"] not in MONEY_UNITS or not CORE_METRIC_RE.match(g["metric"]):
            continue
        if not (3 <= len(g["docs"]) <= 6):
            continue
        items = list(g["by_doc"].values())
        if any(float(it["f0"]["value"]) <= 0 or float(it["f1"]["value"]) <= 0 for it in items):
            continue
        growths = {it["doc"]: (float(it["f1"]["value"]) - float(it["f0"]["value"])) / float(it["f0"]["value"]) * 100.0
                   for it in items}
        vals = list(growths.values())
        if len(set(round(v, 9) for v in vals)) < len(vals):
            continue
        chdoc = max(growths, key=lambda d: growths[d])
        ch = g["by_doc"][chdoc]
        gM = growths[chdoc]
        ch_tab = ch["tab"]
        M = g["metric"]
        mv = xi.tab[(chdoc, ch_tab)]
        partners = defaultdict(dict)
        for (m, c), f in mv.items():
            if c not in (g["p0"], g["p1"]) or m == M or f["unit"] != g["unit"]:
                continue
            if not metric_ok(m) or float(f["value"]) <= 0:
                continue
            partners[m][c] = f
        good = []
        for N in sorted(partners):
            cm = partners[N]
            if g["p0"] not in cm or g["p1"] not in cm:
                continue
            n0, n1 = cm[g["p0"]], cm[g["p1"]]
            if _unique_doc_fact(xi, N, g["p0"], chdoc) is not n0:
                continue
            if _unique_doc_fact(xi, N, g["p1"], chdoc) is not n1:
                continue
            gN = (float(n1["value"]) - float(n0["value"])) / float(n0["value"]) * 100.0
            gap = gN - gM
            if abs(gap) < 0.05 or abs(gap) > 200:
                continue
            if abs(gN - gap) < 0.05:
                continue
            good.append((abs(float(n1["value"])), N, n0, n1, gap))
        good.sort(key=lambda x: (-x[0], x[1]))
        for _, N, n0, n1, gap in good[:2]:
            doc = docs[chdoc]
            lang = doc["language"]
            d0, d1 = disp_period(g["p0"], lang), disp_period(g["p1"], lang)
            key = f"X4|{M}|{g['p0']}|{g['p1']}|{N}"
            program = [
                {"op": "sel_cross_doc_growth_extreme", "out": "x",
                 "args": {"metric": M, "p0": g["p0"], "p1": g["p1"], "unit": g["unit"],
                          "mode": "max", "min_docs": 3, "max_docs": 6}},
                {"op": "lookup", "out": "n1",
                 "args": {"doc_id": {"state": "x_doc"}, "metric": N, "period": n1["period"],
                          "unit": g["unit"], "table_idx": {"state": "x_tab"}}},
                {"op": "lookup", "out": "n0",
                 "args": {"doc_id": {"state": "x_doc"}, "metric": N, "period": n0["period"],
                          "unit": g["unit"], "table_idx": {"state": "x_tab"}}},
                {"op": "arith", "out": "g_n", "expr": {"op": "growth_pct", "cur": "n1", "prev": "n0"}},
                {"op": "arith", "out": "gap", "expr": {"op": "sub", "a": "g_n", "b": "x_growth"}},
            ]
            ul = _unit_label(g["unit"], lang)
            if lang == "en":
                text = (f"Among the archives reporting {M} in {ul} for both {d0} and {d1} in the "
                        f"same table, for the archive with the highest {M} growth, its {N} "
                        f"growth minus its {M} growth is about {{v}}.")
            else:
                text = (f"在同一张表格中同时以{ul}披露{d0}与{d1}两期{M}的档案中，{M}增速最高的档案，"
                        f"其{N}增速减{M}增速约为{{v}}。")
            fam = make_family(doc, "X4", "个百分点", f"跨档案{M}增速最高者的{N}增速差",
                              f"{g['p0']}→{g['p1']}", text, program,
                              {"op": "growth_pct", "cur": "n1", "prev": "n0"},
                              uses_entity=False, check_doc_ids=list(g["docs"]))
            fam["key"] = key
            out.append(fam)
    return out


def gen_x5(ctx):
    """Cross-doc: among docs giving N and D in one table for period P, highest N/D ratio."""
    docs, xi = ctx["docs"], ctx["xi"]
    xi._build_ratio()
    out = []
    for g in xi._ratio_single:
        N, D = g["num"], g["den"]
        ratios = g["ratios"]
        rmax = max(ratios)
        if ratios.count(rmax) != 1:
            continue
        mean = sum(ratios) / len(ratios)
        if abs(rmax - mean) < 0.5:
            continue
        idx = ratios.index(rmax)
        doc = docs[g["items"][idx][0]]
        lang = doc["language"]
        dp = disp_period(g["period"], lang)
        key = f"X5|{N}|{D}|{g['period']}"
        program = [
            {"op": "sel_cross_doc_ratio_stats", "out": "x",
             "args": {"num": N, "den": D, "p1": g["period"], "p0": None,
                      "min_docs": 3, "max_docs": 6}},
            {"op": "arith", "out": "ans", "expr": {"op": "var", "var": "x_rmax"}},
        ]
        # fix 2026-12-22: "same report" was ambiguous (a report has many tables);
        # the scope is one and the same <table>, in which N and D share one money unit.
        # The unit may differ between archives (the ratio is unit-invariant), so no single
        # unit label is named in the claim.
        if lang == "en":
            text = (f"Among the archives that, within one and the same table, report positive {N} "
                    f"and {D} in the same money unit for {dp}, the highest {N} as a share of {D} "
                    f"is about {{v}}.")
        else:
            text = (f"在同一张表格内以相同金额单位同时给出{dp}为正值的{N}与{D}的档案中，"
                    f"各档案{N}占{D}的比重最高约为{{v}}。")
        fam = make_family(doc, "X5", "%", f"跨档案{N}占{D}最高比重", g["period"],
                          text, program, {"op": "var", "var": "x_rmean1"},
                          uses_entity=False, check_doc_ids=list(g["docs"]))
        fam["key"] = key
        out.append(fam)
    return out


def gen_x6(ctx):
    """Cross-doc: mean N/D ratio change across docs giving N and D for both p0 and p1."""
    docs, xi = ctx["docs"], ctx["xi"]
    xi._build_ratio()
    out = []
    for g in xi._ratio_paired:
        if len(g["items"]) > 5:
            continue
        N, D = g["num"], g["den"]
        diffs = g["diffs"]
        mean_diff = sum(diffs) / len(diffs)
        if abs(mean_diff) < 0.05 or abs(mean_diff) > 100:
            continue
        n1 = sum(float(x[4]["value"]) for x in g["items"])
        d1 = sum(float(x[5]["value"]) for x in g["items"])
        n0 = sum(float(x[2]["value"]) for x in g["items"])
        d0 = sum(float(x[3]["value"]) for x in g["items"])
        wdiff = (n1 / d1 - n0 / d0) * 100.0
        if abs(wdiff - mean_diff) < 0.05:
            continue
        idx = g["r1"].index(max(g["r1"]))
        doc = docs[g["items"][idx][0]]
        lang = doc["language"]
        d0s, d1s = disp_period(g["p0"], lang), disp_period(g["p1"], lang)
        key = f"X6|{N}|{D}|{g['p0']}|{g['p1']}"
        program = [
            {"op": "sel_cross_doc_ratio_stats", "out": "x",
             "args": {"num": N, "den": D, "p1": g["p1"], "p0": g["p0"],
                      "min_docs": 3, "max_docs": 6}},
            {"op": "arith", "out": "ans", "expr": {"op": "var", "var": "x_rmeandiff"}},
        ]
        if lang == "en":
            text = (f"Among the archives that, in one and the same table and in the same money "
                    f"unit, report positive {N} and {D} for both {d0s} and {d1s}, the average "
                    f"change in {N} as a share of {D} from {d0s} to {d1s} is about {{v}}.")
        else:
            text = (f"在{d0s}与{d1s}两期均在同一张表格内以相同金额单位同时给出为正值{N}与{D}的档案中，"
                    f"各档案(d1s减d0s的){N}占{D}比重之差的平均值约为{{v}}。").replace("(d1s减d0s的)", f"{d1s}减{d0s}")
        fam = make_family(doc, "X6", "个百分点", f"跨档案{N}占{D}平均占比变化", f"{g['p0']}→{g['p1']}",
                          text, program, {"op": "var", "var": "x_rweighted_diff"},
                          uses_entity=False, check_doc_ids=list(g["docs"]))
        fam["key"] = key
        out.append(fam)
    return out


def gen_x7(ctx):
    """Cross-doc: M extremes docs -> ratio of partner N between the two extreme docs."""
    docs, xi = ctx["docs"], ctx["xi"]
    out = []
    for g in xi.single:
        if not (3 <= len(g["docs"]) <= 6) or not metric_ok_generic(g["metric"]):
            continue
        vals = {d: float(g["by_doc"][d]["value"]) for d in g["docs"]}
        if len(set(vals.values())) < len(vals):
            continue
        mx, mn = max(vals.values()), min(vals.values())
        if list(vals.values()).count(mx) != 1 or list(vals.values()).count(mn) != 1:
            continue
        hi = max(vals, key=lambda d: vals[d])
        lo = min(vals, key=lambda d: vals[d])
        hi_tab = g["by_doc"][hi]["table_idx"]
        lo_tab = g["by_doc"][lo]["table_idx"]
        P = g["period"]
        M = g["metric"]
        hi_mv, lo_mv = xi.tab[(hi, hi_tab)], xi.tab[(lo, lo_tab)]
        cands = []
        for (m, c), fh in hi_mv.items():
            if c != P or m == M or fh["unit"] not in MONEY_UNITS:
                continue
            if not ratio_metric_ok(m) or float(fh["value"]) <= 0:
                continue
            fl = lo_mv.get((m, P))
            if fl is None or fl["unit"] != fh["unit"] or float(fl["value"]) <= 0:
                continue
            if _unique_doc_fact(xi, m, P, hi) is not fh:
                continue
            if _unique_doc_fact(xi, m, P, lo) is not fl:
                continue
            ratio = float(fh["value"]) / float(fl["value"])
            if not (0.05 <= ratio <= 20) or abs(ratio - 1) < 0.05:
                continue
            cands.append((m, fh, fl, ratio))
        if not cands:
            continue
        cands.sort(key=lambda x: x[0])
        m, fh, fl, ratio = cands[0]
        doc = docs[hi]
        lang = doc["language"]
        dp = disp_period(P, lang)
        key = f"X7|{M}|{m}|{P}"
        program = [
            {"op": "sel_cross_doc_extreme_join", "out": "x",
             "args": {"metric": M, "period": P, "unit": g["unit"], "partner": m,
                      "partner_unit": fh["unit"], "min_docs": 3, "max_docs": 6}},
            {"op": "arith", "out": "ans", "expr": {"op": "ratio", "num": "x_n_hi", "den": "x_n_lo"}},
        ]
        ul = _unit_label(g["unit"], lang)
        # If M takes negative values (e.g. "支付股利及利息"), "highest/lowest" is ambiguous
        # unless the comparison is declared to use the signed values printed in the table.
        signed = any(v < 0 for v in vals.values())
        if lang == "en":
            lead = "comparing the signed (algebraic) values printed in the table, " if signed else ""
            text = (f"Among the archives reporting {M} in {ul} for {dp}, {lead}the {m} in the same table "
                    f"for {dp} of the archive with the highest {M} is about {{v}} that in the same "
                    f"table for {dp} of the archive with the lowest {M}.")
        else:
            lead = "按表内带符号数值（代数值）比较，" if signed else ""
            text = (f"在以{ul}披露{dp}{M}数值的档案中，{lead}{M}最高的档案在同一张表格中{dp}的{m}"
                    f"约为{M}最低的档案在同一张表格中{dp}的{m}的{{v}}。")
        fam = make_family(doc, "X7", "倍", f"跨档案{M}两端档案的{m}之比", P,
                          text, program, {"op": "ratio", "num": "x_n_lo", "den": "x_n_hi"},
                          uses_entity=False, check_doc_ids=list(g["docs"]))
        fam["key"] = key
        out.append(fam)
    return out


def _stats_metric_ok(m: str) -> bool:
    if not metric_ok_generic(m) or not (2 <= len(m) <= 20):
        return False
    return len(re.findall(r"[A-Za-z]", m)) <= 6


def _stats_group_ok(g) -> bool:
    if g["unit"] not in MONEY_UNITS or not (3 <= len(g["docs"]) <= 6):
        return False
    if not _stats_metric_ok(g["metric"]):
        return False
    vals = [float(g["by_doc"][d]["value"]) for d in g["docs"]]
    return not any(v <= 0 for v in vals) and len(set(vals)) == len(vals)


def gen_x8(ctx):
    """Cross-doc single-period group: the highest value's share of the group sum."""
    docs, xi = ctx["docs"], ctx["xi"]
    out = []
    for g in xi.single:
        if not _stats_group_ok(g):
            continue
        vals = [float(g["by_doc"][d]["value"]) for d in g["docs"]]
        top_doc = max(g["docs"], key=lambda d: float(g["by_doc"][d]["value"]))
        top, total = max(vals), sum(vals)
        share = top / total * 100.0
        alt_share = top / (total - top) * 100.0
        if not (1.0 < share < 85.0) or alt_share > 500.0:
            continue
        if abs(alt_share - share) < max(0.5, share * 0.005):
            continue
        doc = docs[top_doc]
        lang = doc["language"]
        m, P, U = g["metric"], g["period"], g["unit"]
        dp = disp_period(P, lang)
        ul = _unit_label(U, lang)
        key = f"X8|{m}|{P}|{U}"
        program = [
            {"op": "sel_cross_doc_stats", "out": "x",
             "args": {"metric": m, "period": P, "unit": U, "min_docs": 3, "max_docs": 6}},
            {"op": "arith", "out": "ans", "expr": {"op": "ratio_pct", "num": "x_max", "den": "x_sum"}},
        ]
        if lang == "en":
            text = (f"Among the archives whose tables report positive {m} in {ul} for {dp}, the "
                    f"highest {m} accounts for about {{v}} of the sum of {m} across these archives.")
        else:
            text = (f"在档案的表格中以{ul}为单位给出{dp}「{m}」正值的档案中，"
                    f"数值最高的档案占这些档案「{m}」合计的约{{v}}。")
        fam = make_family(doc, "X8", "%", f"跨档案{m}最高者占合计比重", P, text, program,
                          {"op": "ratio_pct", "num": "x_max", "den": "x_sum_minus_max"},
                          uses_entity=False, check_doc_ids=list(g["docs"]))
        fam["key"] = key
        out.append(fam)
    return out


def gen_x9(ctx):
    """Cross-doc single-period group: max minus min in the metric's unit."""
    docs, xi = ctx["docs"], ctx["xi"]
    out = []
    for g in xi.single:
        if not _stats_group_ok(g):
            continue
        vals = [float(g["by_doc"][d]["value"]) for d in g["docs"]]
        top_doc = max(g["docs"], key=lambda d: float(g["by_doc"][d]["value"]))
        doc = docs[top_doc]
        if doc["language"] != "zh":
            continue  # money units are only rendered cleanly in Chinese claims
        rng = max(vals) - min(vals)
        alt_rng = max(vals) - sum(vals) / len(vals)
        if f"{alt_rng:,.2f}" == f"{rng:,.2f}":
            continue
        m, P, U = g["metric"], g["period"], g["unit"]
        dp = disp_period(P, "zh")
        key = f"X9|{m}|{P}|{U}"
        program = [
            {"op": "sel_cross_doc_stats", "out": "x",
             "args": {"metric": m, "period": P, "unit": U, "min_docs": 3, "max_docs": 6}},
            {"op": "arith", "out": "ans", "expr": {"op": "sub", "a": "x_max", "b": "x_min"}},
        ]
        text = (f"在档案的表格中以{U}为单位给出{dp}「{m}」正值的档案中，"
                f"最高值比最低值多约{{v}}。")
        fam = make_family(doc, "X9", U, f"跨档案{m}极差", P, text, program,
                          {"op": "sub", "a": "x_max", "b": "x_mean"},
                          uses_entity=False, check_doc_ids=list(g["docs"]))
        fam["key"] = key
        out.append(fam)
    return out


def gen_x10(ctx):
    """Cross-doc single-period group: arithmetic mean in the metric's unit."""
    docs, xi = ctx["docs"], ctx["xi"]
    out = []
    for g in xi.single:
        if not _stats_group_ok(g):
            continue
        vals = [float(g["by_doc"][d]["value"]) for d in g["docs"]]
        top_doc = max(g["docs"], key=lambda d: float(g["by_doc"][d]["value"]))
        doc = docs[top_doc]
        if doc["language"] != "zh":
            continue
        mean = sum(vals) / len(vals)
        mid = (max(vals) + min(vals)) / 2.0
        if abs(mid - mean) < max(0.05, abs(mean) * 0.005):
            continue
        m, P, U = g["metric"], g["period"], g["unit"]
        dp = disp_period(P, "zh")
        key = f"X10|{m}|{P}|{U}"
        program = [
            {"op": "sel_cross_doc_stats", "out": "x",
             "args": {"metric": m, "period": P, "unit": U, "min_docs": 3, "max_docs": 6}},
            {"op": "arith", "out": "ans", "expr": {"op": "var", "var": "x_mean"}},
        ]
        text = (f"在档案的表格中以{U}为单位给出{dp}「{m}」正值的档案中，"
                f"这些档案「{m}」的算术平均值约为{{v}}。")
        fam = make_family(doc, "X10", U, f"跨档案{m}平均值", P, text, program,
                          {"op": "var", "var": "x_midrange"},
                          uses_entity=False, check_doc_ids=list(g["docs"]))
        fam["key"] = key
        out.append(fam)
    return out


def gen_x11(ctx):
    """Cross-doc paired group: how many archives increased from p0 to p1."""
    docs, xi = ctx["docs"], ctx["xi"]
    out = []
    for g in xi.paired:
        if g["unit"] not in MONEY_UNITS or not (3 <= len(g["docs"]) <= 6):
            continue
        m = g["metric"]
        if not _stats_metric_ok(m):
            continue
        items = [g["by_doc"][d] for d in g["docs"]]
        vs = [(float(it["f0"]["value"]), float(it["f1"]["value"])) for it in items]
        if any(a <= 0 or b <= 0 for a, b in vs):
            continue
        up = sum(1 for a, b in vs if b > a)
        if not (1 <= up <= len(vs) - 1):
            continue
        best = max(g["docs"], key=lambda d: (float(g["by_doc"][d]["f1"]["value"])
                                             - float(g["by_doc"][d]["f0"]["value"]))
                                       / float(g["by_doc"][d]["f0"]["value"]))
        doc = docs[best]
        if doc["language"] != "zh":
            continue
        U = g["unit"]
        d0, d1 = disp_period(g["p0"], "zh"), disp_period(g["p1"], "zh")
        key = f"X11|{m}|{g['p0']}|{g['p1']}|{U}"
        program = [
            {"op": "sel_cross_doc_growth_stats", "out": "x",
             "args": {"metric": m, "p0": g["p0"], "p1": g["p1"], "unit": U,
                      "min_docs": 3, "max_docs": 6}},
            {"op": "arith", "out": "ans", "expr": {"op": "var", "var": "x_n_up"}},
        ]
        text = (f"在同一张表格中以{U}为单位同时给出{d0}与{d1}两期「{m}」正值的档案中，"
                f"{d1}「{m}」高于{d0}「{m}」的档案共有{{v}}。")
        fam = make_family(doc, "X11", "份", f"跨档案{m}上升档案数",
                          f"{g['p0']}→{g['p1']}", text, program,
                          {"op": "var", "var": "x_n"},
                          uses_entity=False, check_doc_ids=list(g["docs"]))
        fam["decimals"] = 0
        fam["key"] = key
        out.append(fam)
    return out


CROSS_TEMPLATES = {
    "X1": gen_x1, "X2": gen_x2, "X3": gen_x3, "X4": gen_x4,
    "X5": gen_x5, "X6": gen_x6, "X7": gen_x7,
    "X8": gen_x8, "X9": gen_x9, "X10": gen_x10, "X11": gen_x11,
}
