"""P1.8：运行资源作用域、owner 登记、失败/取消清理与卸载快照。"""

import asyncio
from pathlib import Path
import tempfile
import unittest

from defaults.tools import DefaultTools
from harness import Extension, Harness, ResourceCloseError
from loop import Agent
from models import LLMResponse, ToolCall
from runtime.adapters import ToolRegistryAdapter
from runtime.owned_tools import OwnedToolPort
from runtime.ports import RunPorts
from test_runner import EchoTools, ScriptedModel
from tools import Tool, ToolRegistry


def make_harness(responses=None, tools=None):
    model = ScriptedModel(responses if responses is not None else [LLMResponse("ok")])
    agent = Agent(ports=RunPorts(model, tools if tools is not None else EchoTools()))
    return Harness.default(agent), agent, model


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_unuse_preserves_active_snapshot_then_removes_tools_and_hooks(self):
        """活动会话仍使用已构建的工具和 Hook；关闭后清空登记，下次不再加载。"""
        events = []

        class Paper(Extension):
            id = "paper"
            hooks = ("after_run",)

            def tools(self):
                return (Tool("paper_tool", "", {}, lambda: "paper result", owner="spoofed"),)

            async def after_run(self, event):
                events.append("after")

            async def close(self):
                events.append("close")

        harness, agent, model = make_harness([
            LLMResponse(tool_calls=[ToolCall("c1", "paper_tool")]),
            LLMResponse("done"), LLMResponse("next"),
        ])
        original = agent.ports
        harness.use(Paper)
        run = await harness.build()
        self.assertEqual(run.tool_owners, {"echo": "caller", "paper_tool": "paper"})
        self.assertEqual(run.hook_owners, {"after_run": ("paper",)})
        harness.unuse(Paper)
        async with run:
            self.assertEqual(await run.run("first"), "done")
        self.assertEqual(events, ["after", "close"])
        self.assertTrue(run.closed)
        self.assertEqual(run.tool_owners, {})
        self.assertEqual(run.hook_owners, {})
        self.assertIs(agent.ports, original)
        self.assertEqual(await harness.run("second"), "next")
        self.assertEqual([schema["name"] for schema in model.requests[-1][1]], ["echo"])
        self.assertEqual(events, ["after", "close"])
        self.assertEqual(model.requests[1][0][-1].content, "paper result")

    async def test_explicit_close_is_idempotent_and_run_is_single_use(self):
        """显式构建也必须关闭；不重复执行已完成任务，不在运行间复用组件。"""
        closed = []

        class Resource(Extension):
            id = "resource"

            async def close(self):
                closed.append(self)

        harness, _, model = make_harness()
        harness.use(Resource)
        run = await harness.build()
        with self.assertRaisesRegex(RuntimeError, "open run"):
            await harness.build()
        await run.run("hi")
        with self.assertRaisesRegex(RuntimeError, "only once"):
            await run.run("again")
        await harness.close()
        await run.close()
        await harness.close()
        self.assertEqual(len(closed), 1)
        self.assertEqual(len(model.requests), 1)
        with self.assertRaises(RuntimeError):
            await run.run("closed")

    async def test_tool_conflicts_close_every_constructed_provider(self):
        """冲突包含同名调用方工具、不同 owner 工具、同一提供者重复工具。"""
        for mode in ("caller", "owners", "duplicate"):
            with self.subTest(mode=mode):
                closed = []

                class First(Extension):
                    id = "first"

                    def tools(self):
                        name = "echo" if mode == "caller" else "shared"
                        definition = Tool(name, "", {}, lambda: "first")
                        return (definition, definition) if mode == "duplicate" else (definition,)

                    async def close(self):
                        closed.append(self.id)

                class Second(Extension):
                    id = "second"

                    def tools(self):
                        return (Tool("shared", "", {}, lambda: "second"),)

                    async def close(self):
                        closed.append(self.id)

                harness, agent, model = make_harness()
                original = agent.ports
                harness.use(First)
                if mode == "owners":
                    harness.use(Second)
                with self.assertRaisesRegex(ValueError, "Tool name conflict"):
                    await harness.build()
                self.assertEqual(closed, ["second", "first"] if mode == "owners" else ["first"])
                self.assertEqual(model.requests, [])
                self.assertIs(agent.ports, original)
                harness.unuse(First)
                if mode == "owners":
                    harness.unuse(Second)
                self.assertEqual(await harness.run("recovered"), "ok")

    async def test_partial_build_failure_releases_previous_resources(self):
        """构造失败关闭先前实例；tools() 失败也关闭该工具提供者自身。"""
        for stage in ("constructor", "tools"):
            with self.subTest(stage=stage):
                closed = []
                failure = RuntimeError("build failed")

                class First(Extension):
                    id = "first"

                    async def close(self):
                        closed.append("first")

                class Broken(Extension):
                    id = "broken"
                    # P1.9 不再依赖挂载顺序，显式表达测试需要的构造先后。
                    after = ("first",)

                    def __init__(self):
                        if stage == "constructor":
                            raise failure

                    def tools(self):
                        raise failure

                    async def close(self):
                        closed.append("broken")

                harness, _, model = make_harness()
                harness.use(First).use(Broken)
                with self.assertRaises(RuntimeError) as caught:
                    await harness.build()
                self.assertIs(caught.exception, failure)
                self.assertEqual(closed, ["first"] if stage == "constructor" else ["broken", "first"])
                self.assertEqual(model.requests, [])

    async def test_cleanup_failure_attempts_all_closers_and_preserves_primary_exception(self):
        """清理异常不阻止其他组件释放；原模型错误仍作为主错误向上传播。"""
        for model_fails in (False, True):
            with self.subTest(model_fails=model_fails):
                events = []
                failure = RuntimeError("model failed")

                class First(Extension):
                    id = "first"

                    async def close(self):
                        events.append("first")

                class BrokenClose(Extension):
                    id = "broken_close"
                    after = ("first",)

                    async def close(self):
                        events.append("broken")
                        raise ValueError("close failed")

                class Model:
                    async def infer(self, **kwargs):
                        if model_fails:
                            raise failure
                        return LLMResponse("ok")

                agent = Agent(ports=RunPorts(Model(), EchoTools()))
                original = agent.ports
                harness = Harness.default(agent).use(First).use(BrokenClose)
                with self.assertRaises(RuntimeError) as caught:
                    await harness.run("hi")
                if model_fails:
                    self.assertIs(caught.exception, failure)
                    self.assertIsInstance(failure.__cause__, ResourceCloseError)
                else:
                    self.assertIsInstance(caught.exception, ResourceCloseError)
                self.assertEqual(events, ["broken", "first"])
                self.assertEqual(harness.last_proposals, ())
                self.assertIs(agent.ports, original)
                await harness.close()

    async def test_cancellation_closes_resources_and_restores_ports(self):
        """取消模型等待后，自动 close 仍执行，工具与 Hook 都不残留。"""
        started = asyncio.Event()
        closed = []

        class Resource(Extension):
            id = "resource"

            async def close(self):
                closed.append(self)

        class WaitingModel:
            async def infer(self, **kwargs):
                started.set()
                await asyncio.Event().wait()

        agent = Agent(ports=RunPorts(WaitingModel(), EchoTools()))
        original = agent.ports
        harness = Harness.default(agent).use(Resource)
        task = asyncio.create_task(harness.run("hi"))
        await asyncio.wait_for(started.wait(), timeout=1)
        with self.assertRaisesRegex(RuntimeError, "Cannot close"):
            await harness.close()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(closed), 1)
        self.assertIs(agent.ports, original)
        await harness.close()

    async def test_registry_snapshot_keeps_active_definition(self):
        """构建后调用方替换其 Registry 定义，已构建 Run 仍执行旧 handler。"""
        registry = ToolRegistry([Tool("echo", "", {}, lambda: "old")])
        harness, _, model = make_harness([
            LLMResponse(tool_calls=[ToolCall("c1", "echo")]), LLMResponse("done"),
        ], ToolRegistryAdapter(registry))
        run = await harness.build()
        registry.unregister_owner("caller")
        registry.register(Tool("echo", "", {}, lambda: "new"))
        async with run:
            await run.run("hi")
        self.assertEqual(model.requests[1][0][-1].content, "old")
        self.assertEqual(await registry.execute("echo", {}), "new")

    async def test_default_tools_use_the_same_owner_registration_path(self):
        """默认 tools() 也通过 owner 登记，可实际读取临时文件，结束后清理视图。"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.txt"
            path.write_text("hello default tools")
            harness, _, model = make_harness([
                LLMResponse(tool_calls=[ToolCall("c1", "read_file", {"file_path": str(path)})]),
                LLMResponse("done"),
            ])
            harness.use(DefaultTools)
            run = await harness.build()
            self.assertEqual(run.tool_owners["read_file"], "default.tools")
            async with run:
                await run.run("read")
            self.assertEqual(model.requests[1][0][-1].content, "hello default tools")
            self.assertEqual(run.tool_owners, {})

    async def test_two_harnesses_do_not_share_tool_handlers_or_component_state(self):
        """两个 Harness 可使用相同 owner/工具名，但 handler 绑定各自私有实例。"""
        instances = []

        class Counter(Extension):
            id = "counter"

            def __init__(self):
                self.count = 0
                self.closed = False
                instances.append(self)

            def tools(self):
                return (Tool("increment", "", {}, self.increment),)

            def increment(self):
                self.count += 1
                return str(self.count)

            async def close(self):
                self.closed = True

        for _ in range(2):
            harness, _, model = make_harness([
                LLMResponse(tool_calls=[ToolCall("c1", "increment")]), LLMResponse("done"),
            ])
            await harness.use(Counter).run("hi")
            self.assertEqual(model.requests[1][0][-1].content, "1")
        self.assertIsNot(instances[0], instances[1])
        self.assertTrue(all(instance.closed for instance in instances))

    async def test_owner_unregister_and_closed_port_cannot_execute_stale_tools(self):
        """按 owner 注销保留其他定义；已关闭工具视图拒绝继续执行。"""
        registry = ToolRegistry()
        registry.register(Tool("one", "", {}, lambda: "1", owner="fake"), owner="a")
        registry.register(Tool("two", "", {}, lambda: "2"), owner="b")
        registry.unregister_owner("a")
        self.assertEqual(registry.owners(), {"two": "b"})
        port = OwnedToolPort(EchoTools())
        port.register("paper", (Tool("local", "", {}, lambda: "value"),))
        self.assertEqual(await port.execute(ToolCall("c1", "local")), "value")
        port.close()
        self.assertEqual(port.owners(), {})
        with self.assertRaisesRegex(RuntimeError, "closed"):
            await port.execute(ToolCall("c2", "local"))

    def test_invalid_lifecycle_methods_and_duplicate_owners_fail_early(self):
        class Resource(Extension):
            id = "resource"

        class DuplicateOwner(Extension):
            id = "resource"

        class AsyncTools(Extension):
            id = "async_tools"

            async def tools(self):
                return ()

        class SyncClose(Extension):
            id = "sync_close"

            def close(self):
                pass

        harness, _, _ = make_harness()
        harness.use(Resource)
        for extension in (DuplicateOwner, AsyncTools, SyncClose):
            with self.subTest(extension=extension.__name__), self.assertRaises(ValueError):
                harness.use(extension)

    async def test_hook_failure_also_releases_resources(self):
        closed = []

        class BrokenHook(Extension):
            id = "broken_hook"
            hooks = ("after_run",)

            async def after_run(self, event):
                raise RuntimeError("hook failed")

            async def close(self):
                closed.append(self)

        harness, agent, _ = make_harness()
        original = agent.ports
        with self.assertRaisesRegex(RuntimeError, "hook failed"):
            await harness.use(BrokenHook).run("hi")
        self.assertEqual(len(closed), 1)
        self.assertIs(agent.ports, original)
        self.assertEqual(harness.last_proposals, ())


if __name__ == "__main__":
    unittest.main()
