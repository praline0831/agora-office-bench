"""Smoke-test rules for the ACA gold-construction pipeline.

Everything in this file is *rule input*: which real AGORA docs we use, which prose /
table patterns define a gold fact, and which claims we assemble from those facts.
No gold value is written here by hand: every value is derived from the document text
and replayed by verify_dataset.py.
"""
from __future__ import annotations

# The 5 real docs (flattened names in data/real_agora/docs/<prefix>_*.md).
SMOKE_DOCS = [
    {
        "prefix": "R06039",
        "doc_id": "doc_R06039",
        "domain": "Finance & Economics",
        "entity": "亨通光电",
        "language": "zh",
    },
    {
        "prefix": "R02538",
        "doc_id": "doc_R02538",
        "domain": "Finance & Economics",
        "entity": "全国",
        "language": "zh",
    },
    {
        "prefix": "R00611",
        "doc_id": "doc_R00611",
        "domain": "Law",
        "entity": "SSA",
        "language": "en",
    },
    {
        "prefix": "R08690",
        "doc_id": "doc_R08690",
        "domain": "Healthcare & Medicine",
        "entity": "negation detection literature",
        "language": "en",
    },
    {
        "prefix": "R02092",
        "doc_id": "doc_R02092",
        "domain": "Finance & Economics",
        "entity": "璞泰来",
        "language": "zh",
    },
]

# Prose facts: named group `v` is the printed number.  A rule must match at least once and
# every match must yield the same value (so a repeated sentence cannot hide a second value).
PROSE_RULES = [
    # ---- R06039 亨通光电 2024 三季报点评 ----
    {
        "doc_id": "doc_R06039", "name": "revenue_9m_2024",
        "metric": "营业收入", "entity": "亨通光电", "period": "2024年前三季度", "unit": "亿元",
        "pattern": r"前三季度实现营业收入\s*(?P<v>\d+(?:\.\d+)?)\s*亿元",
    },
    {
        "doc_id": "doc_R06039", "name": "net_profit_9m_2024",
        "metric": "归母净利润", "entity": "亨通光电", "period": "2024年前三季度", "unit": "亿元",
        "pattern": r"前三季度实现营业收入[^。]*?实现归母净利润\s*(?P<v>\d+(?:\.\d+)?)\s*亿元",
    },
    {
        "doc_id": "doc_R06039", "name": "revenue_q3_2024",
        "metric": "营业收入", "entity": "亨通光电", "period": "2024Q3", "unit": "亿元",
        "pattern": r"公司\s*Q3\s*单季度实现营业收入\s*(?P<v>\d+(?:\.\d+)?)\s*亿元",
    },
    # ---- R02538 风电行业周报 ----
    {
        "doc_id": "doc_R02538", "name": "wind_install_10m_2024",
        "metric": "风电新增装机", "entity": "全国", "period": "2024年1-10月", "unit": "GW",
        "pattern": r"2024 年 1-10 月我国风电新增装机\s*(?P<v>\d+(?:\.\d+)?)\s*GW",
    },
    {
        "doc_id": "doc_R02538", "name": "wind_install_oct_2024",
        "metric": "风电新增装机", "entity": "全国", "period": "2024年10月单月", "unit": "GW",
        "pattern": r"2024 年 10 月单月新增装机\s*(?P<v>\d+(?:\.\d+)?)\s*GW",
    },
    {
        "doc_id": "doc_R02538", "name": "wind_approval_nov_2024",
        "metric": "风电项目核准", "entity": "全国", "period": "2024年11月", "unit": "GW",
        "pattern": r"2024 年 11 月风电项目核准\s*(?P<v>\d+(?:\.\d+)?)\s*GW",
    },
    # ---- R00611 GAO report on SSA hearing appeals ----
    {
        "doc_id": "doc_R00611", "name": "average_wait_fy2017",
        "metric": "average wait for a hearing decision", "entity": "SSA", "period": "end of fiscal year 2017",
        "unit": "days",
        "pattern": r"waited, on average, (?P<v>\d+) days",
    },
    {
        "doc_id": "doc_R00611", "name": "average_wait_goal_fy2019",
        "metric": "average wait goal", "entity": "SSA", "period": "fiscal year 2019",
        "unit": "days",
        "pattern": r"drops to (?P<v>\d+) days for fiscal year 2019",
    },
    {
        "doc_id": "doc_R00611", "name": "appeals_processing_time_target",
        "metric": "target average appeals processing time", "entity": "SSA", "period": "long-term target",
        "unit": "days",
        "pattern": r"average appeals processing time of (?P<v>\d+) days by the end of fiscal year",
    },
    {
        "doc_id": "doc_R00611", "name": "worst_office_processing_time",
        "metric": "hearing office processing time", "entity": "some hearing offices", "period": "as reported",
        "unit": "days",
        "pattern": r"taking over (?P<v>\d+) days",
    },
    {
        "doc_id": "doc_R00611", "name": "transfer_share_fy2008",
        "metric": "share of dispositions transferred", "entity": "SSA", "period": "fiscal year 2008",
        "unit": "%",
        "pattern": r"increased from (?P<v>14) to 43 percent",
    },
    {
        "doc_id": "doc_R00611", "name": "transfer_share_fy2017",
        "metric": "share of dispositions transferred", "entity": "SSA", "period": "fiscal year 2017",
        "unit": "%",
        "pattern": r"increased from 14 to (?P<v>43) percent",
    },
    {
        "doc_id": "doc_R00611", "name": "aged_cases_goal_fy2017",
        "metric": "aged cases decided share", "entity": "SSA", "period": "fiscal year 2017 goal",
        "unit": "%",
        "pattern": r"goal is to decide (?P<v>97) percent of those cases",
    },
    {
        "doc_id": "doc_R00611", "name": "aged_cases_actual_fy2017",
        "metric": "aged cases decided share", "entity": "SSA", "period": "fiscal year 2017 actual",
        "unit": "%",
        "pattern": r"having decided (?P<v>96) percent of aged cases",
    },
    # ---- R02538 total approvals Jan-Nov 2024 (LaTeX-wrapped in the doc) ----
    {
        "doc_id": "doc_R02538", "name": "wind_approval_11m_2024",
        "metric": "风电项目核准", "entity": "全国", "period": "2024年1-11月", "unit": "GW",
        "pattern": r"2024 年 1-11 月国内风电项目共计核准\s*\$\{(?P<v>\d+(?:\.\d+)?)\}\\mathrm",
    },
]

