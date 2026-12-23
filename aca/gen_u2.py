"""Archive-verified INSUFFICIENT (U) question generator (V3.2).

A U claim states a plausible value for (entity, metric, period) that is NOT disclosed
anywhere in the archive.  The gold label INSUFFICIENT is backed by a deterministic
absence proof over the *complete* set of documents that mention the entity:

  * scope = every document whose raw text contains the entity name (all 9,643 docs scanned);
  * no raw table fact of the metric (or its listed synonyms) exists for that period in any
    scope document, at any unit (parsed independently by `rawtables`, not the fact index);
  * the metric (or any synonym) never occurs within +/-120 chars of the period pattern in
    any scope document;
  * the claimed numeric value (formatted and plain) never occurs in any scope document.

The generator is deterministic (no model calls) and returns candidate records carrying the
scope document ids and regex absence patterns so `v3.verify` can re-prove each one.
"""
from __future__ import annotations

import re
import zlib
from collections import defaultdict

from .chain_utils import MONEY_UNITS
from .gen_u import CORE, SYNONYMS, _fmt, _near, _period_pat
from .periods import canon_period, canon_period_actual, disp_period, is_year_like, year_of
from .rawtables import doc_table_facts

ALLOWED_UNITS = set(MONEY_UNITS) | {"%"}
TARGET_PERIODS = ["2016", "2017", "2018", "2019", "2020", "2021", "2022", "2023",
                  "2024", "2025E", "2026E"]
# obviously garbled / generic extraction artefacts (not company names)
ENTITY_DENY = {"客户的信息", "保险科技", "化学制药德源药业", "一双林股份", "一大商股份"}


def entity_clean(e: str, all_entities: set[str]) -> bool:
    if not e or not re.fullmatch(r"[\u4e00-\u9fff]{2,8}", e):
        return False
    if e in ENTITY_DENY:
        return False
    if e[0] in "一二三四五六七八九十" and (e[1:] in all_entities or e[2:] in all_entities):
        return False
    return True


_A_COL = re.compile(r"^((?:19|20)\d{2})(?:年|年度)?\s*A$")


def _canon_u_tag(p: str | None) -> str | None:
    """Parse once for both legacy period semantics and historical-actual (#A) conflict checks.

    A column '2023A' becomes '2023#A': year_of() sees 2023 (so U absence proof catches
    it), while disclosed/base_rows skip the '#A' tag to keep candidate generation stable.
    """
    c = canon_period_actual(p)
    if c and _A_COL.match((p or "").strip()):
        return c + "#A"
    return c


def _value_present(text: str, v: float) -> bool:
    for s in (f"{v:,.2f}", f"{v:.2f}"):
        pat = r"(?<![\d.,])" + re.escape(s) + r"(?!\d)"
        if re.search(pat, text):
            return True
    return False


def _near_patterns(metric: str, period: str) -> list[str]:
    pp = _period_pat(period)
    syns = sorted(set(SYNONYMS.get(metric, [metric])), key=lambda x: (-len(x), x))
    alt = "|".join(re.escape(s) for s in syns)
    return [
        rf"(?:{alt})[\s\S]{{0,120}}(?:{pp})",
        rf"(?:{pp})[\s\S]{{0,120}}(?:{alt})",
    ]


def _value_pattern(v: float) -> str:
    s1, s2 = f"{v:,.2f}", f"{v:.2f}"
    alts = sorted({s1, s2}, key=len, reverse=True)
    return r"(?<![\d.,])(?:" + "|".join(re.escape(s) for s in alts) + r")(?!\d)"


def scan_entity_docs(docs_list: list[dict], view, entities: list[str]) -> dict[str, list[str]]:
    """For each entity: sorted doc ids of documents whose raw text contains the entity."""
    if not entities:
        return {}
    pat = re.compile("|".join(re.escape(e) for e in sorted(entities, key=len, reverse=True)))
    out: dict[str, list[str]] = {e: [] for e in entities}
    for d in docs_list:
        txt = view.raw_text(d["doc_id"])
        for m in set(pat.findall(txt)):
            if m in out:
                out[m].append(d["doc_id"])
    for e in out:
        out[e].sort()
    return out


