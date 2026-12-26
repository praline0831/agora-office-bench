"""Optional mini-swe-agent (bash-only) runner for ACA V3.2.

This module is completely opt-in: the legacy custom harness (`aca.run_model`) is
NOT modified and stays the default entry point.  Run this module explicitly:

  python -m aca.run_miniswe --data-dir data/aca_v3 \
      --llm custom --model qwen4-35b-a3b --max-turns 48 --binding-evidence \
      --chat-template-kwargs '{"reasoning_effort":"low"}'

Dependencies (not added to the main requirements.txt on purpose):
  pip install "mini-swe-agent>=2.2.8"
  # On Linux for strong isolation: install bubblewrap (provides `bwrap`).
  # For a quick unsandboxed smoke test only: pass `--env local`.

Design choices:
- Agent loop: mini-swe-agent `DefaultAgent` with a bash-only environment.
  - `--model-mode textbased` (default): `LitellmTextbasedModel`, parses ONE
    ```mswea_bash_command block per reply. Works even when an OpenAI-compatible
    gateway/vLLM does not emit native `tool_calls` cleanly.
  - `--model-mode toolcall`: `LitellmModel`, native bash tool call. Sets
    `parallel_tool_calls=False` by default so 1 step == 1 bash command.
- Sandboxing (`--env bwrap`, recommended on Linux):
  - fresh minimal root filesystem; `/archive` is bind-mounted READ-ONLY;
  - per-task empty scratch dir mounted writable at `/work` (cwd of every command);
  - network namespace unshared (`--unshare-net`), PID namespace unshared
    (`--unshare-pid`), environment cleared (`--clearenv`, so API keys in the host
    process env are NOT visible inside the sandbox);
  - neither the repo nor `gold.jsonl` / `claims.jsonl` is mounted into the sandbox.
  - `--env local` runs commands directly on the host in a scratch dir WITHOUT
    isolation; only use it for trusted smoke tests.
- Scoring: reuses `aca.run_model.norm_answer` and `aca.run_model.score_answer`
  (the exact legacy scoring path, including quote repair and optional layered
  `binding_score` when `--binding-evidence` is on, which matches the published
  legacy baselines).  Answers are only scored if the agent explicitly submits
  before termination (same semantics as legacy `answer` action vs timeout).
- Trajectories: full per-task mini-swe trajectories (all messages + raw model
  responses + observations) are saved under `<data-dir>/model_runs/miniswe_trajs/`,
  and a legacy-style summary JSON is checkpointed after every question.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from pipeline.llm import LLMConfig, get_config

from . import run_model as _legacy_rm
from .common import ROOT, read_jsonl
from .run_model import BINDING_PROMPT, SYSTEM_PROMPT as LEGACY_SYSTEM_PROMPT
from .run_model import norm_answer, score_answer

SUBMIT_MARKER = "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
ARCHIVE_MOUNT = "/archive"
WORK_MOUNT = "/work"
DEFAULT_DATA = ROOT / "data" / "aca_v3"


# ---------------------------------------------------------------- prompts
def legacy_submission_rules(binding: bool = True) -> str:
    """Extract the exact submission-rules block from legacy SYSTEM_PROMPT."""
    marker = "提交要求（确定性判分，请看仔细）："
    tail_marker = "先检索定位相关档案集合"
    text = marker + LEGACY_SYSTEM_PROMPT.split(marker, 1)[1].split(tail_marker, 1)[0]
    if binding:
        text += "\n" + BINDING_PROMPT.strip()
    return text.strip()


def build_system_prompt(archive_dir: str, work_dir: str, max_turns: int,
                        binding: bool = True, model_mode: str = "textbased") -> str:
    rules = legacy_submission_rules(binding=binding)
    if model_mode == "toolcall":
        format_rules = (
            "【回复格式：原生 bash 工具调用】\n"
            "每次回复只调用一次 bash 工具（恰好 1 个 bash tool call，command 参数为一条 bash 命令，"
            "可用 && 或换行连接多条 shell 语句）。不要用纯文本代替工具调用。分析思路简短即可。"
        )
    else:
        format_rules = (
            "【回复格式：每轮恰好一个 bash 代码块】\n"
            "每次回复必须恰好包含一个 mswea_bash_command 代码块，格式如下（代码块外可写简短分析）：\n"
            "THOUGHT: 下一步要查什么或算什么。\n"
            "```mswea_bash_command\n"
            "grep -l '关键词' " + archive_dir + "/*.md | head -20\n"
            "```\n"
            "每次回复只能有这一个代码块（多条 shell 语句可用 && 或换行写在这一个块内）。\n"
            "目录切换和环境变量不跨轮保留：每轮命令都在独立子 shell 中从工作目录启动。"
        )

    return f"""你是一名档案核验（claim audit）智能体，正在一个 Linux bash 环境中工作。你只有 bash 工具，但 bash 里可以自由使用 python3、grep、find、ls、sed、awk、head、cat 等系统工具（没有命令白名单，也没有禁用 python 计算）。

档案库：共 9,643 份真实工作档案（中文/英文财务报告、券商研报及跨领域文档，表格多为 HTML <table>），以只读方式挂载在 {archive_dir}/ 下（扁平目录，直接读其中的 .md 文件）。
- 文件名形如 R07431_xxx.md，对应的 doc_id 是 "doc_R07431"（文件名前缀 Rxxxxx 对应 doc_Rxxxxx）。
- 当前工作目录（每轮命令启动位置）是可写的草稿目录 {work_dir}/（你写到当前目录的文件跨轮保留，可用来存候选 doc_id 列表、Python 脚本、中间表格和证据草稿）。
- 注意：部分 HTML 表格单行非常长，不要直接 cat 整个文件或无过滤地 grep 整行大表，以免输出被截断；建议写 Python 脚本（标准库 re / html.parser / json / math 等）把表格解析成行标签+单元格后再筛选和计算，并用脚本核对计算过程。
- 档案仅供检索取证，不要联网搜索（沙箱无网络）。你可以在 {work_dir} 里随意运行 python3 脚本做精确计算、极差/均值/比值、scope 枚举与去重。

