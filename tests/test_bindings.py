"""P1.5：单端口显式替换、冲突失败不改配置，以及请求 Hook 的独立保留。"""

from dataclasses import replace
import unittest

from harness import Extension, Harness
from loop import Agent
from models import LLMResponse, ToolCall
from runtime.ports import RunPorts
from test_runner import EchoTools, ScriptedModel


class ContextA(Extension):
    id = "context_a"
    provides = ("context.policy",)

    async def build(self, request):
        return replace(request, system=request.system + " A")


class ContextB(Extension):
    id = "context_b"
    replaces = ("context.policy",)

    async def build(self, request):
        return replace(request, system=request.system + " B")


def make_harness(responses=None):
    model = ScriptedModel(responses if responses is not None else [LLMResponse("ok")])
    agent = Agent(ports=RunPorts(model, EchoTools()), system_prompt="base")
    return Harness(agent), agent, model


class BindingTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_replacement_calls_only_selected_policy(self):
        """B 仅声明 replaces 即可提供端口，最终请求只含 B，不叠加 A。"""
        harness, agent, model = make_harness()
        original_ports = agent.ports
        harness.use(ContextA).use(ContextB)
        self.assertEqual(await harness.run("go"), "ok")
        self.assertEqual(model.requests[0][2], "base B")
        self.assertEqual(agent.system_prompt, "base")
        self.assertIs(agent.ports, original_ports)

    async def test_second_provider_without_replace_fails_in_both_orders(self):
        """调换挂载顺序都报错；失败配置不残留，仍使用先前提供者。"""
        class Other(ContextA):
            id = "other"

            async def build(self, request):
                return replace(request, system=request.system + " other")

        for first, second, suffix in ((ContextA, Other, " A"), (Other, ContextA, " other")):
            with self.subTest(first=first.id):
                harness, _, model = make_harness()
                harness.use(first)
                with self.assertRaisesRegex(ValueError, "context.policy.*replaces"):
                    harness.use(second)
                self.assertEqual(model.requests, [])
                await harness.run("go")
                self.assertEqual(model.requests[0][2], "base" + suffix)
                # 若失败挂载残留，这次显式替换也会因重复类而失败。
                self.assertIs(harness.use(ContextB), harness)

    async def test_undeclared_build_is_rejected_instead_of_silently_ignored(self):
        """实现 build 仍需声明提供或替换；无声明不会被自动识别为新提供者。"""
        class Undeclared(Extension):
            id = "undeclared"

            async def build(self, request):
                return request

        harness, _, model = make_harness()
        harness.use(ContextA)
        with self.assertRaisesRegex(ValueError, "requires provides/replaces"):
            harness.use(Undeclared)
        await harness.run("go")
        self.assertEqual(model.requests[0][2], "base A")

    async def test_unuse_restores_previous_or_default_policy(self):
        """卸载当前提供者恢复 A；也可先移除被遮蔽的 A，最终均回退默认。"""
        for remove_shadowed_first in (False, True):
            with self.subTest(remove_shadowed_first=remove_shadowed_first):
                harness, _, model = make_harness([LLMResponse("ok")] * 3)
                harness.use(ContextA).use(ContextB)
                await harness.run("first")
                if remove_shadowed_first:
                    harness.unuse(ContextA)
                    await harness.run("second")
                    harness.unuse(ContextB)
                else:
                    harness.unuse(ContextB)
                    await harness.run("second")
                    harness.unuse(ContextA)
                await harness.run("third")
                expected = ["base B", "base B" if remove_shadowed_first else "base A", "base"]
                self.assertEqual([request[2] for request in model.requests], expected)

    async def test_policy_and_hooks_share_instance_and_keep_other_hooks(self):
        """只替换策略槽位；A 的观察保留，B 的 build 与自身 Hook 共享本次实例。"""
        events = []

        class ObserverA(ContextA):
            hooks = ("after_run",)

            async def build(self, request):
                raise AssertionError("replaced policy must not run")

            async def after_run(self, event):
                events.append("A observed")

        class StatefulB(ContextB):
            hooks = ("build_request", "after_run")

            def __init__(self):
                self.builds = 0

            async def build(self, request):
                self.builds += 1
                return await super().build(request)

            async def build_request(self, request):
                return replace(request, system=request.system + f" hook{self.builds}")

            async def after_run(self, event):
                events.append(self.builds)

        harness, _, model = make_harness([
            LLMResponse(tool_calls=[ToolCall("c1", "echo", {"value": "result"})]),
            LLMResponse("ok"), LLMResponse("next"),
        ])
        harness.use(ObserverA).use(StatefulB)
        await harness.run("go")
        await harness.run("next")
        self.assertEqual([request[2] for request in model.requests], ["base B hook1", "base B hook2", "base B hook1"])
        self.assertEqual(events, ["A observed", 2, "A observed", 1])

    def test_invalid_port_declarations_and_missing_async_build_fail_early(self):
        """只支持当前 context.policy 契约，不提前接入其他端口。"""
        class Unknown(ContextA):
            provides = ("memory.policy",)

        class InvalidTuple(ContextA):
            provides = ["context.policy"]

        class Duplicate(ContextA):
            provides = ("context.policy", "context.policy")

        class Missing(Extension):
            id = "missing"
            replaces = ("context.policy",)

        class Sync(ContextA):
            def build(self, request):
                return request

        for extension in (Unknown, InvalidTuple, Duplicate, Missing, Sync):
            with self.subTest(extension=extension.__name__):
                harness, _, _ = make_harness()
                with self.assertRaises(ValueError):
                    harness.use(extension)
                # 校验失败不占用绑定；合法提供者仍能挂载。
                harness.use(ContextA)

    async def test_invalid_result_or_policy_failure_stops_before_model_and_hooks(self):
        """选中策略失败或返回无效值时，后续 Hook/模型不执行，原端口恢复。"""
        for invalid_result in (False, True):
            with self.subTest(invalid_result=invalid_result):
                failure = RuntimeError("policy failed")

                class Broken(ContextB):
                    hooks = ("build_request",)

                    async def build(self, request):
                        if invalid_result:
                            return None
                        raise failure

                    async def build_request(self, request):
                        raise AssertionError("hook must not run")

                harness, agent, model = make_harness()
                original = agent.ports
                harness.use(ContextA).use(Broken)
                with self.assertRaises(TypeError if invalid_result else RuntimeError) as caught:
                    await harness.run("go")
                if not invalid_result:
                    self.assertIs(caught.exception, failure)
                self.assertIs(agent.ports, original)
                self.assertEqual(model.requests, [])

    async def test_configuration_changes_only_affect_next_run(self):
        """运行中移除 B 不改变本次快照，下次运行才恢复 A。"""
        class SelfRemoving(ContextB):
            def __init__(self):
                self.removed = False

            async def build(self, request):
                if not self.removed:
                    harness.unuse(SelfRemoving)
                    self.removed = True
                return await super().build(request)

        harness, _, model = make_harness([
            LLMResponse(tool_calls=[ToolCall("c1", "echo", {"value": "result"})]),
            LLMResponse("done"), LLMResponse("next"),
        ])
        harness.use(ContextA).use(SelfRemoving)
        await harness.run("go")
        await harness.run("next")
        self.assertEqual([request[2] for request in model.requests], ["base B", "base B", "base A"])


if __name__ == "__main__":
    unittest.main()
