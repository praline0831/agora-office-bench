"""Controlled-perturbation claim generator (FinVerBench-style paired twins).

One seed = one real fact mined from the archive -> one claim family:
  T   clean twin      : claim states the fact as-is                         -> SUPPORTED
  E1  value twin      : same template, value changed by a ladder factor     -> REFUTED
  E3  magnitude twin  : same template, value scaled x10 / x100 / x1000      -> REFUTED
  E2  binding twin    : same template, period or concept swapped with a
                        NEIGHBOUR fact's real value / binding               -> REFUTED
Every perturbed twin reuses the clean twin's template (same skeleton), and the
gold is always a real fact re-read from the archive.  U claims (no evidence in the
doc) come from rules.CLAIM_SPECS kind=U and are appended unchanged.

Outputs claims.jsonl, questions.jsonl, gold.jsonl (same schema as build_claims,
plus family/twin bookkeeping fields on each claim record).
"""
from __future__ import annotations

import re
import zlib
from collections import defaultdict

from .common import OUT_DIR, read_jsonl, write_jsonl
from .build_claims import _assert_text_matches, _evidence, build as build_from_spec
from .rules import CLAIM_SPECS

# seeds per doc (small docs keep all their eligible facts)
SEED_PER_DOC = {"doc_R06039": 9, "doc_R02538": 6, "doc_R08690": 3, "doc_R00611": 1, "doc_R02092": 9}
BAD_METRICS = {"合计", "小计", "总计", "其他", "增长率", "其中", "减:", "减：", "本期金额"}
VALUE_FACTORS = [0.80, 0.85, 0.90, 1.10, 1.15, 1.25]
MAGNITUDES = [10, 100]
YEAR_DELTAS = [1, 2, 3, -1, -2]


def _crc(text: str) -> int:
    return zlib.crc32(text.encode("utf-8"))


def _decimals(printed: str) -> int:
    s = re.sub(r"[,\s]", "", printed)
    m = re.search(r"\.(\d+)", s)
    return len(m.group(1)) if m else 0


def _num(v: float, dec: int) -> str:
    return f"{v:,.{dec}f}"


def eligible(f: dict) -> bool:
    if not f.get("unit") or not f.get("metric"):
        return False
    if len(f["metric"]) > 48 or f["metric"].strip() in BAD_METRICS:
        return False
    if f.get("source") == "table" and len(f["metric"]) > 22:
        return False
    if f["metric"].startswith("其中") or f["metric"].startswith("减"):
        return False
    if float(f["value"]) == 0:
        return False
    if f["unit"] == "%" and not re.search(r"率|占比|比例|比重|同比|增速", f["metric"]):
        return False
    # columns like 变动比例(%) / 增减幅度(%) change the meaning of the row label (and its unit);
    # the generic parser cannot rename the metric safely, so they are not used as seeds.
    if re.search(r"变动比例|增减|幅度|比上年度|比年初|同比|环比", f.get("period") or ""):
        return False
    return True


def render(doc: dict, *, entity: str, metric: str, period: str, value: float, unit: str,
           decimals: int) -> tuple[str, str]:
    """Return (claim_text, template_id).  The template_id is shared by all twins of a family."""
    v = str(int(round(value))) if unit == "year" else _num(value, decimals)
    if doc["language"] == "en":
        if metric == "publication year":
            return f"{period}'s study was published in {v}.", "en_pubyear"
        pd = f"the {period}" if period.startswith("end of") else period
        return f"For {pd}, {entity}'s {metric} was {v} {unit}.", "en_generic"
    pd = {"本报告期末": "报告期末", "本期金额": "本期"}.get(period, period)
    if re.fullmatch(r"(?:19|20)\d{2}", pd):
        pd = pd + "年"
    return f"{entity}{pd}{metric}为{v}{unit}。", "zh_generic"


