"""P1.2 离线验收：Runner 与直接调用 Agent 的可观察行为保持一致。"""

from copy import deepcopy
import unittest

from loop import Agent
from models import LLMResponse, Message, ToolCall
from runtime.ports import RunPorts
from runtime.runner import DefaultRunner


class ScriptedModel:
    """直接实现模型端口，记录请求快照，避免后续历史追加影响断言。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    async def infer(self, messages, tools, system):
        self.requests.append(deepcopy((messages, tools, system)))
        return self.responses.pop(0)


class EchoTools:
    """确定性的工具端口：记录调用并回显参数，不产生外部副作用。"""

    def __init__(self):
        self.calls = []

    def schemas(self):
        return [{"name": "echo", "description": "Echo", "parameters": {"type": "object"}}]

    async def execute(self, call):
        self.calls.append(deepcopy(call))
        return call.arguments["value"]


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_and_wrapped_runs_have_identical_observations(self):
        """分别验证直接回答与工具闭环，并比较连续对话和清空后的行为。"""
        for with_tool in (False, True):
            with self.subTest(with_tool=with_tool):
                responses = [LLMResponse("first answer"), LLMResponse("second answer"), LLMResponse("fresh answer")]
                if with_tool:
                    responses.insert(0, LLMResponse(tool_calls=[ToolCall("c1", "echo", {"value": "你好"})]))
                observations = []
                for wrapped in (False, True):
                    # 两条路径各用独立的脚本和 Agent，避免共享历史掩盖差异。
                    model = ScriptedModel(deepcopy(responses))
                    tools = EchoTools()
                    events = []
                    agent = Agent(
                        ports=RunPorts(model, tools), system_prompt="test system",
                        on_tool_call=lambda call: events.append(("call", call.id)),
                        on_tool_result=lambda call, result: events.append(("result", call.id, result)),
                    )
                    entry = DefaultRunner(agent) if wrapped else agent
                    answers = [await entry.run("first"), await entry.run("second")]
                    history = deepcopy(agent.messages)
                    # Runner 不保存第二份上下文，清空 Agent 后首个请求只含新输入。
                    agent.clear()
                    answers.append(await entry.run("fresh"))
                    self.assertEqual(answers, ["first answer", "second answer", "fresh answer"])
                    self.assertEqual(len(model.requests), len(responses))
                    self.assertEqual(model.requests[-1][0], [Message("user", "fresh")])
                    self.assertEqual(len(tools.calls), int(with_tool))
                    observations.append((answers, history, agent.messages, model.requests, tools.calls, events))
                # 同时核对回答、消息、模型输入、工具调用和回调，避免只比较最终文本。
                self.assertEqual(observations[0], observations[1])

    async def test_model_error_propagates_without_retry(self):
        """模型异常原样向上传播；Wrapper 不吞异常，也不重试导致重复调用。"""
        failure = RuntimeError("model failed")
        attempts = []

        class BrokenModel:
            async def infer(self, messages, tools, system):
                attempts.append(1)
                raise failure

        agent = Agent(ports=RunPorts(BrokenModel(), EchoTools()))
        with self.assertRaises(RuntimeError) as caught:
            await DefaultRunner(agent).run("go")
        self.assertIs(caught.exception, failure)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(agent.messages, [Message("user", "go")])

    async def test_loop_turn_limit_remains_effective(self):
        """达到原 Loop 的轮数上限仍失败，Runner 不额外启动新一轮 Loop。"""
        model = ScriptedModel([LLMResponse(tool_calls=[ToolCall("c1", "echo", {"value": "again"})])])
        tools = EchoTools()
        agent = Agent(ports=RunPorts(model, tools), max_turns=1)
        with self.assertRaisesRegex(RuntimeError, r"Agent exceeded max_turns \(1\)"):
            await DefaultRunner(agent).run("go")
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(len(tools.calls), 1)
        self.assertEqual(agent.messages[-1], Message("tool", "again", tool_call_id="c1"))


if __name__ == "__main__":
    unittest.main()
