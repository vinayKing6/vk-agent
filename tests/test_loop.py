"""Unit tests for the minimal vk_agent loop, tools, and protocol adapters."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from llm import to_anthropic_messages, to_openai_messages
from loop import Agent
from models import LLMResponse, Message, ToolCall
from tools import Tool, ToolRegistry, create_default_tools


class FakeLLM:
    """Deterministic scripted LLM for testing the agent loop without network calls."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[list[Message]] = []

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        system: str,
    ) -> LLMResponse:
        self.calls.append(list(messages))
        return self._responses.pop(0)


class AgentLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_reply_without_tools(self) -> None:
        llm = FakeLLM([LLMResponse(content="hello back")])
        agent = Agent(llm=llm)

        answer = await agent.run("hi")

        self.assertEqual(answer, "hello back")
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual([m.role for m in agent.messages], ["user", "assistant"])

    async def test_multi_step_tool_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "note.txt"
            llm = FakeLLM(
                [
                    LLMResponse(
                        content="Let me write the file.",
                        tool_calls=[
                            ToolCall(
                                id="call_1",
                                name="write_file",
                                arguments={"file_path": str(target), "content": "hello loop"},
                            )
                        ],
                    ),
                    LLMResponse(
                        tool_calls=[
                            ToolCall(
                                id="call_2",
                                name="read_file",
                                arguments={"file_path": str(target)},
                            )
                        ],
                    ),
                    LLMResponse(content="Verified content: hello loop"),
                ]
            )
            seen_events: list[str] = []
            agent = Agent(
                llm=llm,
                tools=create_default_tools(),
                on_tool_call=lambda c: seen_events.append(f"call:{c.name}"),
                on_tool_result=lambda c, r: seen_events.append(f"res:{c.name}:{r}"),
            )

            answer = await agent.run("Write and verify a file")

            self.assertEqual(answer, "Verified content: hello loop")
            self.assertEqual(len(llm.calls), 3)
            self.assertEqual(
                [m.role for m in agent.messages],
                ["user", "assistant", "tool", "assistant", "tool", "assistant"],
            )
            self.assertEqual(agent.messages[4].content, "hello loop")
            self.assertEqual(seen_events[0], "call:write_file")
            self.assertIn("res:read_file:hello loop", seen_events)

    async def test_unknown_tool_returns_error_to_model(self) -> None:
        llm = FakeLLM(
            [
                LLMResponse(tool_calls=[ToolCall(id="c1", name="missing_tool", arguments={})]),
                LLMResponse(content="Recovered after unknown tool"),
            ]
        )
        agent = Agent(llm=llm, tools=ToolRegistry())

        answer = await agent.run("try calling a missing tool")

        self.assertEqual(answer, "Recovered after unknown tool")
        self.assertIn("unknown tool", agent.messages[2].content)

    async def test_max_turns_guard(self) -> None:
        echo = Tool(
            name="ping",
            description="Return pong",
            parameters={"type": "object", "properties": {}},
            handler=lambda: "pong",
        )
        llm = FakeLLM(
            [
                LLMResponse(tool_calls=[ToolCall(id="1", name="ping")]),
                LLMResponse(tool_calls=[ToolCall(id="2", name="ping")]),
            ]
        )
        agent = Agent(llm=llm, tools=ToolRegistry([echo]), max_turns=2)

        with self.assertRaises(RuntimeError):
            await agent.run("loop forever")

    async def test_shell_tool(self) -> None:
        registry = create_default_tools()
        output = await registry.execute("run_shell", {"command": "echo ok_shell"})
        self.assertEqual(output, "ok_shell")

    def test_protocol_message_adapters(self) -> None:
        messages = [
            Message(role="user", content="check two things"),
            Message(
                role="assistant",
                content="checking",
                tool_calls=[
                    ToolCall(id="t1", name="a", arguments={"x": 1}),
                    ToolCall(id="t2", name="b", arguments={"y": 2}),
                ],
            ),
            Message(role="tool", content="res1", tool_call_id="t1"),
            Message(role="tool", content="res2", tool_call_id="t2"),
        ]

        openai_msgs = to_openai_messages(messages, system="sys")
        self.assertEqual([m["role"] for m in openai_msgs], ["system", "user", "assistant", "tool", "tool"])
        self.assertEqual(len(openai_msgs[2]["tool_calls"]), 2)

        anthropic_msgs = to_anthropic_messages(messages)
        # Consecutive tool messages must be grouped into one user message for Anthropic.
        self.assertEqual([m["role"] for m in anthropic_msgs], ["user", "assistant", "user"])
        self.assertEqual(len(anthropic_msgs[2]["content"]), 2)
        self.assertEqual(anthropic_msgs[2]["content"][0]["type"], "tool_result")
        self.assertEqual(anthropic_msgs[2]["content"][1]["tool_use_id"], "t2")


if __name__ == "__main__":
    unittest.main()
