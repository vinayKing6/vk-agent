"""P2.3 离线验收：标准请求、规范路径、解析失败阻断以及模型—工具闭环。

文件操作都在 TemporaryDirectory 内；ScriptedModel 的响应预先给定，用来验证
运行时的消息与执行顺序，不声称验证真实模型能自行选择或修正参数。
"""

import asyncio
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from defaults.tools import DefaultTools
from harness import Extension, Harness
from loop import Agent
from models import LLMResponse, ToolCall
from runtime.adapters import ToolRegistryAdapter
from runtime.gateways import ResourceFailure
from runtime.ports import EffectRequest, RunPorts
from test_runner import EchoTools, ScriptedModel
from tools import Tool, ToolRegistry, create_default_tools


class EffectRequestTests(unittest.IsolatedAsyncioTestCase):
    def test_equivalent_paths_resolve_to_same_file_resource(self):
        """相对路径、绝对路径、点段和链接必须指向同一个资源身份。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "中文 note.txt"
            target.write_text("hello", encoding="utf-8")
            (root / "sub").mkdir()
            (root / "alias").symlink_to(target)
            registry = create_default_tools(base_path=root)
            for spelling in ("中文 note.txt", "./中文 note.txt", "sub/../中文 note.txt", str(target), "alias"):
                with self.subTest(spelling=spelling):
                    request = registry.resolve_effects("read_file", {"file_path": spelling}, tool_call_id="read-1")
                    self.assertIsInstance(request, EffectRequest)
                    self.assertEqual(request.resources, (target.as_uri(),))
                    self.assertEqual(request.tool_call_id, "read-1")
                    self.assertEqual(request.effects, frozenset({"read"}))

    def test_home_expansion_uses_same_resource_as_absolute_path(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"HOME": directory}):
            registry = create_default_tools(base_path=directory)
            request = registry.resolve_effects("read_file", {"file_path": "~/note.txt"})
            self.assertEqual(request.resources, ((Path(directory).resolve() / "note.txt").as_uri(),))

    def test_missing_write_target_resolves_without_creating_it(self):
        """解析是只描述的阶段，不能为“看看会写哪里”先创建父目录或文件。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            registry = create_default_tools(base_path=root)
            request = registry.resolve_effects("write_file", {"file_path": "new/note.txt", "content": "hello"})
            self.assertEqual(request.resources, ((root / "new/note.txt").as_uri(),))
            self.assertFalse((root / "new").exists())

    async def test_default_execution_uses_captured_base_and_same_file_as_request(self):
        """解析基准与文件执行必须一致，不能因为 cwd 变化而读写另一目录。"""
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as elsewhere:
            root = Path(directory).resolve()
            registry = create_default_tools(base_path=root)
            with patch.object(Path, "cwd", return_value=Path(elsewhere)):
                await registry.execute("write_file", {"file_path": "new/../note.txt", "content": "hello"})
                request = registry.resolve_effects("read_file", {"file_path": "./note.txt"})
                self.assertEqual(await registry.execute("read_file", request.arguments), "hello")
            self.assertEqual(request.resources, ((root / "note.txt").as_uri(),))
            self.assertFalse((Path(elsewhere) / "note.txt").exists())

    def test_directory_symlink_and_nonexistent_child_are_canonicalized(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "real").mkdir()
            (root / "linked").symlink_to(root / "real", target_is_directory=True)
            request = create_default_tools(base_path=root).resolve_effects(
                "write_file", {"file_path": "linked/missing/note.txt", "content": "x"},
            )
            self.assertEqual(request.resources, ((root / "real/missing/note.txt").as_uri(),))
            self.assertFalse((root / "real/missing").exists())

    async def test_invalid_schema_never_reaches_resolver_or_handler(self):
        calls = []
        registry = ToolRegistry([Tool("save", "", {
            "type": "object", "required": ["path"], "properties": {"path": {"type": "string"}},
        }, lambda **args: calls.append("handler"),
            resource_resolver=lambda args: calls.append("resolver") or ())])
        result = json.loads(await registry.execute("save", {"path": 42}, tool_call_id="bad-schema"))
        self.assertEqual(result["error"], "schema_error")
        self.assertEqual(calls, [])

    async def test_resolver_exception_or_bad_result_blocks_handler(self):
        """坏解析器不能退化成 resources=None 然后继续执行。"""
        def broken(arguments):
            raise ValueError("invalid candidate id")

        async def accidental_async():
            return ()

        for resolver in (broken, lambda args: ["file:x"], lambda args: "file:x",
                         lambda args: ("",), lambda args: (42,), lambda args: None,
                         lambda args: accidental_async()):
            calls = []
            registry = ToolRegistry([Tool("save", "", {}, lambda: calls.append(1), resource_resolver=resolver)])
            with self.subTest(resolver=resolver):
                result = json.loads(await registry.execute("save", {}, tool_call_id="bad-resource"))
                self.assertEqual(result["error"], "resource_error")
                self.assertEqual(result["tool_call_id"], "bad-resource")
                self.assertEqual(result["tool_name"], "save")
                self.assertEqual(calls, [])

    async def test_cancellation_from_resolver_propagates_without_handler(self):
        def cancel(arguments):
            raise asyncio.CancelledError()

        calls = []
        registry = ToolRegistry([Tool("cancel", "", {}, lambda: calls.append(1), resource_resolver=cancel)])
        with self.assertRaises(asyncio.CancelledError):
            await registry.execute("cancel", {})
        self.assertEqual(calls, [])

    async def test_resolver_and_request_arguments_cannot_mutate_execution(self):
        """冻结请求的深层参数；不能只测 frozen=True 的顶层属性。"""
        def resolver(arguments):
            resource = arguments["nested"]["id"]
            arguments["nested"]["id"] = "tampered"
            return ("memory:" + resource,)

        registry = ToolRegistry([Tool("memory", "", {}, lambda nested: nested["id"],
                                      effects={"write"}, resource_resolver=resolver)])
        arguments = {"nested": {"id": "original"}}
        request = registry.resolve_effects("memory", arguments)
        arguments["nested"]["id"] = "caller changed"
        request.arguments["nested"]["id"] = "reader changed"
        self.assertEqual(request.arguments, {"nested": {"id": "original"}})
        self.assertEqual(request.resources, ("memory:original",))
        with self.assertRaises(FrozenInstanceError):
            request.owner = "fake"
        self.assertEqual(await registry.execute("memory", request.arguments), "original")

    def test_unknown_differs_from_explicit_empty_and_does_not_guess_shell(self):
        registry = ToolRegistry([
            Tool("unknown", "", {}, lambda: "ok"),
            Tool("pure", "", {}, lambda: "ok", effects=set(), resource_resolver=lambda args: ()),
        ])
        unknown, pure = (registry.resolve_effects(name, {}) for name in ("unknown", "pure"))
        self.assertIsNone(unknown.effects)
        self.assertIsNone(unknown.resources)
        self.assertEqual(pure.effects, frozenset())
        self.assertEqual(pure.resources, ())
        shell = create_default_tools().resolve_effects("run_shell", {"command": "echo hello"})
        self.assertIsNone(shell.effects)
        self.assertIsNone(shell.resources)

    def test_extension_namespace_owner_multiple_effects_and_snapshot(self):
        """网关不理解 memory 业务，也能保存真实 owner 和多种副作用。"""
        registry = ToolRegistry()
        registry.register(Tool("publish", "", {}, lambda **args: "ok", owner="spoofed",
                               effects={"write", "network"},
                               resource_resolver=lambda args: ("memory:paper/1", "url:https://example.test", "memory:paper/1")),
                          owner="paper")
        adapter = ToolRegistryAdapter(registry).snapshot()
        registry.unregister_owner("paper")
        request = adapter.resolve_effects(ToolCall("publish-1", "publish", {}))
        self.assertEqual(request.owner, "paper")
        self.assertEqual(request.effects, frozenset({"write", "network"}))
        self.assertEqual(request.resources, ("memory:paper/1", "url:https://example.test"))
        self.assertEqual(set(adapter.schemas()[0]), {"name", "description", "parameters"})

    async def test_empty_or_nul_file_path_fails_before_any_file_operation(self):
        registry = create_default_tools()
        for file_path in ("", "bad\x00path"):
            result = json.loads(await registry.execute("write_file", {"file_path": file_path, "content": "x"}))
            self.assertEqual(result["error"], "resource_error")

    def test_canonicalization_does_not_pretend_to_authorize_path(self):
        """base_path 是相对路径基准；越界裁决属于后续 Host，不能伪称已有沙箱。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            request = create_default_tools(base_path=root / "workspace").resolve_effects(
                "read_file", {"file_path": "../outside.txt"},
            )
            self.assertEqual(request.resources, ((root / "outside.txt").as_uri(),))

    def test_resolve_unknown_tool_is_structured_but_execute_keeps_legacy_contract(self):
        failure = ToolRegistry().resolve_effects("missing", {}, tool_call_id="missing-1")
        self.assertIsInstance(failure, ResourceFailure)
        self.assertEqual(json.loads(failure.to_text())["tool_call_id"], "missing-1")

    async def test_default_harness_write_read_loop_uses_one_canonical_file(self):
        """实际落盘和实际读取，核对 call ID、回写观察以及元数据不泄漏到 Schema。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            model = ScriptedModel([
                LLMResponse(tool_calls=[ToolCall("write-1", "write_file", {"file_path": "./note.txt", "content": "P2.3 hello"})]),
                LLMResponse(tool_calls=[ToolCall("read-1", "read_file", {"file_path": str(root / "note.txt")})]),
                LLMResponse("文件内容是 P2.3 hello"),
            ])
            # 仍走正式 DefaultTools 挂载链，只把其文件基准注入为测试临时目录。
            with patch("defaults.tools.create_default_tools", side_effect=lambda: create_default_tools(base_path=root)):
                harness = Harness.default(Agent(ports=RunPorts(model, EchoTools()))).use(DefaultTools)
                self.assertEqual(await harness.run("写入后读取 note.txt"), "文件内容是 P2.3 hello")
            self.assertEqual((root / "note.txt").read_text(), "P2.3 hello")
            self.assertEqual(model.requests[1][0][-1].tool_call_id, "write-1")
            self.assertEqual(model.requests[2][0][-1].tool_call_id, "read-1")
            self.assertEqual(model.requests[2][0][-1].content, "P2.3 hello")
            self.assertTrue(all(set(item) == {"name", "description", "parameters"} for item in model.requests[0][1]))

    async def test_extension_resolution_error_is_written_back_then_valid_call_executes_once(self):
        """论文自己解释资源：非法 ID 不进 handler；下一轮合法调用只执行一次。"""
        calls = []

        class PaperMemory(Extension):
            id = "paper.memory"

            def tools(self):
                return (Tool("save_memory", "", {
                    "type": "object", "required": ["id"], "properties": {"id": {"type": "string"}},
                }, lambda id: calls.append(id) or "saved", effects={"write"}, resource_resolver=self.resolve),)

            def resolve(self, arguments):
                if "/" in arguments["id"]:
                    raise ValueError("memory id must not contain slash")
                return ("memory:paper.memory/" + arguments["id"],)

        model = ScriptedModel([
            LLMResponse(tool_calls=[ToolCall("bad", "save_memory", {"id": "../bad"})]),
            LLMResponse(tool_calls=[ToolCall("good", "save_memory", {"id": "note-1"})]),
            LLMResponse("done"),
        ])
        harness = Harness.default(Agent(ports=RunPorts(model, EchoTools()))).use(PaperMemory)
        self.assertEqual(await harness.run("save"), "done")
        failure = json.loads(model.requests[1][0][-1].content)
        self.assertEqual(failure["error"], "resource_error")
        self.assertEqual(failure["tool_call_id"], "bad")
        self.assertEqual(model.requests[2][0][-1].content, "saved")
        self.assertEqual(calls, ["note-1"])


if __name__ == "__main__":
    unittest.main()
