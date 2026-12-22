"""Generate a human review sheet for the smoke gold (eyeball check)."""
from __future__ import annotations

import json
import re

from .common import OUT_DIR, fmt_num, fmt_val, read_jsonl


def main() -> None:
    docs = {d["doc_id"]: d for d in read_jsonl(OUT_DIR / "docs.jsonl")}
    claims = read_jsonl(OUT_DIR / "claims.jsonl")
    report = json.loads((OUT_DIR / "report.json").read_text(encoding="utf-8"))

    lines = [
        "# ACA smoke gold 复核单", "",
        f"- 文档 {report['n_docs']} 份 ｜ 抽取事实 {report['n_facts']} 条 ｜ 主张 {report['n_claims']} 条 ｜ "
        f"自检 **{'全部通过' if report['ok'] else '有失败'}** ｜ 确定性：{report['determinism']}",
        f"- 三态分布：{report['verdicts']}",
        "",
    ]
    for c in claims:
        d = docs[c["doc_id"]]
        lines.append(f"## {c['id']} · {c['claim_type']} · {c['verdict']}")
        lines.append(f"- 主张：{c['claim']}")
        if c["verdict"] == "INSUFFICIENT":
            lines.append("- gold：档案中查无实据（`absent_patterns` 全部 0 命中）")
            lines.append(f"- 文档：{c['doc_id']}（{d['domain']}）")
            lines.append("")
            continue
        ev = c["evidence"]
        ctx = re.sub(r"\s+", " ", d["text"][max(0, ev["start"] - 80): ev["end"] + 80]).strip()
        if c["verdict"] == "SUPPORTED":
            lines.append(f"- gold：主张为真；证据 `{ev['doc_id']}` [{ev['start']}:{ev['end']}] `{ev['quote']}`")
        else:
            lines.append(
                f"- gold：证伪 → 正确值 **{fmt_val(c['corrected_value'], c['corrected_unit'])} {c['corrected_unit']}**；"
                f"证据 `{ev['doc_id']}` [{ev['start']}:{ev['end']}] `{ev['quote']}`"
            )
        lines.append(f"- 原文上下文：…{ctx}…")
        lines.append("")
    out = OUT_DIR / "gold_review.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote", out)
    # also print a compact eyeball table
    for c in claims:
        if c["verdict"] == "INSUFFICIENT":
            print(f"  {c['id']} U  {c['claim'][:46]}")
        else:
            d = docs[c["doc_id"]]
            ev = c["evidence"]
            ctx = re.sub(r"\s+", " ", d["text"][max(0, ev["start"] - 32): ev["end"] + 32])
            corr = "" if c["verdict"] == "SUPPORTED" else f" -> {fmt_val(c['corrected_value'], c['corrected_unit'])} {c['corrected_unit']}"
            print(f"  {c['id']} {c['claim_type']:<3} {c['claim'][:36]:<38}{corr:<26} | …{ctx[:90]}…")


if __name__ == "__main__":
    main()
