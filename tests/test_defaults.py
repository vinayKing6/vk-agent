"""P1.6：默认 Prompt/Context 独立装配，Context 替换不影响另一个默认组件。"""

from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import patch

from defaults import DefaultContext, DefaultPrompt
from harness import Extension, Harness
from loop import Agent
from models import LLMResponse, Message, ToolCall
from runtime.ports import RunPorts
from test_runner import EchoTools, ScriptedModel


class ReplacementContext(Extension):
    id = "replacement_context"
    replaces = ("context.policy",)

    async def build(self, request):
        return replace(request, system=request.system + "\ncontext hint")


class DefaultTests(unittest.IsolatedAsyncioTestCase):
    def test_default_prompt_preserves_existing_instruction_exactly(self):
        """固定单片段渲染保持自定义指令、空串和首尾空白，不覆盖调用方配置。"""
        for system in ("", "custom system", "  请使用中文。\n", "line one\n\nline two"):
            with self.subTest(system=system):
                self.assertEqual(DefaultPrompt().render(system), system)

    async def test_default_context_returns_same_request(self):
        """显式默认 Context 有效实现透传契约。"""
        from runtime.ports import ModelRequest

        request = ModelRequest([Message("user", "hi")], [], "base")
        self.assertIs(await DefaultContext().build(request), request)

    async def test_bare_and_default_match_original_loop_behavior(self):
        """默认栈接入后，工具闭环、连续对话、清空和回调仍与裸 Agent 一致。"""
        observations = []
        for mode in ("agent", "bare", "default"):
            model = ScriptedModel([
                LLMResponse(tool_calls=[ToolCall("c1", "echo", {"value": "工具结果"})]),
                LLMResponse("done"), LLMResponse("next"), LLMResponse("fresh"),
            ])
            tools = EchoTools()
            events = []
            agent = Agent(
                ports=RunPorts(model, tools), system_prompt="custom system",
                on_tool_call=lambda call: events.append(("call", call.id)),
                on_tool_result=lambda call, result: events.append(("result", call.id, result)),
            )
            original_ports = agent.ports
            entry = agent if mode == "agent" else getattr(Harness, mode)(agent)
            answers = [await entry.run("first"), await entry.run("second")]
            history = deepcopy(agent.messages)
            agent.clear()
            answers.append(await entry.run("new"))
            self.assertIs(agent.ports, original_ports)
            observations.append((answers, history, agent.messages, model.requests, tools.calls, events))
        self.assertEqual(observations[0], observations[1])
        self.assertEqual(observations[0], observations[2])

    async def test_bare_and_legacy_constructor_do_not_create_default_components(self):
        """bare 不创建默认组件，但保留调用方的提示、工具及可用历史。"""
        with patch.object(DefaultPrompt, "__init__", side_effect=AssertionError("unexpected default prompt")), \
                patch.object(DefaultContext, "__init__", side_effect=AssertionError("unexpected default context")):
            for factory in (Harness, Harness.bare):
                model = ScriptedModel([LLMResponse("ok")])
                tools = EchoTools()
                agent = Agent(ports=RunPorts(model, tools), system_prompt="explicit prompt")
                self.assertEqual(await factory(agent).run("hi"), "ok")
                self.assertEqual(model.requests[0][1], tools.schemas())
                self.assertEqual(model.requests[0][2], "explicit prompt")

    async def test_replacing_context_keeps_prompt_and_runs_it_first(self):
        """让渲染结果可辨认，确认替换 Context 后 Prompt 仍先执行且不重复叠加。"""
        seen_by_context = []

        class InspectingContext(ReplacementContext):
            async def build(self, request):
                seen_by_context.append(request.system)
                return await super().build(request)

        model = ScriptedModel([
            LLMResponse(tool_calls=[ToolCall("c1", "echo", {"value": "result"})]),
            LLMResponse("done"),
        ])
        agent = Agent(ports=RunPorts(model, EchoTools()), system_prompt="base")
        with patch.object(DefaultPrompt, "render", autospec=True, side_effect=lambda self, system: "rendered: " + system) as render:
            await Harness.default(agent).use(InspectingContext).run("go")
        self.assertEqual(render.call_count, 2)
        self.assertEqual(seen_by_context, ["rendered: base"] * 2)
        self.assertEqual([request[2] for request in model.requests], ["rendered: base\ncontext hint"] * 2)
        self.assertEqual(agent.system_prompt, "base")

    async def test_unuse_restores_default_context_and_keeps_prompt(self):
        """卸载替换者后回到 DefaultContext，并非丢掉整套默认能力。"""
        model = ScriptedModel([LLMResponse("first"), LLMResponse("second")])
        agent = Agent(ports=RunPorts(model, EchoTools()), system_prompt="base")
        harness = Harness.default(agent).use(ReplacementContext)
        with patch.object(DefaultContext, "build", autospec=True, side_effect=lambda self, request: request) as build, \
                patch.object(DefaultPrompt, "render", autospec=True, side_effect=lambda self, system: system) as render:
            await harness.run("first")
            self.assertEqual(build.call_count, 0)
            harness.unuse(ReplacementContext)
            await harness.run("second")
            self.assertEqual(build.call_count, 1)
            self.assertEqual(render.call_count, 2)
        self.assertEqual([request[2] for request in model.requests], ["base\ncontext hint", "base"])

    async def test_default_factories_create_private_instances_and_configs(self):
        """构造 default 不创建活动实例；跨请求/跨 Harness 不共享组件或局部替换。"""
        prompts = []
        contexts = []

        def render(prompt, system):
            prompts.append(prompt)
            return system

        async def build(context, request):
            contexts.append(context)
            return request

        with patch.object(DefaultPrompt, "render", autospec=True, side_effect=render), \
                patch.object(DefaultContext, "build", autospec=True, side_effect=build):
            model1 = ScriptedModel([LLMResponse("one"), LLMResponse("two")])
            model2 = ScriptedModel([LLMResponse("three")])
            first = Harness.default(Agent(ports=RunPorts(model1, EchoTools()), system_prompt="base"))
            second = Harness.default(Agent(ports=RunPorts(model2, EchoTools()), system_prompt="base"))
            self.assertEqual(prompts, [])
            self.assertEqual(contexts, [])
            first.use(ReplacementContext)
            await first.run("one")
            first.unuse(ReplacementContext)
            await first.run("two")
            await second.run("three")
        self.assertEqual(len({id(prompt) for prompt in prompts}), 3)
        self.assertEqual(len({id(context) for context in contexts}), 2)
        self.assertEqual(model2.requests[0][2], "base")

    async def test_default_context_requires_explicit_replacement(self):
        """默认栈已有正式 Context 提供者，普通 provides 不可静默覆盖它。"""
        class Unannounced(ReplacementContext):
            provides = ("context.policy",)
            replaces = ()

        model = ScriptedModel([LLMResponse("ok")])
        harness = Harness.default(Agent(ports=RunPorts(model, EchoTools()), system_prompt="base"))
        with self.assertRaisesRegex(ValueError, "default.context.*replaces"):
            harness.use(Unannounced)
        await harness.run("hi")
        self.assertEqual(model.requests[0][2], "base")


if __name__ == "__main__":
    unittest.main()
