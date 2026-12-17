#!/usr/bin/env python
"""Aggregate all baseline/*.json runs into a comparison table for the report.

Usage:  python summarize_results.py
Prints a markdown table grouped by (harness, model, setting).
"""
from __future__ import annotations

import glob
import json
import os
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))


FINAL = {
    "result_sage_growthrate.json": ("oracle-retrieval", "growth_rate 12题"),
    "result_qwen_oracle51.json": ("oracle-retrieval", "全51题"),
    "result_qwen_noise20.json": ("oracle-retrieval+noise20", "全51题"),
    "result_qwen_agentic_anon.json": ("agentic检索·小库68文档(匿名)", "全51题"),
    "result_qwen_hard12_agentic.json": ("agentic检索·小库68文档", "难题12道"),
    "result_qwen_versionverdict_agentic.json": ("agentic检索·小库68文档", "版本裁决11道"),
    "result_sage_versionverdict_oracle.json": ("oracle-retrieval·小库", "版本裁决11道"),
    "result_big_lookup_probe.json": ("agentic检索·大库9711文档(证据聚集)", "lookup 2题"),
    "result_big_verdict_clustered3.json": ("agentic检索·大库9711文档(证据聚集)", "版本裁决3题"),
    "result_big_verdict_scatter11.json": ("agentic检索·大库9711文档(证据散布)", "版本裁决11题"),
    "result_big_verdict_scatter20.json": ("agentic检索·大库9711文档(证据散布)", "示范集20题"),
    "result_small_verdict_demo20_max22.json": ("agentic检索·小库68文档(匿名,22轮)", "示范集20题"),
    "result_small_verdict_demo20_max14.json": ("agentic检索·小库68文档(匿名,14轮)", "示范集20题"),
}


def classify(fn: str) -> str:
    base = os.path.basename(fn)
    if base in FINAL:
        return FINAL[base][0]
    if base.startswith("agentic_"):
        return "agentic (debug)"
    return "oracle-retrieval (debug)"


def main():
    rows = []
    for fn in sorted(glob.glob(os.path.join(HERE, "result_*.json"))):
        base = os.path.basename(fn)
        try:
            d = json.load(open(fn, encoding="utf-8"))
        except Exception:
            continue
        rows.append({
            "file": base,
            "harness": classify(fn),
            "model": d.get("model", "?"),
            "n": d.get("n", 0),
            "acc": d.get("acc", 0.0),
        })

    print("| 设置 | 模型 | 题数 | 准确率 |")
    print("|---|---|---:|---:|")
    for r in rows:
        print(f"| {r['harness']} | {r['model']} | {r['n']} | {r['acc']:.1%} |")

    print("\n最终实验矩阵（报告用）：")
    print("| 设置 | 模型 | 题数 | 准确率 | 文件 |")
    print("|---|---|---:|---:|---|")
    for r in rows:
        scope = FINAL.get(r["file"], ("", ""))[1]
        print(f"| {r['harness']} | {r['model']} | {r['n']} ({scope}) | {r['acc']:.1%} | {r['file']} |")


if __name__ == "__main__":
    main()
