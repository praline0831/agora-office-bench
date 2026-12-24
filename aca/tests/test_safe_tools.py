"""Unit tests for the restricted calc/python/bash tools (stdlib unittest, no LLM needed)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from aca.safe_tools import run_bash, run_calc, run_python, validate_bash, validate_python


class TestCalc(unittest.TestCase):
    def test_basic(self):
        self.assertIn("73.51626", run_calc("(1572.04 - 905.99) / 905.99 * 100"))
        self.assertIn("=> 2.5", run_calc("round(sqrt(6.25), 2)"))
        self.assertIn("=> 100", run_calc("sum([10, 20, 30, 40])"))

    def test_rejects_unsafe(self):
        for expr in ("__import__('os')", "open('x')", "(1).__class__", "2 ** 1000", "x = 1"):
            with self.subTest(expr=expr):
                self.assertTrue(run_calc(expr).startswith("ERROR:"))


class TestPython(unittest.TestCase):
    def test_allowed_subset(self):
        code = "vals = [1.2, 3.4, 5.6]\nout = [round(v / sum(vals) * 100, 2) for v in vals]\nprint(out)"
        self.assertIsNone(validate_python(code))
        res = run_python(code)
        self.assertTrue(res.startswith("[python] ok"), res)
        self.assertIn("[11.76, 33.33, 54.9]", res)

    def test_for_loop(self):
        code = "total = 0\nfor i in range(1, 5):\n    total += i\nprint(total)"
        self.assertIn("10", run_python(code))

    def test_rejects_unsafe(self):
        for code in (
            "import os",
            "open('secret').read()",
            "print((1).__class__)",
            "while True: pass",
            "def f(): return 1",
            "print(globals())",
            "range(999999)",
        ):
            with self.subTest(code=code):
                self.assertIsNotNone(validate_python(code))
                self.assertTrue(run_python(code).startswith("ERROR:"))


class TestBash(unittest.TestCase):
    def test_allowed(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "R00001_demo.md").write_text("营业总收入(百万元) 1,572.04\n净利润 278.78\n", encoding="utf-8")
            res = run_bash("grep -Hn '营业总收入' R00001_demo.md", p)
            self.assertTrue(res.startswith("[bash]"), res)
            self.assertIn("1,572.04", res)
            self.assertIn("doc_R00001", res)

    def test_rejects_unsafe(self):
        for cmd in (
            "echo hi > out.txt",
            "echo $(whoami)",
            "rm -rf /",
            "cat ../secret.md",
            "python -c 'import os'",
            "find . -exec rm {} \\;",
            "grep x /etc/passwd",
            "curl http://example.com",
            "grep -Hn 营业总收入 R00001_demo.md &",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(validate_bash(cmd))
                self.assertTrue(run_bash(cmd, Path(".")).startswith("ERROR:"))


if __name__ == "__main__":
    unittest.main()