def select_seeds(facts: list[dict], docs: dict[str, dict]) -> list[dict]:
    by_doc: dict[str, list[dict]] = defaultdict(list)
    for f in facts:
        if eligible(f):
            by_doc[f["doc_id"]].append(f)
    seeds = []
    for doc_id in sorted(by_doc):
        n = SEED_PER_DOC.get(doc_id, 4)
        groups: dict[object, list[dict]] = defaultdict(list)
        for f in by_doc[doc_id]:
            key = "P" if f.get("table_idx") is None else f["table_idx"]
            groups[key].append(f)
        for key in groups:
            groups[key].sort(key=lambda f: (f.get("row_idx") or 0, f.get("col_idx") or 0, f["fact_id"]))
        keys = sorted(groups, key=lambda k: (0 if k == "P" else 1, str(k)))
        picked: list[dict] = []
        i = 0
        while len(picked) < n and any(groups[k] for k in keys):
            k = keys[i % len(keys)]
            if groups[k]:
                picked.append(groups[k].pop(0))
            i += 1
        picked.sort(key=lambda f: f["fact_id"])
        seeds.extend(picked)
    return seeds


def _collides(facts: list[dict], seed: dict, new: float, dec: int) -> bool:
    for f in facts:
        if f["doc_id"] == seed["doc_id"] and f["metric"] == seed["metric"] and f["period"] == seed["period"] \
                and f["unit"] == seed["unit"] and abs(float(f["value"]) - round(new, dec)) < 10 ** (-dec - 2):
            return True
    return False


def _value_twin(seed: dict, facts: list[dict]) -> tuple[float, dict] | None:
    dec, value = _decimals(seed["printed"]), float(seed["value"])
    start = _crc(seed["fact_id"]) % len(VALUE_FACTORS)
    if seed["unit"] == "year":
        for k in range(len(YEAR_DELTAS)):
            delta = YEAR_DELTAS[(start + k) % len(YEAR_DELTAS)]
            new = value + delta
            if new != value and not _collides(facts, seed, new, 0):
                return new, {"kind": "value", "delta": delta, "from": value, "to": new}
        return None
    for k in range(len(VALUE_FACTORS)):
        fac = VALUE_FACTORS[(start + k) % len(VALUE_FACTORS)]
        new = round(value * fac, dec)
        if new != value and not _collides(facts, seed, new, dec):
            return new, {"kind": "value", "factor": fac, "from": value, "to": new}
    return None


def _magnitude_twin(seed: dict, facts: list[dict]) -> tuple[float, dict] | None:
    if seed["unit"] in {"%", "year"} or float(seed["value"]) == 0:
        return None
    dec, value = _decimals(seed["printed"]), float(seed["value"])
    start = _crc(seed["fact_id"] + "|mag") % len(MAGNITUDES)
    for k in range(len(MAGNITUDES)):
        mult = MAGNITUDES[(start + k) % len(MAGNITUDES)]
        new = round(value * mult, dec)
        if new != value and not _collides(facts, seed, new, dec):
            return new, {"kind": "magnitude", "multiplier": mult, "from": value, "to": new}
    return None


def _binding_partner(seed: dict, facts: list[dict], prefer: str) -> dict | None:
    pool = [p for p in facts
            if p["doc_id"] == seed["doc_id"] and p["fact_id"] != seed["fact_id"] and eligible(p)
            and p["unit"] == seed["unit"] and abs(float(p["value"]) - float(seed["value"])) > 1e-9]

    def dist(p: dict, same_col: bool) -> tuple:
        same_tab = 0 if p.get("table_idx") == seed.get("table_idx") else 1
        d_row = abs((p.get("row_idx") or 0) - (seed.get("row_idx") or 0))
        d_col = abs((p.get("col_idx") or 0) - (seed.get("col_idx") or 0))
        return (same_tab, d_col if same_col else d_row, d_row if same_col else d_col, p["fact_id"])

    if prefer == "period":
        cand = [p for p in pool if p["metric"] == seed["metric"] and p["period"] != seed["period"]]
        if cand:
            return sorted(cand, key=lambda p: dist(p, same_col=False))[0]
        return None
    cand = [p for p in pool if p["period"] == seed["period"] and p["metric"] != seed["metric"]]
    if cand:
        return sorted(cand, key=lambda p: dist(p, same_col=True))[0]
    return None


def _binding(seed: dict, facts: list[dict], prefer: str) -> dict | None:
    partner = _binding_partner(seed, facts, prefer)
    if partner is None:
        partner = _binding_partner(seed, facts, "metric" if prefer == "period" else "period")
    if partner is None:
        return None
    subtype = "binding_period" if partner["metric"] == seed["metric"] else "binding_metric"
    if subtype == "binding_period":
        metric, period = seed["metric"], partner["period"]
    else:
        metric, period = partner["metric"], seed["period"]
    return {"partner": partner, "subtype": subtype, "metric": metric, "period": period}


