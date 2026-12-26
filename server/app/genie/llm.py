"""LLM adapters. One OpenAI-compatible client covers Gemini, Groq and OpenRouter."""

from __future__ import annotations

import asyncio
import json
import time
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Provider-specific extras that must be echoed back verbatim. Gemini 3 puts its
    # thought_signature here ({"google": {"thought_signature": ...}}); omitting it gives HTTP 400.
    extra_content: dict[str, Any] | None = None


@dataclass
class LLMEvent:
    kind: str  # "text" | "tool_calls"
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)


class LLM(Protocol):
    name: str

    def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[LLMEvent]: ...


# Documented by Google as a last resort for function calls that did not come from a Gemini model
# (or came from a different one). Safe for correctness; only the model's reasoning continuity suffers.
DUMMY_THOUGHT_SIGNATURE = "skip_thought_signature_validator"


def prepare_messages(messages: list[dict], *, model: str, base_url: str) -> list[dict]:
    """Make the shared chat history acceptable to *this* model without touching the stored history.

    - Gemini 3.x requires a thought signature on tool calls, and it must come from the same model.
      Own signature -> returned unchanged. Missing (call made by Groq) or from another Gemini model -> dummy.
    - Every other provider/model gets tool calls with no provider-specific fields.
    Our private "_model" marker is never sent.
    """
    gemini3 = "googleapis.com" in base_url and model.startswith("gemini-3")
    out = []
    for m in messages:
        if not m.get("tool_calls"):
            out.append(m)
            continue
        calls = []
        for tc in m["tool_calls"]:
            ec = tc.get("extra_content") or {}
            tc = {k: v for k, v in tc.items() if k != "extra_content"}
            if gemini3:
                sig = (ec.get("google") or {}).get("thought_signature")
                own = bool(sig) and ec.get("_model") == model
                tc["extra_content"] = {"google": {"thought_signature": sig if own else DUMMY_THOUGHT_SIGNATURE}}
            calls.append(tc)
        out.append({**m, "tool_calls": calls})
    return out


