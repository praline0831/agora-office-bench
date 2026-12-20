"""Shared constants and small helpers for chain synthesis (single- and cross-doc)."""
from __future__ import annotations

import re
from collections import defaultdict

from .periods import canon_period, disp_period

MONEY_UNITS = {"百万元", "元", "亿元", "万元"}
GROUP_PATTERNS = [(r"费用$", "费用")]
UNITS_OK = {"%", "百万元", "元", "亿元", "万元", "千元", "GW", "MW", "人", "万人", "天", "年",
            "个", "家", "股", "倍", "亿票", "美元", "亿人民币", "万欧元", "百万美元", "港元"}
ACCOUNTING_METRIC = re.compile(
    r"(收入|成本|费用|利润|损益|资产|负债|权益|现金|毛利|净利|EBITDA|EBIT|每股|股本|市值|价格|存货|应收|应付|"
    r"预付|预收|合同|投资|折旧|摊销|税|研发|销售|管理|财务|装机|核准|year|share|wait|asset|revenue|cost|"
    r"expense|income|profit|debt|equity|cash|margin)", re.I)
DENOM_RE = re.compile(
    r"^(?:营业总?收入|营业收入|营业总成本|营业成本|利润总额|净利润|归属于?母公司.*净利润|总资产|资产总计|"
    r"所有者权益|经营活动.*现金流量净额|EBITDA|EBIT|毛利)")
# exact denominators for ratio-type claims (avoid prefix matches like 营业收入增长率)
RATIO_DEN_RE = re.compile(
    r"^(?:营业总?收入|营业收入|营业总成本|营业成本|利润总额|净利润|"
    r"归属于?(?:上市公司|母公司)(?:股东)?的?净利润|归属母公司净利润|归属于母公司净利润|"
    r"总资产|资产总计|所有者权益合计|归属于?(?:上市公司|母公司)(?:股东)?(?:的)?权益|股东权益合计|"
    r"经营活动产生的现金流量净额|EBIT|EBITDA|毛利|毛利润)$")
CORE_METRIC_RE = re.compile(
    r"^(?:营业总?收入|营业收入|营业总成本|营业成本|利润总额|净利润|"
    r"归属于?(?:上市公司|母公司)(?:股东)?的?净利润|归属母公司净利润|归属于母公司净利润|"
    r"总资产|资产总计|所有者权益合计|归属于?(?:上市公司|母公司)(?:股东)?(?:的)?权益|"
    r"股东权益合计|经营活动产生的现金流量净额|EBIT|EBITDA|毛利|毛利润)$")
X3_DEN_RE = re.compile(
    r"^(?:营业总?收入|营业收入|营业总成本|营业成本|利润总额|净利润|"
    r"归属于?(?:上市公司|母公司)(?:股东)?的?净利润|归属母公司净利润|归属于母公司净利润|"
    r"总资产|资产总计|所有者权益合计|股东权益合计)$")
RATIO_METRIC_BAN = re.compile(
    r"(?:增长率|增速|增幅|降幅|占比|比重|比例|变动|同比|环比|周转率|收益率|报酬率|每股|股息|"
    r"市盈率|市净率|Margin|growth|ratio|change|yoy|qoq|per share|yield)", re.I)
PERIOD_STD = re.compile(
    r"^(?:(?:19|20)\d{2}(?:E|年度|年)?|(?:19|20)\d{2}年?第[一二三四]季度|(?:19|20)\d{2}Q[1-4])$")
YEARISH = re.compile(r"^(?:19|20)\d{2}(?:E|年度)?$")
GENERIC_ENTITY = re.compile(
    r"^(?:foreword|preface|contents|index|disposal|general information|trademarks|"
    r"第[一二三四五六七八九十百]+[条章节]|新规背景|摘要|目录|释义|声明|重要提示|重大事项提示|"
    r"\d{4}\s*年.?度?报告|.*报告期?$)", re.I)
