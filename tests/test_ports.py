"""P1.1 契约测试：模型请求、工具结果和消息序列保持原样。"""

from copy import deepcopy
import unittest

from loop import Agent
from models import LLMResponse, Message, ToolCall
from runtime.adapters import LLMAdapter, ToolRegistryAdapter, adapt_ports
from runtime.ports import RunPorts
from tools import Tool, ToolRegistry


class FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    async def complete(self, messages, tools, system):
        self.requests.append(deepcopy((messages, tools, system)))
        return self.responses.pop(0)


class PortTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_adapter_preserves_request_and_response_identity(self):
        """用对象身份确认适配器直接透传请求和响应，没有复制或改写。"""
        response = LLMResponse("hello", [ToolCall("c1", "echo", {"value": "你好"})])
        messages = [Message("user", "hi")]
        schemas = [{"name": "echo"}]

        class Client:
            async def complete(inner, **kwargs):
                self.assertIs(kwargs["messages"], messages)
                self.assertIs(kwargs["tools"], schemas)
                self.assertEqual(kwargs["system"], "custom system")
                return response

        self.assertIs(await LLMAdapter(Client()).infer(messages, schemas, "custom system"), response)

    async def test_legacy_and_port_paths_match_original_message_sequence(self):
        """同一响应脚本跑两种装配方式，核对请求、历史和回调符合 P0 顺序。"""
        calls = [ToolCall("c1", "echo", {"value": "你好"}), ToolCall("c2", "missing")]
        responses = [LLMResponse("checking", calls), LLMResponse("done"), LLMResponse("next")]
        expected_history = [
            Message("user", "first"),
            Message("assistant", "checking", calls),
            Message("tool", "你好", tool_call_id="c1"),
            Message("tool", "Error: unknown tool 'missing'", tool_call_id="c2"),
            Message("assistant", "done"),
            Message("user", "second"),
            Message("assistant", "next"),
        ]
        for explicit_ports in (False, True):
            with self.subTest(explicit_ports=explicit_ports):
                llm = FakeLLM(deepcopy(responses))
                registry = ToolRegistry([Tool("echo", "Echo input", {"type": "object"}, lambda value: value)])
                events = []
                kwargs = {"ports": adapt_ports(llm, registry)} if explicit_ports else {"llm": llm, "tools": registry}
                agent = Agent(
                    **kwargs, system_prompt="system",
                    on_tool_call=lambda call: events.append(("call", call.id)),
                    on_tool_result=lambda call, result: events.append(("result", call.id, result)),
                )
                self.assertEqual(await agent.run("first"), "done")
                self.assertEqual(await agent.run("second"), "next")
                self.assertEqual(agent.messages, expected_history)
                self.assertEqual(llm.requests, [
                    (expected_history[:1], registry.schemas(), "system"),
                    (expected_history[:4], registry.schemas(), "system"),
                    (expected_history[:6], registry.schemas(), "system"),
                ])
                self.assertEqual(events, [
                    ("call", "c1"), ("result", "c1", "你好"),
                    ("call", "c2"), ("result", "c2", "Error: unknown tool 'missing'"),
                ])
                agent.clear()
                self.assertEqual(agent.messages, [])

    async def test_native_ports_need_no_client_or_registry(self):
        """Fake 直接实现端口方法即可运行，验证 Loop 不要求具体客户端或 Registry。"""
        call = ToolCall("fake1", "fake")
        seen = []

        class FakeModel:
            async def infer(inner, messages, tools, system):
                seen.append(deepcopy(messages))
                return LLMResponse(tool_calls=[call]) if len(seen) == 1 else LLMResponse("finished")

        class FakeTools:
            def schemas(inner):
                return []

            async def execute(inner, received):
                self.assertIs(received, call)
                return "observation"

        agent = Agent(ports=RunPorts(FakeModel(), FakeTools()))
        self.assertEqual(await agent.run("go"), "finished")
        self.assertEqual(seen[1][-1], Message("tool", "observation", tool_call_id="fake1"))

    async def test_tool_adapter_keeps_errors_sync_async_and_live_schemas(self):
        """适配器继续使用实时 Registry，其结果转换和错误处理保持原样。"""
        def fail():
            raise ValueError("boom")

        async def async_value():
            return "async value"

        registry = ToolRegistry([Tool("fail", "", {}, fail)])
        adapter = ToolRegistryAdapter(registry)
        registry.register(Tool("async", "", {}, async_value))
        registry.register(Tool("number", "", {}, lambda: 42))
        self.assertEqual(adapter.schemas(), registry.schemas())
        for name, expected in [("fail", "Error executing 'fail': boom"), ("async", "async value"), ("number", "42"), ("unknown", "Error: unknown tool 'unknown'")]:
            self.assertEqual(await adapter.execute(ToolCall("c", name)), expected)

    async def test_model_failure_propagates_without_extra_messages(self):
        """模型异常仍向上传播，Loop 不伪造 assistant 或 tool 消息。"""
        class BrokenModel:
            async def complete(inner, **kwargs):
                raise RuntimeError("model failed")

        agent = Agent(ports=adapt_ports(BrokenModel()))
        with self.assertRaisesRegex(RuntimeError, "model failed"):
            await agent.run("hi")
        self.assertEqual(agent.messages, [Message("user", "hi")])

    def test_configuration_rejects_ambiguous_or_missing_dependencies(self):
        """缺少模型或同时提供两套依赖时明确失败，避免不确定的装配。"""
        ports = adapt_ports(FakeLLM([]))
        for kwargs in ({}, {"ports": ports, "llm": FakeLLM([])}, {"ports": ports, "tools": ToolRegistry()}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Agent(**kwargs)

    def test_empty_registries_are_isolated(self):
        """省略工具时每次创建独立 Registry，避免一个 Agent 的工具泄漏到另一个。"""
        first = adapt_ports(FakeLLM([]))
        second = adapt_ports(FakeLLM([]))
        first.tools.registry.register(Tool("local", "", {}, lambda: "ok"))
        self.assertEqual(second.tools.schemas(), [])


if __name__ == "__main__":
    unittest.main()
