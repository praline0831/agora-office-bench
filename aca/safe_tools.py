"""Restricted computation and bash tools for the ACA agent harness.

Three tools are exposed to the model without changing the deterministic verifier:

  calc(expr)          pure AST-whitelisted arithmetic expression (in-process)
  python(code)        AST-whitelisted restricted Python script (subprocess)
  bash(command)       read-only command whitelist inside the archive dir (subprocess)

Security scope: these guards prevent accidental writes, escapes and obvious abuse
so the benchmark stays reproducible; they are NOT an adversarial sandbox.  For
strong isolation run the harness itself inside Docker / bubblewrap.
"""
from __future__ import annotations

import ast
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MAX_CALC_CHARS = 2000
MAX_CALC_NODES = 200
MAX_PY_CHARS = 4000
MAX_PY_NODES = 400
MAX_BASH_CHARS = 1200
MAX_OUTPUT_CHARS = 6000

SAFE_FUNCS = {
    "abs": abs, "round": round, "min": min, "max": max, "sum": sum,
    "len": len, "sorted": sorted, "enumerate": enumerate, "zip": zip,
    "range": range, "float": float, "int": int, "str": str, "bool": bool,
    "list": list, "tuple": tuple, "dict": dict, "set": set,
    "sqrt": math.sqrt, "log": math.log, "log10": math.log10, "exp": math.exp,
    "floor": math.floor, "ceil": math.ceil, "pow": pow,
}
SAFE_PY_FUNCS = {**SAFE_FUNCS, "print": print}
SAFE_NAMES = set(SAFE_PY_FUNCS) | {"True", "False", "None", "pi", "e"}
SAFE_CONSTANTS = {"pi": math.pi, "e": math.e}

_CALC_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)
_CALC_UNARY = (ast.UAdd, ast.USub)
_PY_BINOPS = _CALC_BINOPS + (ast.BitOr, ast.BitAnd, ast.BitXor, ast.LShift, ast.RShift)
_PY_CMP = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.Is, ast.IsNot)

_PY_BANNED_NODES = (
    ast.Import, ast.ImportFrom, ast.Attribute, ast.With, ast.AsyncWith,
    ast.Try, ast.Raise, ast.Assert, ast.Global, ast.Nonlocal,
    ast.Delete, ast.Lambda, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef,
    ast.AsyncFor, ast.While, ast.Yield, ast.YieldFrom, ast.Await,
    ast.NamedExpr, ast.Starred, ast.Match,
) + ((ast.TryStar,) if hasattr(ast, "TryStar") else ())
_PY_BANNED_WORDS = ("import", "exec(", "eval(", "compile(", "open(", "__")
_PY_MAX_RANGE = 20000

_BASH_COMMANDS = {
    "ls", "find", "grep", "rg", "cat", "head", "tail", "wc", "sort", "uniq",
    "cut", "tr", "echo", "pwd", "basename", "dirname", "file", "stat", "du",
    "paste", "comm", "diff", "nl",
}
_BASH_DENY = (
    r"(?:^|[\s;&|])>[^>]", r">>", r"<[\s(]", r"\$\(", r"`", r"\.\.",
    r"(?:^|[\s;&|])(?:sudo|rm|mv|cp|chmod|chown|curl|wget|python|python3|perl|ruby|bash|sh|zsh|tee|xargs|dd|mkfifo|nc|ssh|scp|git|pip|uv)\b",
    r"\b(?:-exec|-execdir|-delete|-ok|-okdir|--pre|--pre-glob)\b",
    r"\b(?:system|popen)\s*\(", r"\bprint\s*>",
)
_BASH_DENY_RE = re.compile("|".join(_BASH_DENY), re.I)
_BASH_SPLIT_RE = re.compile(r"\s*(?:\|\||&&|&|\||;)\s*")


def _safe_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": os.environ.get("TEMP", "/tmp"),
        "PYTHONIOENCODING": "utf-8",
    }


