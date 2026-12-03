"""The minimal Agent Loop: prompt -> model -> tool calls -> repeat."""

from __future__ import annotations

from typing import Callable

from llm import LLMClient
from models import Message, ToolCall
from tools import ToolRegistry

DEFAULT_SYSTEM_PROMPT = (
    "You are vk-agent, a concise and capable coding assistant. "
    "Use the available tools when you need to inspect or modify files or run commands."
)


class Agent:
    """Minimal protocol-agnostic agent loop.

    State is just a list of `Message` objects; LLM protocol differences live in
    `LLMClient`, and tool definitions/execution live in `ToolRegistry`.
    """

    def __init__(
        self,
        llm: LLMClient,
        tools: ToolRegistry | None = None,
        *,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        max_turns: int = 20,
        on_tool_call: Callable[[ToolCall], None] | None = None,
        on_tool_result: Callable[[ToolCall, str], None] | None = None,
    ) -> None:
        self.llm = llm
        self.tools = tools or ToolRegistry()
        self.system_prompt = system_prompt
        self.max_turns = max_turns
        self.on_tool_call = on_tool_call
        self.on_tool_result = on_tool_result
        self.messages: list[Message] = []

    def clear(self) -> None:
        """Reset conversation history."""
        self.messages.clear()

    async def run(self, user_input: str) -> str:
        """Run one user turn until the model responds without tool calls."""
        self.messages.append(Message(role="user", content=user_input))

        for _ in range(self.max_turns):
            response = await self.llm.complete(
                messages=self.messages,
                tools=self.tools.schemas(),
                system=self.system_prompt,
            )
            self.messages.append(
                Message(
                    role="assistant",
                    content=response.content,
                    tool_calls=response.tool_calls,
                )
            )

            if not response.tool_calls:
                return response.content

            for call in response.tool_calls:
                if self.on_tool_call:
                    self.on_tool_call(call)

                result = await self.tools.execute(call.name, call.arguments)

                if self.on_tool_result:
                    self.on_tool_result(call, result)

                self.messages.append(
                    Message(
                        role="tool",
                        content=result,
                        tool_call_id=call.id,
                    )
                )

        raise RuntimeError(f"Agent exceeded max_turns ({self.max_turns})")
