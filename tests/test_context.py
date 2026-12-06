"""P1.4 契约：请求变换对模型可见，默认透传、历史隔离与端口恢复可验证。"""

import asyncio
from copy import deepcopy
from dataclasses import replace
import unittest

from harness import Extension, Harness
from loop import Agent
from models import LLMResponse, Message, ToolCall
from runtime.context import ContextModel, PassThroughContext
from runtime.ports import ModelRequest, RunPorts
from runtime.runner import DefaultRunner
from test_runner import EchoTools, ScriptedModel


class ContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_policy_returns_same_request(self):
        """默认策略确实返回同一个请求，而非悄悄添加消息或改写字段。"""
        request = ModelRequest([Message("user", "hi")], [], "base")
        self.assertIs(await PassThroughContext().build(request), request)

    async def test_hint_is_visible_each_inference_and_disappears_after_unuse(self):
        """工具闭环每次请求都带提示，但不叠加；卸载后下一请求恢复原系统提示。"""
        events = []

        class Hint(Extension):
            id = "hint"
            hooks = ("build_request", "after_run")

            def __init__(self):
                self.builds = 0

            async def build_request(self, request):
                self.builds += 1
                return replace(request, system=request.system + "\n请使用中文回答。")

            async def after_run(self, event):
                events.append((self.builds, event.answer))

        model = ScriptedModel([
            LLMResponse(tool_calls=[ToolCall("c1", "echo", {"value": "result"})]),
            LLMResponse("done"), LLMResponse("next"),
        ])
        agent = Agent(ports=RunPorts(model, EchoTools()), system_prompt="base")
        original_ports = agent.ports
        harness = Harness(agent).use(Hint)
        self.assertEqual(await harness.run("go"), "done")
        self.assertEqual([request[2] for request in model.requests], ["base\n请使用中文回答。"] * 2)
        self.assertEqual(events, [(2, "done")])
        self.assertEqual(agent.system_prompt, "base")
        self.assertIs(agent.ports, original_ports)
        self.assertIs(harness.unuse(Hint), harness)
        self.assertEqual(await harness.run("again"), "next")
        self.assertEqual(model.requests[-1][2], "base")
        self.assertEqual(events, [(2, "done")])
        self.assertFalse(any("请使用中文" in message.content for message in agent.messages))

    async def test_empty_and_undeclared_context_match_bare_agent(self):
        """无扩展或未订阅时，模型请求、响应和历史都保持原值。"""
        class Undeclared(Extension):
            id = "undeclared_context"

            async def build_request(self, request):
                raise AssertionError("undeclared hook must not run")

        observations = []
        for kind in ("bare", "empty", "undeclared"):
            model = ScriptedModel([LLMResponse("answer")])
            agent = Agent(ports=RunPorts(model, EchoTools()), system_prompt="base")
            entry = agent if kind == "bare" else Harness(agent)
            if kind == "undeclared":
                entry.use(Undeclared)
            answer = await entry.run("hi")
            observations.append((answer, model.requests, agent.messages))
        self.assertEqual(observations[0], observations[1])
        self.assertEqual(observations[0], observations[2])

    async def test_in_place_context_edits_do_not_mutate_history_or_schemas(self):
        """深层原地编辑只改变发出的请求；历史、工具参数和原 Schema 都保留。"""
        messages = [Message("assistant", tool_calls=[ToolCall("c1", "echo", {"nested": {"value": "old"}})])]
        schemas = [{"name": "echo", "parameters": {"properties": {"value": {"type": "string"}}}}]
        before = deepcopy((messages, schemas))

        class MutatingContext:
            async def build(self, request):
                request.messages[0].tool_calls[0].arguments["nested"]["value"] = "new"
                request.messages.append(Message("user", "temporary hint"))
                request.tools[0]["parameters"]["properties"]["value"]["type"] = "number"
                return request

        model = ScriptedModel([LLMResponse("ok")])
        await ContextModel(model, MutatingContext()).infer(messages, schemas, "base")
        self.assertEqual((messages, schemas), before)
        self.assertEqual(model.requests[0][0][-1], Message("user", "temporary hint"))
        self.assertEqual(model.requests[0][0][0].tool_calls[0].arguments["nested"]["value"], "new")
        self.assertEqual(model.requests[0][1][0]["parameters"]["properties"]["value"]["type"], "number")

    async def test_context_and_model_failures_restore_original_ports(self):
        """无效返回、策略异常及模型异常均向上传播，并移除临时包装层。"""
        for mode in ("invalid", "context_error", "model_error"):
            with self.subTest(mode=mode):
                failure = RuntimeError(mode)

                class Policy:
                    async def build(self, request):
                        if mode == "invalid":
                            return None
                        if mode == "context_error":
                            raise failure
                        return request

                class Model:
                    async def infer(self, **kwargs):
                        raise failure

                agent = Agent(ports=RunPorts(Model(), EchoTools()))
                original = agent.ports
                with self.assertRaises(TypeError if mode == "invalid" else RuntimeError) as caught:
                    await DefaultRunner(agent).run("hi", context=Policy())
                if mode != "invalid":
                    self.assertIs(caught.exception, failure)
                self.assertIs(agent.ports, original)
                self.assertEqual(agent.messages, [Message("user", "hi")])

    async def test_cancellation_restores_original_ports(self):
        """请求变换被取消时 finally 也恢复端口，避免影响下一次运行。"""
        started = asyncio.Event()

        class WaitingContext:
            async def build(self, request):
                started.set()
                await asyncio.Event().wait()

        agent = Agent(ports=RunPorts(ScriptedModel([]), EchoTools()))
        original = agent.ports
        task = asyncio.create_task(DefaultRunner(agent).run("hi", context=WaitingContext()))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIs(agent.ports, original)

    async def test_request_hooks_follow_mount_order_and_reject_invalid_result(self):
        """本步仅顺序组合请求 Hook，尚不涉及 P1.5 的端口提供者替换。"""
        class First(Extension):
            id = "first"
            hooks = ("build_request",)

            async def build_request(self, request):
                return replace(request, system=request.system + " A")

        class Second(Extension):
            id = "second"
            hooks = ("build_request",)

            async def build_request(self, request):
                return replace(request, system=request.system + " B")

        class Invalid(Extension):
            id = "invalid"
            hooks = ("build_request",)

            async def build_request(self, request):
                return None

        model = ScriptedModel([LLMResponse("ok")])
        agent = Agent(ports=RunPorts(model, EchoTools()), system_prompt="base")
        original = agent.ports
        harness = Harness(agent).use(First).use(Second)
        await harness.run("hi")
        self.assertEqual(model.requests[0][2], "base A B")
        harness.use(Invalid)
        with self.assertRaisesRegex(TypeError, "build_request"):
            await harness.run("bad")
        self.assertEqual(len(model.requests), 1)
        self.assertIs(agent.ports, original)


if __name__ == "__main__":
    unittest.main()