{format_rules}

任务与核验规则：
- 判断给定主张能否由档案事实推出：SUPPORTED / REFUTED / INSUFFICIENT。
- 先确定题目 scope 涉及的全部档案（跨档案极值/比较题必须把满足条件的候选档案集合找全，不能只看前几个搜索结果），再逐份核对行标签、期间、单位、口径，用 python3 精确计算。
- 交卷方式（两步，最后一步才结束任务）：
  1) 在当前工作目录写最终 JSON 文件 answer.json，例如用 heredoc：
     cat > answer.json <<'EOF'
     {{"verdict":"REFUTED","corrected_value":35.28,"corrected_unit":"个百分点","evidence":[{{"doc_id":"doc_R02392","quote":"原文逐字片段"}}]}}
     EOF
     （如果你是自己手写 JSON 字符串，请保证它是合法 JSON、UTF-8 编码；建议写完后先跑一条 `python3 -m json.tool answer.json` 或自己的 python 校验脚本，确认 JSON 可解析且每条 quote 确实是对应档案原文的连续子串。）
  2) 确认无误后，单独执行下面这一条交卷命令（不要在它前面拼接任何会输出内容的命令）：
     printf 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\\n' && cat answer.json
     该命令 stdout 第一行是结束标记，会立即终止任务并把后面的 answer.json 内容作为提交答案。
     注意：只有执行上述结束标记命令才算交卷；只写了 answer.json 文件但没执行交卷命令、直到预算耗尽，按未交卷处理。

你最多有 {max_turns} 次模型动作预算（格式错误未执行命令的轮次也计入预算）。请高效规划，不要反复无目的搜索。

{rules}
"""


TASK_TEMPLATE = """任务领域：{domain}
待核验主张：
{claim}

