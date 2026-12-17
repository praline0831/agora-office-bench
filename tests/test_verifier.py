"""Unit tests for the deterministic verifier (stdlib unittest, no deps).

Run:  python -m unittest tests.test_verifier -v
"""
import unittest

from pipeline.verifier import verify, verify_task


class VerifierUnitTests(unittest.TestCase):
    def test_plain_number(self):
        ok, _ = verify("<answer>5073.96</answer>", 5073.96, answer_unit="万元")
        self.assertTrue(ok)

    def test_same_unit_suffix(self):
        for pred in ("<answer>5073.96万元</answer>",
                     "<answer>5073.96 万元</answer>",
                     "<answer>5,073.96万元</answer>",
                     "<answer>5073.96万</answer>",
                     "<answer>约 5073.96 万元</answer>"):
            ok, detail = verify(pred, 5073.96, answer_unit="万元")
            self.assertTrue(ok, (pred, detail))

    def test_equivalent_other_unit(self):
        # 5073.96 万元 == 50,739,600 元 == 0.507396 亿元
        for pred in ("<answer>50739600元</answer>",
                     "<answer>0.507396亿元</answer>"):
            ok, detail = verify(pred, 5073.96, answer_unit="万元")
            self.assertTrue(ok, (pred, detail))

    def test_percent(self):
        for pred in ("<answer>95.36%</answer>", "<answer>95.36</answer>",
                     "<answer>95.36％</answer>"):
            ok, detail = verify(pred, 95.36, answer_unit="%")
            self.assertTrue(ok, (pred, detail))
        ok, _ = verify("<answer>0.9536</answer>", 95.36, answer_unit="%")
        self.assertFalse(ok)

    def test_count_unit(self):
        ok, _ = verify("<answer>995件</answer>", 995, answer_unit="件")
        self.assertTrue(ok)
        ok, _ = verify("<answer>995万元</answer>", 995, answer_unit="件")
        self.assertFalse(ok)

    def test_wrong_unit_rejected(self):
        ok, _ = verify("<answer>95.36%</answer>", 95.36, answer_unit="万元")
        self.assertFalse(ok)

    def test_tolerance_is_tight(self):
        # gold has 2 decimals: ±0.01 is the entire tolerance budget
        ok, _ = verify("<answer>3040.37</answer>", 3040.36, answer_unit="万元")
        self.assertTrue(ok)
        ok, _ = verify("<answer>3040.50</answer>", 3040.36, answer_unit="万元")
        self.assertFalse(ok)
        ok, _ = verify("<answer>3040.06</answer>", 3040.36, answer_unit="万元")
        self.assertFalse(ok)

    def test_negative_percentage(self):
        ok, _ = verify("<answer>-72.21%</answer>", -72.21, answer_unit="%")
        self.assertTrue(ok)

    def test_fallback_without_tag_is_flagged(self):
        ok, detail = verify("5073.96", 5073.96, answer_unit="万元")
        self.assertTrue(ok)
        self.assertTrue(detail["used_fallback"])

    def test_unparseable(self):
        ok, _ = verify("<answer>不知道</answer>", 5073.96, answer_unit="万元")
        self.assertFalse(ok)

    def test_verify_task_passes_unit(self):
        task = {"gold_answer": 5073.96, "answer_unit": "万元"}
        ok, detail = verify_task("<answer>5073.96万元</answer>", task)
        self.assertTrue(ok, detail)


if __name__ == "__main__":
    unittest.main()
