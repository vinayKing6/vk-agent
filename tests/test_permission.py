"""P2.4：只测 EffectRequest → 默认策略 → 裁决，不连接工具执行或审批 UI。

路径来自临时目录并经过真实 P2.3 解析；检查“策略允许”不会提前读写文件。
有意保留现有工具执行路径的行为，统一权限拦截属于 P2.6，而非本步的测试目标。
"""

from dataclasses import FrozenInstanceError, replace
from pathlib import Path
import tempfile
import unittest

from defaults.permission import DefaultPermission, PermissionGrant
from runtime.gateways import SchemaFailure
from runtime.ports import EffectRequest, PermissionDecision
from tools import Tool, ToolRegistry, create_default_tools


def request(*, effects=frozenset({"read"}), resources=("memory:paper/note-1",), **changes):
    """构造没有 handler 的最小请求，便于逐一改变权限判断的输入维度。"""
    return replace(EffectRequest("call-1", "memory", "paper", effects, resources, "{}"), **changes)


class DefaultPermissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_and_explicit_no_effects_use_readonly_baseline_in_all_modes(self):
        for mode in ("readonly", "ask", "auto"):
            for effects in (frozenset(), frozenset({"read"})):
                with self.subTest(mode=mode, effects=effects):
                    verdict = await DefaultPermission(mode).decide(request(effects=effects))
                    self.assertEqual(verdict.decision, PermissionDecision.ALLOW)
                    self.assertEqual(verdict.reason, "readonly_baseline")

    async def test_readonly_denies_every_non_read_effect_and_mixed_effects(self):
        for effects in ({"write"}, {"exec"}, {"network"}, {"message"}, {"read", "write"}, {"write", "network"}):
            with self.subTest(effects=effects):
                verdict = await DefaultPermission("readonly").decide(request(effects=frozenset(effects)))
                self.assertEqual(verdict.decision, PermissionDecision.DENY)
                self.assertEqual(verdict.reason, "readonly_effect_denied")

    async def test_ask_requires_confirmation_for_every_non_read_effect(self):
        for effect in ("write", "exec", "network", "message"):
            verdict = await DefaultPermission("ask").decide(request(effects=frozenset({effect})))
            self.assertEqual(verdict.decision, PermissionDecision.ASK)
            self.assertEqual(verdict.reason, "confirmation_required")

    async def test_default_mode_is_ask_and_verdict_is_immutable(self):
        verdict = await DefaultPermission().decide(request(effects=frozenset({"write"})))
        self.assertEqual(verdict.decision, PermissionDecision.ASK)
        with self.assertRaises(FrozenInstanceError):
            verdict.decision = PermissionDecision.ALLOW

    async def test_unknown_effects_and_unknown_resources_never_allow(self):
        """None 与明确空集合不同；含 read 名称或资源也不能补成安全结论。"""
        for mode in ("readonly", "ask", "auto"):
            for candidate in (request(effects=None), request(resources=None), request(effects=frozenset(), resources=None)):
                with self.subTest(mode=mode, candidate=candidate):
                    verdict = await DefaultPermission(mode).decide(candidate)
                    expected = PermissionDecision.DENY if mode == "readonly" else PermissionDecision.ASK
                    self.assertEqual(verdict.decision, expected)

    async def test_auto_needs_explicit_complete_grant_for_non_read_call(self):
        candidate = request(effects=frozenset({"write"}))
        without = await DefaultPermission("auto").decide(candidate)
        grant = PermissionGrant("paper", "memory", {"write"}, {"memory:paper/note-1"})
        with_grant = await DefaultPermission("auto", (grant,)).decide(candidate)
        self.assertEqual(without.decision, PermissionDecision.ASK)
        self.assertEqual(without.reason, "grant_required")
        self.assertEqual(with_grant.decision, PermissionDecision.ALLOW)
        self.assertEqual(with_grant.reason, "explicit_grant")

    async def test_grant_does_not_change_readonly_or_ask_mode(self):
        grant = PermissionGrant("paper", "memory", {"write"}, {"memory:paper/note-1"})
        candidate = request(effects=frozenset({"write"}))
        for mode, expected in (("readonly", PermissionDecision.DENY), ("ask", PermissionDecision.ASK)):
            verdict = await DefaultPermission(mode, (grant,)).decide(candidate)
            self.assertEqual(verdict.decision, expected)

    async def test_unknown_metadata_cannot_be_unlocked_by_grant(self):
        grant = PermissionGrant("paper", "memory", {"read", "write", "exec", "network", "message"}, {"memory:paper/note-1"})
        policy = DefaultPermission("auto", (grant,))
        for candidate in (request(effects=None), request(effects=frozenset({"write"}), resources=None)):
            self.assertEqual((await policy.decide(candidate)).decision, PermissionDecision.ASK)

    async def test_all_grant_dimensions_must_match(self):
        """分别改变 owner、工具、效果与资源，任一缺项都不能自动批准。"""
        grant = PermissionGrant("paper", "memory", {"write"}, {"memory:paper/note-1"})
        policy = DefaultPermission("auto", (grant,))
        for candidate in (
            request(effects=frozenset({"write"}), owner="other-paper"),
            request(effects=frozenset({"write"}), tool_name="another-tool"),
            request(effects=frozenset({"write", "network"})),
            request(effects=frozenset({"write"}), resources=("memory:paper/note-2",)),
            request(effects=frozenset({"write"}), resources=("memory:paper/note-1", "memory:paper/note-2")),
        ):
            with self.subTest(candidate=candidate):
                self.assertEqual((await policy.decide(candidate)).decision, PermissionDecision.ASK)

    async def test_one_grant_can_cover_superset_of_effects_and_resources(self):
        grant = PermissionGrant("paper", "memory", {"read", "write", "network"}, {"memory:paper/1", "memory:paper/2", "url:https://example.test"})
        candidate = request(effects=frozenset({"write", "network"}), resources=("memory:paper/1", "url:https://example.test"))
        verdict = await DefaultPermission("auto", (grant,)).decide(candidate)
        self.assertEqual(verdict.decision, PermissionDecision.ALLOW)

    async def test_separate_partial_grants_are_not_combined_into_new_authority(self):
        grants = (
            PermissionGrant("paper", "memory", {"write"}, {"memory:paper/note-1"}),
            PermissionGrant("paper", "memory", {"network"}, {"url:https://example.test"}),
        )
        candidate = request(effects=frozenset({"write", "network"}), resources=("memory:paper/note-1", "url:https://example.test"))
        self.assertEqual((await DefaultPermission("auto", grants).decide(candidate)).decision, PermissionDecision.ASK)

    async def test_resource_matching_is_literal_not_prefix_or_glob(self):
        """不因 note 是 note-secret 的前缀就授权，也不隐式解释 '*'。"""
        candidate = request(effects=frozenset({"write"}), resources=("memory:paper/note-secret",))
        for allowed in ("memory:paper/note", "memory:paper/*"):
            grant = PermissionGrant("paper", "memory", {"write"}, {allowed})
            self.assertEqual((await DefaultPermission("auto", (grant,)).decide(candidate)).decision, PermissionDecision.ASK)

    def test_grants_freeze_caller_sets_and_policy_configuration(self):
        effects, resources = {"write"}, {"memory:paper/note-1"}
        grant = PermissionGrant("paper", "memory", effects, resources)
        effects.clear()
        resources.clear()
        self.assertEqual(grant.effects, frozenset({"write"}))
        self.assertEqual(grant.resources, frozenset({"memory:paper/note-1"}))
        with self.assertRaises(FrozenInstanceError):
            DefaultPermission().mode = "auto"

    def test_invalid_configuration_fails_early(self):
        for mode in ("read_only", "AUTO", "", None):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                DefaultPermission(mode)
        for grants in ([], ("not a grant",), None):
            with self.subTest(grants=grants), self.assertRaises(ValueError):
                DefaultPermission(grants=grants)
        for changes in (
            {"owner": ""}, {"tool_name": ""}, {"effects": "write"}, {"effects": {"typo"}},
            {"effects": set()}, {"resources": "memory:x"}, {"resources": {""}}, {"resources": {42}},
        ):
            fields = dict(owner="paper", tool_name="memory", effects={"write"}, resources={"memory:x"})
            fields.update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                PermissionGrant(**fields)

    async def test_malformed_request_metadata_is_denied_in_every_mode(self):
        for mode in ("readonly", "ask", "auto"):
            for candidate in (
                request(effects=frozenset({"typo"})), request(effects={"read"}),
                request(resources=["memory:x"]), request(resources=("",)), request(resources=(42,)),
                request(owner=""), request(tool_name=""),
            ):
                with self.subTest(mode=mode, candidate=candidate):
                    self.assertEqual((await DefaultPermission(mode).decide(candidate)).decision, PermissionDecision.DENY)

    async def test_raw_call_is_not_a_permission_request(self):
        with self.assertRaises(TypeError):
            await DefaultPermission().decide({"tool_name": "read_file"})

    async def test_real_default_tools_produce_mode_verdicts_without_file_execution(self):
        """Schema → 真实路径解析 → 默认策略；到裁决结束，不读写或运行 Shell。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            registry = create_default_tools(base_path=root)
            calls = {
                "read": ("read_file", {"file_path": "note.txt"}),
                "write": ("write_file", {"file_path": "./note.txt", "content": "P2.4 hello"}),
                "shell": ("run_shell", {"command": "echo hello"}),
            }
            expected = {
                "readonly": (PermissionDecision.ALLOW, PermissionDecision.DENY, PermissionDecision.DENY),
                "ask": (PermissionDecision.ALLOW, PermissionDecision.ASK, PermissionDecision.ASK),
                "auto": (PermissionDecision.ALLOW, PermissionDecision.ASK, PermissionDecision.ASK),
            }
            for mode, decisions in expected.items():
                for (label, (name, arguments)), decision in zip(calls.items(), decisions):
                    candidate = registry.resolve_effects(name, arguments, tool_call_id=label)
                    self.assertIsInstance(candidate, EffectRequest)
                    verdict = await DefaultPermission(mode).decide(candidate)
                    self.assertEqual(verdict.decision, decision)
            write = registry.resolve_effects("write_file", calls["write"][1], tool_call_id="write")
            self.assertEqual(write.resources, ((root / "note.txt").as_uri(),))
            grant = PermissionGrant("caller", "write_file", {"write"}, {write.resources[0]})
            self.assertEqual((await DefaultPermission("auto", (grant,)).decide(write)).decision, PermissionDecision.ALLOW)
            self.assertFalse((root / "note.txt").exists())

    async def test_extension_owner_and_resolver_feed_policy_without_business_branch(self):
        """策略不认识论文 ID 字段，也能基于真实 owner 与资源判断。"""
        handler_calls = []
        registry = ToolRegistry()
        registry.register(Tool("save", "", {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}},
                               lambda id: handler_calls.append(id), owner="spoofed", effects={"write"},
                               resource_resolver=lambda args: ("memory:paper/" + args["id"],)), owner="paper")
        candidate = registry.resolve_effects("save", {"id": "note-1"}, tool_call_id="memory-1")
        self.assertEqual(candidate.owner, "paper")
        self.assertEqual(candidate.resources, ("memory:paper/note-1",))
        wrong_grant = PermissionGrant("spoofed", "save", {"write"}, set(candidate.resources))
        self.assertEqual((await DefaultPermission("auto", (wrong_grant,)).decide(candidate)).decision, PermissionDecision.ASK)
        actual_grant = PermissionGrant("paper", "save", {"write"}, set(candidate.resources))
        self.assertEqual((await DefaultPermission("auto", (actual_grant,)).decide(candidate)).decision, PermissionDecision.ALLOW)
        self.assertEqual(handler_calls, [])

    async def test_schema_failure_is_not_sent_to_permission_strategy(self):
        """上一步错误保持错误；调用方必须先确认拿到了标准请求。"""
        result = create_default_tools().resolve_effects("read_file", {"file_path": 42})
        self.assertIsInstance(result, SchemaFailure)
        with self.assertRaises(TypeError):
            await DefaultPermission().decide(result)


if __name__ == "__main__":
    unittest.main()