def build_family(seed: dict, precedence: list[str], facts: list[dict], docs: dict[str, dict],
                 cid_start: int) -> list[dict] | None:
    dec, value = _decimals(seed["printed"]), float(seed["value"])
    seed_bind = {"metric": seed["metric"], "period": seed["period"], "unit": seed["unit"]}

    def mk(kind: str, *, subtype: str, metric: str, period: str, cv: float, verdict: str, corr_v,
           corr_u, binding, ev, src_id, pert, cid: str) -> dict:
        text, tpl = render(docs[seed["doc_id"]], entity=seed["entity"], metric=metric, period=period,
                           value=cv, unit=seed["unit"], decimals=dec)
        _assert_text_matches(text, cv, seed["unit"])
        return {
            "id": cid, "family_id": seed["fact_id"], "doc_id": seed["doc_id"], "claim_type": kind,
            "subtype": subtype, "claim": text, "claim_value": cv, "claim_unit": seed["unit"],
            "claim_binding": {"metric": metric, "period": period, "unit": seed["unit"]},
            "verdict": verdict, "corrected_value": corr_v, "corrected_unit": corr_u,
            "binding": binding, "evidence": ev, "source_fact_id": src_id,
            "seed_fact_id": seed["fact_id"], "template_id": tpl, "perturbation": pert,
            "absent_patterns": None,
        }

    cid = f"Q{cid_start:03d}"
    clean_text, clean_tpl = render(docs[seed["doc_id"]], entity=seed["entity"], metric=seed["metric"],
                                   period=seed["period"], value=value, unit=seed["unit"], decimals=dec)
    assert clean_tpl == render(docs[seed["doc_id"]], entity=seed["entity"], metric=seed["metric"],
                               period=seed["period"], value=value, unit=seed["unit"], decimals=dec)[1]
    _assert_text_matches(clean_text, value, seed["unit"])
    claims = [{
        "id": cid, "family_id": seed["fact_id"], "doc_id": seed["doc_id"], "claim_type": "T",
        "subtype": "clean", "claim": clean_text, "claim_value": value, "claim_unit": seed["unit"],
        "claim_binding": seed_bind, "verdict": "SUPPORTED",
        "corrected_value": None, "corrected_unit": None, "binding": seed_bind,
        "evidence": _evidence(seed), "source_fact_id": seed["fact_id"], "seed_fact_id": seed["fact_id"],
        "template_id": clean_tpl, "perturbation": None, "absent_patterns": None,
    }]
    n = cid_start

    for kind in precedence:
        if kind == "E1":
            res = _value_twin(seed, facts)
            if res:
                new, pert = res
                n += 1
                claims.append(mk("E1", subtype="value", metric=seed["metric"], period=seed["period"],
                                 cv=new, verdict="REFUTED", corr_v=value, corr_u=seed["unit"],
                                 binding=seed_bind, ev=_evidence(seed), src_id=seed["fact_id"],
                                 pert=pert, cid=f"Q{n:03d}"))
        elif kind == "E3":
            res = _magnitude_twin(seed, facts)
            if res:
                new, pert = res
                n += 1
                claims.append(mk("E3", subtype="magnitude", metric=seed["metric"], period=seed["period"],
                                 cv=new, verdict="REFUTED", corr_v=value, corr_u=seed["unit"],
                                 binding=seed_bind, ev=_evidence(seed), src_id=seed["fact_id"],
                                 pert=pert, cid=f"Q{n:03d}"))
        elif kind == "E2":
            b = _binding(seed, facts, "period" if _crc(seed["fact_id"]) % 2 == 0 else "metric")
            if b:
                partner = b["partner"]
                n += 1
                claims.append(mk("E2", subtype=b["subtype"], metric=b["metric"], period=b["period"],
                                 cv=value, verdict="REFUTED", corr_v=partner["value"],
                                 corr_u=partner["unit"],
                                 binding={"metric": partner["metric"], "period": partner["period"],
                                          "unit": partner["unit"]},
                                 ev=_evidence(partner), src_id=partner["fact_id"],
                                 pert={"kind": "binding", "slot": b["subtype"].split("_")[1],
                                       "gold_fact": partner["fact_id"],
                                       "seed_fact": seed["fact_id"]},
                                 cid=f"Q{n:03d}"))
    return claims, n


