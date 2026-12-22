"""Fact graph (SQLite) + executable reasoning-program engine.

The archive facts (facts.jsonl) are loaded into a relational table.  A reasoning program
is a small linear SSA program:
  * selection steps scan the table and return a state (period / metric / extreme / doc),
    recording every fact they scanned as evidence;
  * lookup steps read a fact by (doc, metric, period, unit), optionally using a state
    variable produced by an earlier hop as the metric/period/doc/table;
  * arithmetic steps compute final derived values from numeric variables.

Gold = executing the program.  Evidence = every fact read or scanned during execution.
Cross-document selection ops scan the FULL filtered fact index, so a claim's comparison
set ("among the archives disclosing M for period P ...") is exact for the archive.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict

from .derived_ops import fmt_value  # noqa: F401
from .periods import canon_period, period_variants


def period_key(p: str) -> tuple:
    p = (p or "").strip()
    if p in ("本报告期末", "本期末"):
        return (9999, 12, 1)
    if p in ("上年度末", "上年末", "期初"):
        return (0, 1, 0)
    if p in ("报告期", "本期金额", "本期"):
        return (5000, 1, 0)
    m = re.search(r"(\d{4})\s*年\s*第([一二三四])季度", p)
    if m:
        return (int(m.group(1)), "一二三四".index(m.group(2)) + 1, 0)
    m = re.search(r"(\d{4})Q([1-4])", p)
    if m:
        return (int(m.group(1)), int(m.group(2)), 0)
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", p)
    if m:
        return (int(m.group(1)), int(m.group(2)), 0)
    c = canon_period(p)
    if c:
        if c.endswith("E"):
            return (int(c[:4]), 12, 1)
        if "Q" in c:
            y, q = c.split("Q")
            return (int(y), int(q), 0)
        return (int(c), 6, 0)
    return (0, 0, 0)


class FactGraph:
    def __init__(self, facts: list[dict]):
        self.facts = facts
        self.by_id = {f["fact_id"]: f for f in facts}
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("""
            CREATE TABLE facts (
                fact_id TEXT PRIMARY KEY, doc_id TEXT, entity TEXT, metric TEXT, period TEXT,
                unit TEXT, value REAL, printed TEXT, source TEXT, table_idx INTEGER,
                row_idx INTEGER, col_idx INTEGER, start INTEGER, end INTEGER,
                quote TEXT, context TEXT)
        """)
        self.conn.executemany(
            "INSERT INTO facts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(f["fact_id"], f["doc_id"], f["entity"], f["metric"], f["period"], f["unit"],
              float(f["value"]), f.get("printed", ""), f.get("source", ""),
              f.get("table_idx"), f.get("row_idx"), f.get("col_idx"),
              f["start"], f["end"], f["quote"], f.get("context", "")) for f in facts],
        )
        self.conn.execute("CREATE INDEX idx_doc_metric_period ON facts(doc_id, metric, period, unit)")
        self.conn.execute("CREATE INDEX idx_doc_table ON facts(doc_id, table_idx)")
        self.conn.execute("CREATE INDEX idx_metric_period ON facts(metric, period, unit)")
        self.conn.commit()

    def q(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, params)]

    def lookup(self, doc_id: str, metric: str, period: str, unit: str, table_idx=None) -> dict:
        sql = "SELECT * FROM facts WHERE doc_id=? AND metric=? AND period=? AND unit=?"
        params = [doc_id, metric, period, unit]
        if table_idx is not None:
            sql += " AND table_idx=?"
            params.append(table_idx)
        rows = self.q(sql, tuple(params))
        if len(rows) != 1:
            raise ValueError(f"lookup not unique: {(doc_id, metric, period, unit, table_idx)} -> {len(rows)}")
        return rows[0]

    def series(self, doc_id: str, metric: str, unit: str, table_idx=None) -> list[dict]:
        sql = "SELECT * FROM facts WHERE doc_id=? AND metric=? AND unit=?"
        params = [doc_id, metric, unit]
        if table_idx is not None:
            sql += " AND table_idx=?"
            params.append(table_idx)
        else:
            sql += " AND table_idx IS NULL"
        rows = self.q(sql, tuple(params))
        return sorted(rows, key=lambda r: period_key(r["period"]))

    def tables(self, doc_id: str) -> list[int]:
        rows = self.q("SELECT DISTINCT table_idx FROM facts WHERE doc_id=? AND source='table' "
                      "AND table_idx IS NOT NULL ORDER BY table_idx", (doc_id,))
        return [r["table_idx"] for r in rows]


# --------------------------------------------------------------------------- #
# program execution
# --------------------------------------------------------------------------- #
def _resolve(arg, env):
    if isinstance(arg, dict):
        if "state" in arg:
            return env[arg["state"]]
        if "var" in arg:
            return env[arg["var"]]
    return arg


def _num(arg, env):
    if isinstance(arg, str):
        return env[arg]
    if isinstance(arg, dict) and "var" in arg:
        return env[arg["var"]]
    return arg


def eval_expr(e: dict, env: dict) -> float:
    op = e["op"]
    if op == "sub":
        return _num(e["a"], env) - _num(e["b"], env)
    if op == "add":
        return _num(e["a"], env) + _num(e["b"], env)
    if op == "ratio_pct":
        return _num(e["num"], env) / _num(e["den"], env) * 100.0
    if op == "ratio":
        return _num(e["num"], env) / _num(e["den"], env)
    if op == "growth_pct":
        cur, prev = _num(e["cur"], env), _num(e["prev"], env)
        return (cur - prev) / abs(prev) * 100.0
    if op == "rel_change_pct":
        a, b = _num(e["a"], env), _num(e["b"], env)
        return (a - b) / abs(b) * 100.0
    if op == "var":
        return _num(e["var"], env)
    raise ValueError(f"unknown expr op {op}")


def _in(periods: list[str]) -> str:
    return "period IN (" + ",".join("?" * len(periods)) + ")"


def _facts_at(fg: FactGraph, metric: str, canon: str) -> list[dict]:
    pv = period_variants(canon)
    return fg.q(f"SELECT * FROM facts WHERE metric=? AND source='table' AND {_in(pv)}",
                (metric, *pv))


def _strict_doc_rows(rows: list[dict]) -> dict[str, list[dict]]:
    by = defaultdict(list)
    for r in rows:
        by[r["doc_id"]].append(r)
    return by


def execute_program(program: list[dict], fg: FactGraph, fill: bool = True):
    """Run a program; returns (env, evidence_ids, final_value).

    If fill=True each step gets `result` (and selection steps get `scanned`).
    """
    env: dict = {}
    evidence: list[str] = []
    for step in program:
        op = step["op"]
        if op == "sel_period_extreme":
            a = step["args"]
            rows = fg.series(a["doc_id"], a["metric"], a["unit"], a.get("table_idx"))
            if len(rows) < 3:
                raise ValueError("sel_period_extreme needs >=3 periods")
            vals = [float(r["value"]) for r in rows]
            if len(set(vals)) < len(vals):
                raise ValueError("tie in period extreme")
            chosen = max(rows, key=lambda r: float(r["value"])) if a["mode"] == "max" else \
                     min(rows, key=lambda r: float(r["value"]))
            env[step["out"]] = chosen["period"]
            evidence += [r["fact_id"] for r in rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in rows]
                step["result"] = {"period": chosen["period"], "value": float(chosen["value"]),
                                  "fact_id": chosen["fact_id"]}
        elif op == "sel_growth_pair":
            a = step["args"]
            rows = fg.series(a["doc_id"], a["metric"], a["unit"], a.get("table_idx"))
            if len(rows) < 4:
                raise ValueError("sel_growth_pair needs >=4 periods")
            pairs = []
            for prev, cur in zip(rows, rows[1:]):
                if float(prev["value"]) == 0:
                    continue
                g = (float(cur["value"]) - float(prev["value"])) / abs(float(prev["value"])) * 100.0
                pairs.append((g, prev, cur))
            if not pairs:
                raise ValueError("no pairs")
            best = max(pairs, key=lambda x: x[0]) if a["mode"] == "max" else min(pairs, key=lambda x: x[0])
            g, prev, cur = best
            env[step["out"][0]], env[step["out"][1]] = cur["period"], prev["period"]
            evidence += [r["fact_id"] for r in rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in rows]
                step["result"] = {"p_cur": cur["period"], "p_prev": prev["period"], "growth": g}
        elif op == "sel_group_extreme":
            a = step["args"]
            rows = fg.q("SELECT * FROM facts WHERE doc_id=? AND unit=? AND period=?"
                        + (" AND table_idx=?" if a.get("table_idx") is not None else ""),
                        (a["doc_id"], a["unit"], a["period"]) + ((a["table_idx"],) if a.get("table_idx") is not None else ()))
            rows = [r for r in rows if re.search(a["pattern"], r["metric"])]
            if len(rows) < 2:
                raise ValueError(f"group {a['pattern']} has <2 members at {a['period']}")
            vals = [float(r["value"]) for r in rows]
            if len(set(vals)) < len(vals):
                raise ValueError("tie in group extreme")
            chosen = max(rows, key=lambda r: float(r["value"])) if a["mode"] == "max" else \
                     min(rows, key=lambda r: float(r["value"]))
            env[step["out"]] = chosen["metric"]
            evidence += [r["fact_id"] for r in rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in rows]
                step["result"] = {"metric": chosen["metric"], "value": float(chosen["value"]),
                                  "fact_id": chosen["fact_id"], "n_candidates": len(rows)}
        elif op == "sel_unit_extremes":
            a = step["args"]
            rows = fg.q("SELECT * FROM facts WHERE doc_id=? AND unit=?", (a["doc_id"], a["unit"]))
            if len(rows) < 3 or len({r["metric"] for r in rows}) < 3:
                raise ValueError("unit group needs >=3 facts and >=3 metrics")
            hi = max(rows, key=lambda r: float(r["value"]))
            lo = min(rows, key=lambda r: float(r["value"]))
            env[step["out"][0]], env[step["out"][1]] = float(hi["value"]), float(lo["value"])
            env[step["out"][0] + "_fact"], env[step["out"][1] + "_fact"] = hi["fact_id"], lo["fact_id"]
            evidence += [r["fact_id"] for r in rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in rows]
                step["result"] = {"max": float(hi["value"]), "min": float(lo["value"]),
                                  "max_fact": hi["fact_id"], "min_fact": lo["fact_id"]}
        elif op == "sel_metric_extremes":
            a = step["args"]
            sql = "SELECT * FROM facts WHERE doc_id=? AND metric=? AND unit=?"
            params = [a["doc_id"], a["metric"], a["unit"]]
            if a.get("table_idx") is not None:
                sql += " AND table_idx=?"
                params.append(a["table_idx"])
            else:
                sql += " AND table_idx IS NULL"
            rows = fg.q(sql, tuple(params))
            if len(rows) < 2 or len({float(r["value"]) for r in rows}) < 2:
                raise ValueError("metric series needs >=2 distinct values")
            hi = max(rows, key=lambda r: float(r["value"]))
            lo = min(rows, key=lambda r: float(r["value"]))
            env[step["out"][0]], env[step["out"][1]] = float(hi["value"]), float(lo["value"])
            env[step["out"][0] + "_fact"], env[step["out"][1] + "_fact"] = hi["fact_id"], lo["fact_id"]
            evidence += [r["fact_id"] for r in rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in rows]
                step["result"] = {"max": float(hi["value"]), "min": float(lo["value"]),
                                  "max_fact": hi["fact_id"], "min_fact": lo["fact_id"]}
        elif op == "sel_cross_doc_extreme":
            a = step["args"]
            rows1 = _facts_at(fg, a["metric"], a["period"])
            if any(r["unit"] != a["unit"] for r in rows1):
                raise ValueError("unit mismatch across docs at period")
            extra: list[dict] = []
            if a.get("require_period"):
                rows0 = _facts_at(fg, a["metric"], a["require_period"])
                if any(r["unit"] != a["unit"] for r in rows0):
                    raise ValueError("unit mismatch across docs at base period")
                by0 = _strict_doc_rows(rows0)
                by1 = _strict_doc_rows(rows1)
                scope = sorted(set(by0) & set(by1))
                for d in scope:
                    if len(by0[d]) != 1 or len(by1[d]) != 1:
                        raise ValueError(f"duplicate facts for {d} in cross-doc group")
                    if by0[d][0]["table_idx"] != by1[d][0]["table_idx"]:
                        raise ValueError(f"period facts from different tables for {d}")
                rows = [by1[d][0] for d in scope]
                extra = [by0[d][0] for d in scope]
            else:
                by1 = _strict_doc_rows(rows1)
                if any(len(v) != 1 for v in by1.values()):
                    raise ValueError("duplicate facts across docs")
                rows = [v[0] for v in by1.values()]
            if not (a.get("min_docs", 3) <= len(rows) <= a.get("max_docs", 8)):
                raise ValueError(f"cross-doc group size {len(rows)} out of range")
            vals = [float(r["value"]) for r in rows]
            if len(set(vals)) < len(vals):
                raise ValueError("tie in cross-doc extreme")
            ch = max(rows, key=lambda r: float(r["value"])) if a["mode"] == "max" else \
                 min(rows, key=lambda r: float(r["value"]))
            out = step["out"]
            env[out[0]], env[out[1]], env[out[2]] = ch["doc_id"], ch["table_idx"], float(ch["value"])
            env[out[0] + "_fact"] = ch["fact_id"]
            ev_rows = rows + extra
            evidence += [r["fact_id"] for r in ev_rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in ev_rows]
                step["result"] = {"doc_id": ch["doc_id"], "table_idx": ch["table_idx"],
                                  "value": float(ch["value"]), "fact_id": ch["fact_id"],
                                  "n_docs": len(rows)}
        elif op == "sel_cross_doc_group_extremes":
            a = step["args"]
            rows = _facts_at(fg, a["metric"], a["period"])
            units = {r["unit"] for r in rows}
            if units != {a["unit"]}:
                raise ValueError("unit mismatch across docs")
            by = _strict_doc_rows(rows)
            if any(len(v) != 1 for v in by.values()):
                raise ValueError("duplicate facts across docs")
            if not (a.get("min_docs", 3) <= len(rows) <= a.get("max_docs", 8)):
                raise ValueError(f"cross-doc group size {len(rows)} out of range")
            vals = [float(r["value"]) for r in rows]
            if len(set(vals)) < len(vals):
                raise ValueError("tie in cross-doc group")
            hi = max(rows, key=lambda r: float(r["value"]))
            lo = min(rows, key=lambda r: float(r["value"]))
            env[step["out"][0]], env[step["out"][1]] = float(hi["value"]), float(lo["value"])
            env[step["out"][0] + "_fact"], env[step["out"][1] + "_fact"] = hi["fact_id"], lo["fact_id"]
            evidence += [r["fact_id"] for r in rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in rows]
                step["result"] = {"max": float(hi["value"]), "min": float(lo["value"]),
                                  "max_fact": hi["fact_id"], "min_fact": lo["fact_id"],
                                  "max_doc": hi["doc_id"], "min_doc": lo["doc_id"], "n_docs": len(rows)}
        elif op == "sel_cross_doc_growth_extreme":
            a = step["args"]
            rows0 = _facts_at(fg, a["metric"], a["p0"])
            rows1 = _facts_at(fg, a["metric"], a["p1"])
            if any(r["unit"] != a["unit"] for r in rows0 + rows1):
                raise ValueError("unit mismatch across docs")
            by0, by1 = _strict_doc_rows(rows0), _strict_doc_rows(rows1)
            scope = sorted(set(by0) & set(by1))
            for d in scope:
                if len(by0[d]) != 1 or len(by1[d]) != 1:
                    raise ValueError(f"duplicate facts for {d} in growth group")
                if by0[d][0]["table_idx"] != by1[d][0]["table_idx"]:
                    raise ValueError(f"period facts from different tables for {d}")
            if not (a.get("min_docs", 3) <= len(scope) <= a.get("max_docs", 8)):
                raise ValueError(f"cross-doc growth group size {len(scope)} out of range")
            items = []
            for d in scope:
                f0, f1 = by0[d][0], by1[d][0]
                v0, v1 = float(f0["value"]), float(f1["value"])
                if v0 == 0:
                    raise ValueError("zero base value")
                items.append(((v1 - v0) / abs(v0) * 100.0, d, f0, f1))
            gvals = [it[0] for it in items]
            if len(set(round(g, 9) for g in gvals)) < len(gvals):
                raise ValueError("tie in cross-doc growth")
            chosen = max(items, key=lambda it: it[0]) if a["mode"] == "max" else min(items, key=lambda it: it[0])
            g, doc, f0, f1 = chosen
            px = step["out"]
            env[px + "_doc"] = doc
            env[px + "_tab"] = f1["table_idx"]
            env[px + "_v1"] = float(f1["value"])
            env[px + "_v0"] = float(f0["value"])
            env[px + "_growth"] = g
            env[px + "_fact1"], env[px + "_fact0"] = f1["fact_id"], f0["fact_id"]
            ev_rows = [by0[d][0] for d in scope] + [by1[d][0] for d in scope]
            evidence += [r["fact_id"] for r in ev_rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in ev_rows]
                step["result"] = {"doc_id": doc, "table_idx": f1["table_idx"], "v1": float(f1["value"]),
                                  "v0": float(f0["value"]), "growth": g, "n_docs": len(scope)}
        elif op == "sel_cross_doc_ratio_stats":
            a = step["args"]
            p1, p0 = a["p1"], a.get("p0")
            pvars = list(period_variants(p1))
            if p0:
                pvars += [x for x in period_variants(p0) if x not in pvars]
            rows = fg.q(
                f"SELECT * FROM facts WHERE source='table' AND metric IN (?,?) AND {_in(pvars)} "
                f"AND unit IN ('元','万元','百万元','亿元')",
                (a["num"], a["den"], *pvars))
            cell: dict[tuple, dict] = {}
            for r in rows:
                c = canon_period(r["period"])
                if c not in ((p1, p0) if p0 else (p1,)):
                    continue
                k = (r["doc_id"], r["table_idx"], r["metric"], c)
                if k in cell:
                    raise ValueError(f"duplicate {k} in ratio scan")
                cell[k] = r
            doc_tabs: dict[str, set] = defaultdict(set)
            for (d, t, m, c) in cell:
                doc_tabs[d].add((t, c))
            groups = []
            for d in sorted(doc_tabs):
                tabs_for_doc = sorted({t for t, _ in doc_tabs[d]})
                qual = []
                for t in tabs_for_doc:
                    need = [(a["num"], p1), (a["den"], p1)]
                    if p0:
                        need += [(a["num"], p0), (a["den"], p0)]
                    if not all((d, t, m, c) in cell for m, c in need):
                        continue
                    n1, d1 = cell[(d, t, a["num"], p1)], cell[(d, t, a["den"], p1)]
                    if n1["unit"] != d1["unit"]:
                        raise ValueError("ratio operands in different units")
                    vals = [float(n1["value"]), float(d1["value"])]
                    if p0:
                        n0, d0 = cell[(d, t, a["num"], p0)], cell[(d, t, a["den"], p0)]
                        if n0["unit"] != d0["unit"]:
                            raise ValueError("ratio operands in different units")
                        vals += [float(n0["value"]), float(d0["value"])]
                    if any(v <= 0 for v in vals):
                        raise ValueError("non-positive ratio operand")
                    qual.append((d, t, n1, d1, cell.get((d, t, a["num"], p0)), cell.get((d, t, a["den"], p0))))
                if len(qual) > 1:
                    raise ValueError(f"doc {d} has multiple qualifying tables")
                groups.extend(qual)
            if not (a.get("min_docs", 3) <= len(groups) <= a.get("max_docs", 6)):
                raise ValueError(f"ratio group size {len(groups)} out of range")
            if len({g[0] for g in groups}) != len(groups):
                raise ValueError("ratio group repeats a doc")
            r1s = [float(g[2]["value"]) / float(g[3]["value"]) * 100.0 for g in groups]
            sum_n1 = sum(float(g[2]["value"]) for g in groups)
            sum_d1 = sum(float(g[3]["value"]) for g in groups)
            best_i = max(range(len(groups)), key=lambda i: r1s[i])
            px = step["out"]
            env[px + "_doc_max"] = groups[best_i][0]
            env[px + "_tab_max"] = groups[best_i][1]
            env[px + "_rmax"] = r1s[best_i]
            env[px + "_rmin"] = min(r1s)
            env[px + "_rmean1"] = sum(r1s) / len(r1s)
            env[px + "_rweighted1"] = sum_n1 / sum_d1 * 100.0
            ev_facts = []
            for g in groups:
                ev_facts += [g[2], g[3]]
                if p0:
                    ev_facts += [g[4], g[5]]
            if p0:
                r0s, diffs = [], []
                for g in groups:
                    r0 = float(g[4]["value"]) / float(g[5]["value"]) * 100.0
                    r1 = float(g[2]["value"]) / float(g[3]["value"]) * 100.0
                    r0s.append(r0)
                    diffs.append(r1 - r0)
                sum_n0 = sum(float(g[4]["value"]) for g in groups)
                sum_d0 = sum(float(g[5]["value"]) for g in groups)
                w0 = sum_n0 / sum_d0 * 100.0
                env[px + "_rmean0"] = sum(r0s) / len(r0s)
                env[px + "_rweighted0"] = w0
                env[px + "_rmeandiff"] = sum(diffs) / len(diffs)
                env[px + "_rweighted_diff"] = env[px + "_rweighted1"] - w0
            evidence += [r["fact_id"] for r in ev_facts]
            if fill:
                step["scanned"] = [r["fact_id"] for r in ev_facts]
                res = {"doc_max": groups[best_i][0], "rmax": env[px + "_rmax"],
                       "rmin": env[px + "_rmin"], "rmean1": env[px + "_rmean1"],
                       "rweighted1": env[px + "_rweighted1"], "n_groups": len(groups)}
                if p0:
                    res.update({"rmean0": env[px + "_rmean0"], "rweighted0": env[px + "_rweighted0"],
                                "rmeandiff": env[px + "_rmeandiff"],
                                "rweighted_diff": env[px + "_rweighted_diff"]})
                step["result"] = res
        elif op == "sel_cross_doc_extreme_join":
            a = step["args"]
            rows = _facts_at(fg, a["metric"], a["period"])
            if any(r["unit"] != a["unit"] for r in rows):
                raise ValueError("unit mismatch across docs")
            by = _strict_doc_rows(rows)
            if any(len(v) != 1 for v in by.values()):
                raise ValueError("duplicate facts across docs")
            if not (a.get("min_docs", 3) <= len(rows) <= a.get("max_docs", 6)):
                raise ValueError(f"extreme-join group size {len(rows)} out of range")
            vals = [float(r["value"]) for r in rows]
            mx, mn = max(vals), min(vals)
            if vals.count(mx) != 1 or vals.count(mn) != 1:
                raise ValueError("tie in extreme-join extremes")
            hi = max(rows, key=lambda r: float(r["value"]))
            lo = min(rows, key=lambda r: float(r["value"]))
            pv = period_variants(a["period"])

            def partner(doc, tab):
                pr = fg.q(f"SELECT * FROM facts WHERE doc_id=? AND table_idx=? AND metric=? "
                          f"AND source='table' AND {_in(pv)}", (doc, tab, a["partner"], *pv))
                if len(pr) != 1:
                    raise ValueError(f"partner {a['partner']} not unique for {doc}")
                if pr[0]["unit"] != a["partner_unit"] or float(pr[0]["value"]) <= 0:
                    raise ValueError("partner unit/positive check failed")
                return pr[0]

            nhi, nlo = partner(hi["doc_id"], hi["table_idx"]), partner(lo["doc_id"], lo["table_idx"])
            px = step["out"]
            env[px + "_hi_doc"], env[px + "_lo_doc"] = hi["doc_id"], lo["doc_id"]
            env[px + "_m_hi"], env[px + "_m_lo"] = float(hi["value"]), float(lo["value"])
            env[px + "_n_hi"], env[px + "_n_lo"] = float(nhi["value"]), float(nlo["value"])
            ev_rows = rows + [nhi, nlo]
            evidence += [r["fact_id"] for r in ev_rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in ev_rows]
                step["result"] = {"hi_doc": hi["doc_id"], "lo_doc": lo["doc_id"],
                                  "m_hi": float(hi["value"]), "m_lo": float(lo["value"]),
                                  "n_hi": float(nhi["value"]), "n_lo": float(nlo["value"]),
                                  "n_docs": len(rows)}
        elif op == "sel_cross_doc_stats":
            a = step["args"]
            rows = _facts_at(fg, a["metric"], a["period"])
            if any(r["unit"] != a["unit"] for r in rows):
                raise ValueError("unit mismatch across docs at period")
            by = _strict_doc_rows(rows)
            if any(len(v) != 1 for v in by.values()):
                raise ValueError("duplicate facts across docs")
            if not (a.get("min_docs", 3) <= len(rows) <= a.get("max_docs", 6)):
                raise ValueError(f"cross-doc stats group size {len(rows)} out of range")
            vals = [float(r["value"]) for r in rows]
            if any(v <= 0 for v in vals):
                raise ValueError("non-positive value in stats group")
            hi = max(rows, key=lambda r: float(r["value"]))
            lo = min(rows, key=lambda r: float(r["value"]))
            total = sum(vals)
            px = step["out"]
            env[px + "_n"] = len(rows)
            env[px + "_sum"] = total
            env[px + "_mean"] = total / len(rows)
            env[px + "_max"] = float(hi["value"])
            env[px + "_min"] = float(lo["value"])
            env[px + "_range"] = float(hi["value"]) - float(lo["value"])
            env[px + "_midrange"] = (float(hi["value"]) + float(lo["value"])) / 2.0
            env[px + "_top_share"] = float(hi["value"]) / total * 100.0
            env[px + "_sum_minus_max"] = total - float(hi["value"])
            env[px + "_top_doc"] = hi["doc_id"]
            env[px + "_top_fact"] = hi["fact_id"]
            env[px + "_max_fact"] = hi["fact_id"]
            env[px + "_min_fact"] = lo["fact_id"]
            evidence += [r["fact_id"] for r in rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in rows]
                step["result"] = {
                    "n_docs": len(rows), "sum": total, "mean": total / len(rows),
                    "max": float(hi["value"]), "min": float(lo["value"]),
                    "max_fact": hi["fact_id"], "min_fact": lo["fact_id"],
                    "top_doc": hi["doc_id"], "top_fact": hi["fact_id"],
                    "top_share": float(hi["value"]) / total * 100.0,
                    "range": float(hi["value"]) - float(lo["value"]),
                    "midrange": (float(hi["value"]) + float(lo["value"])) / 2.0,
                }
        elif op == "sel_cross_doc_growth_stats":
            a = step["args"]
            rows0 = _facts_at(fg, a["metric"], a["p0"])
            rows1 = _facts_at(fg, a["metric"], a["p1"])
            if any(r["unit"] != a["unit"] for r in rows0 + rows1):
                raise ValueError("unit mismatch across docs")
            by0, by1 = _strict_doc_rows(rows0), _strict_doc_rows(rows1)
            scope = sorted(set(by0) & set(by1))
            for d in scope:
                if len(by0[d]) != 1 or len(by1[d]) != 1:
                    raise ValueError(f"duplicate facts for {d} in growth stats group")
                if by0[d][0]["table_idx"] != by1[d][0]["table_idx"]:
                    raise ValueError(f"period facts from different tables for {d}")
            if not (a.get("min_docs", 3) <= len(scope) <= a.get("max_docs", 6)):
                raise ValueError(f"cross-doc growth stats group size {len(scope)} out of range")
            items = []
            for d in scope:
                f0, f1 = by0[d][0], by1[d][0]
                v0, v1 = float(f0["value"]), float(f1["value"])
                if v0 <= 0 or v1 <= 0:
                    raise ValueError("non-positive value in growth stats group")
                items.append(((v1 - v0) / v0 * 100.0, d, f0, f1))
            up = sum(1 for it in items if it[0] > 0)
            down = sum(1 for it in items if it[0] < 0)
            best = max(items, key=lambda it: it[0])
            worst = min(items, key=lambda it: it[0])
            px = step["out"]
            env[px + "_n"] = len(scope)
            env[px + "_n_up"] = up
            env[px + "_n_down"] = down
            env[px + "_max_growth"] = best[0]
            env[px + "_min_growth"] = worst[0]
            env[px + "_max_growth_doc"] = best[1]
            env[px + "_min_growth_doc"] = worst[1]
            env[px + "_max_growth_fact"] = best[3]["fact_id"]
            env[px + "_min_growth_fact"] = worst[3]["fact_id"]
            ev_rows = [by0[d][0] for d in scope] + [by1[d][0] for d in scope]
            evidence += [r["fact_id"] for r in ev_rows]
            if fill:
                step["scanned"] = [r["fact_id"] for r in ev_rows]
                step["result"] = {
                    "n_docs": len(scope), "n_up": up, "n_down": down,
                    "max_growth": best[0], "min_growth": worst[0],
                    "max_growth_doc": best[1], "min_growth_doc": worst[1],
                }
        elif op == "lookup":
            a = step["args"]
            metric = _resolve(a["metric"], env)
            period = _resolve(a["period"], env)
            doc_arg = _resolve(a["doc_id"], env)
            tab_arg = _resolve(a.get("table_idx"), env)
            row = fg.lookup(doc_arg, metric, period, a["unit"], tab_arg)
            env[step["out"]] = float(row["value"])
            env[step["out"] + "_fact"] = row["fact_id"]
            evidence.append(row["fact_id"])
            if fill:
                step["scanned"] = [row["fact_id"]]
                step["result"] = {"value": float(row["value"]), "fact_id": row["fact_id"],
                                  "metric": metric, "period": period}
        elif op == "arith":
            v = eval_expr(step["expr"], env)
            env[step["out"]] = v
            if fill:
                step["result"] = {"value": v}
        else:
            raise ValueError(f"unknown step op {op}")
    # dedupe evidence preserving order
    ev = list(dict.fromkeys(evidence))
    final_var = program[-1]["out"]
    return env, ev, env[final_var]
