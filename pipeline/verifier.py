"""Deterministic verifier: normalized numeric match with unit alignment.

AGORA uses `normalized exact answer match`: responses are checked against the
gold value after normalizing superficial formatting differences, with NO human
or model judging. This module implements that contract, and additionally
aligns the unit written in the answer (元/千元/万元/亿元/%) with the task's
`answer_unit`, so a correct value written with an equivalent unit is not
rejected.

Handles:
  - <answer>...</answer> tag extraction (AGORA submission protocol)
  - Chinese full-width digits / punctuation
  - thousand separators, whitespace, currency symbols
  - scale units (千/万/亿/百万元) converted to the task's answer unit
  - percent vs. bare number, count units (件/单/...)
  - fixed absolute tolerance (gold answers carry at most 2 decimals)
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Optional, Tuple

# Chinese numerals commonly appearing in answers
_CN_DIGITS = {"零": "0", "一": "1", "二": "2", "两": "2", "三": "3", "四": "4",
              "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"}
# Currency units expressed relative to 元. Keys are matched exactly, so
# "百万元" and "万元" stay distinct.
_CURRENCY_SCALE = {
    "元": 1.0, "圆": 1.0, "块": 1.0,
    "千元": 1e3, "千": 1e3,
    "万元": 1e4, "万": 1e4, "萬": 1e4, "萬元": 1e4,
    "百万元": 1e6, "百萬": 1e6,
    "亿元": 1e8, "亿": 1e8, "億": 1e8,
}
_COUNT_UNITS = {"件", "单", "个", "条", "人", "次", "份", "台", "套"}
_ANSWER_RE = re.compile(r"<answer>(.*?)</answer>", re.S | re.I)


def extract_answer(text: str) -> Optional[str]:
    """Pull the content of the last <answer> tag. Return None if absent."""
    if not text:
        return None
    matches = _ANSWER_RE.findall(text)
    return matches[-1].strip() if matches else None


def _normalize_to_number(raw: str, answer_unit: str = "") -> Optional[float]:
    """Convert a raw answer string to a number expressed in `answer_unit`.

    Unit suffixes are aligned with the task's unit when both sides are known
    currency scales (e.g. "50739600元" is accepted for a gold in 万元), so
    equivalent answers are not rejected. Returns None if the string is
    unparseable or the written unit contradicts the task.
    """
    if raw is None:
        return None
    s = unicodedata.normalize("NFKC", str(raw)).strip()
    # strip answer label leftovers
    s = re.sub(r"(?i)^answer\s*[:：]?\s*", "", s).strip()

    # chinese digit string, e.g. 十二 -> best-effort digit-by-digit
    if all(ch in _CN_DIGITS for ch in s) and len(s) <= 4:
        try:
            return float("".join(_CN_DIGITS[ch] for ch in s))
        except ValueError:
            return None

    # whitespace / thousands separators / decorative tokens
    s = re.sub(r"\s+", "", s)
    s = s.replace(",", "").replace("，", "").replace("_", "")
    for token in ("大约", "约", "≈", "¥", "￥", "$", "人民币", "RMB", "CNY"):
        s = s.replace(token, "")
    s = s.strip("。；;，,")
    if not s:
        return None

    m = re.fullmatch(r"([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)(.*)", s, re.I)
    if not m:
        return None
    value = float(m.group(1))
    suffix = m.group(2).strip()
    suffix = re.sub(r"[（(][^）)]*[）)]", "", suffix)  # drop parenthetical notes
    for token in ("左右", "上下", "整"):
        suffix = suffix.replace(token, "")

    unit = (answer_unit or "").strip().replace("人民币", "")
    if suffix == "":
        return value
    if suffix in ("%", "％", "百分比", "percent"):
        return value if unit in ("", "%", "％") else None
    if suffix in _COUNT_UNITS:
        return value if (unit == "" or suffix == unit or suffix == "个") else None
    scale = _CURRENCY_SCALE.get(suffix)
    unit_scale = _CURRENCY_SCALE.get(unit)
    if scale is not None:
        if unit_scale is not None:
            return value * scale / unit_scale
        return value * scale if unit == "" else None
    if suffix == unit:
        return value
    return None


def verify(
    prediction: str,
    gold_answer: float,
    atol: float = 0.01,
    rtol: float = 0.0,
    answer_unit: str = "",
) -> Tuple[bool, Dict[str, Any]]:
    """Verify a model response against a gold numeric answer.

    `answer_unit` (万元/%/件/...) lets the verifier align unit suffixes; pass it
    whenever available (`verify_task` does this automatically). If the response
    lacks an <answer> tag we fall back to parsing the whole response, but flag
    `used_fallback=True` so the harness can decide whether to count it (AGORA
    counts no-tag as incorrect).
    """
    tag = extract_answer(prediction)
    used_fallback = tag is None
    raw = tag if tag is not None else prediction
    pred_num = _normalize_to_number(raw, answer_unit=answer_unit)

    detail: Dict[str, Any] = {
        "has_answer_tag": tag is not None,
        "used_fallback": used_fallback,
        "raw_answer": raw,
        "answer_unit": answer_unit,
        "pred_number": pred_num,
        "gold_number": gold_answer,
    }
    if pred_num is None:
        detail["reason"] = "unparseable"
        return False, detail
    diff = abs(pred_num - gold_answer)
    tol = max(atol, rtol * abs(gold_answer))
    detail["abs_diff"] = diff
    detail["tolerance"] = tol
    passed = diff <= tol
    detail["reason"] = "match" if passed else "mismatch"
    return passed, detail


def verify_task(prediction: str, task: Dict[str, Any]) -> Tuple[bool, Dict[str, Any]]:
    """Convenience wrapper taking a task dict (with gold_answer / answer_unit)."""
    gold = float(task["gold_answer"])
    return verify(prediction, gold, answer_unit=str(task.get("answer_unit") or ""))
