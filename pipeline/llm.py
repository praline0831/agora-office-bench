"""Thin LLM client over OpenAI-compatible gateways.

Built-in presets:
  - intern     书生 gateway          (INTERN_BASE / INTERN_KEY / INTERN_MODEL)
  - modelscope 魔搭 free inference   (MODELSCOPE_BASE / MODELSCOPE_TOKEN / MODELSCOPE_MODEL)
  - sensenova  SenseNova flash       (OPENAI_API_BASE / OPENAI_API_KEY / SENSE_NOVA_MODEL)
  - custom     ANY OpenAI-compatible endpoint (LLM_BASE_URL / LLM_API_KEY / LLM_MODEL)

The `custom` preset is what team members should use with their own token: set
LLM_BASE_URL / LLM_API_KEY / LLM_MODEL in .env (see .env.example) and pass
`--llm custom --model <your-model-id>`. Any endpoint that speaks the OpenAI
Chat Completions API (vLLM, One-API, OpenAI, DeepSeek, Moonshot, ...) works.

Robustness notes learned from prior runs in this repo:
  - reasoning models hang with huge token budgets -> keep max_completion_tokens modest
  - gateways occasionally return empty content -> retry
  - no proxy -> pass proxy=None explicitly
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from openai import OpenAI

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(_HERE, ".env"), override=False)


@dataclass
class LLMConfig:
    base_url: str
    api_key: str
    model: str
    max_completion_tokens: int = 2048
    timeout: float = 60.0
    retries: int = 6
    temperature: Optional[float] = None
    extra_body: Optional[dict] = None


def get_config(which: str = "intern", model: str = "") -> LLMConfig:
    """Return a config for 'intern' (书生) or 'sensenova'.

    `model` overrides the default model on the chosen endpoint, enabling quick
    A/B baseline runs (e.g. qwen3.8-27b vs Sage-A1.5) without editing .env.
    """
    if which == "intern":
        cfg = LLMConfig(
            base_url=os.getenv("INTERN_BASE", "https://discovery-api.intern-ai.org.cn/v1"),
            api_key=os.getenv("INTERN_KEY", ""),
            model=os.getenv("INTERN_MODEL", "Sage-A1.5"),
        )
    elif which == "sensenova":
        cfg = LLMConfig(
            base_url=os.getenv("OPENAI_API_BASE", "https://token.sensenova.cn/v1"),
            api_key=os.getenv("OPENAI_API_KEY", ""),
            model=os.getenv("SENSE_NOVA_MODEL", "sensenova-6.8-flash-lite"),
        )
    elif which == "modelscope":
        cfg = LLMConfig(
            base_url=os.getenv("MODELSCOPE_BASE", "https://api-inference.modelscope.cn/v1"),
            api_key=os.getenv("MODELSCOPE_TOKEN", ""),
            model=os.getenv("MODELSCOPE_MODEL", "Qwen/Qwen3.8-27B"),
        )
    elif which == "custom":
        # Generic OpenAI-compatible endpoint. Team members put their own token
        # and model id here (see .env.example); no code change required.
        cfg = LLMConfig(
            base_url=os.getenv("LLM_BASE_URL", os.getenv("OPENAI_API_BASE", "")),
            api_key=os.getenv("LLM_API_KEY", os.getenv("OPENAI_API_KEY", "")),
            model=os.getenv("LLM_MODEL", ""),
        )
        if not cfg.base_url or not cfg.api_key:
            raise ValueError(
                "custom endpoint needs LLM_BASE_URL and LLM_API_KEY in .env "
                "(see .env.example)"
            )
    else:
        raise ValueError(
            f"unknown endpoint: {which} (choose intern | modelscope | sensenova | custom)"
        )
    if model:
        cfg.model = model
    return cfg


def make_llm(which: str = "intern", model: str = "",
             base_url: str = "", api_key: str = "") -> "LLM":
    """Build an LLM, optionally overriding endpoint/key from CLI flags.

    Handy for one-off runs against a teammate's gateway without editing .env:
        --llm custom --model gpt-4o --base-url https://api.openai.com/v1 \\
            --api-key sk-...
    If base_url/api_key are empty, the preset's .env values are used.
    """
    cfg = get_config(which, model=model)
    if base_url:
        cfg.base_url = base_url
    if api_key:
        cfg.api_key = api_key
    return LLM(config=cfg)


class LLM:
    def __init__(self, config: Optional[LLMConfig] = None, which: str = "intern", model: str = ""):
        self.cfg = config or get_config(which, model=model)
        # larger reasoning models (qwen3.8-27b etc.) need a longer wall-clock budget
        self.cfg.timeout = max(self.cfg.timeout, 180.0)
        self.client = OpenAI(
            base_url=self.cfg.base_url,
            api_key=self.cfg.api_key,
            timeout=self.cfg.timeout,
            max_retries=0,
        )

    def chat(
        self,
        messages: List[Dict[str, str]],
        max_completion_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> str:
        """Send a chat completion; return the message content. Retries empty/error replies."""
        kwargs: Dict[str, Any] = {
            "model": self.cfg.model,
            "messages": messages,
            "max_completion_tokens": max_completion_tokens or self.cfg.max_completion_tokens,
        }
        temp = temperature if temperature is not None else self.cfg.temperature
        if temp is not None:
            kwargs["temperature"] = temp
        if self.cfg.extra_body:
            kwargs["extra_body"] = self.cfg.extra_body

        # Reasoning models (qwen3.8-27b, Sage minimal, ...) often put their final
        # answer in `reasoning_content` and leave `content` empty. Track it so we
        # can surface a useful fallback instead of failing the whole call.
        last_reasoning = ""
        last_err: Optional[Exception] = None
        for attempt in range(self.cfg.retries):
            try:
                resp = self.client.chat.completions.create(**kwargs)
                msg = resp.choices[0].message
                content = (msg.content or "").strip()
                if content:
                    return content
                reasoning = (getattr(msg, "reasoning_content", "") or "").strip()
                if reasoning:
                    last_reasoning = reasoning
                    # reasoning models sometimes emit the answer only here; return
                    # the tail so <answer> extraction can still find it.
                    return reasoning
                last_err = RuntimeError("empty content and reasoning")
            except Exception as e:  # noqa: BLE001 - gateway errors vary
                last_err = e
                # rate-limit: back off generously (gateway counts req/min)
                if "429" in str(e) or "rate_limit" in str(e):
                    time.sleep(20.0 * (attempt + 1))
                    continue
            time.sleep(1.0 * (attempt + 1))
        if last_reasoning:
            return last_reasoning
        raise RuntimeError(f"LLM call failed after {self.cfg.retries} attempts: {last_err}")

    def one_shot(self, prompt: str, system: str = "", **kw) -> str:
        messages: List[Dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return self.chat(messages, **kw)