def build_candidates(fg, docs_list, docs_by_id, view, *, seed: str = "aca-v3-u",
                     pool_size: int = 120) -> list[dict]:
    """Return verified U candidate records (deterministic order)."""
    entities = sorted({(d.get("entity") or "").strip() for d in docs_list} - {""})
    entset = set(entities)
    # entities that are metadata names of at least one doc AND mention a CORE metric fact
    docs_with_core = defaultdict(set)
    by_doc_core = defaultdict(list)
    for f in fg.facts:
        if f.get("source") != "table" or f.get("metric") not in CORE:
            continue
        c = canon_period(f.get("period") or "")
        if not c or not is_year_like(c) or f.get("unit") not in ALLOWED_UNITS:
            continue
        val = float(f.get("value") or 0)
        if val <= 0:
            continue
        by_doc_core[f["doc_id"]].append((f["metric"], c, val, f["unit"]))
        docs_with_core[f["doc_id"]].add(f["metric"])

    pool = []
    for e in entities:
        if not entity_clean(e, entset):
            continue
        # at least one metadata doc with this entity and some clean core fact
        if not any(docs_by_id[d].get("entity") == e and by_doc_core.get(d) for d in docs_by_id):
            continue
        pool.append(e)
    pool.sort(key=lambda e: zlib.crc32(f"{seed}|{e}".encode()))
    pool = pool[:pool_size]

    scope_docs = scan_entity_docs(docs_list, view, pool)
    raw_cache: dict[str, list[dict]] = {}

    def raw_of(did: str) -> list[dict]:
        if did not in raw_cache:
            raw_cache[did] = doc_table_facts(view.text(did), canon=_canon_u_tag)
        return raw_cache[did]

    out = []
    for e in pool:
        scope = scope_docs.get(e) or []
        if not (1 <= len(scope) <= 10):
            continue
        # scope texts
        texts = {d: view.text(d) for d in scope}
        # disclosed (metric -> set of periods) over raw tables; metric -> base facts
        disclosed = defaultdict(set)
        base_rows = defaultdict(list)
        for d in scope:
            for rf in raw_of(d):
                for m, syns in SYNONYMS.items():
                    if rf["metric"] in syns and rf["period"] and "#" not in rf["period"]:
                        disclosed[m].add(rf["period"])
                        if rf["metric"] == m and rf["period"] and is_year_like(rf["period"]) \
                                and rf["unit"] in ALLOWED_UNITS and rf["value"] > 0:
                            base_rows[m].append((rf["period"], float(rf["value"]), rf["unit"], d))
        # anchor entity metadata doc(s)
        meta_docs = [d for d in scope if docs_by_id[d].get("entity") == e]
        if not meta_docs:
            continue
        for metric in CORE:
            rows = [r for r in base_rows.get(metric, []) if r[3] in meta_docs] or base_rows.get(metric, [])
            rows = [r for r in rows if r[0] in TARGET_PERIODS or is_year_like(r[0])]
            if not rows:
                continue
            rows.sort(key=lambda r: (year_of(r[0]) or 0, r[0].endswith("E"), r[3]))
            base_p, base_v, unit, base_doc = rows[0]
            # candidate absent periods: prefer close to the disclosed range
            tgt = [p for p in TARGET_PERIODS if p not in disclosed.get(metric, set())]
            tgt.sort(key=lambda p: (abs((year_of(p) or 0) - (year_of(base_p) or 0)),
                                    zlib.crc32(f"{seed}|{e}|{metric}|{p}".encode())))
            syns = set(SYNONYMS.get(metric, [metric]))
            made = 0
            for pt in tgt:
                if made >= 2:
                    break
                if pt == base_p:
                    continue
                # 1) no raw table fact of metric/synonym in the same calendar year anywhere in
                #    scope (any period form: YYYY, historical actual YYYYA, forecast YYYYE,
                #    quarterly, ...).  canon_period_actual is essential here: research reports
                #    commonly label actual columns "2023A"/"2022A", which canon_period drops.
                ypt = year_of(pt)
                bad = False
                for d in scope:
                    for rf in raw_of(d):
                        if rf["metric"] in syns and rf["period"] and (
                                rf["period"] == pt or (ypt and year_of(rf["period"]) == ypt)):
                            bad = True
                            break
                    if bad:
                        break
                if bad:
                    continue
                # 2) no textual co-occurrence metric + period
                if any(_near(metric, pt, texts[d]) for d in scope):
                    continue
                # 3) claimed value must not occur anywhere in scope docs
                fac = [0.83, 0.87, 1.13, 1.21, 0.76][zlib.crc32(f"{seed}|{e}|{metric}|{pt}".encode()) % 5]
                v = round(base_v * fac, 2)
                if v <= 0 or f"{v:.2f}" == f"{base_v:.2f}":
                    continue
                if any(_value_present(texts[d], v) for d in scope):
                    continue
                vphrase = _fmt(v, 2, unit)
                pats = _near_patterns(metric, pt) + [_value_pattern(v)]
                out.append({
                    "entity": e, "metric": metric, "period": pt, "value": v, "unit": unit,
                    "base_period": base_p, "base_value": base_v, "base_doc": base_doc,
                    "scope_docs": list(scope), "vphrase": vphrase,
                    "absent_patterns": pats,
                    "claim": f"{e}{disp_period(pt, 'zh')}{metric}为{vphrase}。",
                    "domain": docs_by_id[base_doc].get("domain", ""),
                })
                made += 1
    return out