def _clip_out(s: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(s) <= limit:
        return s
    return s[:limit] + f"\n...[truncated {len(s) - limit} chars]"


# ---------------------------------------------------------------- calc
def _calc_eval(node: ast.AST, depth: int = 0) -> float:
    if depth > 40:
        raise ValueError("expression nested too deep")
    if isinstance(node, ast.Expression):
        return _calc_eval(node.body, depth + 1)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.List) or isinstance(node, ast.Tuple):
        return [_calc_eval(e, depth + 1) for e in node.elts]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, _CALC_UNARY):
        v = _calc_eval(node.operand, depth + 1)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp) and isinstance(node.op, _CALC_BINOPS):
        a = _calc_eval(node.left, depth + 1)
        b = _calc_eval(node.right, depth + 1)
        if isinstance(node.op, ast.Pow):
            if abs(b) > 64:
                raise ValueError("exponent must be <= 64")
            return float(a) ** float(b)
        if isinstance(node.op, ast.Add):
            return float(a) + float(b)
        if isinstance(node.op, ast.Sub):
            return float(a) - float(b)
        if isinstance(node.op, ast.Mult):
            return float(a) * float(b)
        if isinstance(node.op, ast.Div):
            return float(a) / float(b)
        if isinstance(node.op, ast.FloorDiv):
            return float(a) // float(b)
        if isinstance(node.op, ast.Mod):
            return float(a) % float(b)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        fn = SAFE_FUNCS.get(node.func.id)
        if fn is None:
            raise ValueError(f"function {node.func.id!r} not allowed")
        args = [_calc_eval(a, depth + 1) for a in node.args]
        if node.func.id == "round" and len(args) > 1:
            args[1:] = [int(a) for a in args[1:]]
        return fn(*args)
    raise ValueError("unsupported expression syntax")


def run_calc(expr: str) -> str:
    expr = (expr or "").strip()
    if not expr:
        return "ERROR: empty calc expression."
    if len(expr) > MAX_CALC_CHARS:
        return f"ERROR: expression too long (max {MAX_CALC_CHARS} chars)."
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        return f"ERROR: calc syntax error: {exc.msg}"
    if sum(1 for _ in ast.walk(tree)) > MAX_CALC_NODES:
        return "ERROR: expression too complex."
    try:
        val = _calc_eval(tree)
        if isinstance(val, list):
            return f"[calc] {expr} => {val}"
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
            return "ERROR: non-finite result."
        return f"[calc] {expr} => {val:.10g}" if isinstance(val, float) else f"[calc] {expr} => {val}"
    except Exception as exc:  # noqa: BLE001
        return f"ERROR: calc failed: {type(exc).__name__}: {exc}"


# ---------------------------------------------------------------- python
def validate_python(code: str) -> str | None:
    """Return an error message if code is outside the restricted Python subset."""
    if not code or not code.strip():
        return "empty python code"
    if len(code) > MAX_PY_CHARS:
        return f"code too long (max {MAX_PY_CHARS} chars)"
    low = code.lower()
    for w in _PY_BANNED_WORDS:
        if w in low:
            return f"forbidden token {w!r}"
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return f"syntax error: {exc.msg}"
    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_PY_NODES:
        return "code too complex"
    for n in nodes:
        if isinstance(n, _PY_BANNED_NODES):
            return f"forbidden syntax: {type(n).__name__}"
    assigned = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    for n in nodes:
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            if n.id.startswith("_") or (n.id not in SAFE_NAMES and n.id not in assigned):
                return f"name {n.id!r} not allowed"
        if isinstance(n, ast.Call) and not isinstance(n.func, ast.Name):
            return "only direct calls to whitelisted functions are allowed"
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id not in SAFE_PY_FUNCS:
            return f"function {n.func.id!r} not allowed"
        if isinstance(n, ast.Compare) and not all(isinstance(o, _PY_CMP) for o in n.ops):
            return "unsupported comparison"
        if isinstance(n, ast.BinOp) and not isinstance(n.op, _PY_BINOPS):
            return "unsupported operator"
        if isinstance(n, ast.keyword) and n.arg is None:
            return "starred keyword arguments not allowed"
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and len(n.value) > 2000:
            return "string literal too long"
    for n in nodes:
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "range" and n.args:
            last = n.args[-1]
            if isinstance(last, ast.Constant) and isinstance(last.value, (int, float)) and last.value > _PY_MAX_RANGE:
                return f"range limit {_PY_MAX_RANGE} exceeded"
    return None


