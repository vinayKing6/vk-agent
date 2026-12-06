"""P1.3 离线验收：显式扩展订阅、每任务通知一次，以及原 Loop 行为保持。"""

from dataclasses import FrozenInstanceError
import unittest

from harness import AfterRunEvent, Extension, Harness
from loop import Agent
from models import LLMResponse, Message, ToolCall
from runtime.ports import RunPorts
from test_runner import EchoTools, ScriptedModel


class HarnessTests(unittest.IsolatedAsyncioTestCase):
    async def test_echo_observes_once_after_tool_loop_without_changing_answer(self):
        """经过两轮推理的任务也只通知一次，模型输入、历史和工具行为与直接调用一致。"""
        events = []

        class EchoExtension(Extension):
            id = "echo"
            hooks = ("after_run",)

            async def after_run(self, event):
                events.append(event)
                return "ignored replacement"

        observations = []
        for wrapped in (False, True):
            model = ScriptedModel([
                LLMResponse(tool_calls=[ToolCall("c1", "echo", {"value": "observation"})]),
                LLMResponse("original answer"),
            ])
            tools = EchoTools()
            agent = Agent(ports=RunPorts(model, tools))
            entry = Harness(agent).use(EchoExtension) if wrapped else agent
            answer = await entry.run("go")
            observations.append((answer, agent.messages, model.requests, tools.calls))
        self.assertEqual(observations[0], observations[1])
        self.assertEqual(events, [AfterRunEvent("go", "original answer")])
        with self.assertRaises(FrozenInstanceError):
            events[0].answer = "changed"

    async def test_empty_and_undeclared_extensions_leave_conversation_unchanged(self):
        """未挂载或未声明 Hook 时不触发回调，清空仍作用于原 Agent。"""
        class Undeclared(Extension):
            id = "undeclared"

            async def after_run(self, event):
                raise AssertionError("Undeclared hook must not run")

        for extension in (None, Undeclared):
            with self.subTest(extension=extension):
                model = ScriptedModel([LLMResponse("first"), LLMResponse("second"), LLMResponse("fresh")])
                agent = Agent(ports=RunPorts(model, EchoTools()))
                harness = Harness(agent)
                if extension is not None:
                    self.assertIs(harness.use(extension), harness)
                self.assertEqual(await harness.run("one"), "first")
                self.assertEqual(await harness.run("two"), "second")
                self.assertEqual(len(model.requests[1][0]), 3)
                agent.clear()
                self.assertEqual(await harness.run("new"), "fresh")
                self.assertEqual(model.requests[2][0], [Message("user", "new")])

    async def test_extension_instances_are_private_to_each_run_and_harness(self):
        """use() 保存类，每次请求新建实例；实例计数不会跨请求或 Harness 累积。"""
        instances = []
        counts = []

        class Counter(Extension):
            id = "counter"
            hooks = ("after_run",)

            def __init__(self):
                self.count = 0
                instances.append(self)

            async def after_run(self, event):
                self.count += 1
                counts.append(self.count)

        def make_harness():
            return Harness(Agent(ports=RunPorts(ScriptedModel([LLMResponse("ok"), LLMResponse("ok")]), EchoTools())))

        first = make_harness().use(Counter)
        second = make_harness().use(Counter)
        self.assertEqual(instances, [])
        await first.run("one")
        await first.run("two")
        await second.run("three")
        self.assertEqual(counts, [1, 1, 1])
        self.assertEqual(len({id(instance) for instance in instances}), 3)

    async def test_model_failure_does_not_emit_success_hook(self):
        """Loop 失败时传播原异常，不伪造成功事件。"""
        events = []
        failure = RuntimeError("model failed")

        class Observer(Extension):
            id = "observer"
            hooks = ("after_run",)

            async def after_run(self, event):
                events.append(event)

        class BrokenModel:
            async def infer(self, **kwargs):
                raise failure

        harness = Harness(Agent(ports=RunPorts(BrokenModel(), EchoTools()))).use(Observer)
        with self.assertRaises(RuntimeError) as caught:
            await harness.run("go")
        self.assertIs(caught.exception, failure)
        self.assertEqual(events, [])

    async def test_hook_failure_stops_dispatch_without_retrying_loop(self):
        """回调失败明确报错；模型已完成的回答仍保留，不重复执行任务。"""
        failure = RuntimeError("hook failed")
        events = []

        class BrokenObserver(Extension):
            id = "broken"
            hooks = ("after_run",)

            async def after_run(self, event):
                events.append("broken")
                raise failure

        class LaterObserver(Extension):
            id = "later"
            hooks = ("after_run",)

            async def after_run(self, event):
                events.append("later")

        model = ScriptedModel([LLMResponse("done")])
        agent = Agent(ports=RunPorts(model, EchoTools()))
        harness = Harness(agent).use(BrokenObserver).use(LaterObserver)
        with self.assertRaises(RuntimeError) as caught:
            await harness.run("go")
        self.assertIs(caught.exception, failure)
        self.assertEqual(events, ["broken"])
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(agent.messages[-1], Message("assistant", "done"))

    def test_invalid_mounts_fail_before_execution(self):
        """只接受带 id 的扩展类与已支持事件，重复挂载同一类时报错。"""
        class Valid(Extension):
            id = "valid"

        class UnknownHook(Extension):
            id = "unknown"
            hooks = ("before_run",)

        harness = Harness(Agent(ports=RunPorts(ScriptedModel([]), EchoTools())))
        for invalid in (Valid(), object, None):
            with self.subTest(invalid=invalid), self.assertRaises(TypeError):
                harness.use(invalid)
        for invalid in (Extension, UnknownHook):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                harness.use(invalid)
        harness.use(Valid)
        with self.assertRaises(ValueError):
            harness.use(Valid)


if __name__ == "__main__":
    unittest.main()
