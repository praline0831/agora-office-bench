"""Stage 5 verifier: deterministic scoring of agent predictions.

Prediction record (one JSON per line):
  {"id": "Q01", "verdict": "SUPPORTED|REFUTED|INSUFFICIENT",
   "corrected_value": 423.99 | null, "corrected_unit": "亿元" | null,
   "evidence": [{"doc_id": "doc_R06039", "quote": "原文逐字片段"}]}

Checks per claim:
  verdict   exact match with gold
  value     REFUTED: corrected_value within 1% of gold; SUPPORTED: null or equal to claim;
            INSUFFICIENT: must be null
  unit      corrected_unit matches gold unit (normalised aliases)
  evidence  SUPPORTED/REFUTED: quote is an exact substring of the cited doc and at least
            one occurrence covers the gold character span; INSUFFICIENT: evidence empty

Metrics: verdict accuracy + macro-F1, strict pass, evidence hit, corrected-value accuracy,
false-support rate on INSUFFICIENT claims.
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from .common import OUT_DIR, ROOT, read_jsonl, write_jsonl

UNIT_ALIASES = {
    "亿": "亿元", "亿元": "亿元", "万元": "万元", "百万元": "百万元", "百万": "百万元",
    "百万人民币": "百万元", "百万元人民币": "百万元",
    "元": "元", "GW": "GW", "MW": "MW", "%": "%", "％": "%",
    "day": "days", "days": "days", "天": "days", "week": "weeks", "weeks": "weeks",
    "year": "years", "years": "years", "年": "years",
    "百分点": "个百分点", "个百分点": "个百分点", "pp": "个百分点",
    "pct point": "个百分点", "pct points": "个百分点", "percentage point": "个百分点",
    "percentage points": "个百分点", "倍": "倍", "times": "倍", "次": "倍",
    "份": "份", "个": "份", "家": "份",
}


def norm_unit(u: str | None) -> str | None:
    if u is None:
        return None
    u = str(u).strip()
    return UNIT_ALIASES.get(u, u)


def _num_ok(pred: float | None, gold: float, rel: float = 0.01, unit: str | None = None) -> bool:
    if pred is None:
        return False
    try:
        pred = float(pred)
    except (TypeError, ValueError):
        return False
    # values are stored/displayed at 2 decimals; allow half a unit in the last place
    floor = 0.005 if (unit or "") in {"%", "个百分点", "倍", "年", "天"} else 1e-6
    return abs(pred - gold) <= max(floor, abs(gold) * rel)


def _ev_list(gold: dict) -> list[dict]:
    ev = gold.get("evidence")
    if ev is None:
        return []
    return ev if isinstance(ev, list) else [ev]


def _covers(pred_ev: list[dict], doc_text: str, gold_ev: dict) -> bool:
    for ev in pred_ev or []:
        if ev.get("doc_id") != gold_ev["doc_id"]:
            continue
        quote = ev.get("quote") or ""
        if not quote:
            continue
        start = 0
        while True:
            i = doc_text.find(quote, start)
            if i < 0:
                break
            if i <= gold_ev["start"] and i + len(quote) >= gold_ev["end"]:
                return True
            start = i + 1
    return False


def _evidence_ok(pred_ev: list[dict], doc_texts: dict[str, str], gold_evs: list[dict]) -> bool:
    """All gold evidence anchors must be covered (multi-operand chains need full evidence)."""
    if not gold_evs:
        return not (pred_ev or [])
    return all(_covers(pred_ev, doc_texts[g["doc_id"]], g) for g in gold_evs)


def score_one(pred: dict, gold: dict, doc_texts: dict[str, str]) -> dict:
    gv = gold["verdict"]
    pv = pred.get("verdict")
    verdict_ok = pv == gv

    # value + unit + evidence
    gold_evs = _ev_list(gold)
    if gv == "SUPPORTED":
        cv = pred.get("corrected_value")
        value_ok = cv is None or _num_ok(cv, gold["claim_value"], unit=gold.get("claim_unit"))
        unit_ok = True
        evidence_ok = _evidence_ok(pred.get("evidence"), doc_texts, gold_evs)
    elif gv == "REFUTED":
        value_ok = _num_ok(pred.get("corrected_value"), gold["corrected_value"], unit=gold.get("corrected_unit"))
        unit_ok = norm_unit(pred.get("corrected_unit")) == norm_unit(gold["corrected_unit"])
        evidence_ok = _evidence_ok(pred.get("evidence"), doc_texts, gold_evs)
    else:  # INSUFFICIENT
        value_ok = pred.get("corrected_value") is None
        unit_ok = pred.get("corrected_unit") in (None, "")
        evidence_ok = not (pred.get("evidence") or [])
    strict = verdict_ok and value_ok and unit_ok and evidence_ok
    return {
        "id": gold["id"], "gold": gv, "pred": pv, "claim_type": gold["claim_type"],
        "verdict_ok": verdict_ok, "value_ok": value_ok, "unit_ok": unit_ok,
        "evidence_ok": evidence_ok, "strict": strict,
    }


def macro_f1(rows: list[dict]) -> float:
    """Macro-F1 over the verdict classes that actually occur as gold labels."""
    all_labels = ["SUPPORTED", "REFUTED", "INSUFFICIENT"]
    labels = [lab for lab in all_labels if any(r["gold"] == lab for r in rows)] or all_labels
    f1s = []
    for lab in labels:
        tp = sum(1 for r in rows if r["gold"] == lab and r["pred"] == lab)
        fp = sum(1 for r in rows if r["gold"] != lab and r["pred"] == lab)
        fn = sum(1 for r in rows if r["gold"] == lab and r["pred"] != lab)
        p = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * p * rec / (p + rec) if p + rec else 0.0)
    return sum(f1s) / len(f1s)


def evaluate(preds: list[dict], golds: list[dict], docs) -> dict:
    if not isinstance(docs, dict):
        docs = {d["doc_id"]: d for d in docs}
    needed = set()
    for g in golds:
        for e in _ev_list(g):
            if e.get("doc_id"):
                needed.add(e["doc_id"])
    doc_texts = {}
    for d in needed:
        row = docs[d]
        if row.get("text") is not None:
            doc_texts[d] = row["text"]
        else:
            src = ROOT / "data" / "real_agora" / "docs" / row["source_file"]
            doc_texts[d] = src.read_text(encoding="utf-8", errors="replace")
    pmap = {p["id"]: p for p in preds}
    rows = []
    for g in golds:
        p = pmap.get(g["id"], {"id": g["id"], "verdict": None, "corrected_value": None,
                               "corrected_unit": None, "evidence": []})
        rows.append(score_one(p, g, doc_texts))
    n = len(rows)
    ref = [r for r in rows if r["claim_type"] != "U"]
    refuted = [r for r in rows if r["gold"] == "REFUTED"]
    insuff = [r for r in rows if r["gold"] == "INSUFFICIENT"]
    false_support = [r for r in insuff if r["pred"] != "INSUFFICIENT"]
    return {
        "n": n,
        "verdict_accuracy": sum(r["verdict_ok"] for r in rows) / n,
        "verdict_macro_f1": macro_f1(rows),
        "strict_pass": sum(r["strict"] for r in rows) / n,
        "evidence_hit": sum(r["evidence_ok"] for r in ref) / max(1, len(ref)),
        "corrected_value_acc": sum(r["value_ok"] for r in refuted) / max(1, len(refuted)),
        # share of truly INSUFFICIENT claims on which the model committed to a verdict anyway
        "false_support_rate": len(false_support) / max(1, len(insuff)),
        "insufficient_n": len(insuff),
        "false_support_n": len(false_support),
        "per_type": {t: {"n": sum(1 for r in rows if r["claim_type"] == t),
                         "strict": sum(r["strict"] for r in rows if r["claim_type"] == t)}
                     for t in sorted(set(r["claim_type"] for r in rows))},
        "rows": rows,
    }


def _oracle_preds(claims: list[dict]) -> list[dict]:
    out = []
    for c in claims:
        evs = [_ev_list(c)][0]
        pev = [{"doc_id": e["doc_id"], "quote": e["quote"]} for e in evs]
        if c["verdict"] == "INSUFFICIENT":
            out.append({"id": c["id"], "verdict": "INSUFFICIENT", "corrected_value": None,
                        "corrected_unit": None, "evidence": []})
        elif c["verdict"] == "SUPPORTED":
            out.append({"id": c["id"], "verdict": "SUPPORTED", "corrected_value": None,
                        "corrected_unit": None, "evidence": pev})
        else:
            out.append({"id": c["id"], "verdict": "REFUTED", "corrected_value": c["corrected_value"],
                        "corrected_unit": c["corrected_unit"], "evidence": pev})
    return out


def _answer_only_preds(claims: list[dict]) -> list[dict]:
    preds = _oracle_preds(claims)
    for p in preds:
        p["evidence"] = []
    return preds


def _naive_preds(claims: list[dict]) -> list[dict]:
    return [{"id": c["id"], "verdict": "SUPPORTED", "corrected_value": None,
             "corrected_unit": None, "evidence": []} for c in claims]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preds", type=Path, help="predictions jsonl")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    docs = read_jsonl(OUT_DIR / "docs.jsonl")
    claims = read_jsonl(OUT_DIR / "claims.jsonl")
    golds = read_jsonl(OUT_DIR / "gold.jsonl")

    if args.self_test:
        for name, preds in (("oracle", _oracle_preds(claims)),
                            ("answer_only_no_evidence", _answer_only_preds(claims)),
                            ("naive_all_supported", _naive_preds(claims))):
            res = evaluate(preds, golds, docs)
            res.pop("rows")
            print(f"[{name}] n={res['n']} verdict_acc={res['verdict_accuracy']:.3f} "
                  f"macroF1={res['verdict_macro_f1']:.3f} strict={res['strict_pass']:.3f} "
                  f"ev_hit={res['evidence_hit']:.3f} corrected={res['corrected_value_acc']:.3f} "
                  f"false_support={res['false_support_rate']:.3f}")
            print("   per_type:", res["per_type"])
        return

    if not args.preds:
        raise SystemExit("pass --preds <file> or --self-test")
    preds = read_jsonl(args.preds)
    res = evaluate(preds, golds, docs)
    write_jsonl(OUT_DIR / "eval_rows.jsonl", res.pop("rows"))
    (OUT_DIR / "eval_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
