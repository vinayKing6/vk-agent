"""Phase 0 单元测试：验证最简 Agent Loop、工具执行以及 OpenAI/Anthropic 协议转换。

测试设计要点：
- 使用确定性的 FakeLLM 代替真实模型接口，零网络、零 Token 费用即可快速跑通所有核心路径。
"""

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
    """脚本化假模型：按预设顺序吐出响应，并记录每轮收到的消息快照。"""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[list[Message]] = []

    async def complete(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        system: str,
    ) -> LLMResponse:
        # 拷贝当前消息快照，方便断言每轮喂给模型的上下文是否正确
        self.calls.append(list(messages))
        return self._responses.pop(0)


class AgentLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_reply_without_tools(self) -> None:
        """场景 1：模型不调用工具直接回复，循环应 1 轮即结束。"""
        llm = FakeLLM([LLMResponse(content="hello back")])
        agent = Agent(llm=llm)

        answer = await agent.run("hi")

        self.assertEqual(answer, "hello back")
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual([m.role for m in agent.messages], ["user", "assistant"])

    async def test_multi_step_tool_loop(self) -> None:
        """场景 2：多轮工具闭环（先写文件 -> 再读文件 -> 汇总回复）及回调触发顺序。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "note.txt"
            llm = FakeLLM(
                [
                    # 第 1 轮：请求写文件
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
                    # 第 2 轮：请求读回刚写的文件做验证
                    LLMResponse(
                        tool_calls=[
                            ToolCall(
                                id="call_2",
                                name="read_file",
                                arguments={"file_path": str(target)},
                            )
                        ],
                    ),
                    # 第 3 轮：给出最终答案，退出循环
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
        """场景 3：模型幻觉出不存在的工具名时，不崩循环，而是把错误文本回传让模型恢复。"""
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
        """场景 4：模型持续调用工具不收敛时，超过 max_turns 应抛出 RuntimeError 熔断。"""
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
        """场景 5：验证内置异步 run_shell 工具正常执行并捕获标准输出。"""
        registry = create_default_tools()
        output = await registry.execute("run_shell", {"command": "echo ok_shell"})
        self.assertEqual(output, "ok_shell")

    def test_protocol_message_adapters(self) -> None:
        """场景 6：验证统一 Message 分别转换为 OpenAI 与 Anthropic 格式时的协议差异。"""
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

        # OpenAI：system 置顶 + 每条 tool 结果各自独立一条 role="tool"
        openai_msgs = to_openai_messages(messages, system="sys")
        self.assertEqual([m["role"] for m in openai_msgs], ["system", "user", "assistant", "tool", "tool"])
        self.assertEqual(len(openai_msgs[2]["tool_calls"]), 2)

        # Anthropic：同一轮连续的多个 tool 结果必须合并为一条 role="user" 消息
        anthropic_msgs = to_anthropic_messages(messages)
        self.assertEqual([m["role"] for m in anthropic_msgs], ["user", "assistant", "user"])
        self.assertEqual(len(anthropic_msgs[2]["content"]), 2)
        self.assertEqual(anthropic_msgs[2]["content"][0]["type"], "tool_result")
        self.assertEqual(anthropic_msgs[2]["content"][1]["tool_use_id"], "t2")


if __name__ == "__main__":
    unittest.main()
