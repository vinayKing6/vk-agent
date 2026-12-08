"""P1.9：稳定装配、无副作用的错误校验、原子包与绑定证据。"""

import unittest

from harness import Extension, Harness
from loop import Agent
from models import LLMResponse
from runtime.assembly import AssemblyError
from runtime.ports import LearningProposal, RunPorts
from test_runner import EchoTools, ScriptedModel
from tools import Tool


def make_harness(responses=2):
    model = ScriptedModel([LLMResponse("ok") for _ in range(responses)])
    return Harness.default(Agent(ports=RunPorts(model, EchoTools()))), model


class Multi(Extension):
    id = "multi"
    provides = ("skill.policy", "learning.policy")

    async def select(self, query):
        return ("multi snippet",)

    async def propose(self, view):
        return (LearningProposal("multi proposal"),)


class SkillReplacement(Extension):
    id = "skill_replacement"
    replaces = ("skill.policy",)

    async def select(self, query):
        return ("replacement snippet",)


class LearningReplacement(Extension):
    id = "learning_replacement"
    replaces = ("learning.policy",)

    async def propose(self, view):
        return (LearningProposal("replacement proposal"),)


class AssemblyTests(unittest.IsolatedAsyncioTestCase):
    async def test_independent_hooks_are_sorted_by_id_not_mount_order(self):
        events = []

        class Z(Extension):
            id = "z"
            hooks = ("after_run",)

            async def after_run(self, event):
                events.append(self.id)

        class A(Z):
            id = "a"

        for order in ((Z, A), (A, Z)):
            harness, _ = make_harness()
            await harness.use(*order).run("hi")
        self.assertEqual(events, ["a", "z", "a", "z"])

    async def test_dependencies_control_construction_hooks_and_reverse_cleanup(self):
        events = []

        class Source(Extension):
            id = "z_source"
            before = ("m_last",)
            hooks = ("after_run",)

            def __init__(self):
                events.append(("new", self.id))

            async def after_run(self, event):
                events.append(("hook", self.id))

            async def close(self):
                events.append(("close", self.id))

        class Middle(Source):
            id = "a_middle"
            before = ()
            requires = ("z_source",)

        class Last(Source):
            id = "m_last"
            before = ()
            after = ("a_middle",)

        harness, _ = make_harness()
        await harness.use(Last, Middle, Source).run("hi")
        ids = ["z_source", "a_middle", "m_last"]
        self.assertEqual(events, [(stage, owner) for stage in ("new", "hook") for owner in ids]
                         + [("close", owner) for owner in reversed(ids)])

    async def test_cycle_reports_structured_error_without_constructing_components(self):
        constructed = []

        class A(Extension):
            id = "a"
            after = ("b",)

            def __init__(self):
                constructed.append(self)

        class B(A):
            id = "b"
            after = ("a",)

        harness, model = make_harness()
        before = harness.explain_bindings()
        with self.assertRaises(AssemblyError) as caught:
            harness.use(A, B)
        self.assertEqual(caught.exception.detail.code, "dependency_cycle")
        self.assertEqual(caught.exception.detail.extensions, ("a", "b"))
        self.assertEqual(constructed, [])
        self.assertEqual(harness.explain_bindings(), before)
        await harness.run("unchanged")
        self.assertEqual(len(model.requests), 1)

    def test_missing_dependency_and_order_targets_fail_early(self):
        for field in ("requires", "before", "after"):
            with self.subTest(field=field):
                Missing = type("Missing", (Extension,), {"id": "missing", field: ("absent",)})
                harness, model = make_harness()
                with self.assertRaises(AssemblyError) as caught:
                    harness.use(Missing)
                self.assertEqual(caught.exception.detail.code, "missing_dependency")
                self.assertIn("absent", caught.exception.detail.message)
                self.assertEqual(model.requests, [])

    def test_declared_conflicts_and_duplicate_ids_are_structured(self):
        class A(Extension):
            id = "a"
            conflicts = ("b",)

        class B(Extension):
            id = "b"

        class Duplicate(Extension):
            id = "a"

        harness, _ = make_harness()
        harness.use(A)
        for candidate, code in ((B, "declared_conflict"), (Duplicate, "duplicate_id")):
            with self.subTest(code=code), self.assertRaises(AssemblyError) as caught:
                harness.use(candidate)
            self.assertEqual(caught.exception.detail.as_dict()["code"], code)

    def test_dependency_removal_is_atomic_and_batch_removal_is_supported(self):
        class A(Extension):
            id = "a"

        class B(Extension):
            id = "b"
            requires = ("a",)

        harness, _ = make_harness()
        harness.use(B, A)
        with self.assertRaises(AssemblyError) as caught:
            harness.unuse(A)
        self.assertEqual(caught.exception.detail.code, "missing_dependency")
        harness.unuse(A, B)
        self.assertEqual(set(harness.explain_bindings()), {"context.policy", "prompt.policy"})

    def test_partial_replacement_of_atomic_package_is_rejected(self):
        harness, _ = make_harness()
        harness.use(Multi)
        before = harness.explain_bindings()
        with self.assertRaises(AssemblyError) as caught:
            harness.use(SkillReplacement)
        self.assertEqual(caught.exception.detail.code, "partial_replacement")
        self.assertEqual(set(caught.exception.detail.ports), {"skill.policy", "learning.policy"})
        self.assertEqual(harness.explain_bindings(), before)

    async def test_full_replacement_disables_old_package_tools_and_hooks(self):
        constructed = []

        class ObservedMulti(Multi):
            hooks = ("after_run",)

            def __init__(self):
                constructed.append(self)

            def tools(self):
                return (Tool("old_tool", "", {}, lambda: "old"),)

            async def after_run(self, event):
                self.observed = True

        harness, _ = make_harness()
        harness.use(ObservedMulti, SkillReplacement, LearningReplacement)
        async with await harness.build() as run:
            self.assertNotIn("old_tool", run.tool_owners)
            self.assertNotIn("multi", run.hook_owners.get("after_run", ()))
            await run.run("replaced")
        self.assertEqual(constructed, [])
        # 只卸载一个替换者会重新产生半替换，因此失败且配置保持不变。
        with self.assertRaises(AssemblyError):
            harness.unuse(SkillReplacement)
        harness.unuse(SkillReplacement, LearningReplacement)
        await harness.run("restored")
        self.assertEqual(len(constructed), 1)
        self.assertTrue(constructed[0].observed)

    async def test_explicitly_splittable_package_preserves_other_capability(self):
        class Splittable(Multi):
            splittable = True

        harness, model = make_harness()
        harness.use(SkillReplacement, Splittable)
        await harness.run("hi")
        self.assertTrue(model.requests[0][2].endswith("replacement snippet"))
        self.assertEqual(harness.last_proposals, (LearningProposal("multi proposal"),))

    def test_hard_dependency_cannot_point_to_dormant_atomic_package(self):
        class Dependent(Extension):
            id = "dependent"
            requires = ("multi",)

        harness, _ = make_harness()
        with self.assertRaises(AssemblyError) as caught:
            harness.use(Multi, Dependent, SkillReplacement, LearningReplacement)
        self.assertEqual(caught.exception.detail.code, "inactive_dependency")

    async def test_binding_report_versions_chain_and_active_run_snapshot(self):
        class A(Extension):
            id = "a"
            version = "1.2.0"
            replaces = ("context.policy",)

            async def build(self, request):
                return request

        class B(A):
            id = "b"
            version = "2.0.0"
            after = ("a",)

        harness, _ = make_harness()
        harness.use(B, A)
        expected = {"provider": "b", "version": "2.0.0", "reason": "replaces a",
                    "history": ("default.context", "a", "b")}
        self.assertEqual(harness.explain_bindings()["context.policy"], expected)
        run = await harness.build()
        harness.unuse(B)
        self.assertEqual(harness.explain_bindings()["context.policy"]["provider"], "a")
        report = run.explain_bindings()
        report["context.policy"]["provider"] = "external mutation"
        self.assertEqual(run.explain_bindings()["context.policy"], expected)
        await run.close()
        self.assertEqual(run.explain_bindings()["context.policy"], expected)

    async def test_invalid_or_changed_metadata_is_rechecked_before_build(self):
        class A(Extension):
            id = "a"

        for metadata in ({"version": ""}, {"requires": ["x"]}, {"splittable": "yes"}):
            with self.subTest(metadata=metadata):
                Invalid = type("Invalid", (A,), metadata)
                harness, _ = make_harness()
                with self.assertRaises(AssemblyError) as caught:
                    harness.use(Invalid)
                self.assertEqual(caught.exception.detail.code, "invalid_metadata")
        harness, _ = make_harness()
        harness.use(A)
        A.requires = ("absent",)
        with self.assertRaises(AssemblyError):
            await harness.build()
        await harness.close()


if __name__ == "__main__":
    unittest.main()
