"""Deterministic verifier: normalized exact numeric match.

AGORA uses `normalized exact answer match`: responses are checked against the
gold value after normalizing superficial formatting differences, with NO human
or model judging. This module implements that contract.

Handles:
  - <answer>...</answer> tag extraction (AGORA submission protocol)
  - Chinese full-width digits / punctuation
  - thousand separators, units (万元/亿/元, %), currency symbols
  - absolute + relative tolerance
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Optional, Tuple

# Chinese numerals commonly appearing in answers
_CN_DIGITS = {"零": "0", "一": "1", "二": "2", "两": "2", "三": "3", "四": "4",
              "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"}
_UNIT_SCALE = {"万": 1e4, "萬": 1e4, "亿": 1e8, "億": 1e8, "千": 1e3, "百": 1e2}
_ANSWER_RE = re.compile(r"<answer>(.*?)</answer>", re.S | re.I)


def extract_answer(text: str) -> Optional[str]:
    """Pull the content of the last <answer> tag. Return None if absent."""
    if not text:
        return None
    matches = _ANSWER_RE.findall(text)
    return matches[-1].strip() if matches else None


def _normalize_to_number(raw: str) -> Optional[float]:
    """Convert a raw answer string to a float, or None if not parseable."""
    if raw is None:
        return None
    s = unicodedata.normalize("NFKC", str(raw)).strip()
    # strip answer label leftovers
    s = re.sub(r"(?i)answer\s*[:：]?", "", s).strip()
    s = s.replace(",", "").replace("，", "").replace("_", "")
    s = s.replace("¥", "").replace("￥", "").replace("$", "").replace("元", "")
    s = s.replace("%", "").replace("％", "")
    s = s.replace("约", "").replace("大约", "").strip()
    if not s:
        return None

    # pure arabic number (may be negative / decimal / scientific)
    m = re.fullmatch(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", s)
    if m:
        try:
            return float(s)
        except ValueError:
            return None

    # number followed by a Chinese scale unit, e.g. 3.5万, 1.2亿, 5千
    m = re.fullmatch(r"([-+]?\d*\.?\d+)([万亿萬億千百])", s)
    if m:
        return float(m.group(1)) * _UNIT_SCALE[m.group(2)]

    # chinese digit string, e.g. 十二 -> currently handled digit-by-digit (best-effort)
    if all(ch in _CN_DIGITS for ch in s) and len(s) <= 4:
        try:
            return float("".join(_CN_DIGITS[ch] for ch in s))
        except ValueError:
            return None
    return None


def verify(
    prediction: str,
    gold_answer: float,
    atol: float = 0.01,
    rtol: float = 1e-4,
) -> Tuple[bool, Dict[str, Any]]:
    """Verify a model response against a gold numeric answer.

    Returns (passed, details). If the response lacks an <answer> tag we fall
    back to parsing the whole response, but flag `used_fallback=True` so the
    harness can decide whether to count it (AGORA counts no-tag as incorrect).
    """
    tag = extract_answer(prediction)
    used_fallback = tag is None
    raw = tag if tag is not None else prediction
    pred_num = _normalize_to_number(raw)

    detail: Dict[str, Any] = {
        "has_answer_tag": tag is not None,
        "used_fallback": used_fallback,
        "raw_answer": raw,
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
    # if gold is a percentage answer, allow the answer to be given with or without %
    return verify(prediction, gold)
