"""Offline unit + loop-integration tests for aca.run_miniswe.

Runs without network, API keys, or bubblewrap.  If `minisweagent` is importable
(or `ACA_MINISWE_SRC` points to a local mini-swe-agent `src/` checkout), a real
`DefaultAgent` + real `LitellmTextbasedModel` parser loop is exercised offline.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from aca import run_miniswe as ms

AGORA_ROOT = Path(__file__).resolve().parents[2]


def _fake_completed(stdout: str = "", returncode: int = 0):
    return types.SimpleNamespace(stdout=stdout, returncode=returncode)


class PromptAndParseTests(unittest.TestCase):
    def test_system_prompt_includes_rules_and_protocol(self):
        for mode in ("textbased", "toolcall"):
            s = ms.build_system_prompt("/archive", "/work", 48, binding=True, model_mode=mode)
            self.assertIn("9,643", s)
            self.assertIn("doc_R", s)
            self.assertIn(ms.SUBMIT_MARKER, s)
            self.assertIn("INSUFFICIENT 必须令 corrected_value=null", s)
            self.assertIn("分层 binding", s)
            self.assertIn("python3", s)
            # Never leak gold answer files or repo data paths into agent prompt.
            self.assertNotIn("gold.jsonl", s)
            self.assertNotIn("claims.jsonl", s)
            self.assertEqual(s.count("```mswea_bash_command\n"), 1 if mode == "textbased" else 0)

    def test_norm_answer_reuses_legacy_normalization(self):
        sub = json.dumps({
            "verdict": "false",
            "corrected_value": "1,234.5 百万",
            "corrected_unit": "百万元",
            "evidence": [{"doc_id": "R02392", "quote": "<tr><td>x</td></tr>"}],
        }, ensure_ascii=False)
        # legacy norm_answer expects SUPPORTED/REFUTED/INSUFFICIENT aliases (FALSE -> REFUTED)
        ans = ms.norm_answer(sub)
        self.assertIsNotNone(ans)
        self.assertEqual(ans["verdict"], "REFUTED")
        self.assertEqual(ans["corrected_value"], 1234.5)
        self.assertEqual(ans["evidence"][0]["doc_id"], "doc_R02392")


class BwrapEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.docs = root / "docs"
        self.docs.mkdir()
        (self.docs / "R00001_test.md").write_text("hello world", encoding="utf-8")
        self.work = root / "work"
        self.env = ms.BwrapEnvironment(
            self.docs, self.work, timeout=60, max_output_chars=100,
            executable=sys.executable,  # any existing absolute executable placeholder
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_wrapper_args_isolate_archive_and_clear_env(self):
        args = self.env.wrapper_args
        joined = " ".join(args)
        self.assertIn("--unshare-net", args)
        self.assertIn("--unshare-pid", args)
        self.assertIn("--clearenv", args)
        self.assertIn("--die-with-parent", args)
        # Archive must be mounted read-only, never with --bind rw.
        self.assertIn(f"--ro-bind {self.docs.resolve()} /archive", joined)
        self.assertNotIn(f"--bind {self.docs.resolve()} /archive", joined)
        # Scratch work dir is the only host rw bind and is cwd.
        self.assertIn(f"--bind {self.work.resolve()} /work", joined)
        self.assertIn("--chdir /work", joined)
        # API keys / host env are explicitly cleared and minimal env set afterwards.
        clear_idx = args.index("--clearenv")
        self.assertGreater(args.index("--setenv"), clear_idx)

    def test_missing_bwrap_raises_helpful_error(self):
        with patch("shutil.which", return_value=""):
            with self.assertRaises(RuntimeError):
                ms.BwrapEnvironment(self.docs, self.work, executable="definitely-missing-bwrap")

    def test_marker_submission_and_nonzero_exit(self):
        # Deliberately make submission larger than max_output_chars=100 to verify
        # that final answers are NEVER truncated before submission.
        payload = json.dumps({"verdict": "REFUTED", "corrected_value": 20.0, "corrected_unit": "%",
                              "evidence": [{"doc_id": "doc_R00001", "quote": "q" * 500}]})
        fake_exc = type("Submitted", (Exception,), {"__init__": lambda self, payload: setattr(self, "payload", payload)})
        fake_pkg = types.ModuleType("minisweagent")
        fake_sub = types.ModuleType("minisweagent.exceptions")
        fake_sub.Submitted = fake_exc

        with patch.dict(sys.modules, {"minisweagent": fake_pkg, "minisweagent.exceptions": fake_sub}):
            # Non-zero exit must NOT trigger submission even if marker printed.
            with patch("subprocess.run", return_value=_fake_completed(f"{ms.SUBMIT_MARKER}\n{payload}\n", returncode=1)):
                out = self.env.execute({"command": "false"})
                self.assertEqual(out["returncode"], 1)

            with patch("subprocess.run", return_value=_fake_completed(f"{ms.SUBMIT_MARKER}\n{payload}\n", returncode=0)):
                with self.assertRaises(fake_exc) as cm:
                    self.env.execute({"command": "submit"})
                submitted = cm.exception.payload["extra"]["submission"]
                self.assertEqual(submitted.strip(), payload)
                self.assertEqual(json.loads(submitted)["evidence"][0]["quote"], "q" * 500)

    def test_output_clipping(self):
        big = "x" * 500
        with patch("subprocess.run", return_value=_fake_completed(big, returncode=0)):
            out = self.env.execute({"command": "cat huge"})
        self.assertLessEqual(len(out["output"]), 200)
        self.assertTrue(out["extra"]["truncated"])
        self.assertEqual(out["extra"]["raw_output_chars"], 500)

    def test_clipping_preserves_tail_traceback(self):
        s = "noise line\n" * 2000 + "Traceback (most recent call last):\nValueError: bad input 12345\n"
        out = ms._clip_output(s, 800)
        self.assertIn("ValueError: bad input 12345", out)
        self.assertIn("elided", out)


class SafetyPolicyTests(unittest.TestCase):
    def test_transient_retry_retries_429_but_never_400(self):
        retry_fn = ms._make_transient_retry(max_attempts=3)

        class FakeErr(Exception):
            def __init__(self, status):
                super().__init__(f"status {status}")
                self.status_code = status

        # 400 aborts on first attempt
        calls_400 = []
        with patch("tenacity.nap.time.sleep", lambda s: None):
            with self.assertRaises(FakeErr):
                for attempt in retry_fn(logger=__import__("logging").getLogger("t"), abort_exceptions=[]):
                    with attempt:
                        calls_400.append(1)
                        raise FakeErr(400)
        self.assertEqual(len(calls_400), 1)

        # 429 retries then succeeds on attempt 3
        calls_429 = []
        with patch("tenacity.nap.time.sleep", lambda s: None):
            for attempt in retry_fn(logger=__import__("logging").getLogger("t"), abort_exceptions=[]):
                with attempt:
                    calls_429.append(1)
                    if len(calls_429) < 3:
                        raise FakeErr(429)
        self.assertEqual(len(calls_429), 3)

    def test_preflight_sandbox_rejects_writable_archive_without_miniswe(self):
        with tempfile.TemporaryDirectory() as td:
            docs = Path(td) / "docs"
            docs.mkdir()
            (docs / "R00001_a.md").write_text("x", encoding="utf-8")
            work = Path(td) / "work"

            class FakeWritableEnv:
                docs_dir = docs
                def execute(self, action, **kw):
                    cmd = action["command"]
                    if "python3" in cmd:
                        return {"output": "PYOK 3", "returncode": 0, "exception_info": ""}
                    if "ls " in cmd:
                        return {"output": "R00001_a.md", "returncode": 0, "exception_info": ""}
                    if "touch" in cmd:
                        (docs / ".aca_ro_probe").write_text("", encoding="utf-8")
                        return {"output": "", "returncode": 0, "exception_info": ""}
                    return {"output": "", "returncode": 0, "exception_info": ""}

            args = ms.build_argparser().parse_args(["--env", "bwrap"])
            with self.assertRaises(RuntimeError) as cm:
                ms.preflight_sandbox(FakeWritableEnv(), args)
            self.assertIn("WRITABLE", str(cm.exception))
            # Probe file cleaned up on failure
            self.assertFalse((docs / ".aca_ro_probe").exists())

    def test_summarize_error_breakdown(self):
        results = [
            {"qid": "Q1", "answer": None, "error": "max_turns_exhausted", "seconds": 1, "turns": 48, "format_errors": 2},
            {"qid": "Q2", "answer": None, "error": "exception: BadRequestError: msg", "seconds": 1, "turns": 1, "format_errors": 0},
            {"qid": "Q3", "answer": None, "error": "exception: BadRequestError: other", "seconds": 1, "turns": 1, "format_errors": 0},
        ]
        s = ms.summarize(results)
        self.assertEqual(s["error_breakdown"]["max_turns_exhausted"], 1)
        self.assertEqual(s["error_breakdown"]["exception: BadRequestError"], 2)
        self.assertEqual(s["format_error_turns_total"], 2)


def _mini_swe_available() -> bool:
    try:
        import minisweagent  # noqa: F401
        return True
    except ImportError:
        src = os.environ.get("ACA_MINISWE_SRC")
        if src and src not in sys.path:
            sys.path.insert(0, src)
        try:
            import minisweagent  # noqa: F401
            return True
        except ImportError:
            return False


class RealAgentLoopIntegrationTests(unittest.TestCase):
    """End-to-end mini-swe loop offline, scoring on tiny synthetic corpus."""

    @classmethod
    def setUpClass(cls):
        if not _mini_swe_available():
            raise unittest.SkipTest("mini-swe-agent not importable (set ACA_MINISWE_SRC to test offline loop)")

    def _write_fixture(self, root: Path):
        data_dir = root / "data"
        docs_dir = root / "docs"
        data_dir.mkdir(parents=True)
        docs_dir.mkdir()

        doc_text = (
            "表1 财务数据 单位：百万元\n"
            "<table><tr><td>指标</td><td>2024年预测</td><td>2023年</td></tr>"
            "<tr><td>营业收入</td><td>120.00</td><td>100.00</td></tr></table>\n"
        )
        (docs_dir / "R00001_test.md").write_text(doc_text, encoding="utf-8")
        # Anchor for 120.00 value
        v_start = doc_text.index("120.00")
        v_end = v_start + len("120.00")

        gold_ev = [{"doc_id": "doc_R00001", "start": v_start, "end": v_end, "quote": "120.00"}]
        common = {
            "family_id": "f1", "doc_id": "doc_R00001", "domain": "Finance & Economics",
            "claim_value": 25.0, "claim_unit": "%", "evidence": gold_ev,
        }
        c1 = {**common, "id": "Q001", "claim_type": "E1", "claim": "营业收入增速为 25%。",
              "template_meta": {"template": "X9"}, "verdict": "REFUTED",
              "corrected_value": 20.0, "corrected_unit": "%"}
        c2 = {**common, "id": "Q002", "claim_type": "U", "claim": "某指标为 10%。",
              "template_meta": {"template": "U"}, "verdict": "INSUFFICIENT",
              "corrected_value": None, "corrected_unit": None, "evidence": [], "bindings": []}
        g1 = {k: v for k, v in c1.items() if k not in ("claim", "template_meta")}
        g1["evidence"] = gold_ev
        g1["bindings"] = [{
            "doc_id": "doc_R00001", "row_label": "营业收入",
            "start": v_start, "end": v_end, "quote": "120.00",
            "period_text": "2024年预测", "unit_text": "百万元",
        }]
        g2 = {k: v for k, v in c2.items() if k not in ("claim", "template_meta")}

        for name, rows in (("docs.jsonl", [{"doc_id": "doc_R00001", "source_file": "R00001_test.md", "title": "t"}]),
                           ("claims.jsonl", [c1, c2]), ("gold.jsonl", [g1, g2])):
            (data_dir / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        return data_dir, docs_dir, doc_text

    def test_build_model_kwargs_offline(self):
        for mode, expect_parallel in (("textbased", None), ("toolcall", False)):
            argv = [
                "--model-mode", mode, "--llm", "custom", "--model", "qwen4-35b-a3b",
                "--base-url", "http://127.0.0.1:18000/v1", "--api-key", "dummy",
                "--chat-template-kwargs", '{"reasoning_effort":"low"}',
                "--model-kwarg", "temperature=1.0", "--context-window", "393216",
            ]
            args = ms.build_argparser().parse_args(argv)
            m, model_name, _ = ms.build_model(args)
            self.assertEqual(model_name, "openai/qwen4-35b-a3b")
            self.assertEqual(m.config.model_kwargs["api_base"], "http://127.0.0.1:18000/v1")
            self.assertEqual(m.config.model_kwargs["extra_body"]["chat_template_kwargs"], {"reasoning_effort": "low"})
            self.assertEqual(m.config.model_kwargs["temperature"], 1.0)
            self.assertEqual(m.config.model_kwargs.get("parallel_tool_calls"), expect_parallel)
            self.assertEqual(m.config.context_window, 393216)
            expected_tmpl = ms.TOOLCALL_FORMAT_ERROR if mode == "toolcall" else ms.TEXTBASED_FORMAT_ERROR
            self.assertEqual(m.config.format_error_template, expected_tmpl)

    def test_cli_base_url_key_override_without_env(self):
        clean_env = {k: v for k, v in __import__("os").environ.items()
                     if k not in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")}
        with patch.dict("os.environ", clean_env, clear=True):
            args = ms.build_argparser().parse_args([
                "--llm", "custom", "--model", "m-cli",
                "--base-url", "http://127.0.0.1:18000/v1", "--api-key", "cli-key",
            ])
            m, name, cfg = ms.build_model(args)
            self.assertEqual(name, "openai/m-cli")
            self.assertEqual(cfg.base_url, "http://127.0.0.1:18000/v1")
            self.assertEqual(m.config.model_kwargs["api_key"], "cli-key")

    def test_real_default_agent_end_to_end_offline(self):
        from minisweagent.models.litellm_textbased_model import LitellmTextbasedModel

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        data_dir, docs_dir, doc_text = self._write_fixture(root)

        # One contiguous verbatim quote covering value + row label + period + unit
        full_quote = doc_text.split("\n", 1)[1].strip()
        # Also include unit line via the prefix up to end of table
        full_quote = doc_text[doc_text.index("表1"): doc_text.index("</table>") + len("</table>")]
        good_ans = json.dumps({
            "verdict": "REFUTED", "corrected_value": 20.0, "corrected_unit": "%",
            "evidence": [{"doc_id": "doc_R00001", "quote": full_quote}],
        }, ensure_ascii=False)

        class FakeMsg:
            def __init__(self, content):
                self.content = content
                self.tool_calls = None

            def model_dump(self):
                return {"role": "assistant", "content": self.content, "tool_calls": None}

        class FakeResp:
            def __init__(self, content):
                self.choices = [types.SimpleNamespace(message=FakeMsg(content), finish_reason="stop")]

            def model_dump(self):
                return {"choices": [{"message": self.choices[0].message.model_dump()}]}

        # Scripted per task (each task gets its own agent/model via agent_factory)
        scripts = {
            "Q001": [
                "```mswea_bash_command\necho found R00001\n```",
                "```mswea_bash_command\ncat > answer.json <<'EOF'\n" + good_ans + "\nEOF\n```",
                "```mswea_bash_command\nprintf 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\\n' && cat answer.json\n```",
            ],
            # Model outputs prose (format error) and never submits -> LimitsExceeded
            "Q002": ["我正在分析，暂时没有输出代码块。"] * 5,
        }

        class ScriptedTextModel(LitellmTextbasedModel):
            def __init__(self, replies, **kw):
                super().__init__(**kw)
                self._replies = list(replies)

            def _query(self, messages, **kwargs):
                return FakeResp(self._replies.pop(0) if self._replies else "```mswea_bash_command\ntrue\n```")

        submitted_json = json.dumps({
            "verdict": "INSUFFICIENT", "corrected_value": None, "corrected_unit": None, "evidence": []
        })

        def factory(model, env, system_prompt, output_path, args):
            # Identify task by unique claim substring in rendered instance template? system_prompt is shared
            # shape; pass a queue per task deterministically via call counter below.
            idx = factory.counter
            factory.counter += 1
            if idx == 0:
                # Simulate the real bash side-effects in-process for deterministic cross-platform test,
                # while delegating submission marker check to real BwrapEnvironment._check_finished logic.
                replies = scripts["Q001"]
            else:
                replies = scripts["Q002"]

            m = ScriptedTextModel(replies, model_name="openai/fake", cost_tracking="ignore_errors")

            class InProcessBashEnv:
                work_dir = env.work_dir

                def get_template_vars(self, **kw):
                    return {"archive_dir": "/archive", "work_dir": "/work", "system": "Linux"}

                def serialize(self):
                    return {}

                def execute(self, action, cwd="", **kw):
                    cmd = action["command"]
                    if cmd.startswith("echo found"):
                        raw = "R00001_test.md\n"
                    elif cmd.startswith("cat > answer.json"):
                        (Path(self.work_dir) / "answer.json").write_text(good_ans, encoding="utf-8")
                        raw = ""
                    elif "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in cmd:
                        raw = ms.SUBMIT_MARKER + "\n" + good_ans + "\n"
                    else:
                        raw = ""
                    out = {"output": raw, "returncode": 0, "exception_info": ""}
                    ms._check_finished_output(out)
                    return out

            from minisweagent.agents.default import DefaultAgent
            agent = DefaultAgent(
                m, InProcessBashEnv(),
                system_template=system_prompt, instance_template="{{task}}",
                step_limit=args.max_turns, cost_limit=0, max_consecutive_format_errors=0,
                output_path=output_path, context={"context_class": "full"},
            )
            return agent

        factory.counter = 0

        out_json = root / "summary.json"
        traj_dir = root / "trajs"
        argv = [
            "--data-dir", str(data_dir), "--docs-dir", str(docs_dir),
            "--env", "local", "--work-root", str(root / "scratch"),
            "--out", str(out_json), "--traj-dir", str(traj_dir),
            "--max-turns", "3", "--ids", "Q001,Q002", "--binding-evidence",
        ]
        with patch("aca.run_model.DOCS_DIR", docs_dir):
            res = ms.main(argv, agent_factory=factory)

        summary = res["summary"]
        self.assertEqual(summary["n"], 2)
        self.assertEqual(summary["strict"], 1)
        self.assertEqual(summary["answered"], 1)
        self.assertEqual(summary["max_turns_exhausted"], 1)

        r1, r2 = res["results"]
        self.assertEqual(r1["qid"], "Q001")
        self.assertTrue(r1["score"]["strict"])
        self.assertTrue(r1["score"]["binding_ok"])
        self.assertEqual(r1["exit_status"], "Submitted")

        self.assertEqual(r2["qid"], "Q002")
        self.assertIsNone(r2["answer"])
        self.assertEqual(r2["error"], "max_turns_exhausted")
        # mini-swe counts every model query (including format errors) toward step_limit=3.
        self.assertEqual(r2["turns"], 3)
        self.assertEqual(r2["format_errors"], 3)

        # Full per-task trajectories saved and contain raw model responses + observations
        t1 = json.loads((traj_dir / "Q001.json").read_text(encoding="utf-8"))
        self.assertIn("messages", t1)
        self.assertTrue(any("mswea_bash_command" in (m.get("content") or "") for m in t1["messages"]))
        t2 = json.loads((traj_dir / "Q002.json").read_text(encoding="utf-8"))
        self.assertEqual(t2["info"]["exit_status"], "LimitsExceeded")

        saved = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(saved["harness"], "miniswe")
        self.assertTrue(saved["binding_evidence"])
        self.assertIn("claims_sha256", saved)


if __name__ == "__main__":
    unittest.main()