BAD_LABEL = re.compile(
    r"^(?:内容|目录|重要|【|[（(]|问题|第|附件|附录|附表|释义|声明|本次|发行|保荐|律师|会计师|审计|评估|"
    r"风险|前言|引言|摘要|概述|公司简介|基本|主要|合并|母公司|资产负债表|利润表|现金流量表|所有者权益变动表|"
    r"财务报表|关于|因此|综上|招股|募集|上市|问询|回复|反馈|落实|审核|核查|尽调|重大|特别|一般|"
    r"[一二三四五六七八九十]+、|\d+[、.)）]|i\.|ii\.|iii\.|section|table of contents|appendix|part\s+[ivx]+|chapter|"
    r"核心观点|报告摘要|摘要|概览|导读|编者按|卷首语)")
ALLOWED_T6_UNITS = {"%", "百万元", "元", "亿元", "万元", "千元", "GW", "MW", "亿票", "万人", "人", "天", "年",
                    "days", "years", "亿美元", "港元"}


def metric_ok(m: str) -> bool:
    if not m or len(m) > 40 or "单位" in m:
        return False
    if re.match(r"^(?:减|其中|加|[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|\d+[、.]|其他$)", m):
        return False
    return bool(ACCOUNTING_METRIC.search(m))


def metric_ok_generic(m: str) -> bool:
    if not m or len(m) > 24 or "单位" in m or "(" in m or "（" in m:
        return False
    if re.search(r"<|>|</|http|www\.", m) or len(re.findall(r"[A-Za-z]", m)) > 28:
        return False
    if not re.search(r"[A-Za-z\u4e00-\u9fff]", m):
        return False
    if re.match(r"^(?:合计|小计|总计|其他|其中|减|加|不符|不适用|无|N/?A|项目|序号|备注|说明|目录|页码)", m, re.I):
        return False
    if re.match(r"^(?:平均数|平均值|中位数|数值|数量|金额)$", m):
        return False
    if re.match(r"^[（(]?[一二三四五六七八九十]+[）)、.．]", m) or re.match(r"^\d+[、.]", m):
        return False
    return True


def ratio_metric_ok(m: str) -> bool:
    return metric_ok(m) and not RATIO_METRIC_BAN.search(m)


def label_ok(label: str) -> bool:
    label = (label or "").strip()
    if len(label) < 4 or len(label) > 42:
        return False
    if GENERIC_ENTITY.match(label) or BAD_LABEL.match(label):
        return False
    if any(w in label for w in ("目录", "风险揭示", "发行概况", "内容摘要", "声明", "释义", "公司债券", "募集说明书",
                                "报告摘要", "核心观点")):
        return False
    return True


def display_unit(unit: str, lang: str) -> str:
    if lang == "en":
        return {"个百分点": "percentage points", "days": "days", "years": "years", "倍": "times"}.get(unit, unit)
    return {"days": "天", "years": "年"}.get(unit, unit)


def _phrase_present(text: str, num: str, disp_unit: str) -> bool:
    nums = {num, num.replace(",", "")}
    for v in nums:
        for sep in ("", " "):
            if re.search(r"(?<![\d.,])" + re.escape(v) + re.escape(sep) + re.escape(disp_unit) + r"(?!\w)", text):
                return True
    return False


def tables(fg):
    """(doc, table_idx) -> {metric: {period: fact}} for table facts with canonical periods."""
    tabs = defaultdict(lambda: defaultdict(dict))
    for f in fg.facts:
        if f.get("source") != "table" or f.get("table_idx") is None or not f.get("unit"):
            continue
        if canon_period(f.get("period") or "") is None:
            continue
        tabs[(f["doc_id"], f["table_idx"])][f["metric"]][f["period"]] = f
    return tabs


def make_family(doc, tmpl, unit, metric_label, period_label, text_template, program, alt_expr,
                uses_entity=False, check_doc_ids=None):
    return {
        "key": "", "doc_id": doc["doc_id"], "template": tmpl, "unit": unit,
        "lang": doc["language"], "disp_unit": display_unit(unit, doc["language"]),
        "decimals": 0 if unit in ("days", "years") else 2,
        "metric": metric_label, "period": period_label, "text_template": text_template,
        "program": program, "alt_expr": alt_expr, "uses_entity": uses_entity,
        "check_doc_ids": check_doc_ids,
    }