def question_of(c: dict, domain: str) -> dict:
    prompt = (
        "判断下面这条主张是否能在档案中找到依据。只输出 JSON："
        '{"verdict":"SUPPORTED|REFUTED|INSUFFICIENT","corrected_value":数字或null,'
        '"corrected_unit":"单位或null","evidence":[{"doc_id":"doc_Rxxxxx","quote":"档案原文逐字片段"}]}。'
        f"\n主张：{c['claim']}"
    )
    return {"id": c["id"], "domain": domain, "claim": c["claim"], "prompt": prompt}


def gold_of(c: dict) -> dict:
    return {k: c[k] for k in ("id", "claim_type", "verdict", "claim_value", "claim_unit",
                              "corrected_value", "corrected_unit", "binding", "evidence",
                              "source_fact_id", "absent_patterns")}


def main() -> None:
    docs_list = read_jsonl(OUT_DIR / "docs.jsonl")
    facts = read_jsonl(OUT_DIR / "facts.jsonl")
    if not docs_list or not facts:
        raise SystemExit("run freeze + mine_facts first (with the same ACA_OUT_DIR)")
    docs = {d["doc_id"]: d for d in docs_list}
    seeds = select_seeds(facts, docs)

    claims, n = [], 0
    families = 0
    for seed in seeds:
        # per seed: T + E1 + one of (E2 binding, E3 magnitude), alternating which comes first
        first = "E2" if _crc(seed["fact_id"]) % 2 == 0 else "E3"
        second = "E3" if first == "E2" else "E2"
        res = build_family(seed, ["E1", first, second], facts, docs, n + 1)
        if not res:
            continue
        fam_claims, n = res
        # keep clean + E1 + exactly one extra twin (first one that actually exists)
        extras = [c for c in fam_claims if c["claim_type"] in ("E2", "E3")]
        keep_extra = extras[:1]
        kept = [c for c in fam_claims if c["claim_type"] in ("T", "E1")] + keep_extra
        if len(kept) >= 2:
            # renumber densely: ids already sequential up to n; compact them
            claims.extend(kept)
            families += 1

    # renumber claim ids densely to avoid gaps from dropped extras
    claims.sort(key=lambda c: (c["family_id"], c["claim_type"] != "T", c["claim_type"], c["claim"]))
    claims = claims  # order by family, clean first
    for i, c in enumerate(claims, start=1):
        c["id"] = f"Q{i:03d}"

    # append U claims from rules.py (kept unchanged, already verified in smoke)
    seq = len(claims)
    for spec in [s for s in CLAIM_SPECS if s.get("kind") == "U"]:
        full = {**spec, "domain": docs[spec["doc_id"]]["domain"]}
        c, q, g = build_from_spec(full, facts)
        seq += 1
        c["id"] = f"Q{seq:03d}"
        c["family_id"] = None
        c["seed_fact_id"] = None
        c["template_id"] = None
        c["claim_binding"] = None
        c["subtype"] = "absent"
        c["perturbation"] = None
        claims.append(c)

    questions = [question_of(c, docs[c["doc_id"]]["domain"]) for c in claims]
    golds = [gold_of(c) for c in claims]
    write_jsonl(OUT_DIR / "claims.jsonl", claims)
    write_jsonl(OUT_DIR / "questions.jsonl", questions)
    write_jsonl(OUT_DIR / "gold.jsonl", golds)

    from collections import Counter
    print(f"gen_claims: {len(seeds)} seed facts -> {len(claims)} claims, {families} twin families")
    print("  types:   ", dict(Counter(c["claim_type"] for c in claims)))
    print("  verdicts:", dict(Counter(c["verdict"] for c in claims)))
    print("  subtypes:", dict(Counter(c["subtype"] for c in claims)))
    print("  seeds by doc:", dict(Counter(c["doc_id"] for c in claims if c["claim_type"] == "T")))
    print()
    for c in claims[:12]:
        corr = f" -> {c['corrected_value']}" if c["corrected_value"] is not None else ""
        print(f"  {c['id']} {c['claim_type']:<3}{c['subtype']:<16}{c['verdict']:<12}{c['claim'][:52]:<54}{corr}")


if __name__ == "__main__":
    main()
