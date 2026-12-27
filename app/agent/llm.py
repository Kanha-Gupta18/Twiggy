"""Thin streaming wrapper over any OpenAI-compatible chat-completions endpoint
(Gemini's OpenAI endpoint, Groq, OpenRouter, Together, a local vLLM...)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import AsyncIterator

from openai import AsyncOpenAI

from app.config import settings

_client: AsyncOpenAI | None = None


def client() -> AsyncOpenAI:
    global _client
    if _client is None:
        if not settings.LLM_API_KEY:
            raise RuntimeError("LLM_API_KEY is not set. Configure LLM_BASE_URL / LLM_API_KEY / LLM_MODEL.")
        _client = AsyncOpenAI(base_url=settings.LLM_BASE_URL, api_key=settings.LLM_API_KEY, timeout=60, max_retries=2)
    return _client


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str = ""

    def parsed_args(self) -> dict:
        try:
            val = json.loads(self.arguments or "{}")
            return val if isinstance(val, dict) else {}
        except json.JSONDecodeError:
            return {}


@dataclass
class StepResult:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


async def complete(messages: list[dict], tools: list[dict]) -> AsyncIterator[tuple[str, object]]:
    """Yields ("delta", str) for streamed text and finally ("result", StepResult)."""
    kwargs = dict(model=settings.LLM_MODEL, messages=messages, temperature=settings.LLM_TEMPERATURE)
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    result = StepResult()

    if not settings.LLM_STREAM:
        resp = await client().chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        result.text = msg.content or ""
        for i, tc in enumerate(msg.tool_calls or []):
            result.tool_calls.append(ToolCall(id=tc.id or f"call_{i}", name=tc.function.name, arguments=tc.function.arguments or ""))
        if resp.usage:
            result.prompt_tokens, result.completion_tokens = resp.usage.prompt_tokens or 0, resp.usage.completion_tokens or 0
        if result.text:
            yield "delta", result.text
        yield "result", result
        return

    try:
        stream = await client().chat.completions.create(**kwargs, stream=True, stream_options={"include_usage": True})
    except Exception:  # some providers reject stream_options
        stream = await client().chat.completions.create(**kwargs, stream=True)

    slots: dict[int, ToolCall] = {}
    async for chunk in stream:
        if getattr(chunk, "usage", None):
            result.prompt_tokens = chunk.usage.prompt_tokens or 0
            result.completion_tokens = chunk.usage.completion_tokens or 0
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta is None:
            continue
        if delta.content:
            result.text += delta.content
            yield "delta", delta.content
        for tc in delta.tool_calls or []:
            idx = tc.index if tc.index is not None else len(slots)
            slot = slots.get(idx)
            if slot is None:
                slot = slots[idx] = ToolCall(id=tc.id or f"call_{idx}", name="")
            if tc.id:
                slot.id = tc.id
            if tc.function is not None:
                if tc.function.name and not slot.name:
                    slot.name = tc.function.name
                if tc.function.arguments:
                    slot.arguments += tc.function.arguments
    result.tool_calls = [slots[k] for k in sorted(slots) if slots[k].name]
    if not result.prompt_tokens:  # rough estimate when the provider doesn't report usage in streams
        result.prompt_tokens = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages) // 4
        result.completion_tokens = (len(result.text) + sum(len(t.arguments) for t in result.tool_calls)) // 4
    yield "result", result


def cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    return (prompt_tokens * settings.LLM_PRICE_IN_PER_MTOK + completion_tokens * settings.LLM_PRICE_OUT_PER_MTOK) / 1_000_000
