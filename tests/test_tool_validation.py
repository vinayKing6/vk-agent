"""P2.2：真实执行入口的 Schema 校验、call ID 错误回写与修正闭环。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from harness import Extension, Harness
from loop import Agent
from models import LLMResponse, ToolCall
from runtime.adapters import ToolRegistryAdapter
from runtime.gateways import ToolArgumentSchema
from runtime.ports import RunPorts
from test_runner import EchoTools, ScriptedModel
from tools import Tool, ToolRegistry, create_default_tools


class ToolValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_tools_reject_missing_types_and_extra_fields_before_handler(self):
        """默认工具的错误参数不会到文件/Shell handler，失败包含原 call ID。"""
        read, write, shell = Mock(), Mock(), Mock()
        with patch('tools._read_file', read), patch('tools._write_file', write), patch('tools._run_shell', shell):
            adapter = ToolRegistryAdapter(create_default_tools())
        cases = [
            ("read_file", {}), ("read_file", {"file_path": 42}),
            ("read_file", {"file_path": "x", "extra": True}),
            ("write_file", {"file_path": "x", "content": []}),
            ("run_shell", {"command": 42}), ("run_shell", {"command": "echo hi", "timeout": "5"}),
        ]
        for index, (name, arguments) in enumerate(cases):
            with self.subTest(name=name, arguments=arguments):
                result = json.loads(await adapter.execute(ToolCall(f"c{index}", name, arguments)))
                self.assertEqual(result["error"], "schema_error")
                self.assertEqual(result["tool_call_id"], f"c{index}")
                self.assertEqual(result["tool_name"], name)
        for handler in (read, write, shell):
            handler.assert_not_called()

    async def test_nested_array_constraints_and_types_are_not_coerced(self):
        calls = []
        schema = {
            "type": "object", "required": ["items"], "additionalProperties": False,
            "properties": {"items": {"type": "array", "minItems": 1, "items": {
                "type": "object", "required": ["count", "mode"], "additionalProperties": False,
                "properties": {"count": {"type": "integer", "minimum": 1}, "mode": {"enum": ["fast", "safe"]}},
            }}},
        }
        registry = ToolRegistry([Tool("batch", "", schema, lambda items: calls.append(items) or "ok")])
        for count in (True, "2", 0):
            arguments = {"items": [{"count": count, "mode": "safe"}]}
            failure = json.loads(await registry.execute("batch", arguments, tool_call_id="nested"))
            self.assertEqual(failure["path"], ["items", 0, "count"])
            self.assertEqual(failure["error"], "schema_error")
            self.assertEqual(arguments["items"][0]["count"], count)
        self.assertEqual(calls, [])
        self.assertEqual(await registry.execute("batch", {"items": [{"count": 2, "mode": "safe"}]}), "ok")
        self.assertEqual(calls, [[{"count": 2, "mode": "safe"}]])

    async def test_non_json_and_non_object_arguments_never_execute(self):
        handler = Mock(return_value="should not execute")
        registry = ToolRegistry([Tool("any", "", {}, handler)])
        for arguments in ([], None, "text", {1: "key"}, {"x": float("nan")}, {"x": float("inf")}, {"x": {1, 2}}):
            with self.subTest(arguments=arguments):
                failure = json.loads(await registry.execute("any", arguments, tool_call_id="bad-json"))
                self.assertEqual(failure["error"], "schema_error")
                self.assertEqual(failure["tool_call_id"], "bad-json")
        handler.assert_not_called()

    def test_invalid_schema_fails_registration_without_partial_entry(self):
        registry = ToolRegistry()
        for parameters in ({"type": "strng"}, {"required": "name"}, {"minimum": "1"}, {"$schema": "https://json-schema.org/draft-07/schema"}):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                registry.register(Tool("invalid", "", parameters, lambda: "no"))
            self.assertEqual(registry.schemas(), [])
            self.assertEqual(registry.metadata(), {})

    async def test_local_reference_is_validated(self):
        schema = {
            "$defs": {"positive": {"type": "integer", "minimum": 1}},
            "type": "object", "required": ["n"],
            "properties": {"n": {"$ref": "#/$defs/positive"}},
        }
        calls = []
        registry = ToolRegistry([Tool("ref", "", schema, lambda n: calls.append(n) or str(n))])
        self.assertEqual(json.loads(await registry.execute("ref", {"n": -1}))["path"], ["n"])
        self.assertEqual(calls, [])
        self.assertEqual(await registry.execute("ref", {"n": 2}), "2")

    async def test_external_reference_does_not_fetch_or_allow_handler(self):
        for reference in ("https://example.invalid/schema.json", "file:///private/tmp/schema.json"):
            with self.subTest(reference=reference):
                handler = Mock()
                registry = ToolRegistry([Tool("external", "", {"$ref": reference}, handler)])
                with patch("urllib.request.urlopen", side_effect=AssertionError("no HTTP retrieval")) as fetch:
                    result = json.loads(await registry.execute("external", {}, tool_call_id="external"))
                self.assertEqual(result["error"], "schema_error")
                handler.assert_not_called()
                fetch.assert_not_called()

    async def test_harness_validates_custom_port_before_forwarding(self):
        calls = []

        class NativeTools:
            def schemas(self):
                return [{"name": "native", "description": "", "parameters": {
                    "type": "object", "required": ["value"],
                    "properties": {"value": {"type": "string"}},
                }}]

            async def execute(self, call):
                calls.append(call)
                return "executed"

        model = ScriptedModel([LLMResponse(tool_calls=[ToolCall("c-native", "native", {"value": 7})]), LLMResponse("recovered")])
        agent = Agent(ports=RunPorts(model, NativeTools()))
        self.assertEqual(await Harness.bare(agent).run("go"), "recovered")
        self.assertEqual(calls, [])
        failure = json.loads(model.requests[1][0][-1].content)
        self.assertEqual(failure["tool_call_id"], "c-native")
        self.assertEqual(model.requests[1][0][-1].tool_call_id, "c-native")

    async def test_extension_loop_can_fix_invalid_call_without_invalid_file_write(self):
        """错误先回写模型，修正后只执行有效调用；整个链路无需修改 Loop。"""
        calls = []

        class Writer(Extension):
            id = "writer"

            def tools(self):
                return (Tool("save", "", {
                    "type": "object", "required": ["path", "text"], "additionalProperties": False,
                    "properties": {"path": {"type": "string"}, "text": {"type": "string"}},
                }, self.save, effects={"write"}),)

            def save(self, path, text):
                calls.append((path, text))
                Path(path).write_text(text)
                return "saved"

        with tempfile.TemporaryDirectory() as directory:
            invalid_path, valid_path = Path(directory) / "invalid.txt", Path(directory) / "valid.txt"
            model = ScriptedModel([
                LLMResponse(tool_calls=[ToolCall("bad", "save", {"path": str(invalid_path), "text": 42})]),
                LLMResponse(tool_calls=[ToolCall("good", "save", {"path": str(valid_path), "text": "corrected"})]),
                LLMResponse("done"),
            ])
            agent = Agent(ports=RunPorts(model, EchoTools()))
            self.assertEqual(await Harness.default(agent).use(Writer).run("save"), "done")
            self.assertFalse(invalid_path.exists())
            self.assertEqual(valid_path.read_text(), "corrected")
            self.assertEqual(calls, [(str(valid_path), "corrected")])
            self.assertEqual(json.loads(model.requests[1][0][-1].content)["tool_call_id"], "bad")

    async def test_snapshot_uses_same_schema_as_model_even_if_caller_mutates_export(self):
        schema = {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]}
        calls = []
        original = Tool("typed", "", schema, lambda value: calls.append(value) or str(value))
        registry = ToolRegistry([original])
        adapter = ToolRegistryAdapter(registry.snapshot())
        original.parameters["properties"]["value"]["type"] = "string"
        exported = adapter.schemas()
        exported[0]["parameters"]["properties"]["value"]["type"] = "string"
        self.assertEqual(adapter.schemas()[0]["parameters"]["properties"]["value"]["type"], "integer")
        self.assertEqual(json.loads(await adapter.execute(ToolCall("bad", "typed", {"value": "7"})))["error"], "schema_error")
        self.assertEqual(calls, [])
        self.assertEqual(await adapter.execute(ToolCall("good", "typed", {"value": 7})), "7")

    async def test_runtime_failure_after_valid_arguments_keeps_existing_error_semantics(self):
        def fail(value):
            raise RuntimeError("runtime failure")

        adapter = ToolRegistryAdapter(ToolRegistry([Tool("fail", "", {
            "type": "object", "required": ["value"], "properties": {"value": {"type": "string"}},
        }, fail)]))
        self.assertEqual(await adapter.execute(ToolCall("valid", "fail", {"value": "ok"})), "Error executing 'fail': runtime failure")

    def test_gateway_reports_error_without_changing_arguments(self):
        arguments = {"n": "1"}
        schema = ToolArgumentSchema({"type": "object", "properties": {"n": {"type": "integer"}}})
        failure = schema.validate(arguments, tool_name="count", tool_call_id="count-1")
        self.assertEqual(failure.path, ("n",))
        self.assertEqual(json.loads(failure.to_text())["tool_call_id"], "count-1")
        self.assertEqual(arguments, {"n": "1"})


if __name__ == "__main__":
    unittest.main()
