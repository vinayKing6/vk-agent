"""P1.7：新增能力的真实消费路径与一个实例提供多个端口的契约验收。"""

from dataclasses import FrozenInstanceError, replace
import unittest

from harness import Extension, Harness
from loop import Agent
from models import LLMResponse, Message, ToolCall
from runtime.ports import LearningInput, LearningProposal, RunPorts
from test_runner import EchoTools, ScriptedModel


def make_harness(responses=None):
    model = ScriptedModel(responses if responses is not None else [LLMResponse("ok")])
    agent = Agent(ports=RunPorts(model, EchoTools()), system_prompt="base")
    return Harness.default(agent), agent, model


class CapabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_adding_learning_preserves_skill_policy_and_original_answer(self):
        """学习通过 provides 新增，原 Skill 仍被调用，片段只进入请求副本。"""
        calls = []

        class Skills(Extension):
            id = "skills"
            provides = ("skill.policy",)

            async def select(self, query):
                calls.append(("select", query))
                return ("Use a concise answer.",)

        class Learning(Extension):
            id = "learning"
            provides = ("learning.policy",)

            async def propose(self, view):
                calls.append(("propose", view))
                return (LearningProposal("Consider concise replies."),)

        harness, agent, model = make_harness()
        harness.use(Skills).use(Learning)
        self.assertEqual(await harness.run("hi"), "ok")
        self.assertEqual(calls, [("select", "hi"), ("propose", LearningInput("hi", "ok"))])
        self.assertEqual(model.requests[0][2], "base\n\nUse a concise answer.")
        self.assertEqual(agent.messages, [Message("user", "hi"), Message("assistant", "ok")])
        self.assertEqual(harness.last_proposals, (LearningProposal("Consider concise replies."),))
        with self.assertRaises(FrozenInstanceError):
            harness.last_proposals[0].text = "changed"

    async def test_one_instance_serves_multiple_ports_and_hook_without_duplicate_learning(self):
        """同类提供 Skill/学习并观察结束，工具多轮也只 select/propose 各一次。"""
        instances = []
        events = []

        class Combined(Extension):
            id = "combined"
            provides = ("skill.policy", "learning.policy")
            hooks = ("after_run",)

            def __init__(self):
                instances.append(self)
                self.selections = 0
                self.proposals = 0

            async def select(self, query):
                self.selections += 1
                events.append(("select", self))
                return ("selected snippet",)

            async def propose(self, view):
                self.proposals += 1
                events.append(("propose", self))
                return ()

            async def after_run(self, event):
                events.append(("after", self, self.selections, self.proposals))

        harness, _, model = make_harness([
            LLMResponse(tool_calls=[ToolCall("c1", "echo", {"value": "tool result"})]),
            LLMResponse("done"), LLMResponse("next"),
        ])
        harness.use(Combined)
        self.assertEqual(instances, [])
        await harness.run("first")
        await harness.run("second")
        self.assertEqual(len(instances), 2)
        self.assertIsNot(instances[0], instances[1])
        self.assertEqual([event[0] for event in events], ["select", "propose", "after"] * 2)
        self.assertTrue(all(event[1] is instances[index // 3] for index, event in enumerate(events)))
        self.assertEqual(events[2][2:], (1, 1))
        self.assertEqual([request[2] for request in model.requests], ["base\n\nselected snippet"] * 3)

    async def test_single_class_can_render_prompt_and_build_context(self):
        """一个类替换两个已知接口，共享计数状态，并保持固定消费顺序。"""
        instances = []

        class PromptAndContext(Extension):
            id = "prompt_and_context"
            replaces = ("prompt.policy", "context.policy")

            def __init__(self):
                self.renders = 0
                instances.append(self)

            def render(self, system):
                self.renders += 1
                return "rendered: " + system

            async def build(self, request):
                return replace(request, system=request.system + f" context{self.renders}")

        harness, _, model = make_harness()
        harness.use(PromptAndContext)
        await harness.run("hi")
        self.assertEqual(len(instances), 1)
        self.assertEqual(model.requests[0][2], "rendered: base context1")
        harness.unuse(PromptAndContext)
        model.responses.append(LLMResponse("restored"))
        await harness.run("next")
        self.assertEqual(model.requests[-1][2], "base")

    async def test_unknown_required_port_reports_missing_consumer_and_keeps_configuration(self):
        """未实现 consumer/契约的能力在模型调用前拒绝，不留下半挂载配置。"""
        class Unsupported(Extension):
            id = "unsupported"
            provides = ("planning.policy",)

        harness, _, model = make_harness()
        with self.assertRaisesRegex(ValueError, "planning.policy.*no consumer/interface contract"):
            harness.use(Unsupported)
        await harness.run("hi")
        self.assertEqual(model.requests[0][2], "base")

    def test_invalid_capability_methods_fail_during_mount(self):
        """各能力校验声明、方法实现和同步/异步形状，不通过则不改变装配。"""
        class Missing(Extension):
            id = "missing"
            provides = ("learning.policy",)

        class SyncLearning(Missing):
            def propose(self, view):
                return ()

        class AsyncPrompt(Extension):
            id = "async_prompt"
            replaces = ("prompt.policy",)

            async def render(self, system):
                return system

        class Undeclared(Extension):
            id = "undeclared"

            async def select(self, query):
                return ()

        class BadNames(Extension):
            id = "bad_names"
            provides = ([],)

        for extension in (Missing, SyncLearning, AsyncPrompt, Undeclared, BadNames):
            with self.subTest(extension=extension.__name__):
                harness, _, _ = make_harness()
                with self.assertRaises(ValueError):
                    harness.use(extension)

    async def test_second_learning_provider_requires_replace_and_unuse_restores_previous(self):
        """新增学习端口沿用单提供者规则，冲突不能覆盖，显式替换可卸载恢复。"""
        class First(Extension):
            id = "first"
            provides = ("learning.policy",)

            async def propose(self, view):
                return (LearningProposal("first"),)

        class Second(Extension):
            id = "second"
            provides = ("learning.policy",)

            async def propose(self, view):
                return (LearningProposal("second"),)

        class Replacement(Second):
            provides = ()
            replaces = ("learning.policy",)

        harness, _, _ = make_harness([LLMResponse("ok")] * 3)
        harness.use(First)
        with self.assertRaisesRegex(ValueError, "learning.policy.*replaces"):
            harness.use(Second)
        await harness.run("one")
        self.assertEqual(harness.last_proposals, (LearningProposal("first"),))
        harness.use(Replacement)
        await harness.run("two")
        self.assertEqual(harness.last_proposals, (LearningProposal("second"),))
        harness.unuse(Replacement)
        await harness.run("three")
        self.assertEqual(harness.last_proposals, (LearningProposal("first"),))

    async def test_invalid_skill_output_stops_before_model(self):
        """错误的选择结果不进入模型请求，历史和原端口保持原样。"""
        for result in (["not tuple"], ("",), (42,)):
            with self.subTest(result=result):
                class InvalidSkill(Extension):
                    id = "invalid_skill"
                    provides = ("skill.policy",)

                    async def select(self, query):
                        return result

                harness, agent, model = make_harness()
                original = agent.ports
                with self.assertRaisesRegex(TypeError, "SkillPolicy.select"):
                    await harness.use(InvalidSkill).run("hi")
                self.assertEqual(model.requests, [])
                self.assertEqual(agent.messages, [])
                self.assertIs(agent.ports, original)

    async def test_invalid_learning_output_does_not_publish_proposals_or_change_answer_history(self):
        """模型已完成但学习结果不合法时失败，不把错误结果暴露为有效提案。"""
        for result in ([LearningProposal("list")], ("not proposal",), (LearningProposal(""),)):
            with self.subTest(result=result):
                class InvalidLearning(Extension):
                    id = "invalid_learning"
                    provides = ("learning.policy",)

                    async def propose(self, view):
                        return result

                harness, agent, model = make_harness()
                original = agent.ports
                with self.assertRaisesRegex(TypeError, "LearningPolicy.propose"):
                    await harness.use(InvalidLearning).run("hi")
                self.assertEqual(harness.last_proposals, ())
                self.assertEqual(agent.messages[-1], Message("assistant", "ok"))
                self.assertEqual(len(model.requests), 1)
                self.assertIs(agent.ports, original)

    async def test_model_failure_skips_learning_and_clears_stale_proposals(self):
        """上次成功提案不应被误认为失败任务的新提案，模型失败也不触发学习。"""
        calls = []

        class Learner(Extension):
            id = "learner"
            provides = ("learning.policy",)

            async def propose(self, view):
                calls.append(view)
                return (LearningProposal("suggestion"),)

        harness, _, _ = make_harness()
        harness.use(Learner)
        await harness.run("first")
        self.assertTrue(harness.last_proposals)
        # 脚本耗尽使下一次模型调用失败；学习不会执行第二次。
        with self.assertRaises(IndexError):
            await harness.run("failed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(harness.last_proposals, ())

    async def test_policy_exceptions_propagate_without_retry(self):
        """选择/学习策略异常均原样传播；按各自阶段判断是否已有模型回答。"""
        for stage in ("skill", "learning"):
            with self.subTest(stage=stage):
                failure = RuntimeError("policy failed")
                calls = []

                class Broken(Extension):
                    id = "broken"
                    provides = ("skill.policy", "learning.policy")

                    async def select(self, query):
                        calls.append("select")
                        if stage == "skill":
                            raise failure
                        return ()

                    async def propose(self, view):
                        calls.append("propose")
                        raise failure

                harness, agent, model = make_harness()
                with self.assertRaises(RuntimeError) as caught:
                    await harness.use(Broken).run("hi")
                self.assertIs(caught.exception, failure)
                self.assertEqual(calls, ["select"] if stage == "skill" else ["select", "propose"])
                self.assertEqual(len(model.requests), 0 if stage == "skill" else 1)
                self.assertEqual(harness.last_proposals, ())

    async def test_unuse_multiport_extension_removes_both_capabilities(self):
        """卸载同一类后两个能力都不再消费，默认 Prompt/Context 继续执行。"""
        class Combined(Extension):
            id = "combined"
            provides = ("skill.policy", "learning.policy")

            async def select(self, query):
                return ("snippet",)

            async def propose(self, view):
                return (LearningProposal("proposal"),)

        harness, _, model = make_harness([LLMResponse("ok")] * 2)
        harness.use(Combined)
        await harness.run("first")
        harness.unuse(Combined)
        await harness.run("second")
        self.assertEqual([request[2] for request in model.requests], ["base\n\nsnippet", "base"])
        self.assertEqual(harness.last_proposals, ())


if __name__ == "__main__":
    unittest.main()
