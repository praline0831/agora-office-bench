"""Shared helpers for the ACA smoke pipeline (deterministic, no model calls)."""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SMOKE_DOCS_DIR = ROOT / "data" / "real_agora" / "docs"
OUT_DIR = Path(os.environ.get("ACA_OUT_DIR") or (ROOT / "data" / "aca_v3")).resolve()
SNAPSHOT_ID = "aca-smoke-v1"

UNIT_TOKEN = (
    r"(?:元/股|元/吨|百万元|千万元|百万元|万元|亿元|千元|百万股|万股|千股|百分点|"
    r"GW|MW|kW|GWh|MWh|kWh|%|％|元|股|户|人|天|年|倍|台|套|项|个|吨|份|家|只|条|次|页|月|日)"
)
ALLOWED_SUFFIX = re.compile(
    r"^(?:元/股|元/吨|百万元|万元|亿元|千元|百万股|万股|千股|百分点|GW|MW|kW|GWh|MWh|kWh|%|元|股|户|人|天|年|倍|台|套|项|个|吨|份|家|只|条|次|页)$"
)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def clean_cell(raw: str) -> str:
    t = re.sub(r"<[^>]+>", " ", raw)
    t = html_lib.unescape(t).replace("\xa0", " ").replace("−", "-").replace("（", "(").replace("）", ")")
    return re.sub(r"\s+", " ", t).strip()


def norm_unit(u: str | None) -> str:
    if u is None:
        return ""
    u = u.strip().replace("％", "%")
    return u


CANON_UNITS = {
    "%", "百万元", "千万元", "万元", "亿元", "元", "千元", "GW", "MW", "kW", "GWh", "MWh", "kWh",
    "亿美元", "万美元", "百万美元", "美元", "亿欧元", "万欧元", "百万欧元", "欧元",
    "港元", "万港元", "百万港元", "亿港元", "亿人民币",
    "人", "万人", "个", "家", "台", "套", "辆", "艘", "架", "吨", "万吨", "千吨", "亿吨",
    "股", "万股", "亿股", "亿票", "倍", "天", "年", "月", "日", "次", "户", "支", "份",
    "万份", "亿份", "平方米", "万平方米",
}


def canon_unit(u: str | None) -> str:
    """Normalise a table unit label to a canonical unit, or '' if not a clean unit."""
    if u is None:
        return ""
    u = clean_cell(str(u))
    u = u.replace("％", "%").replace("／", "/").replace(" ", "")
    u = u.strip("()（）[]【】:：,，;；。、")
    if u.startswith("单位"):
        u = u[2:].lstrip(":：")
    if u.startswith("元币种"):
        return "元"
    u = u.replace("人民币", "")
    u = u.strip("()（）[]【】:：,，;；。、")
    alias = {"百万": "百万元", "千万": "千万元", "万": "万元", "亿": "亿元"}
    u = alias.get(u, u)
    return u if u in CANON_UNITS else ""


def parse_number(text: str) -> tuple[float, bool] | None:
    """Parse a pure numeric cell (optionally % / accounting negative / currency prefix)."""
    t = clean_cell(text).strip()
    if not t or t in {"-", "—", "–", "/", "N/A", "不适用", "无"}:
        return None
    neg = False
    if t.startswith("(") and t.endswith(")"):
        neg, t = True, t[1:-1].strip()
    if t.startswith("-"):
        neg, t = (not neg), t[1:].strip()
    pct = False
    if t.endswith("%"):
        pct, t = True, t[:-1].strip()
    t = t.lstrip("$￥¥€£").replace(" ", "")
    if "," in t:
        # OCR sometimes turns the decimal point into a comma ("8,316,37", "30,47").
        # A thousands separator must have exactly 3 digits after each comma, so a final
        # group of 1-2 digits can only be a decimal fraction -> treat that comma as '.'.
        if re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+),\d{1,2}", t):
            head, frac = t.rsplit(",", 1)
            t = head.replace(",", "") + "." + frac
        else:
            t = t.replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", t):
        return None
    v = float(t)
    return (-v if neg else v), pct


def parse_cell(raw: str) -> tuple[float, str] | None:
    """Parse a table value cell -> (value, suffix_unit) or None."""
    t = clean_cell(raw).strip()
    if not t:
        return None
    r = parse_number(t)
    if r is not None:
        v, pct = r
        return v, ("%" if pct else "")
    # number + a short unit suffix, e.g. "17.03 元", "1.01GW"
    m = re.match(r"^(?P<num>[（(]?[-−]?\s*[\d, ]+(?:\.\d+)?\s*[)）]?\s*[%％]?)\s*(?P<unit>[A-Za-z元角分万亿千百十股户人天年倍台套项个吨份家只条次页/]+)$", t)
    if not m:
        return None
    r = parse_number(m.group("num"))
    unit = norm_unit(m.group("unit"))
    if r is None or (unit and not ALLOWED_SUFFIX.match(unit)):
        return None
    v, pct = r
    return v, ("%" if pct else unit)


def unit_from_parens(label: str) -> tuple[str, str]:
    """'A 股总股本(百万股)' -> ('A 股总股本', '百万股'); no canonical parenthesised unit -> (label, '')."""
    m = re.search(r"\s*[（(]\s*([^()（）]{1,16})\s*[)）]\s*$", label)
    if m:
        cand = canon_unit(m.group(1))
        if cand in CANON_UNITS:
            return label[: m.start()].strip(), cand
    return label.strip(), ""


def find_doc_file(prefix: str) -> Path:
    matches = sorted(SMOKE_DOCS_DIR.glob(f"{prefix}_*.md"))
    if len(matches) != 1:
        raise FileNotFoundError(f"expected exactly 1 doc for {prefix}, found {len(matches)}: {matches}")
    return matches[0]


def fmt_val(v: float, unit: str | None) -> str:
    if unit == "year" and float(v).is_integer():
        return str(int(v))
    return fmt_num(v)


def fmt_num(v: float, decimals: int | None = None) -> str:
    if decimals is not None:
        return f"{v:,.{decimals}f}"
    s = f"{v:,.2f}"
    return s[:-3] if s.endswith(".00") else s