请开始：用 bash 命令检索档案并核验，准备就绪后按协议写入 answer.json 并执行交卷命令。"""


# ---------------------------------------------------------------- environments
def _raise_submitted(submission: str) -> None:
    from minisweagent.exceptions import Submitted
    raise Submitted({
        "role": "exit",
        "content": submission,
        "extra": {"exit_status": "Submitted", "submission": submission},
    })


def _check_finished_output(output: dict[str, Any]) -> None:
    lines = (output.get("output") or "").lstrip().splitlines(keepends=True)
    if lines and lines[0].strip() == SUBMIT_MARKER and output.get("returncode") == 0:
        _raise_submitted("".join(lines[1:]))


def _clip_output(s: str, limit: int) -> str:
    """Head + tail elision so error tracebacks at the END of output are never lost."""
    if limit <= 0 or len(s) <= limit:
        return s
    note_tmpl = "\n...[elided {n} chars of middle output (total={total}); use head/sed/python to inspect specific slices]...\n"
    reserve = len(note_tmpl.format(n="999999", total="9999999")) + 20
    budget = max(2, limit - reserve)
    head_n = int(budget * 0.6)
    tail_n = budget - head_n
    return s[:head_n] + note_tmpl.format(n=len(s) - head_n - tail_n, total=len(s)) + (s[-tail_n:] if tail_n else "")


TEXTBASED_FORMAT_ERROR = (
    "{% if finish_reason is defined and finish_reason in ['length', 'tool_calls'] -%}"
    "Your previous response reached the output token limit (finish_reason={{ finish_reason }}) before "
    "completing the bash block. Be much more concise and output exactly one mswea_bash_command block."
    "{%- else -%}"
    "Format error: {{ error }}\n"
    "Every reply MUST contain EXACTLY ONE code block fenced with the tag `mswea_bash_command` "
    "(NOT ```bash, NOT JSON, NOT plain text). Example:\n"
    "<example>\nTHOUGHT: Brief reason.\n```mswea_bash_command\ngrep -l '营业收入' /archive/R00*.md | head\n```\n</example>\n"
    "If you are done, write answer.json first and then submit via the COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT command."
    "{%- endif %}"
)

TOOLCALL_FORMAT_ERROR = (
    "{% if finish_reason is defined and finish_reason == 'length' -%}"
    "Your previous response hit max_tokens (finish_reason=length). Reduce reasoning length and emit a bash tool call."
    "{%- else -%}"
    "Format error: {{ error }}. You must call the `bash` tool with a JSON object containing a string field `command`. "
    "Do not answer with plain text or markdown code blocks."
    "{%- endif %}"
)


class BwrapEnvironment:
    """Hardened bubblewrap environment for mini-swe-agent (duck-typed Environment)."""

    def __init__(self, docs_dir: Path, work_dir: Path, timeout: int = 120,
                 max_output_chars: int = 12000, executable: str = "bwrap"):
        self.docs_dir = Path(docs_dir).resolve()
        self.work_dir = Path(work_dir).resolve()
        self.timeout = int(timeout)
        self.max_output_chars = int(max_output_chars)
        if not self.docs_dir.is_dir():
            raise FileNotFoundError(f"archive docs dir not found: {self.docs_dir}")
        self.work_dir.mkdir(parents=True, exist_ok=True)
        exe = executable if Path(executable).is_absolute() else (shutil.which(executable) or "")
        if not exe:
            raise RuntimeError(
                f"bubblewrap executable {executable!r} not found in PATH. "
                "Run on Linux with bubblewrap installed (e.g. `apt install bubblewrap`), "
                "or pass `--env local` only for unsandboxed smoke tests."
            )
        self.executable = exe
        self.wrapper_args = self._build_wrapper_args()

    def _build_wrapper_args(self) -> list[str]:
        args = [
            "--tmpfs", "/",
            "--ro-bind", "/usr", "/usr",
            "--ro-bind", "/etc", "/etc",
        ]
        # Support both merged-usr (symlink) and non-merged-usr layouts faithfully.
        for name in ("bin", "sbin", "lib", "lib64"):
            p = Path(f"/{name}")
            if p.is_symlink():
                args += ["--symlink", os.readlink(str(p)), f"/{name}"]
            elif p.is_dir():
                args += ["--ro-bind", f"/{name}", f"/{name}"]
        args += [
            "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--ro-bind", str(self.docs_dir), ARCHIVE_MOUNT,
            "--bind", str(self.work_dir), WORK_MOUNT,
            "--chdir", WORK_MOUNT,
            "--unshare-net", "--unshare-pid", "--unshare-user-try",
            "--die-with-parent",
            "--clearenv",
            "--setenv", "PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "--setenv", "HOME", WORK_MOUNT,
            "--setenv", "LANG", "C.UTF-8",
            "--setenv", "LC_ALL", "C.UTF-8",
            "--setenv", "PYTHONIOENCODING", "utf-8",
            "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        ]
        return args

    def build_command(self, command: str) -> list[str]:
        return [self.executable] + self.wrapper_args + ["bash", "-c", command]

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict[str, Any]:
        command = action.get("command", "")
        t = int(timeout or self.timeout)
        cmd = self.build_command(command)
        try:
            proc = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", timeout=t,
                start_new_session=(os.name == "posix"),
            )
            raw = proc.stdout or ""
            output: dict[str, Any] = {
                "output": _clip_output(raw, self.max_output_chars),
                "returncode": proc.returncode,
                "exception_info": "",
                "extra": {"raw_output_chars": len(raw), "truncated": len(raw) > self.max_output_chars},
            }
        except subprocess.TimeoutExpired as exc:
            raw = exc.stdout or ""
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="replace")
            output = {
                "output": _clip_output(raw, self.max_output_chars),
                "returncode": -1,
                "exception_info": f"Command timed out after {t}s (sandbox killed via --die-with-parent).",
                "extra": {"exception_type": "TimeoutExpired"},
            }
            return output
        # Submission check MUST run on the FULL unclipped stdout so a large answer.json
        # is never truncated. Clipping below only affects normal (non-final) observations.
        _check_finished_output({"output": raw, "returncode": output["returncode"]})
        return output

    def get_template_vars(self, **kwargs) -> dict[str, Any]:
        base = {
            "system": "Linux", "release": "bwrap-sandbox", "version": "sandbox", "machine": "x86_64",
            "archive_dir": ARCHIVE_MOUNT, "work_dir": WORK_MOUNT,
        }
        base.update(kwargs)
        return base

    def serialize(self) -> dict:
        return {
            "info": {
                "config": {
                    "environment_type": "aca.miniswe.BwrapEnvironment",
                    "docs_dir": str(self.docs_dir), "work_dir": str(self.work_dir),
                    "timeout": self.timeout, "max_output_chars": self.max_output_chars,
                    "wrapper_args": self.wrapper_args,
                }
            }
        }

    def cleanup(self) -> None:
        pass


class LocalEnvironment:
    """Unsandboxed local environment for smoke tests only (uses host shell)."""

    def __init__(self, docs_dir: Path, work_dir: Path, timeout: int = 120,
                 max_output_chars: int = 12000):
        self.docs_dir = Path(docs_dir).resolve()
        self.work_dir = Path(work_dir).resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = int(timeout)
        self.max_output_chars = int(max_output_chars)
        from minisweagent.environments.local import LocalEnvironment as MsweLocal
        self._inner = MsweLocal(cwd=str(self.work_dir), timeout=self.timeout)

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict[str, Any]:
        out = self._inner.execute(action, cwd=cwd or str(self.work_dir), timeout=timeout or self.timeout)
        raw = out.get("output") or ""
        out["output"] = _clip_output(raw, self.max_output_chars)
        out["extra"] = {**out.get("extra", {}), "raw_output_chars": len(raw), "truncated": len(raw) > self.max_output_chars}
        return out

    def get_template_vars(self, **kwargs) -> dict[str, Any]:
        base = dict(self._inner.get_template_vars())
        base.update({"archive_dir": str(self.docs_dir), "work_dir": str(self.work_dir)})
        base.update(kwargs)
        return base

    def serialize(self) -> dict:
        return self._inner.serialize()

    def cleanup(self) -> None:
        pass


# ---------------------------------------------------------------- model / agent
def build_extra_body(no_think: bool = False, chat_template_kwargs: str = "") -> dict:
    extra: dict[str, Any] = {}
    if chat_template_kwargs:
        parsed = json.loads(chat_template_kwargs)
        if not isinstance(parsed, dict):
            raise ValueError("--chat-template-kwargs must be a JSON object")
        extra["chat_template_kwargs"] = parsed
    if no_think:
        extra["enable_thinking"] = False
    return extra


def parse_kv_items(items: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--model-kwarg expects key=value, got {item!r}")
        k, v = item.split("=", 1)
        try:
            out[k.strip()] = json.loads(v)
        except json.JSONDecodeError:
            out[k.strip()] = v
    return out


def _make_transient_retry(max_attempts: int):
    """Retry ONLY transient failures (429 / 408 / 5xx / network timeouts); never retry 400/401/403.

    Stock mini-swe `retry` retries any non-abort exception (including HTTP 400 BadRequest)
    up to 10 times with exponential backoff up to 60s, which can burn ~10 minutes per task
    on a deterministic parameter error. This mirrors official AGORA's transient-only policy.
    """
    from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

    def _is_transient(exc: BaseException) -> bool:
        status = getattr(exc, "status_code", None)
        for attr in ("response", "cause"):
            obj = getattr(exc, attr, None)
            if status is None and obj is not None:
                status = getattr(obj, "status_code", None)
        if status is not None:
            return status in (408, 409, 429) or status >= 500
        name = type(exc).__name__
        return name in {
            "RateLimitError", "APITimeoutError", "APIConnectionError", "Timeout",
            "ConnectTimeout", "ReadTimeout", "RemoteProtocolError", "ServiceUnavailableError",
            "InternalServerError", "APIError",
        }

    def retry(*, logger, abort_exceptions):
        def _should(exc: BaseException) -> bool:
            if isinstance(exc, tuple(abort_exceptions)):
                return False
            return _is_transient(exc)

        return Retrying(
            reraise=True, stop=stop_after_attempt(max(1, int(max_attempts))),
            wait=wait_exponential(multiplier=3, min=5, max=45),
            retry=retry_if_exception(_should),
        )

    return retry


def preflight_model(model, args: argparse.Namespace) -> None:
    """Make ONE real model call before running 65 tasks to verify auth/params/format."""
    if args.model_mode == "toolcall":
        ping = "Call the bash tool once with command `echo ok`. Do not answer with plain text."
    else:
        ping = (
            "Reply with exactly ONE bash code block and nothing else, using this exact format:\n"
            "```mswea_bash_command\necho ok\n```"
        )
    try:
        msg = model.query([{"role": "user", "content": ping}], max_tokens=min(args.max_tokens, 2048))
    except Exception as exc:  # noqa: BLE001
        snippet = ""
        if hasattr(exc, "messages") and exc.messages:
            snippet = str(exc.messages[0].get("extra", {}).get("model_response") or exc.messages[0].get("content"))[:300]
        raise RuntimeError(
            f"Preflight LLM call failed before running tasks: {type(exc).__name__}: {str(exc)[:400]}\n"
            f"model_response={snippet!r}\n"
            f"Check --base-url/--api-key/model name, or extra_body (--chat-template-kwargs/--no-think) "
            f"compatibility with this gateway. Use --skip-preflight to override."
        ) from exc
    actions = (msg.get("extra") or {}).get("actions") or []
    if not actions or "command" not in actions[0]:
        raise RuntimeError(f"Preflight returned no bash action: {str(msg.get('content'))[:300]!r}")
    print(f"[preflight] LLM call OK; sample command={actions[0]['command'][:80]!r}")


def preflight_sandbox(env, args: argparse.Namespace) -> None:
    """Probe real sandbox (bwrap) before burning API tokens."""
    if args.env != "bwrap":
        print("[preflight] WARNING: --env local is UNSANDBOXED (host shell runs directly).")
        return
    # 1) python3 & bash basic execution
    out = env.execute({"command": "python3 -c \"import sys; print('PYOK', sys.version_info.major)\""})
    if out["returncode"] != 0 or "PYOK" not in out["output"]:
        raise RuntimeError(f"Preflight sandbox failed to run python3 inside bwrap: {out}")
    # 2) /archive must be non-empty and strictly read-only from inside bash
    out_ls = env.execute({"command": f"ls {ARCHIVE_MOUNT} | head -n 1"})
    if out_ls["returncode"] != 0 or not out_ls["output"].strip():
        raise RuntimeError(f"Preflight sandbox cannot list archive at {ARCHIVE_MOUNT}: {out_ls}")
    out_touch = env.execute({"command": f"touch {ARCHIVE_MOUNT}/.aca_ro_probe"})
    if out_touch["returncode"] == 0 or (env.docs_dir / ".aca_ro_probe").exists():
        (env.docs_dir / ".aca_ro_probe").unlink(missing_ok=True)
        raise RuntimeError("Preflight sandbox FAILED: /archive is WRITABLE from inside sandbox!")
    # 3) No API keys leaked into sandbox environment
    out_env = env.execute({"command": "env"})
    leaked = [w for w in ("API_KEY", "TOKEN", "SECRET") if w in out_env["output"].upper()]
    if leaked:
        raise RuntimeError(f"Preflight sandbox FAILED: sensitive env vars visible inside sandbox: {leaked}")
    print("[preflight] bwrap sandbox OK (python3 works, /archive read-only, env clean)")


def build_model(args: argparse.Namespace):
    import minisweagent.models.litellm_model as litellm_module
    from minisweagent.models.litellm_model import LitellmModel, LitellmModelConfig
    from minisweagent.models.litellm_textbased_model import (
        LitellmTextbasedModel, LitellmTextbasedModelConfig,
    )

    litellm_module.retry = _make_transient_retry(args.retry_attempts)

    if args.llm == "custom" and args.base_url and args.api_key:
        cfg = LLMConfig(base_url=args.base_url, api_key=args.api_key, model=args.model or os.getenv("LLM_MODEL", ""))
    else:
        try:
            cfg = get_config(args.llm, args.model)
        except ValueError:
            if not (args.base_url and args.api_key):
                raise
            cfg = LLMConfig(base_url=args.base_url, api_key=args.api_key, model=args.model)
    if args.base_url:
        cfg.base_url = args.base_url
    if args.api_key:
        cfg.api_key = args.api_key
    if args.model:
        cfg.model = args.model
    if not cfg.base_url or not cfg.api_key or not cfg.model:
        raise ValueError("model endpoint needs base_url, api_key and model name (via CLI flags or .env / presets)")

    model_kwargs: dict[str, Any] = {
        "api_base": cfg.base_url,
        "api_key": cfg.api_key,
        "max_tokens": args.max_tokens,
    }
    extra_body = build_extra_body(args.no_think, args.chat_template_kwargs)
    if extra_body:
        model_kwargs["extra_body"] = extra_body
    user_kw = parse_kv_items(args.model_kwarg)
    if "extra_body" in user_kw and isinstance(user_kw["extra_body"], dict):
        merged = {**model_kwargs.get("extra_body", {}), **user_kw.pop("extra_body")}
        model_kwargs["extra_body"] = merged
    model_kwargs.update(user_kw)
    if args.temperature is not None:
        model_kwargs.setdefault("temperature", args.temperature)

    if args.model_mode == "toolcall":
        model_cls, config_cls = LitellmModel, LitellmModelConfig
        fmt_tmpl = TOOLCALL_FORMAT_ERROR
        model_kwargs.setdefault("parallel_tool_calls", False)
    else:
        model_cls, config_cls = LitellmTextbasedModel, LitellmTextbasedModelConfig
        fmt_tmpl = TEXTBASED_FORMAT_ERROR

    model_name = args.litellm_model_name or f"openai/{cfg.model}"
    ctor_kwargs: dict[str, Any] = {
        "model_name": model_name,
        "model_kwargs": model_kwargs,
        "cost_tracking": "ignore_errors",
        "format_error_template": fmt_tmpl,
    }
    fields = getattr(config_cls, "model_fields", {})
    if args.context_window > 0 and (not fields or "context_window" in fields):
        ctor_kwargs["context_window"] = args.context_window
    return model_cls(**ctor_kwargs), model_name, cfg


def build_environment(args: argparse.Namespace, docs_dir: Path, work_dir: Path):
    if args.env == "bwrap":
        return BwrapEnvironment(
            docs_dir, work_dir, timeout=args.bash_timeout,
            max_output_chars=args.max_output_chars, executable=args.bwrap_bin,
        )
    return LocalEnvironment(
        docs_dir, work_dir, timeout=args.bash_timeout,
        max_output_chars=args.max_output_chars,
    )


def build_agent(model, env, system_prompt: str, output_path: Path, args: argparse.Namespace):
    from minisweagent.agents.default import AgentConfig, DefaultAgent

    kwargs: dict[str, Any] = {
        "system_template": system_prompt,
        "instance_template": "{{task}}",
        "step_limit": args.max_turns,
        "cost_limit": args.cost_limit,
        "max_consecutive_format_errors": args.max_consecutive_format_errors,
        "output_path": output_path,
    }
    fields = getattr(AgentConfig, "model_fields", {})
    optional = {
        "wall_time_limit_seconds": args.wall_time_limit,
        "context": {"context_class": args.context_class},
    }
    for k, v in optional.items():
        if not fields or k in fields:
            kwargs[k] = v
    return DefaultAgent(model, env, **kwargs)


# ---------------------------------------------------------------- solve / score
def solve_with_agent(agent, claim_row: dict, gold: dict, docs_meta: dict,
                     data_dir: Path, binding_required: bool = True,
                     output_path: Path | None = None, keep_workdir: bool = False,
                     docs_dir: Path | None = None,
                     verbose: Callable[[str], None] = print) -> dict:
    """Run one task on a constructed mini-swe-compatible agent and score like legacy."""
    qid = claim_row["id"]
    user_prompt = TASK_TEMPLATE.format(domain=claim_row.get("domain", ""), claim=claim_row["claim"])
    work_dir = Path(env_work_dir_from_agent(agent)) if env_work_dir_from_agent(agent) else None

    t0 = time.time()
    exc_info = None
    try:
        info = agent.run(task=user_prompt)
        if not isinstance(info, dict):
            info = {}
    except Exception as exc:  # noqa: BLE001 - keep batch going, mirror legacy resilience
        exc_info = f"{type(exc).__name__}: {str(exc)[:300]}"
        info = {"exit_status": type(exc).__name__, "submission": ""}

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if not output_path.exists() and hasattr(agent, "save"):
            try:
                agent.save(output_path)
            except Exception:  # noqa: BLE001
                pass

    submission = info.get("submission") or ""
    exit_status = info.get("exit_status") or ""
    ans = norm_answer(submission) if submission.strip() else None

    error = None
    if ans is not None and exit_status == "Submitted":
        pass
    elif ans is not None and not exit_status:
        # Custom agent implementations that omit exit_status but return a submission.
        error = None
    elif submission.strip():
        # Submitted marker was reached, but answer JSON could not be parsed into a verdict.
        error = "invalid_submission"
    else:
        if exit_status == "LimitsExceeded":
            error = "max_turns_exhausted"
        elif exc_info:
            error = f"exception: {exc_info}"
        else:
            error = f"exit_{exit_status}" if exit_status else "no_submission"

    messages = getattr(agent, "messages", []) or []
    format_errors = sum(
        1 for m in messages if isinstance(m, dict) and (m.get("extra") or {}).get("interrupt_type") == "FormatError"
    )
    n_actions = sum(
        len((m.get("extra") or {}).get("actions") or [])
        for m in messages if isinstance(m, dict) and m.get("role") == "assistant"
    )

    draft_exists = bool(work_dir is not None and (work_dir / "answer.json").exists())
    res: dict[str, Any] = {
        "qid": qid,
        "template": (claim_row.get("template_meta") or {}).get("template"),
        "claim": claim_row["claim"],
        "harness": "miniswe",
        "turns": int(getattr(agent, "n_calls", 0) or 0),
        "n_actions": n_actions,
        "format_errors": format_errors,
        "seconds": round(time.time() - t0, 1),
        "exit_status": exit_status,
        "answer": ans,
        "error": error,
        "draft_answer_file_exists": draft_exists,
        "trajectory_file": str(output_path) if output_path else "",
    }
    if ans is None and submission.strip():
        res["raw_submission"] = submission[:20000]
    if exc_info:
        res["exception"] = exc_info

    if ans is not None:
        # Fresh per-question text cache avoids accumulating gigabytes of doc text across 65 tasks.
        # Align legacy module DOCS_DIR with --docs-dir so custom corpus dirs are verified correctly.
        orig_docs_dir = _legacy_rm.DOCS_DIR
        if docs_dir is not None:
            _legacy_rm.DOCS_DIR = Path(docs_dir)
        try:
            row = score_answer(ans, gold, docs_meta, {}, binding_required=binding_required)
        finally:
            _legacy_rm.DOCS_DIR = orig_docs_dir
        res["score"] = row
        verbose(
            f"  => pred={row['pred']} verdict_ok={row['verdict_ok']} value_ok={row['value_ok']} "
            f"unit_ok={row['unit_ok']} evidence_covered={row.get('evidence_covered')}/{row.get('evidence_total')} "
            f"evidence_ok={row['evidence_ok']} STRICT={row['strict']}"
            + (f" binding={row.get('binding_facts_ok')}/{row.get('binding_total')}" if "binding_ok" in row else "")
        )
    else:
        verbose(f"  => NO ANSWER ({error}, exit_status={exit_status})")

    if work_dir is not None and not keep_workdir and work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
        res["workdir_cleaned"] = True
    return res


def env_work_dir_from_agent(agent) -> str:
    env = getattr(agent, "env", None)
    wd = getattr(env, "work_dir", None)
    if wd is not None:
        return str(wd)
    return ""


def summarize(results: list[dict]) -> dict:
    from collections import Counter

    n = len(results)
    answered = [r for r in results if r.get("answer") is not None]
    scored = [r.get("score") or {} for r in results]
    strict = sum(1 for s in scored if s.get("strict"))

    def _err_group(r: dict) -> str:
        e = r.get("error")
        if not e:
            return "ok"
        s = str(e)
        if s.startswith("exception:"):
            # e.g. "exception: ContextWindowExceededError: ..." -> group by exception class
            parts = s.split(":", 2)
            return ":".join(parts[:2]).strip()[:80]
        return s[:80]

    err_breakdown = dict(Counter(_err_group(r) for r in results))
    per_verdict: dict[str, dict[str, int]] = {}
    for r, s in zip(results, scored):
        g = s.get("gold")
        if not g:
            continue
        d = per_verdict.setdefault(g, {"n": 0, "answered": 0, "strict": 0})
        d["n"] += 1
        d["answered"] += int(r.get("answer") is not None)
        d["strict"] += int(bool(s.get("strict")))
    return {
        "n": n,
        "answered": len(answered),
        "no_answer": n - len(answered),
        "max_turns_exhausted": sum(1 for r in results if r.get("error") == "max_turns_exhausted"),
        "strict": strict,
        "strict_rate": round(strict / n, 4) if n else 0.0,
        "verdict_ok": sum(1 for s in scored if s.get("verdict_ok")),
        "evidence_ok_among_answered": sum(1 for s in [ (r.get("score") or {}) for r in answered ] if s.get("evidence_ok")),
        "binding_ok_among_answered": sum(1 for s in [ (r.get("score") or {}) for r in answered ] if s.get("binding_ok", True)),
        "mean_turns_answered": round(sum(r["turns"] for r in answered) / len(answered), 2) if answered else 0.0,
        "mean_seconds_answered": round(sum(r["seconds"] for r in answered) / len(answered), 2) if answered else 0.0,
        "mean_seconds_all": round(sum(r["seconds"] for r in results) / n, 2) if n else 0.0,
        "format_error_turns_total": sum(int(r.get("format_errors") or 0) for r in results),
        "error_breakdown": err_breakdown,
        "by_gold_verdict": per_verdict,
    }


def _git_info() -> dict:
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ROOT), capture_output=True, text=True, timeout=5)
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=str(ROOT), capture_output=True, text=True, timeout=5)
        return {
            "git_commit": sha.stdout.strip() if sha.returncode == 0 else "",
            "git_dirty": bool(dirty.stdout.strip()),
        }
    except Exception:  # noqa: BLE001
        return {}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- CLI
def build_argparser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Optional mini-swe-agent bash-only runner for ACA (legacy aca.run_model stays default)."
    )
    ap.add_argument("--ids", default="", help="comma-separated QIDs (default: all questions in data-dir)")
    ap.add_argument("--limit", type=int, default=0, help="take only first N selected questions (0 = all)")
    ap.add_argument("--llm", default="modelscope", choices=["custom", "intern", "sensenova", "modelscope"])
    ap.add_argument("--model", default="")
    ap.add_argument("--base-url", default="")
    ap.add_argument("--api-key", default="")
    ap.add_argument("--litellm-model-name", default="",
                    help="explicit litellm model string (default: openai/<model> for OpenAI-compatible endpoint)")
    ap.add_argument("--model-mode", default="textbased", choices=["textbased", "toolcall"],
                    help="textbased: ```mswea_bash_command block (default); toolcall: native bash tool_calls")
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA))
    ap.add_argument("--max-turns", type=int, default=48, help="LLM step limit (default 48 to match legacy t48 baselines)")
    ap.add_argument("--max-tokens", type=int, default=8192)
    ap.add_argument("--no-think", action="store_true")
    ap.add_argument("--chat-template-kwargs", default="")
    ap.add_argument("--model-kwarg", action="append", default=[],
                    help="extra litellm completion kwarg as key=json_value (repeatable), e.g. temperature=1.0")
    ap.add_argument("--temperature", type=float, default=None)
    ap.add_argument("--context-class", default="full", choices=["full", "compact", "truncate"],
                    help="full (default) preserves verbatim quotes; compact summarizes history when context is full")
    ap.add_argument("--context-window", type=int, default=0,
                    help="model context window tokens (only needed for compact/truncate on unregistered models)")
    ap.add_argument("--cost-limit", type=float, default=0.0, help="USD cost limit per task (0 = disabled)")
    ap.add_argument("--wall-time-limit", type=int, default=3600, help="per-task wall-clock limit seconds (0 = disabled)")
    ap.add_argument("--max-consecutive-format-errors", type=int, default=0,
                    help="stop after N consecutive format errors (0 = no extra early-stop; format errors still count steps)")
    ap.add_argument("--retry-attempts", type=int, default=6,
                    help="max retries for TRANSIENT model errors (429/5xx/timeouts); 4xx param errors never retry")
    ap.add_argument("--skip-preflight", action="store_true",
                    help="skip pre-run LLM ping + sandbox read-only/python3 self-test (not recommended)")
    ap.add_argument("--abort-on-systemic-errors", type=int, default=3,
                    help="abort batch early after N consecutive task-level exceptions (0 = never abort)")

    ap.add_argument("--binding-evidence", action=argparse.BooleanOptionalAction, default=True,
                    help="apply layered binding in strict (default True, matches published legacy baselines)")
    ap.add_argument("--env", default="bwrap", choices=["bwrap", "local"],
                    help="bwrap: isolated Linux bubblewrap sandbox (default); local: UNSANDBOXED smoke only")
    ap.add_argument("--bwrap-bin", default="bwrap")
    ap.add_argument("--docs-dir", default="", help="override archive docs dir (default: ROOT/data/real_agora/docs)")
    ap.add_argument("--work-root", default="", help="parent dir for per-task scratch dirs (default: system temp)")
    ap.add_argument("--bash-timeout", type=int, default=120, help="per-command timeout seconds (default 120)")
    ap.add_argument("--max-output-chars", type=int, default=12000, help="max observation chars fed back per command")
    ap.add_argument("--keep-workdir", action="store_true", help="keep per-task scratch dirs after run")

    ap.add_argument("--tag", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--traj-dir", default="", help="dir for full per-task mini-swe trajectory JSONs")
    return ap


def main(argv: list[str] | None = None, agent_factory: Callable | None = None) -> dict:
    """Run benchmark tasks. `agent_factory` is injectable for offline tests.

    agent_factory signature:
      (model, env, system_prompt, output_path, args) -> DefaultAgent-compatible object
    """
    args = build_argparser().parse_args(argv)
    data_dir = Path(args.data_dir)
    docs_dir = Path(args.docs_dir) if args.docs_dir else (ROOT / "data" / "real_agora" / "docs")

    docs_list = read_jsonl(data_dir / "docs.jsonl")
    docs_meta = {d["doc_id"]: d for d in docs_list}
    claims = {c["id"]: c for c in read_jsonl(data_dir / "claims.jsonl")}
    golds = {g["id"]: g for g in read_jsonl(data_dir / "gold.jsonl")}

    if args.ids:
        ids = [x.strip() for x in args.ids.split(",") if x.strip()]
        missing = [q for q in ids if q not in claims or q not in golds]
        if missing:
            raise SystemExit(f"unknown ids not found in {data_dir}: {missing}")
    else:
        ids = list(claims.keys())
    if args.limit > 0:
        ids = ids[: args.limit]
    if not ids:
        raise SystemExit("no questions selected (check --ids / --data-dir)")
    if not docs_dir.is_dir():
        raise SystemExit(f"archive docs dir not found: {docs_dir} (download/extract archive or pass --docs-dir)")

    run_tag = args.tag or f"miniswe_{(args.model or args.llm).replace('/', '_')}_t{args.max_turns}_{args.model_mode}"
    out_dir = data_dir / "model_runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out) if args.out else out_dir / f"{run_tag}_{datetime.now():%Y%m%d_%H%M%S}.json"
    traj_dir = Path(args.traj_dir) if args.traj_dir else (out_dir / "miniswe_trajs" / out_path.stem)
    traj_dir.mkdir(parents=True, exist_ok=True)

    model, model_name, cfg = (None, "", None)
    if agent_factory is None:
        model, model_name, cfg = build_model(args)
    else:
        try:
            from minisweagent import __version__ as mswe_ver
        except Exception:
            mswe_ver = "injected"
        model_name = args.model or args.litellm_model_name or "injected-model"
        cfg = type("Cfg", (), {"base_url": args.base_url, "model": args.model or model_name})()

    import minisweagent
    work_root = Path(args.work_root) if args.work_root else Path(tempfile.gettempdir())
    work_root.mkdir(parents=True, exist_ok=True)

    base_prompt_for_hash = build_system_prompt(
        ARCHIVE_MOUNT if args.env == "bwrap" else str(docs_dir.resolve()),
        WORK_MOUNT if args.env == "bwrap" else str(work_root.resolve()),
        args.max_turns, binding=args.binding_evidence, model_mode=args.model_mode,
    )

    print(
        f"=== mini-swe-agent run (opt-in): model={model_name} mode={args.model_mode} env={args.env} "
        f"n={len(ids)} max_turns={args.max_turns} max_tokens={args.max_tokens} "
        f"binding_evidence={args.binding_evidence} mini_version={minisweagent.__version__} ==="
    )
    print(f"questions: {ids[0] if ids else ''} .. {ids[-1] if ids else ''} ({len(ids)} total)")

    # Preflight: fail fast BEFORE running 65 tasks if sandbox or endpoint config is broken.
    if agent_factory is None and not args.skip_preflight:
        probe_work = Path(tempfile.mkdtemp(prefix="aca_mswe_preflight_", dir=str(work_root)))
        try:
            probe_env = build_environment(args, docs_dir, probe_work)
            preflight_sandbox(probe_env, args)
            if hasattr(probe_env, "cleanup"):
                probe_env.cleanup()
        finally:
            shutil.rmtree(probe_work, ignore_errors=True)
        preflight_model(model, args)
    elif agent_factory is not None:
        print("[preflight] skipped (injected agent_factory for offline test)")

    results: list[dict] = []
    consecutive_exceptions = 0
    aborted_early = False
    t_start = time.time()
    for idx, qid in enumerate(ids, 1):
        c, g = claims[qid], golds[qid]
        traj_path = traj_dir / f"{qid}.json"
        work_dir = Path(tempfile.mkdtemp(prefix=f"aca_mswe_{qid}_", dir=str(work_root)))

        if args.env == "bwrap":
            archive_shown, work_shown = ARCHIVE_MOUNT, WORK_MOUNT
        else:
            archive_shown, work_shown = str(docs_dir.resolve()), str(work_dir.resolve())
        sys_prompt = build_system_prompt(
            archive_shown, work_shown, args.max_turns,
            binding=args.binding_evidence, model_mode=args.model_mode,
        )
        env = build_environment(args, docs_dir, work_dir)

        print(f"\n[{idx}/{len(ids)}] {qid} template={(c.get('template_meta') or {}).get('template')} "
              f"gold={g['verdict']} (workdir={work_dir if args.keep_workdir else 'ephemeral'})")
        try:
            agent = (agent_factory or build_agent)(model, env, sys_prompt, traj_path, args)
            res = solve_with_agent(
                agent, c, g, docs_meta, data_dir,
                binding_required=args.binding_evidence, output_path=traj_path,
                keep_workdir=args.keep_workdir, docs_dir=docs_dir,
            )
        finally:
            if not args.keep_workdir and work_dir.exists():
                shutil.rmtree(work_dir, ignore_errors=True)
            if hasattr(env, "cleanup"):
                try:
                    env.cleanup()
                except Exception:  # noqa: BLE001
                    pass
        results.append(res)
        s = res.get("score")
        if s:
            print(f"  [{qid}] turns={res['turns']} actions={res['n_actions']} {res['seconds']}s "
                  f"STRICT={s['strict']} error={res['error']}")
        else:
            print(f"  [{qid}] turns={res['turns']} actions={res['n_actions']} {res['seconds']}s NO ANSWER ({res['error']})")

        if str(res.get("error") or "").startswith("exception:"):
            consecutive_exceptions += 1
        else:
            consecutive_exceptions = 0
        should_break = (args.abort_on_systemic_errors > 0
                        and consecutive_exceptions >= args.abort_on_systemic_errors)
        if should_break:
            aborted_early = True
            print(f"\n!! ABORTING EARLY: {consecutive_exceptions} consecutive task-level exceptions. "
                  "Check summary/trajectories before rerunning (fix config or raise --abort-on-systemic-errors).")

        payload = {
            "harness": "miniswe",
            "agent_framework": f"mini-swe-agent {getattr(minisweagent, '__version__', '')}",
            "model_mode": args.model_mode,
            "environment": args.env,
            "litellm_model_name": model_name,
            "model": cfg.model if cfg is not None else model_name,
            "llm": args.llm,
            "base_url": cfg.base_url if cfg is not None else args.base_url,
            "data_dir": str(data_dir),
            "docs_dir": str(docs_dir),
            "max_turns": args.max_turns,
            "max_tokens": args.max_tokens,
            "binding_evidence": args.binding_evidence,
            "no_think": args.no_think,
            "chat_template_kwargs": json.loads(args.chat_template_kwargs) if args.chat_template_kwargs else None,
            "context_class": args.context_class,
            "bash_timeout": args.bash_timeout,
            "max_output_chars": args.max_output_chars,
            "cost_limit": args.cost_limit,
            "wall_time_limit": args.wall_time_limit,
            "max_consecutive_format_errors": args.max_consecutive_format_errors,
            "extra_body": build_extra_body(args.no_think, args.chat_template_kwargs),
            "model_kwarg": args.model_kwarg,
            "system_prompt_sha256": hashlib.sha256(base_prompt_for_hash.encode("utf-8")).hexdigest(),
            "claims_sha256": _file_sha256(data_dir / "claims.jsonl"),
            "gold_sha256": _file_sha256(data_dir / "gold.jsonl"),
            **_git_info(),
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "elapsed_seconds": round(time.time() - t_start, 1),
            "ids": ids,
            "completed_ids": [r["qid"] for r in results],
            "aborted_early": aborted_early,
            "summary": summarize(results),
            "results": results,
        }
        tmp_out = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_out.replace(out_path)
        if should_break:
            break

    summary = summarize(results)
    summary["aborted_early"] = aborted_early
    print("\n================ SUMMARY (mini-swe-agent) ================")
    print(json.dumps({k: v for k, v in summary.items() if k != "by_gold_verdict"}, ensure_ascii=False, indent=2))
    print(f"saved -> {out_path}")
    print(f"per-task full trajectories -> {traj_dir}")
    return {"out_path": str(out_path), "summary": summary, "results": results}


if __name__ == "__main__":
    main()
