"""Model providers.

The agent is written against the Anthropic Messages API (Claude). To allow running the prototype
for free, `GeminiClient` adapts Google's Gemini API (free tier, OpenAI-compatible endpoint) to the
small subset of the Anthropic client the agent uses: `client.messages.create(...)` /
`client.beta.messages.create(...)` returning content blocks (`text`, `tool_use`), a `stop_reason`
and `usage`. Agent loop, tools, guardrails and journal stay identical for both providers.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from types import SimpleNamespace
from typing import Any

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"


class ProviderError(Exception):
    """A non-Anthropic provider failed (network, quota, bad request)."""

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


def _block_get(block: Any, key: str, default=None):
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def _to_openai_messages(system: Any, messages: list[dict]) -> list[dict]:
    out: list[dict] = []
    if system:
        text = system if isinstance(system, str) else "\n\n".join(_block_get(b, "text", "") for b in system)
        out.append({"role": "system", "content": text})
    for msg in messages:
        role, content = msg["role"], msg["content"]
        if isinstance(content, str):
            out.append({"role": "user" if role != "assistant" else "assistant", "content": content})
            continue
        if role == "assistant":
            texts, calls = [], []
            for b in content:
                kind = _block_get(b, "type")
                if kind == "text":
                    texts.append(_block_get(b, "text", ""))
                elif kind == "tool_use":
                    # Echo the provider's raw tool call (it carries Gemini's thought signature).
                    raw = _block_get(b, "raw") or {
                        "id": _block_get(b, "id"), "type": "function",
                        "function": {"name": _block_get(b, "name"),
                                     "arguments": json.dumps(_block_get(b, "input"), ensure_ascii=False)},
                    }
                    calls.append(raw)
            entry: dict[str, Any] = {"role": "assistant", "content": "\n".join(texts) or None}
            if calls:
                entry["tool_calls"] = calls
            out.append(entry)
        else:
            texts = []
            for b in content:
                kind = _block_get(b, "type")
                if kind == "tool_result":
                    out.append({"role": "tool", "tool_call_id": _block_get(b, "tool_use_id"),
                                "content": _block_get(b, "content", "")})
                elif kind == "text":
                    texts.append(_block_get(b, "text", ""))
            if texts:
                out.append({"role": "user", "content": "\n".join(texts)})
    return out


def _to_openai_tools(tools: list[dict]) -> list[dict]:
    converted = []
    for t in tools:
        schema = {k: v for k, v in t["input_schema"].items() if k != "additionalProperties"}
        fn: dict[str, Any] = {"name": t["name"], "description": t["description"]}
        if schema.get("properties"):
            fn["parameters"] = schema
        converted.append({"type": "function", "function": fn})
    return converted


_STOP_MAP = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use", "content_filter": "refusal"}


class _GeminiMessages:
    def __init__(self, client: "GeminiClient"):
        self._client = client

    def create(self, *, model: str, max_tokens: int, messages: list[dict], system: Any = None,
               tools: list[dict] | None = None, **_ignored: Any):
        body: dict[str, Any] = {
            "messages": _to_openai_messages(system, messages),
            "max_tokens": max_tokens,
        }
        if tools:
            body["tools"] = _to_openai_tools(tools)
        # Free-tier models have separate daily quotas and get overloaded: fall back down the list.
        chain = [model] + [m for m in self._client.fallback_models if m != model]
        last: ProviderError | None = None
        for candidate in chain:
            try:
                data = self._client.post({**body, "model": candidate})
                break
            except ProviderError as exc:
                last = exc
                if not exc.retryable:
                    raise
        else:
            raise last or ProviderError("Gemini: no model answered")
        choice = data["choices"][0]
        msg = choice.get("message", {})
        content: list[SimpleNamespace] = []
        if msg.get("content"):
            content.append(SimpleNamespace(type="text", text=msg["content"]))
        for call in msg.get("tool_calls") or []:
            try:
                args = json.loads(call["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            content.append(SimpleNamespace(type="tool_use", id=call["id"], name=call["function"]["name"],
                                           input=args, raw=call))
        stop = "tool_use" if msg.get("tool_calls") else _STOP_MAP.get(choice.get("finish_reason"), "end_turn")
        u = data.get("usage") or {}
        usage = SimpleNamespace(input_tokens=u.get("prompt_tokens", 0), output_tokens=u.get("completion_tokens", 0),
                                cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return SimpleNamespace(content=content, stop_reason=stop, usage=usage, model=data.get("model", model),
                               _request_id=data.get("id"))


class GeminiClient:
    """Minimal Anthropic-shaped client for Gemini. Retries free-tier rate limits (429) with backoff."""

    def __init__(self, api_key: str | None = None, max_retries: int = 2, timeout: float = 120.0,
                 fallback_models: list[str] | None = None):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        env_chain = os.environ.get("ROSA_GEMINI_FALLBACKS", "gemini-3.5-flash,gemini-3-flash-preview,gemini-3.5-flash-lite")
        self.fallback_models = fallback_models if fallback_models is not None else [m.strip() for m in env_chain.split(",") if m.strip()]
        self.max_retries = max_retries
        self.timeout = timeout
        self.messages = _GeminiMessages(self)
        self.beta = SimpleNamespace(messages=self.messages)

    def post(self, body: dict) -> dict:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(GEMINI_URL, data=payload, method="POST", headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:500]
                transient = exc.code in (429, 500, 502, 503, 504)
                quota = exc.code == 429 and "quota" in detail.lower()
                if transient and not quota and attempt < self.max_retries:
                    time.sleep(float(exc.headers.get("retry-after") or min(30, 4 * 2 ** attempt)))
                    continue
                raise ProviderError(f"Gemini HTTP {exc.code}: {detail}", retryable=transient) from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt < self.max_retries:
                    time.sleep(4 * 2 ** attempt)
                    continue
                raise ProviderError(f"Gemini connection error: {exc}", retryable=True) from exc
        raise ProviderError("Gemini: retries exhausted")
