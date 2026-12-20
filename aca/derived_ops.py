"""Derived-claim operators for the ACA hard pilot.

Every claim family starts from 2-5 REAL facts (operands) and asserts a value that
appears nowhere in the archive: it must be computed (growth, ratio, margin change,
residual, gap, span, mean gap ...).  Each family then spawns FinVerBench-style twins
(clean + perturbed), all sharing one template:
  T   clean    -> the computed value
  E1  value    -> computed value x ladder factor
  E2  formula  -> value produced by a plausible WRONG formula (same sentence)
  E2  binding  -> value produced from the previous period pair (wrong period)
  E3  magnitude-> computed value x10 / x100 (amount-like units only)
"""
from __future__ import annotations

from .rules import CLAIM_SPECS  # noqa: F401  (U specs reused by the generator)


# --------------------------------------------------------------------------- #
# operators: (vals, params) -> number
# --------------------------------------------------------------------------- #
def _growth(cur: float, prev: float) -> float:
    return (cur - prev) / abs(prev) * 100.0


def _gp(rev: float, cost: float) -> float:
    return rev - cost


def _margin(rev: float, cost: float) -> float:
    return (rev - cost) / rev * 100.0


OPS = {
    "growth": lambda v, p: _growth(v[p["cur"]], v[p["prev"]]),
    "growth_curden": lambda v, p: (v[p["cur"]] - v[p["prev"]]) / v[p["cur"]] * 100.0,
    "growth_gap": lambda v, p: _growth(v[p["a_cur"]], v[p["a_prev"]]) - _growth(v[p["b_cur"]], v[p["b_prev"]]),
    "gross_profit_growth": lambda v, p: _growth(_gp(v[p["rev_c"]], v[p["cost_c"]]),
                                                _gp(v[p["rev_p"]], v[p["cost_p"]])),
    "gp_rev_growth_gap": lambda v, p: (
        _growth(_gp(v[p["rev_c"]], v[p["cost_c"]]), _gp(v[p["rev_p"]], v[p["cost_p"]]))
        - _growth(v[p["rev_c"]], v[p["rev_p"]])),
    "margin": lambda v, p: _margin(v[p["rev"]], v[p["cost"]]),
    "margin_diff_pp": lambda v, p: _margin(v[p["rev_c"]], v[p["cost_c"]]) - _margin(v[p["rev_p"]], v[p["cost_p"]]),
    "ratio": lambda v, p: v[p["num"]] / v[p["den"]],
    "ratio_pct": lambda v, p: v[p["num"]] / v[p["den"]] * 100.0,
    "ratio_pct_excl": lambda v, p: v[p["num"]] / (v[p["den"]] - v[p["num"]]) * 100.0,
    "growth_curden_minus_rev": lambda v, p: (v[p["a_cur"]] - v[p["a_prev"]]) / v[p["a_cur"]] * 100.0
                                          - _growth(v[p["b_cur"]], v[p["b_prev"]]),
    "ratio_diff_pp": lambda v, p: (v[p["num_c"]] / v[p["den_c"]] - v[p["num_p"]] / v[p["den_p"]]) * 100.0,
    "sum_ratio_pct": lambda v, p: sum(v[k] for k in p["nums"]) / v[p["den"]] * 100.0,
    "diff": lambda v, p: v[p["a"]] - v[p["b"]],
    "sum": lambda v, p: v[p["a"]] + v[p["b"]],
    "leverage_diff_pp": lambda v, p: (
        (v[p["ta_c"]] - v[p["eq_c"]]) / v[p["ta_c"]]
        - (v[p["ta_p"]] - v[p["eq_p"]]) / v[p["ta_p"]]) * 100.0,
    "leverage_liab_change_wrong": lambda v, p: (
        ((v[p["ta_c"]] - v[p["eq_c"]]) - (v[p["ta_p"]] - v[p["eq_p"]])) / v[p["ta_p"]]) * 100.0,
    "gross_profit_drop_m": lambda v, p: (
        _gp(v[p["rev_p"]], v[p["cost_p"]]) - _gp(v[p["rev_c"]], v[p["cost_c"]])) / 1_000_000,
    "cost_drop_m": lambda v, p: (v[p["cost_p"]] - v[p["cost_c"]]) / 1_000_000,
    "years_gap": lambda v, p: v[p["late"]] - v[p["early"]],
    "years_gap_inclusive": lambda v, p: v[p["late"]] - v[p["early"]] + 1,
    "years_span": lambda v, p: max(v[k] for k in p["vars"]) - min(v[k] for k in p["vars"]),
    "years_span_inclusive": lambda v, p: max(v[k] for k in p["vars"]) - min(v[k] for k in p["vars"]) + 1,
    "years_mean_gap": lambda v, p: (max(v[k] for k in p["vars"]) - min(v[k] for k in p["vars"])) / (len(p["vars"]) - 1),
    "years_mean_gap_wrong": lambda v, p: (max(v[k] for k in p["vars"]) - min(v[k] for k in p["vars"])) / len(p["vars"]),
    "oct_vs_monthly_avg": lambda v, p: v["oct"] / ((v["cum10"] - v["oct"]) / 9.0),
    "oct_vs_cum_avg": lambda v, p: v["oct"] / (v["cum10"] / 10.0),
}