def select_u_questions(cands: list[dict], n: int, seed: str = "aca-v3-u",
                       prefer_keys: list[str] | None = None) -> list[dict]:
    """Pick n U questions: balanced metrics, distinct entities where possible, larger scopes first.

    `prefer_keys` ('U|entity|metric|period') pins previously verified candidates so a
    targeted repair can replace only defective questions without renumbering the rest.
    """
    by_metric = defaultdict(list)
    for c in cands:
        by_metric[c["metric"]].append(c)
    for m in by_metric:
        by_metric[m].sort(key=lambda c: (-len(c["scope_docs"]),
                                         zlib.crc32(f"{seed}|{c['entity']}|{c['metric']}|{c['period']}".encode())))
    metrics = [m for m in CORE if by_metric.get(m)]
    if not metrics:
        return []
    per_cap = max(2, (n + len(metrics) - 1) // len(metrics))
    chosen: list[dict] = []
    used_key: set[tuple] = set()
    used_entity: set[str] = set()
    caps = {m: per_cap for m in metrics}

    if prefer_keys:
        by_ukey = {f"U|{c['entity']}|{c['metric']}|{c['period']}": c for c in cands}
        for uk in prefer_keys:
            if len(chosen) >= n:
                break
            c = by_ukey.get(uk)
            if c is None:
                continue
            key = (c["entity"], c["metric"], c["period"])
            if key in used_key:
                continue
            used_key.add(key)
            used_entity.add(c["entity"])
            chosen.append(c)
            if c["metric"] in caps:
                caps[c["metric"]] -= 1

    def take(fresh_entity_only: bool) -> bool:
        progressed = False
        for m in metrics:
            if len(chosen) >= n:
                break
            if caps[m] <= 0:
                continue
            for c in by_metric[m]:
                key = (c["entity"], c["metric"], c["period"])
                if key in used_key:
                    continue
                if fresh_entity_only and c["entity"] in used_entity:
                    continue
                used_key.add(key)
                used_entity.add(c["entity"])
                caps[m] -= 1
                chosen.append(c)
                progressed = True
                break
        return progressed

    while len(chosen) < n:
        if not take(fresh_entity_only=True) and not take(fresh_entity_only=False):
            break
    return chosen[:n]
