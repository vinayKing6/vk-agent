"""统一 LLM 客户端适配层（同时支持 OpenAI-compatible 与 Anthropic-compatible 协议）。

设计要点（对比原 vk-agent-proto 的核心改进）：
- 原项目在 agent.py 里为 OpenAI 和 Anthropic 各写了一套重复的 while 循环；
- 这里把协议差异全部封装在 llm.py 边界内：向上只暴露一个 `complete()` 方法，
  入参出参均使用 models.py 里的统一对象，让 loop.py 只需写一遍主循环。
"""

from __future__ import annotations

import json
import os
from typing import Any, Protocol
from urllib.parse import urlparse

from models import LLMResponse, Message, ToolCall


class LLMClient(Protocol):
    """Agent 主循环唯一依赖的最小模型接口（用 Protocol 方便测试时直接传入 FakeLLM）。"""

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        system: str,
    ) -> LLMResponse: ...


def _parse_json_args(raw: str | None) -> dict[str, Any]:
    """解析模型返回的工具参数 JSON 字符串。

    容错策略：若模型偶尔输出非法 JSON，不直接抛异常，而是包装为 `_invalid_json`
    交给 ToolRegistry 执行时报错并回传模型，让模型在下一轮自动修正参数。
    """
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        return {"_invalid_json": raw}


# ─── 协议消息转换器（统一 Message <-> OpenAI / Anthropic 格式） ───────


def to_openai_messages(messages: list[Message], system: str) -> list[dict[str, Any]]:
    """将统一消息列表转换为 OpenAI Chat Completions 要求的格式。

    OpenAI 协议特征：
    - system prompt 作为第一条 role="system" 消息放在列表开头；
    - 工具调用挂在 assistant.tool_calls 里，arguments 必须是 JSON 字符串；
    - 每条工具结果是一条独立的 role="tool" 消息，通过 tool_call_id 关联。
    """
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
    """将协议中立的工具 Schema 包装为 OpenAI function calling 格式。"""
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
    """将统一消息列表转换为 Anthropic Messages API 要求的格式。

    Anthropic 协议特征（容易踩坑的点）：
    - system prompt 不在 messages 里，而是作为顶层参数单独传入；
    - assistant 的文本和工具调用混在 content block 列表里（type="text" / "tool_use"）；
    - 没有 role="tool"！一轮中连续的多个 tool 结果必须合并成**同一条**
      role="user" 消息，里面放多个 type="tool_result" block。
    """
    result: list[dict[str, Any]] = []
    pending_tool_results: list[dict[str, Any]] = []

    def flush_tool_results() -> None:
        """把暂存的连续工具结果一次性合并成一条 user 消息写入。"""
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

        # 遇到非 tool 消息前，先把前面攒着的工具结果刷新出去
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
            # Anthropic 不允许 assistant content 为空列表，兜底放一个空文本块
            result.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})

    flush_tool_results()
    return result


def to_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将协议中立的工具 Schema 转换为 Anthropic tools 格式（字段名为 input_schema）。"""
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "input_schema": t["parameters"],
        }
        for t in tools
    ]


# ─── 具体模型提供商客户端实现 ─────────────────────────────────────


class OpenAIClient:
    """OpenAI 兼容接口适配器（适用于 OpenAI、DeepSeek OpenAI 端点、本地 vLLM 等）。"""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
        max_tokens: int | None = None,
    ) -> None:
        # 延迟导入 SDK：只在使用 OpenAI 时才要求安装 openai 包，核心循环与单测零外部依赖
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
        # 部分兼容接口在传入 tools=[] 时会报错，因此只在有工具时传递该字段
        if tools:
            params["tools"] = to_openai_tools(tools)
        if self.max_tokens is not None:
            params["max_tokens"] = self.max_tokens

        resp = await self._client.chat.completions.create(**params)
        message = resp.choices[0].message

        # 把 SDK 返回的工具调用对象标准化为内部 ToolCall 列表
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
    """Anthropic 兼容接口适配器（适用于 Claude 官方及 DeepSeek `/anthropic` 等代理端点）。"""

    def __init__(
        self,
        *,
        model: str,
        api_key: str | None = None,
        base_url: str | None = None,
        max_tokens: int = 8192,
    ) -> None:
        # 延迟导入 SDK，理由同 OpenAIClient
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

        # Anthropic 响应内容是混合 block 列表，分别提取文本块与工具调用块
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


# ─── 环境变量配置解析（兼容原 vk-agent-proto 的 .env 变量名） ─────────


def _clean_env(name: str) -> str | None:
    """读取环境变量并去除首尾空白；空字符串视作未配置。"""
    value = os.environ.get(name)
    return value.strip() or None if value is not None else None


def _is_anthropic_url(url: str | None) -> bool:
    """根据 Base URL 特征自动判断是否应走 Anthropic 协议。"""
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
    """从环境变量或最近的 .env 文件构造对应的 LLMClient。

    协议判定优先级（与 vk-agent-proto 保持一致，方便直接复用原有 .env）：
    1. 通用地址 `API` / `MINI_CLAUDE_API_BASE`：URL 含 `/anthropic` 或 `api.anthropic.com` 走 Anthropic，否则走 OpenAI；
    2. 专用地址 `OPENAI_BASE_URL` -> OpenAI；
    3. `ANTHROPIC_BASE_URL` 或 `ANTHROPIC_API_KEY` -> Anthropic；
    4. 兜底默认 OpenAI。
    """
    try:
        from dotenv import find_dotenv, load_dotenv

        # override=False 表示终端中已显式 export 的环境变量优先于 .env 文件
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