class OpenAICompatLLM:
    def __init__(self, *, base_url: str, api_key: str, model: str, temperature: float = 0.2):
        from openai import AsyncOpenAI, Timeout  # the SDK's own Timeout type, whatever httpx it bundles

        self.client = AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=0,
                                 timeout=Timeout(connect=8, read=float(os.getenv("LLM_TIMEOUT", "30")), write=10, pool=10))
        self.model = model
        self.base_url = base_url
        self.temperature = temperature
        self.name = model

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[LLMEvent]:
        messages = prepare_messages(messages, model=self.model, base_url=self.base_url)
        extra: dict[str, Any] = {}
        if "googleapis.com" in self.base_url:
            extra["reasoning_effort"] = os.getenv("LLM_REASONING_EFFORT", "low")  # cuts time-to-first-token a lot
        resp = await self.client.chat.completions.create(
            model=self.model, messages=messages, tools=tools or None, tool_choice="auto" if tools else None,
            temperature=self.temperature, stream=True, **extra,
        )
        acc: dict[int, dict[str, str]] = {}
        async for chunk in resp:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if getattr(delta, "content", None):
                yield LLMEvent("text", text=delta.content)
            for tc in getattr(delta, "tool_calls", None) or []:
                idx = tc.index if tc.index is not None else len(acc)
                slot = acc.setdefault(idx, {"id": "", "name": "", "args": "", "extra": None})
                extra = (getattr(tc, "model_extra", None) or {}).get("extra_content")
                if extra:
                    slot["extra"] = {**extra, "_model": self.model}  # remember who signed it
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments
        if acc:
            calls = []
            for _, s in sorted(acc.items()):
                try:
                    args = json.loads(s["args"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                calls.append(ToolCall(id=s["id"] or f"call_{uuid.uuid4().hex[:12]}", name=s["name"],
                                      arguments=args, extra_content=s["extra"]))
            yield LLMEvent("tool_calls", calls=calls)


class AllProvidersFailed(RuntimeError):
    """Every configured model failed before producing output (overload, timeout, rate limit)."""


class LLMUnavailable(AllProvidersFailed):
    """Every model failed. `failures` maps model -> (kind, wait_seconds) so the UI can say why."""

    def __init__(self, failures: dict[str, tuple[str, float]], last: Exception | None):
        self.failures = failures
        super().__init__(f"All LLM providers failed: {last}")


_RETRY_IN = re.compile(r"(?:try again|retry) in ([\d.]+)\s*(ms|s)\b", re.I)
_RETRY_DELAY = re.compile(r"retryDelay['\"]?\s*:\s*['\"]?([\d.]+)s", re.I)


def classify_failure(exc: Exception) -> tuple[str, float]:
    """(kind, cooldown seconds). kinds: gone | quota | rate | busy | bad."""
    status = getattr(exc, "status_code", None)
    text = f"{exc} {getattr(exc, 'body', '')}"
    if status == 404:
        return "gone", 3600.0  # model not available to this key; do not keep asking
    if status == 429:
        m = _RETRY_IN.search(text)
        if m:
            secs = float(m.group(1)) / (1000.0 if m.group(2).lower() == "ms" else 1.0)
            return "rate", secs + 0.5
        m = _RETRY_DELAY.search(text)
        if m:
            return "rate", float(m.group(1)) + 0.5
        if "perday" in text.lower().replace("_", "").replace(" ", ""):
            return "quota", 1800.0  # daily free quota used up
        return "quota", 120.0
    if status == 400:
        return "bad", 30.0
    return "busy", 60.0  # 5xx, timeouts, connection errors


class FallbackLLM:
    """Try models in order; fall back only if one fails before producing any output.

    Retries live here and nowhere else (the SDK client has max_retries=0), so worst-case time is bounded.
    A failed model is put on a cooldown that depends on *why* it failed (see classify_failure): a 404 model
    sleeps for an hour, a quota-exhausted one for minutes, a rate-limited one only for the seconds the
    provider asked for. Short rate limits are waited out between passes instead of failing the turn.
    """

    MAX_WAIT = 8.0

    def __init__(self, llms: list[LLM], *, cooldown: float | None = None, passes: int = 2, pause: float = 1.5,
                 clock: Callable[[], float] = time.monotonic):
        self.llms = llms
        self.name = "+".join(l.name for l in llms)
        self.fixed_cooldown, self.passes, self.pause, self.clock = cooldown, passes, pause, clock
        self._bad_until: dict[str, float] = {}

    def _order(self) -> list[LLM]:
        now = self.clock()
        healthy = [l for l in self.llms if self._bad_until.get(l.name, 0) <= now]
        cooling = sorted((l for l in self.llms if l not in healthy), key=lambda l: self._bad_until[l.name])
        return healthy + cooling  # cooling models are still tried last, never dropped

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[LLMEvent]:
        log = logging.getLogger("genie.llm")
        last: Exception | None = None
        failures: dict[str, tuple[str, float]] = {}
        for p in range(self.passes):
            short_waits: list[float] = []
            for llm in self._order():
                started = False
                try:
                    t0 = self.clock()
                    async for ev in llm.stream(messages, tools):
                        started = True
                        yield ev
                    self._bad_until.pop(llm.name, None)
                    log.info("LLM %s ok in %.1fs", llm.name, self.clock() - t0)
                    return
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    kind, wait = classify_failure(exc)
                    log.warning("LLM %s failed (pass %d, %s): %s | body=%s", llm.name, p + 1, kind, str(exc)[:160],
                                str(getattr(exc, "body", ""))[:400])
                    if started:
                        raise
                    failures[llm.name] = (kind, wait)
                    self._bad_until[llm.name] = self.clock() + (self.fixed_cooldown if self.fixed_cooldown is not None else wait)
                    if kind == "rate" and wait <= self.MAX_WAIT:
                        short_waits.append(wait)
            if p + 1 < self.passes:
                await asyncio.sleep(min(short_waits) if short_waits else self.pause)
        raise LLMUnavailable(failures, last)


class ScriptedLLM:
    """Deterministic stand-in for tests and offline demos.

    `script` is a function (messages) -> (text, [ (tool_name, args), ... ]).
    """

    name = "scripted"

    def __init__(self, script: Callable[[list[dict]], tuple[str, list[tuple[str, dict]]]]):
        self.script = script
        self.calls = 0

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[LLMEvent]:
        self.calls += 1
        text, calls = self.script(messages)
        if text:
            yield LLMEvent("text", text=text)
        if calls:
            yield LLMEvent("tool_calls", calls=[ToolCall(id=f"call_{self.calls}_{i}", name=n, arguments=a) for i, (n, a) in enumerate(calls)])


# llama-3.3-70b-versatile was shut down by Groq on 2026-08-16 (404); Groq recommends gpt-oss-120b.
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
from .. import config as _config  # noqa: F401  (loads server/.env before any os.environ read)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
# Google's docs now steer new projects to the 3.x Flash models; gemini-2.5-* is limited to
# projects that already used it and is scheduled for shutdown, which surfaces as HTTP 404.
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
# Tried in order when a model is overloaded (503), rate-limited (429) or unavailable (404).
# Order = measured speed on a real key: flash-lite 1-3 s per call, flash 12-24 s, gemini-3.8-flash mostly 503.
# Safety never depends on the model (the kernel enforces it), so speed decides the order. Override with LLM_MODEL.
# Free-tier quota is per model, so more models = more headroom.
# (gemini-2.5-flash now answers 404 "no longer available to new users", so it is not in the default chain.)
DEFAULT_GEMINI_CHAIN = ("gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-3.1-flash-lite", DEFAULT_GEMINI_MODEL)


class LLMConfigError(ValueError):
    """The LLM environment variables are unusable. The message says exactly what to fix."""


def resolve_llm_config(env: dict | None = None) -> dict | None:
    """Validate and normalise LLM settings. Returns None when no key is set; never includes the key in errors."""
    env = os.environ if env is None else env
    key = (env.get("LLM_API_KEY") or env.get("GEMINI_API_KEY") or "").strip().strip('"').strip("'")
    if not key:
        return None
    base = (env.get("LLM_BASE_URL") or GEMINI_BASE_URL).strip()
    if not base.startswith(("http://", "https://")):
        raise LLMConfigError("LLM_BASE_URL must start with https:// (got %r)" % base[:40])
    for suffix in ("chat/completions", "chat/completions/"):
        if base.endswith(suffix):  # the SDK appends this itself; leaving it in causes a 404
            base = base[: -len(suffix)]
    base = base.rstrip("/") + "/"
    raw = env.get("LLM_MODEL")
    names = [m.strip() for m in raw.split(",")] if raw and raw.strip() else list(DEFAULT_GEMINI_CHAIN)
    models = []
    for model in names:
        if model.startswith("models/"):  # native Gemini naming; the OpenAI-compatible endpoint wants the bare id
            model = model[len("models/"):]
        if not model or " " in model:
            raise LLMConfigError("LLM_MODEL must be one or more comma-separated model ids like %s (got %r)" % (DEFAULT_GEMINI_MODEL, model))
        if model not in models:
            models.append(model)
    return {"api_key": key, "base_url": base, "model": models[0], "models": models}


def llm_from_env() -> LLM | None:
    """Gemini by default (free tier); Groq as an automatic fallback when both keys are set."""
    llms: list[LLM] = []
    cfg = resolve_llm_config()
    if cfg:
        for m in cfg["models"]:
            llms.append(OpenAICompatLLM(base_url=cfg["base_url"], api_key=cfg["api_key"], model=m))
    gkey = os.getenv("GROQ_API_KEY")
    if gkey:
        llms.append(OpenAICompatLLM(base_url="https://api.groq.com/openai/v1", api_key=gkey.strip(),
                                    model=os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL)))
    if not llms:
        return None
    return llms[0] if len(llms) == 1 else FallbackLLM(llms)