# Table cells that a generic table parser cannot label correctly (record tables).  The
# anchor is a regex whose group `v` is the printed cell value.
CUSTOM_FACTS = [
    {
        "doc_id": "doc_R08690", "name": "elkin_year", "metric": "publication year",
        "entity": "negation detection literature", "period": "Elkin et al.", "unit": "year",
        "pattern": r"Elkin et al\.\[3\]</td><td>Rules-based</td><td>(?P<v>2005)</td>",
    },
    {
        "doc_id": "doc_R08690", "name": "zamaraeva_year", "metric": "publication year",
        "entity": "negation detection literature", "period": "Zamaraeva et al.", "unit": "year",
        "pattern": r"Zamaraeva et al\.\[17\]</td><td>Rules-based</td><td>(?P<v>2018)</td>",
    },
    {
        "doc_id": "doc_R08690", "name": "hammami_year", "metric": "publication year",
        "entity": "negation detection literature", "period": "Hammami", "unit": "year",
        "pattern": r"Hammami \[6\]</td><td>Rules-based</td><td>(?P<v>2021)</td>",
    },
]

# Claim specs.  kind:
#   T    - true claim, gold = the looked-up fact
#   E1   - value perturbation (`factor`), gold = the fact
#   E2   - period swap: claim states `claim_period`, value comes from `value_from_period`; gold = fact at claim_period
#   E2M  - metric swap: claim states `metric`, value comes from `value_from_metric`; gold = fact at metric
#   E3   - unit error: claim states `claim_unit`, gold fact keeps its real unit
#   U    - insufficient: nothing in the doc supports it
# `text` is the exact claim shown to the agent; builder asserts it is consistent with the spec.
CLAIM_SPECS = [
    # ---------------- R06039 亨通光电 ----------------
    {"id": "Q01", "doc_id": "doc_R06039", "kind": "T", "metric": "营业收入", "period": "2024年前三季度",
     "text": "亨通光电2024年前三季度营业收入为423.99亿元。"},
    {"id": "Q02", "doc_id": "doc_R06039", "kind": "E1", "metric": "营业收入", "period": "2024年前三季度",
     "factor": 1.15, "text": "亨通光电2024年前三季度营业收入为487.59亿元。"},
    {"id": "Q03", "doc_id": "doc_R06039", "kind": "E2", "metric": "营业收入",
     "claim_period": "2024Q3", "value_from_period": "2024年前三季度",
     "text": "亨通光电2024Q3营业收入为423.99亿元。"},
    {"id": "Q04", "doc_id": "doc_R06039", "kind": "E2M", "metric": "营业成本", "period": "2024E", "unit": "百万元",
     "value_from_metric": "营业收入", "value_from_period": "2024E",
     "text": "亨通光电2024E营业成本为54,933.72百万元。"},
    {"id": "Q05", "doc_id": "doc_R06039", "kind": "E3", "metric": "营业收入", "period": "2023", "unit": "百万元",
     "claim_unit": "万元", "text": "亨通光电2023年营业收入为47,621.74万元。"},
    {"id": "Q06", "doc_id": "doc_R06039", "kind": "U",
     "text": "亨通光电2024年第四季度营业收入为168.20亿元。",
     "absent_patterns": [r"第四季度", r"Q4", r"168\.20"]},
    # ---------------- R02538 风电行业周报 ----------------
    {"id": "Q07", "doc_id": "doc_R02538", "kind": "T", "metric": "风电新增装机", "period": "2024年1-10月",
     "text": "2024年1-10月我国风电新增装机为45.80GW。"},
    {"id": "Q08", "doc_id": "doc_R02538", "kind": "E1", "metric": "风电新增装机", "period": "2024年1-10月",
     "factor": 1.2, "text": "2024年1-10月我国风电新增装机为54.96GW。"},
    {"id": "Q09", "doc_id": "doc_R02538", "kind": "E2", "metric": "风电新增装机",
     "claim_period": "2024年10月单月", "value_from_period": "2024年1-10月",
     "text": "2024年10月单月我国风电新增装机为45.80GW。"},
    {"id": "Q10", "doc_id": "doc_R02538", "kind": "E3", "metric": "风电项目核准", "period": "2024年11月",
     "claim_unit": "MW", "text": "2024年11月我国风电项目核准规模为9.35MW。"},
    {"id": "Q11", "doc_id": "doc_R02538", "kind": "U",
     "text": "2024年12月我国风电项目核准规模为12.10GW。",
     "absent_patterns": [r"12\.10", r"12\s*月[^。]{0,16}风电项目核准"]},
    # ---------------- R00611 GAO report ----------------
    {"id": "Q12", "doc_id": "doc_R00611", "kind": "T", "metric": "average wait for a hearing decision",
     "period": "end of fiscal year 2017",
     "text": "At the end of fiscal year 2017, claimants waited an average of 605 days for a hearing decision."},
    {"id": "Q13", "doc_id": "doc_R00611", "kind": "E1", "metric": "average wait for a hearing decision",
     "period": "end of fiscal year 2017", "factor": 1.2,
     "text": "At the end of fiscal year 2017, claimants waited an average of 726 days for a hearing decision."},
    {"id": "Q14", "doc_id": "doc_R00611", "kind": "E3", "metric": "average wait for a hearing decision",
     "period": "end of fiscal year 2017", "claim_unit": "weeks",
     "text": "At the end of fiscal year 2017, claimants waited an average of 605 weeks for a hearing decision."},
    {"id": "Q15", "doc_id": "doc_R00611", "kind": "U",
     "text": "In fiscal year 2018, SSA completed 1,250,000 case transfers.",
     "absent_patterns": [r"1,250,000", r"1\.25 million"]},
    # ---------------- R08690 Healthcare (negation detection review) ----------------
    {"id": "Q16", "doc_id": "doc_R08690", "kind": "T", "metric": "publication year", "period": "Elkin et al.",
     "text": "Elkin et al.'s negation detection study was published in 2005."},
    {"id": "Q17", "doc_id": "doc_R08690", "kind": "E2", "metric": "publication year",
     "claim_period": "Zamaraeva et al.", "value_from_period": "Elkin et al.",
     "text": "Zamaraeva et al.'s negation detection study was published in 2005."},
    {"id": "Q18", "doc_id": "doc_R08690", "kind": "E1", "metric": "publication year", "period": "Hammami",
     "factor": 1.001, "text": "Hammami's negation detection study was published in 2023."},
    {"id": "Q19", "doc_id": "doc_R08690", "kind": "U",
     "text": "Mutalik et al.'s negation detection study was published in 2025.",
     "absent_patterns": [r"2025", r"Mutalik[^.]{0,80}2025"]},
    # ---------------- R02092 璞泰来 2024 一季报 ----------------
    {"id": "Q20", "doc_id": "doc_R02092", "kind": "T", "metric": "总资产", "period": "本报告期末", "unit": "元",
     "text": "璞泰来2024年第一季度报告期末总资产为41,878,726,309.58元。"},
    {"id": "Q21", "doc_id": "doc_R02092", "kind": "E1", "metric": "总资产", "period": "本报告期末", "unit": "元",
     "factor": 1.05, "text": "璞泰来2024年第一季度报告期末总资产为43,972,662,625.06元。"},
    {"id": "Q22", "doc_id": "doc_R02092", "kind": "E2M", "metric": "总资产", "period": "本报告期末", "unit": "元",
     "value_from_metric": "归属于上市公司股东的所有者权益", "value_from_period": "本报告期末",
     "text": "璞泰来2024年第一季度报告期末总资产为18,240,618,899.20元。"},
    {"id": "Q23", "doc_id": "doc_R02092", "kind": "U",
     "text": "璞泰来2024年第二季度营业收入为34.50亿元。",
     "absent_patterns": [r"第二季度", r"二季度", r"34\.50"]},
]
