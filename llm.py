"""Minimal unified LLM client supporting OpenAI-compatible and Anthropic-compatible APIs."""

from __future__ import annotations

import json
import os
from typing import Any, Protocol
from urllib.parse import urlparse

from models import LLMResponse, Message, ToolCall


class LLMClient(Protocol):
    """Single-method interface required by the Agent loop."""

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        system: str,
    ) -> LLMResponse: ...


def _parse_json_args(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        return {"_invalid_json": raw}


# ─── Protocol message adapters ─────────────────────────────────


def to_openai_messages(messages: list[Message], system: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if system:
        result.append({"role": "system", "content": system})

    for msg in messages:
        if msg.role == "user":
            result.append({"role": "user", "content": msg.content})
        elif msg.role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": msg.content or None}
            if msg.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                    for tc in msg.tool_calls
                ]
            result.append(entry)
        elif msg.role == "tool":
            result.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.tool_call_id or "",
                    "content": msg.content,
                }
            )
    return result


def to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["parameters"],
            },
        }
        for t in tools
    ]


def to_anthropic_messages(messages: list[Message]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    pending_tool_results: list[dict[str, Any]] = []

    def flush_tool_results() -> None:
        if pending_tool_results:
            result.append({"role": "user", "content": list(pending_tool_results)})
            pending_tool_results.clear()

    for msg in messages:
        if msg.role == "tool":
            pending_tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": msg.tool_call_id or "",
                    "content": msg.content,
                }
            )
            continue

        flush_tool_results()

        if msg.role == "user":
            result.append({"role": "user", "content": msg.content})
        elif msg.role == "assistant":
            blocks: list[dict[str, Any]] = []
            if msg.content:
                blocks.append({"type": "text", "text": msg.content})
            for tc in msg.tool_calls:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc.id,
                        "name": tc.name,
                        "input": tc.arguments,
                    }
                )
            result.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})

    flush_tool_results()
    return result


def to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "input_schema": t["parameters"],
        }
        for t in tools
    ]


# ─── Concrete provider clients ─────────────────────────────────


class OpenAIClient:
    """OpenAI-compatible chat completions adapter."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
        max_tokens: int | None = None,
    ) -> None:
        import openai

        self.model = model
        self.max_tokens = max_tokens
        self._client = openai.AsyncOpenAI(api_key=api_key, base_url=base_url)

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        system: str,
    ) -> LLMResponse:
        params: dict[str, Any] = {
            "model": self.model,
            "messages": to_openai_messages(messages, system),
        }
        if tools:
            params["tools"] = to_openai_tools(tools)
        if self.max_tokens is not None:
            params["max_tokens"] = self.max_tokens

        resp = await self._client.chat.completions.create(**params)
        message = resp.choices[0].message

        tool_calls = [
            ToolCall(
                id=tc.id,
                name=tc.function.name,
                arguments=_parse_json_args(tc.function.arguments),
            )
            for tc in (message.tool_calls or [])
            if getattr(tc, "type", "function") == "function"
        ]
        return LLMResponse(content=message.content or "", tool_calls=tool_calls)


class AnthropicClient:
    """Anthropic-compatible messages adapter."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
        max_tokens: int = 8192,
    ) -> None:
        import anthropic

        self.model = model
        self.max_tokens = max_tokens
        kwargs: dict[str, Any] = {}
        if api_key:
            kwargs["api_key"] = api_key
        if base_url:
            kwargs["base_url"] = base_url
        self._client = anthropic.AsyncAnthropic(**kwargs)

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        system: str,
    ) -> LLMResponse:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": to_anthropic_messages(messages),
        }
        if system:
            params["system"] = system
        if tools:
            params["tools"] = to_anthropic_tools(tools)

        resp = await self._client.messages.create(**params)

        texts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in resp.content:
            if block.type == "text":
                texts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=dict(block.input) if isinstance(block.input, dict) else {},
                    )
                )
        return LLMResponse(content="".join(texts), tool_calls=tool_calls)


# ─── Environment config helper (compatible with vk-agent-proto .env) ──


def _clean_env(name: str) -> str | None:
    value = os.environ.get(name)
    return value.strip() or None if value is not None else None


def _is_anthropic_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    path = (parsed.path or "").lower().rstrip("/")
    return (
        parsed.hostname == "api.anthropic.com"
        or path.endswith("/anthropic")
        or "/anthropic/" in path
    )


def create_llm_from_env(model: str | None = None) -> LLMClient:
    """Create an OpenAI or Anthropic client from .env / environment variables."""
    try:
        from dotenv import find_dotenv, load_dotenv

        env_path = find_dotenv(usecwd=True)
        load_dotenv(env_path or None, override=False)
    except ImportError:
        pass

    resolved_model = (
        model
        or _clean_env("MODEL")
        or _clean_env("MINI_CLAUDE_MODEL")
        or "deepseek-chat"
    )

    generic_key = _clean_env("APIKEY") or _clean_env("MINI_CLAUDE_API_KEY")
    openai_key = _clean_env("OPENAI_API_KEY")
    anthropic_key = _clean_env("ANTHROPIC_API_KEY")

    generic_base = _clean_env("API") or _clean_env("MINI_CLAUDE_API_BASE")
    openai_base = _clean_env("OPENAI_BASE_URL")
    anthropic_base = _clean_env("ANTHROPIC_BASE_URL")

    if generic_base:
        if _is_anthropic_url(generic_base):
            return AnthropicClient(
                model=resolved_model,
                api_key=generic_key or anthropic_key or openai_key,
                base_url=generic_base,
            )
        return OpenAIClient(
            model=resolved_model,
            api_key=generic_key or openai_key or anthropic_key,
            base_url=generic_base,
        )

    if openai_base:
        return OpenAIClient(
            model=resolved_model,
            api_key=generic_key or openai_key or anthropic_key,
            base_url=openai_base,
        )
    if anthropic_base or anthropic_key:
        return AnthropicClient(
            model=resolved_model,
            api_key=generic_key or anthropic_key or openai_key,
            base_url=anthropic_base,
        )
    return OpenAIClient(
        model=resolved_model,
        api_key=generic_key or openai_key,
    )