_FUNC_SPECS = {
    name: f"{getattr(fn, '__module__', 'builtins')}:{fn.__name__}"
    for name, fn in SAFE_PY_FUNCS.items()
}

_PY_RUNNER = r"""
import importlib, json, sys
spec = json.loads(sys.stdin.read())
g = {"__builtins__": {}}
for name, ref in spec["funcs"].items():
    mod, attr = ref.split(":")
    g[name] = getattr(importlib.import_module(mod), attr)
exec(compile(spec["code"], "<aca-python>", "exec"), g, g)
"""


def run_python(code: str, timeout: float = 5.0) -> str:
    err = validate_python(code)
    if err:
        return f"ERROR: python rejected: {err}"
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _PY_RUNNER],
            input=json.dumps({"code": code, "funcs": _FUNC_SPECS}),
            text=True, capture_output=True, timeout=timeout,
            cwd=tempfile.gettempdir(), env=_safe_env(),
        )
    except subprocess.TimeoutExpired:
        return f"ERROR: python timed out after {timeout:g}s"
    except OSError as exc:
        return f"ERROR: python subprocess failed: {exc}"
    out = _clip_out(proc.stdout.strip())
    if proc.returncode != 0:
        tail = _clip_out(proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "unknown error", 400)
        return f"[python] ERROR: {tail}" + (f"\n{out}" if out else "")
    return f"[python] ok\n{out}" if out else "[python] ok (no output)"


# ---------------------------------------------------------------- bash
def _bash_cmd_name(segment: str) -> str:
    s = segment.strip()
    while s.startswith(("env ", "command ", "exec ")):
        s = s[len(s.split(None, 1)[0]):].strip()
    return s.split(None, 1)[0] if s else ""


def validate_bash(command: str) -> str | None:
    command = (command or "").strip()
    if not command:
        return "empty bash command"
    if len(command) > MAX_BASH_CHARS:
        return f"command too long (max {MAX_BASH_CHARS} chars)"
    if _BASH_DENY_RE.search(command):
        return "forbidden shell syntax, redirection, path escape or command"
    for seg in _BASH_SPLIT_RE.split(command):
        name = _bash_cmd_name(seg)
        if name not in _BASH_COMMANDS:
            return f"command {name!r} not in read-only whitelist"
    for tok in command.replace('"', " ").replace("'", " ").split():
        if tok.startswith("/") or "=/" in tok:
            return "absolute paths are not allowed (work with relative filenames in archive)"
    return None


def run_bash(command: str, docs_dir: Path, timeout: float = 20.0, shell: str = "") -> str:
    command = (command or "").strip()
    err = validate_bash(command)
    if err:
        return f"ERROR: bash rejected: {err}"
    if not docs_dir.is_dir():
        return f"ERROR: archive directory missing: {docs_dir}"
    exe = shell or shutil.which("bash") or shutil.which("sh")
    if not exe:
        return "ERROR: no bash/sh executable found on this host"
    try:
        proc = subprocess.run(
            [exe, "-c", command],
            text=True, capture_output=True, timeout=timeout,
            cwd=str(docs_dir), env=_safe_env(), errors="replace",
        )
    except subprocess.TimeoutExpired:
        return f"ERROR: bash timed out after {timeout:g}s"
    except OSError as exc:
        return f"ERROR: bash subprocess failed: {exc}"
    out = _clip_out(proc.stdout.strip())
    if proc.returncode != 0:
        tail = _clip_out(proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "", 300)
        return f"[bash] exit={proc.returncode} {tail}" + (f"\n{out}" if out else "")
    hint = "cwd=archive (filename Rxxxxx_* -> doc_Rxxxxx; read-only whitelist)"
    ids = sorted({f"doc_R{m}" for m in re.findall(r"(?<![A-Za-z0-9])R(\d{5})(?![0-9])", out)})
    id_line = f"\ndoc_ids: {', '.join(ids[:60])}" if ids else ""
    return f"[bash] {hint}{id_line}\n{out}" if out else f"[bash] {hint}\n(no output)"
