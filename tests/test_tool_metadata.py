"""P2.1：工具声明可识别、多副作用可组合，装配和快照不丢失或误用元数据。"""

import unittest

from defaults.tools import DefaultTools
from harness import Extension, Harness
from loop import Agent
from models import LLMResponse
from runtime.adapters import ToolRegistryAdapter
from runtime.ports import RunPorts
from test_runner import EchoTools, ScriptedModel
from tools import Tool, ToolRegistry, create_default_tools


class ToolMetadataTests(unittest.IsolatedAsyncioTestCase):
    def test_missing_effects_differ_from_explicit_no_effects(self):
        """旧工具保持兼容，但未知不会自动变成无副作用或 read。"""
        unknown = Tool("read_sounding_name", "", {}, lambda: "ok")
        pure = Tool("pure", "", {}, lambda: "ok", effects=frozenset())
        self.assertIsNone(unknown.effects)
        self.assertIsNone(unknown.metadata()["effects"])
        self.assertEqual(pure.metadata()["effects"], [])
        self.assertFalse(unknown.metadata()["has_resource_resolver"])

    def test_multiple_effects_are_copied_into_immutable_set(self):
        """一个工具可以同时写文件并联网，不需要按主效果二选一。"""
        effects = {"write", "network"}
        tool = Tool("upload", "", {}, lambda: "ok", effects=effects)
        effects.clear()
        self.assertEqual(tool.effects, frozenset({"write", "network"}))
        self.assertIsInstance(tool.effects, frozenset)
        self.assertEqual(tool.metadata()["effects"], ["network", "write"])

    def test_definition_validation_rejects_bad_effects_and_resolvers(self):
        async def async_resolver(arguments):
            return ()

        for fields in (
            {"effects": "read"}, {"effects": ["read"]}, {"effects": {"typo"}},
            {"effects": {1}}, {"resource_resolver": 42},
            {"resource_resolver": async_resolver}, {"owner": ""},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                Tool("bad", "", {}, lambda: "ok", **fields)

    async def test_registry_snapshot_preserves_resolver_and_assigned_owner(self):
        """注册/快照保存解析器引用，不在登记时调用，也不丢失其余元数据。"""
        calls = []

        def resolver(arguments):
            calls.append(arguments)
            return ("file:" + arguments["path"],)

        tool = Tool("write_upload", "", {}, lambda: "ok", owner="spoofed",
                    effects={"write", "network"}, resource_resolver=resolver)
        registry = ToolRegistry()
        registry.register(tool, owner="paper")
        snapshot = registry.snapshot()
        saved = snapshot.tools()[0]
        self.assertEqual(calls, [])
        self.assertIs(saved.resource_resolver, resolver)
        self.assertEqual(saved.owner, "paper")
        self.assertEqual(saved.effects, frozenset({"write", "network"}))
        self.assertEqual(saved.resource_resolver({"path": "note.txt"}), ("file:note.txt",))
        registry.unregister_owner("paper")
        self.assertEqual(snapshot.metadata()["write_upload"]["owner"], "paper")

    async def test_harness_exposes_metadata_with_real_owner_and_cleans_it(self):
        """扩展 tools() 的元数据通过私有工具视图保留，关闭后不残留。"""
        class Upload(Extension):
            id = "upload_paper"

            def tools(self):
                return (Tool("upload", "", {}, lambda: "ok", owner="fake",
                             effects={"write", "network"},
                             resource_resolver=lambda arguments: (arguments["path"], arguments["url"])),)

        model = ScriptedModel([LLMResponse("done")])
        harness = Harness.default(Agent(ports=RunPorts(model, EchoTools()))).use(Upload)
        run = await harness.build()
        async with run:
            self.assertEqual(run.tool_metadata["upload"], {
                "owner": "upload_paper", "effects": ["network", "write"],
                "has_resource_resolver": True,
            })
            self.assertIsNone(run.tool_metadata["echo"]["effects"])
            await run.run("hi")
            for schema in model.requests[0][1]:
                self.assertEqual(set(schema), {"name", "description", "parameters"})
        self.assertEqual(run.tool_metadata, {})

    async def test_default_file_effects_are_declared_but_shell_remains_unknown(self):
        """文件语义可明确声明；不把任意 Shell 命令简单归成只读或完整 exec。"""
        metadata = create_default_tools().metadata()
        self.assertEqual(metadata["read_file"]["effects"], ["read"])
        self.assertEqual(metadata["write_file"]["effects"], ["write"])
        self.assertIsNone(metadata["run_shell"]["effects"])
        # P2.3 已给默认文件工具绑定解析器；Shell 仍不能凭命令名猜测资源。
        self.assertTrue(metadata["read_file"]["has_resource_resolver"])
        self.assertTrue(metadata["write_file"]["has_resource_resolver"])
        self.assertFalse(metadata["run_shell"]["has_resource_resolver"])
        harness = Harness.default(Agent(ports=RunPorts(ScriptedModel([]), EchoTools()))).use(DefaultTools)
        async with await harness.build() as run:
            self.assertEqual(run.tool_metadata["read_file"]["owner"], "default.tools")
            self.assertEqual(run.tool_metadata["write_file"]["effects"], ["write"])

    async def test_metadata_is_diagnostic_copy_and_does_not_enter_model_schema(self):
        """诊断结果可修改，但不会改动真实定义；模型工具 Schema 保持原样。"""
        registry = ToolRegistry([Tool("pure", "", {}, lambda: "ok", effects=set())])
        adapter = ToolRegistryAdapter(registry)
        metadata = adapter.metadata()
        metadata["pure"]["effects"].append("write")
        self.assertEqual(adapter.metadata()["pure"]["effects"], [])
        self.assertEqual(adapter.schemas(), [{"name": "pure", "description": "", "parameters": {}}])

    async def test_execute_resolves_resources_but_does_not_authorize(self):
        """P2.3 接上解析，未知 effects 仍保留；尚未加权限和审批阻断。"""
        resolutions = []

        def resolver(arguments):
            resolutions.append(arguments)
            return ()

        registry = ToolRegistry([Tool("legacy", "", {}, lambda: "executed", resource_resolver=resolver)])
        self.assertEqual(await registry.execute("legacy", {}), "executed")
        self.assertEqual(resolutions, [{}])
        self.assertIsNone(registry.metadata()["legacy"]["effects"])

    def test_registration_rechecks_mutated_metadata(self):
        """Tool 本身仍兼容原可变定义，进入 Registry 时再次检查被修改的字段。"""
        tool = Tool("mutated", "", {}, lambda: "ok")
        tool.effects = {"misspelled"}
        registry = ToolRegistry()
        with self.assertRaises(ValueError):
            registry.register(tool)
        self.assertEqual(registry.schemas(), [])


if __name__ == "__main__":
    unittest.main()