MAGNITUDE_UNITS = {"GW", "百万元", "天"}


# --------------------------------------------------------------------------- #
# helpers used by generator / verifier
# --------------------------------------------------------------------------- #
def fmt_value(v: float, decimals: int, unit: str) -> str:
    num = f"{v:,.{decimals}f}"
    return f"{num}{unit}"


def fnum(v: float, decimals: int) -> str:
    return f"{v:,.{decimals}f}"


def I(var: str, metric: str, period: str, unit: str) -> tuple:
    return (var, metric, period, unit)


def F(key: str, doc_id: str, *, unit: str, decimals: int, inputs: list[tuple],
      evidence_vars: list[str], op: str, params: dict, text, metric: str, period: str,
      alts: list[dict] | None = None, magnitude: bool = False) -> dict:
    return {
        "key": key, "doc_id": doc_id, "unit": unit, "decimals": decimals,
        "inputs": inputs, "evidence_vars": evidence_vars, "op": op, "params": params,
        "text": text, "metric": metric, "period": period, "alts": alts or [], "magnitude": magnitude,
    }


# --------------------------------------------------------------------------- #
# families (20 families across the 5 real docs)
# --------------------------------------------------------------------------- #
FAMILIES: list[dict] = [
    # ======================= R06039 亨通光电 ======================= #
    F("r06039_gross_profit_growth", "doc_R06039", unit="%", decimals=2,
      inputs=[I("rev22", "营业收入", "2022", "百万元"), I("rev23", "营业收入", "2023", "百万元"),
              I("rev24", "营业收入", "2024E", "百万元"), I("cost22", "营业成本", "2022", "百万元"),
              I("cost23", "营业成本", "2023", "百万元"), I("cost24", "营业成本", "2024E", "百万元")],
      evidence_vars=["rev24", "cost24", "rev23", "cost23"],
      op="gross_profit_growth",
      params={"rev_c": "rev24", "cost_c": "cost24", "rev_p": "rev23", "cost_p": "cost23"},
      text=lambda v, s: f"亨通光电2024E毛利润较2023年增长约{s}。",
      metric="毛利润同比增速", period="2024E vs 2023",
      alts=[
          {"subtype": "formula", "op": "growth", "params": {"cur": "rev24", "prev": "rev23"}},
          {"subtype": "binding_period", "op": "gross_profit_growth",
           "params": {"rev_c": "rev23", "cost_c": "cost23", "rev_p": "rev22", "cost_p": "cost22"}},
      ]),
    F("r06039_rd_ratio_change", "doc_R06039", unit="个百分点", decimals=2,
      inputs=[I("rd23", "研发费用", "2023", "百万元"), I("rd24", "研发费用", "2024E", "百万元"),
              I("rev23", "营业收入", "2023", "百万元"), I("rev24", "营业收入", "2024E", "百万元")],
      evidence_vars=["rd24", "rev24", "rd23", "rev23"],
      op="ratio_diff_pp", params={"num_c": "rd24", "den_c": "rev24", "num_p": "rd23", "den_p": "rev23"},
      text=lambda v, s: f"亨通光电2024E研发费用率较2023年的差约为{s}。",
      metric="研发费用率变化", period="2024E vs 2023",
      alts=[{"subtype": "formula", "op": "growth", "params": {"cur": "rd24", "prev": "rd23"}}]),
    F("r06039_period_expense_ratio", "doc_R06039", unit="%", decimals=2,
      inputs=[I("sell24", "销售费用", "2024E", "百万元"), I("admin24", "管理费用", "2024E", "百万元"),
              I("rd24", "研发费用", "2024E", "百万元"), I("fin24", "财务费用", "2024E", "百万元"),
              I("rev24", "营业收入", "2024E", "百万元")],
      evidence_vars=["sell24", "admin24", "rd24", "fin24", "rev24"],
      op="sum_ratio_pct", params={"nums": ["sell24", "admin24", "rd24", "fin24"], "den": "rev24"},
      text=lambda v, s: f"亨通光电2024E销售、管理、研发及财务四项费用合计占营业收入约{s}。",
      metric="四项期间费用率", period="2024E",
      alts=[{"subtype": "formula", "op": "sum_ratio_pct",
             "params": {"nums": ["sell24", "admin24", "fin24"], "den": "rev24"}}]),
    F("r06039_gp_vs_rev_growth_gap", "doc_R06039", unit="个百分点", decimals=2,
      inputs=[I("rev23", "营业收入", "2023", "百万元"), I("rev24", "营业收入", "2024E", "百万元"),
              I("cost23", "营业成本", "2023", "百万元"), I("cost24", "营业成本", "2024E", "百万元")],
      evidence_vars=["rev24", "cost24", "rev23", "cost23"],
      op="gp_rev_growth_gap",
      params={"rev_c": "rev24", "cost_c": "cost24", "rev_p": "rev23", "cost_p": "cost23"},
      text=lambda v, s: f"亨通光电2024E毛利润增速与营业收入增速之差约为{s}。",
      metric="毛利润与营收增速差", period="2024E",
      alts=[{"subtype": "formula", "op": "margin_diff_pp",
             "params": {"rev_c": "rev24", "cost_c": "cost24", "rev_p": "rev23", "cost_p": "cost23"}}]),
    F("r06039_profit_growth_gap", "doc_R06039", unit="个百分点", decimals=2,
      inputs=[I("np22", "归属母公司净利润", "2022", "百万元"), I("np23", "归属母公司净利润", "2023", "百万元"),
              I("np24", "归属母公司净利润", "2024E", "百万元"),
              I("rev22", "营业收入", "2022", "百万元"), I("rev23", "营业收入", "2023", "百万元"),
              I("rev24", "营业收入", "2024E", "百万元")],
      evidence_vars=["np24", "np23", "rev24", "rev23"],
      op="growth_gap",
      params={"a_cur": "np24", "a_prev": "np23", "b_cur": "rev24", "b_prev": "rev23"},
      text=lambda v, s: f"亨通光电2024E归母净利润增速与营业收入增速之差约为{s}。",
      metric="归母净利润与营收增速差", period="2024E",
      alts=[
          {"subtype": "formula", "op": "growth_curden_minus_rev",
           "params": {"a_cur": "np24", "a_prev": "np23", "b_cur": "rev24", "b_prev": "rev23"}},
          {"subtype": "binding_period", "op": "growth_gap",
           "params": {"a_cur": "np23", "a_prev": "np22", "b_cur": "rev23", "b_prev": "rev22"}},
      ]),
    # ======================= R02092 璞泰来 ======================= #
    F("r02092_leverage_diff", "doc_R02092", unit="个百分点", decimals=2,
      inputs=[I("ta_c", "总资产", "本报告期末", "元"), I("eq_c", "归属于上市公司股东的所有者权益", "本报告期末", "元"),
              I("ta_p", "总资产", "上年度末", "元"), I("eq_p", "归属于上市公司股东的所有者权益", "上年度末", "元")],
      evidence_vars=["ta_c", "eq_c", "ta_p", "eq_p"],
      op="leverage_diff_pp", params={"ta_c": "ta_c", "eq_c": "eq_c", "ta_p": "ta_p", "eq_p": "eq_p"},
      text=lambda v, s: f"璞泰来2024年3月末资产负债率与上年度末的差约为{s}。",
      metric="资产负债率变化", period="2024Q1末 vs 上年度末",
      alts=[{"subtype": "formula", "op": "leverage_liab_change_wrong",
             "params": {"ta_c": "ta_c", "eq_c": "eq_c", "ta_p": "ta_p", "eq_p": "eq_p"}}]),
    F("r02092_margin_diff", "doc_R02092", unit="个百分点", decimals=2,
      inputs=[I("rev24", "营业总收入", "2024年第一季度", "元"), I("cost24", "营业成本", "2024年第一季度", "元"),
              I("rev23", "营业总收入", "2023年第一季度", "元"), I("cost23", "营业成本", "2023年第一季度", "元")],
      evidence_vars=["rev24", "cost24", "rev23", "cost23"],
      op="margin_diff_pp", params={"rev_c": "rev24", "cost_c": "cost24", "rev_p": "rev23", "cost_p": "cost23"},
      text=lambda v, s: f"璞泰来2024年第一季度毛利率较上年同期的差约为{s}。",
      metric="毛利率同比变化", period="2024Q1 vs 2023Q1",
      alts=[{"subtype": "formula", "op": "gross_profit_growth",
             "params": {"rev_c": "rev24", "cost_c": "cost24", "rev_p": "rev23", "cost_p": "cost23"}}]),
    F("r02092_rev_cost_growth_gap", "doc_R02092", unit="个百分点", decimals=2,
      inputs=[I("rev24", "营业总收入", "2024年第一季度", "元"), I("rev23", "营业总收入", "2023年第一季度", "元"),
              I("cost24", "营业成本", "2024年第一季度", "元"), I("cost23", "营业成本", "2023年第一季度", "元")],
      evidence_vars=["rev24", "rev23", "cost24", "cost23"],
      op="growth_gap", params={"a_cur": "rev24", "a_prev": "rev23", "b_cur": "cost24", "b_prev": "cost23"},
      text=lambda v, s: f"璞泰来2024年第一季度营业总收入增速与营业成本增速之差约为{s}。",
      metric="营收与营业成本增速差", period="2024Q1 vs 2023Q1",
      alts=[{"subtype": "formula", "op": "gp_rev_growth_gap",
             "params": {"rev_c": "rev24", "cost_c": "cost24", "rev_p": "rev23", "cost_p": "cost23"}}]),
    F("r02092_gross_profit_drop", "doc_R02092", unit="百万元", decimals=2,
      inputs=[I("rev24", "营业总收入", "2024年第一季度", "元"), I("cost24", "营业成本", "2024年第一季度", "元"),
              I("rev23", "营业总收入", "2023年第一季度", "元"), I("cost23", "营业成本", "2023年第一季度", "元")],
      evidence_vars=["rev24", "cost24", "rev23", "cost23"],
      op="gross_profit_drop_m", params={"rev_c": "rev24", "cost_c": "cost24", "rev_p": "rev23", "cost_p": "cost23"},
      text=lambda v, s: f"璞泰来2024年第一季度毛利润较上年同期减少约{s}。",
      metric="毛利润同比减少额", period="2024Q1 vs 2023Q1",
      alts=[{"subtype": "formula", "op": "cost_drop_m", "params": {"cost_c": "cost24", "cost_p": "cost23"}}],
      magnitude=True),
    # ======================= R02538 风电行业周报 ======================= #
    F("r02538_jan_sep_install", "doc_R02538", unit="GW", decimals=2,
      inputs=[I("cum10", "风电新增装机", "2024年1-10月", "GW"), I("oct", "风电新增装机", "2024年10月单月", "GW")],
      evidence_vars=["cum10", "oct"],
      op="diff", params={"a": "cum10", "b": "oct"},
      text=lambda v, s: f"2024年1-9月我国风电新增装机约为{s}。",
      metric="1-9月风电新增装机", period="2024年1-9月",
      alts=[{"subtype": "formula", "op": "sum", "params": {"a": "cum10", "b": "oct"}}],
      magnitude=True),
    F("r02538_oct_share", "doc_R02538", unit="%", decimals=2,
      inputs=[I("cum10", "风电新增装机", "2024年1-10月", "GW"), I("oct", "风电新增装机", "2024年10月单月", "GW")],
      evidence_vars=["cum10", "oct"],
      op="ratio_pct", params={"num": "oct", "den": "cum10"},
      text=lambda v, s: f"2024年10月单月风电新增装机约占1-10月累计新增装机的{s}。",
      metric="10月单月占累计比重", period="2024年10月 / 1-10月",
      alts=[{"subtype": "formula", "op": "ratio_pct_excl", "params": {"num": "oct", "den": "cum10"}}]),
    F("r02538_oct_vs_monthly_avg", "doc_R02538", unit="倍", decimals=2,
      inputs=[I("cum10", "风电新增装机", "2024年1-10月", "GW"), I("oct", "风电新增装机", "2024年10月单月", "GW")],
      evidence_vars=["cum10", "oct"],
      op="oct_vs_monthly_avg", params={},
      text=lambda v, s: f"2024年10月单月风电新增装机约为1-9月月均新增装机的{s}。",
      metric="10月单月相对1-9月月均倍数", period="2024年10月 vs 1-9月",
      alts=[{"subtype": "formula", "op": "oct_vs_cum_avg", "params": {}}]),
    F("r02538_nov_approval_share", "doc_R02538", unit="%", decimals=2,
      inputs=[I("nov", "风电项目核准", "2024年11月", "GW"), I("cum11", "风电项目核准", "2024年1-11月", "GW")],
      evidence_vars=["nov", "cum11"],
      op="ratio_pct", params={"num": "nov", "den": "cum11"},
      text=lambda v, s: f"2024年11月我国风电项目核准规模约占1-11月累计核准规模的{s}。",
      metric="11月核准占1-11月比重", period="2024年11月 / 1-11月",
      alts=[{"subtype": "formula", "op": "ratio_pct_excl", "params": {"num": "nov", "den": "cum11"}}]),
    # ======================= R08690 否定检测综述 ======================= #
    F("r08690_span", "doc_R08690", unit="年", decimals=0,
      inputs=[I("e", "publication year", "Elkin et al.", "year"), I("z", "publication year", "Zamaraeva et al.", "year"),
              I("h", "publication year", "Hammami", "year")],
      evidence_vars=["e", "z", "h"],
      op="years_span", params={"vars": ["e", "z", "h"]},
      text=lambda v, s: f"Elkin、Zamaraeva 与 Hammami 三项基于规则（Rules-based）的研究，发表年份跨度约为{s}。",
      metric="rules-based 研究年份跨度", period="Elkin 2005 – Hammami 2021",
      alts=[{"subtype": "formula", "op": "years_span_inclusive", "params": {"vars": ["e", "z", "h"]}}]),
    F("r08690_gap_elkin_zamaraeva", "doc_R08690", unit="年", decimals=0,
      inputs=[I("e", "publication year", "Elkin et al.", "year"), I("z", "publication year", "Zamaraeva et al.", "year")],
      evidence_vars=["e", "z"],
      op="years_gap", params={"late": "z", "early": "e"},
      text=lambda v, s: f"Zamaraeva et al. 的研究比 Elkin et al. 晚发表约{s}。",
      metric="Zamaraeva 与 Elkin 发表间隔", period="2018 vs 2005",
      alts=[{"subtype": "formula", "op": "years_gap_inclusive", "params": {"late": "z", "early": "e"}}]),
    F("r08690_mean_gap", "doc_R08690", unit="年", decimals=1,
      inputs=[I("e", "publication year", "Elkin et al.", "year"), I("z", "publication year", "Zamaraeva et al.", "year"),
              I("h", "publication year", "Hammami", "year")],
      evidence_vars=["e", "z", "h"],
      op="years_mean_gap", params={"vars": ["e", "z", "h"]},
      text=lambda v, s: f"Elkin、Zamaraeva 与 Hammami 三项基于规则（Rules-based）的研究，相邻两项的平均发表间隔约为{s}。",
      metric="rules-based 研究平均发表间隔", period="2005–2021",
      alts=[{"subtype": "formula", "op": "years_mean_gap_wrong", "params": {"vars": ["e", "z", "h"]}}]),
    # ======================= R00611 GAO report ======================= #
    F("r00611_gap_to_fy2019_goal", "doc_R00611", unit="天", decimals=0,
      inputs=[I("actual", "average wait for a hearing decision", "end of fiscal year 2017", "days"),
              I("goal", "average wait goal", "fiscal year 2019", "days"),
              I("target", "target average appeals processing time", "long-term target", "days")],
      evidence_vars=["actual", "goal"],
      op="diff", params={"a": "actual", "b": "goal"},
      text=lambda v, s: f"SSA 要把平均审理时间从2017财年的实际水平降到2019财年目标，需缩短约{s}。",
      metric="距2019财年目标的缩短天数", period="2017 actual vs 2019 goal",
      alts=[{"subtype": "formula", "op": "diff", "params": {"a": "actual", "b": "target"}}]),
    F("r00611_worst_office_gap_vs_avg", "doc_R00611", unit="天", decimals=0,
      inputs=[I("worst", "hearing office processing time", "as reported", "days"),
              I("actual", "average wait for a hearing decision", "end of fiscal year 2017", "days"),
              I("goal", "average wait goal", "fiscal year 2019", "days")],
      evidence_vars=["worst", "actual"],
      op="diff", params={"a": "worst", "b": "actual"},
      text=lambda v, s: f"审理时间最长的部分听证办公室，比2017财年全国平均等待时间多约{s}。",
      metric="最长听证办公室与全国平均差", period="as reported vs FY2017",
      alts=[{"subtype": "formula", "op": "diff", "params": {"a": "worst", "b": "goal"}}]),
    F("r00611_transfer_share_increase", "doc_R00611", unit="个百分点", decimals=1,
      inputs=[I("s08", "share of dispositions transferred", "fiscal year 2008", "%"),
              I("s17", "share of dispositions transferred", "fiscal year 2017", "%")],
      evidence_vars=["s08", "s17"],
      op="diff", params={"a": "s17", "b": "s08"},
      text=lambda v, s: f"2008至2017财年，转移案件占已处理案件的比例上升约{s}。",
      metric="转移案件占比变化", period="FY2008 → FY2017",
      alts=[{"subtype": "formula", "op": "growth", "params": {"cur": "s17", "prev": "s08"}}]),
    F("r00611_actual_vs_target_ratio", "doc_R00611", unit="倍", decimals=2,
      inputs=[I("actual", "average wait for a hearing decision", "end of fiscal year 2017", "days"),
              I("goal", "target average appeals processing time", "long-term target", "days"),
              I("goal19", "average wait goal", "fiscal year 2019", "days")],
      evidence_vars=["actual", "goal"],
      op="ratio", params={"num": "actual", "den": "goal"},
      text=lambda v, s: f"2017财年平均等待时间约为SSA长期审理目标的{s}。",
      metric="2017平均等待 / 长期目标", period="2017 vs long-term target",
      alts=[{"subtype": "formula", "op": "ratio", "params": {"num": "actual", "den": "goal19"}}]),
]
