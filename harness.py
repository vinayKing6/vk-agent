"""P1.3：通过显式类引用挂载第一个观察扩展，不扫描目录或建立全局 registry。

参考 pi-proto/packages/coding-agent/src/core/extensions/types.ts 的
ExtensionFactory 与 ExtensionAPI.on：外部提供扩展入口，并显式订阅事件。
本项目按设计 §3.5 使用类入口和 hooks 声明；P1.4 增加请求 Hook，
P1.5 实现 Context 替换，P1.6 用中央清单装配默认 Prompt 与 Context。
P1.7 开放四个已知端口的最小契约：Prompt、Context、Skill 选择与学习提案。
Skill/学习仅验证调用链，未实现文件发现、候选存储或真实自进化算法。
P1.8 增加运行会话 build/close、tools() 与按 owner 登记的工具/Hook；
生命周期与工具形状参考 pi 的 ToolDefinition，资源作用域是本项目最小实现。
P1.9 在构造前解析稳定依赖顺序与原子组合，并提供纯数据绑定报告。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from copy import deepcopy
from inspect import iscoroutinefunction
from types import MappingProxyType
from typing import Union

from defaults import DEFAULT_COMPONENTS, DefaultPrompt
from loop import Agent
from runtime.context import PassThroughContext
from runtime.assembly import AssemblyError, active_factories, explain, resolve_order
from runtime.owned_tools import OwnedToolPort
from runtime.ports import ContextPolicy, LearningInput, LearningProposal, ModelRequest, PromptPolicy
from runtime.runner import DefaultRunner
from tools import Tool


@dataclass(frozen=True)
class AfterRunEvent:
    """成功完成一次用户任务的只读通知，不暴露 Agent 或可变消息历史。

    当前字段均为不可变字符串；该事件是最小观察接口，不是完整轨迹。
    """

    user_input: str
    answer: str


class Extension:
    """轻量扩展基类：子类提供 id，显式声明端口和需要的 hooks。

    hooks 为空时扩展不订阅事件；仅定义同名方法不会自动启用该能力。
    本步只接受无参构造的扩展类，实例在每次 Harness.run() 内创建。
    """

    id: str = ""
    version: str = "0.1.0"
    # P1.9：这些名字引用组件 id；requires 同时要求其最终处于活动状态。
    requires: tuple[str, ...] = ()
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    splittable: bool = False
    hooks: tuple[str, ...] = ()
    # replaces 同时表示提供该端口；不同端口分别绑定，不移除同类的其他能力。
    provides: tuple[str, ...] = ()
    replaces: tuple[str, ...] = ()

    def tools(self) -> tuple[Tool, ...]:
        """返回本实例的工具定义；owner 由 Harness 赋值，不信任工具自报归属。"""
        return ()

    async def close(self) -> None:
        """释放本实例资源；无资源的扩展默认空操作，失败路径也会调用。"""

    async def build(self, request: ModelRequest) -> ModelRequest:
        """Context 提供者需重写本方法；仅声明端口但未实现时会在挂载时报错。"""
        raise NotImplementedError("Context provider must implement build()")

    def render(self, system: str) -> str:
        """声明 prompt.policy 时实现，沿用 DefaultPrompt 的同步渲染签名。"""
        raise NotImplementedError("Prompt provider must implement render()")

    async def select(self, query: str) -> tuple[str, ...]:
        """声明 skill.policy 时实现：返回供本次请求使用的文本片段。"""
        raise NotImplementedError("Skill provider must implement select()")

    async def propose(self, view: LearningInput) -> tuple[LearningProposal, ...]:
        """声明 learning.policy 时实现：返回提案，不直接发布或改写当前回答。"""
        raise NotImplementedError("Learning provider must implement propose()")

    async def after_run(self, event: AfterRunEvent) -> None:
        """可选的成功结束观察回调；默认空操作，返回值不参与回答生成。"""


    async def build_request(self, request: ModelRequest) -> ModelRequest:
        """可选的请求变换；需声明 build_request Hook，默认原样返回请求。"""
        return request


ComponentType = Union[type[Extension], type[PassThroughContext], type[DefaultPrompt]]

# 固定的接口与消费位置，不是动态插件 registry。每个被接受的端口都有实际调用方：
# render/build 在请求层，select 在任务前，propose 在成功后。
# 声明其他名字会在装配时拒绝，避免“注册成功但永远无人调用”的伪能力。
_PORT_METHODS = MappingProxyType({
    "prompt.policy": ("render", False),
    "context.policy": ("build", True),
    "skill.policy": ("select", True),
    "learning.policy": ("propose", True),
})


class _ExtensionContext:
    """把本次扩展的请求 Hook 接到 ContextPolicy.build()，Loop 无需认识 Hook。"""

    def __init__(
        self, extensions: list[Extension], policy: ContextPolicy,
        prompt: PromptPolicy | None = None, skills: tuple[str, ...] = (),
    ) -> None:
        self.extensions = extensions
        self.policy = policy
        self.prompt = prompt
        self.skills = skills

    async def build(self, request: ModelRequest) -> ModelRequest:
        # P1.6 默认 Prompt 先渲染已有指令，再由 Context 决定模型请求。
        # bare 不装 Prompt；默认组件的实现留在 defaults/，装配器只组织调用顺序。
        if self.prompt is not None:
            system = self.prompt.render(request.system)
            if not isinstance(system, str):
                raise TypeError("PromptPolicy.render() must return str")
            request = replace(request, system=system)
        # 选择只发生一次；每次推理从原始请求副本重建，不向历史追加或重复累积。
        if self.skills:
            request = replace(request, system="\n\n".join((request.system, *self.skills)))
        # 单提供者策略先构造请求，再执行已有的多提供者 Hook 管道。
        # 不串联被替换策略的 build()，也不根据方法名偷偷启用未声明的能力。
        request = await self.policy.build(request)
        if not isinstance(request, ModelRequest):
            raise TypeError("ContextPolicy.build() must return ModelRequest")
        for extension in self.extensions:
            # 已在 build 阶段按 owner 登记，只派发本次快照订阅，不重新读活动配置。
            request = await extension.build_request(request)
            if not isinstance(request, ModelRequest):
                raise TypeError("build_request() must return ModelRequest")
        return request


class Harness:
    """在默认 Runner 外派发扩展事件；不向 Loop 注入扩展判断。

    Harness 持有会话 Agent 与局部扩展类列表；Agent 历史可跨请求保留，
    扩展实例则属于单次运行，build/close 管理其资源；不支持同一 Agent 并发执行。
    """

    def __init__(self, agent: Agent) -> None:
        self._runner = DefaultRunner(agent)
        # 保存已挂载的扩展类，而不是扩展实例；每次 run() 时才创建全新的实例，
        # 避免不同请求之间共享扩展的可变状态。
        self._extension_types: list[type[Extension]] = []
        # 裸构造只有透传保底；default() 会扩充本实例的基础绑定。
        # 裸构造的第一个显式提供者可接管保底，default 中的正式提供者须显式替换。
        self._base_bindings: dict[str, ComponentType] = {
            "context.policy": PassThroughContext,
        }
        self._bindings = self._base_bindings.copy()
        # 保存本次成功运行的纯数据提案；运行前清空、全部回调成功后才更新。
        self.last_proposals: tuple[LearningProposal, ...] = ()
        self._active_run: HarnessRun | None = None

    @classmethod
    def bare(cls, agent: Agent) -> Harness:
        """仅使用调用方已装配的 Agent，不安装 defaults/ 中的组件。

        不移除 Agent 原有提示或显式工具；无默认栈不等于清空用户依赖。
        与已有 Harness(agent) 保持相同行为。
        """
        return cls(agent)

    @classmethod
    def default(cls, agent: Agent) -> Harness:
        """只装配中央清单中的类，不创建模型、工具或活动组件实例。"""
        harness = cls.bare(agent)
        harness._base_bindings.update(DEFAULT_COMPONENTS)
        harness._bindings = harness._resolve_bindings([])
        return harness

    def _resolve_bindings(
        self, extension_types: list[type[Extension]],
    ) -> dict[str, ComponentType]:
        """从候选配置重建局部绑定表，校验失败时不改动现有配置。

        借鉴 pi 的 AgentLoopConfig 显式传入策略；冲突与 replaces 规则来自
        本项目设计 §3.3/§3.5，并非 pi 原有的同名替换 API。
        """
        # 从当前 Harness 的基础栈重建，卸载替换者后恢复该栈，而非总回退 bare。
        # 这是实例方法：default 与 bare 的基础绑定不同，且配置彼此隔离。
        bindings = self._base_bindings.copy()
        for extension_type in extension_types:
            for field in ("provides", "replaces"):
                ports = getattr(extension_type, field)
                if (not isinstance(ports, tuple)
                        or any(not isinstance(port, str) or not port for port in ports)
                        or len(set(ports)) != len(ports)):
                    raise AssemblyError("invalid_metadata", f"{extension_type.id}: {field} must be a tuple of unique non-empty port names")
            ports = tuple(dict.fromkeys((*extension_type.provides, *extension_type.replaces)))
            for port in ports:
                if port not in _PORT_METHODS:
                    raise AssemblyError("unsupported_port", f"{extension_type.id}: required port '{port}' has no consumer/interface contract", extensions=(extension_type.id,), ports=(port,))
            # 方法存在不等于启用能力；每个实现仍需声明所属端口。
            for port, (method_name, asynchronous) in _PORT_METHODS.items():
                method = getattr(extension_type, method_name)
                implemented = method is not getattr(Extension, method_name)
                if implemented and port not in ports:
                    raise AssemblyError("invalid_contract", f"{extension_type.id}: {method_name}() requires provides/replaces=('{port}',)")
                if port not in ports:
                    continue
                if (not implemented or not callable(method)
                        or iscoroutinefunction(method) != asynchronous):
                    kind = "async " if asynchronous else "sync "
                    raise AssemblyError("invalid_contract", f"{extension_type.id}: {port} requires an implemented {kind}{method_name}()")
                current = bindings.get(port)
                # bare 的透传 Context 是保底；其余正式提供者均需显式 replaces。
                if (current is not None and current is not PassThroughContext
                        and port not in extension_type.replaces):
                    raise AssemblyError("provider_conflict",
                        f"{port} already provided by {current.id}; "
                        f"{extension_type.id} must declare replaces=('{port}',)"
                    )
                bindings[port] = extension_type
        return bindings

    def _validate_extension(self, extension_type: type[Extension]) -> None:
        """仅校验类形状；整份候选配置由解析器统一校验。"""
        if not isinstance(extension_type, type) or not issubclass(extension_type, Extension):
            raise TypeError("use() requires an Extension class, not an instance")
        if not isinstance(extension_type.id, str) or not extension_type.id.strip():
            raise ValueError("Extension requires a non-empty id")
        # 只开放本阶段真正有消费方的事件，避免配置看似成功却没有效果。
        hooks = extension_type.hooks
        if (not isinstance(hooks, tuple)
                or any(hook not in ("after_run", "build_request") for hook in hooks)
                or len(set(hooks)) != len(hooks)):
            raise ValueError("Only unique after_run/build_request hooks are supported")
        for method_name, asynchronous in (("tools", False), ("close", True)):
            method = getattr(extension_type, method_name)
            if not callable(method) or iscoroutinefunction(method) != asynchronous:
                raise ValueError(f"{extension_type.id}: invalid lifecycle method {method_name}()")

    def _resolve_configuration(self, candidate):
        # 先校验端口形状，避免非法元数据进入图解析器；不保存这次临时绑定。
        for factory in candidate:
            self._validate_extension(factory)
        # 先独立校验声明，再解析完整顺序，避免先挂载的替换者被错误拒绝。
        self._validate_port_shapes(candidate)
        ordered = resolve_order(candidate, self._base_bindings)
        extension_set = set(candidate)
        ordered_extensions = tuple(factory for factory in ordered if factory in extension_set)
        bindings = self._resolve_bindings(ordered_extensions)
        factories = active_factories(ordered, candidate, bindings)
        active_extensions = tuple(factory for factory in factories if factory in extension_set)
        return bindings, factories, active_extensions, explain(self._base_bindings, ordered_extensions)

    def _validate_port_shapes(self, candidate):
        # 这里只检查端口声明形状，避免 set/图算法处理非法值。
        # 方法契约与真正的提供者冲突在完整排序后统一校验。
        for factory in candidate:
            for field in ("provides", "replaces"):
                ports = getattr(factory, field)
                if (not isinstance(ports, tuple)
                        or any(not isinstance(port, str) or not port for port in ports)
                        or len(set(ports)) != len(ports)):
                    raise AssemblyError("invalid_metadata", f"{factory.id}: {field} must contain unique port names")
                for port in ports:
                    if port not in _PORT_METHODS:
                        raise AssemblyError("unsupported_port", f"{factory.id}: required port '{port}' has no consumer/interface contract", extensions=(factory.id,), ports=(port,))

    def use(self, *extension_types: type[Extension]) -> Harness:
        """原子挂载一个或多个类；有相互依赖时 use(A, B) 一起解析。"""
        if not extension_types:
            raise ValueError("use() requires at least one Extension class")
        for factory in extension_types:
            self._validate_extension(factory)
        candidate = [*self._extension_types, *extension_types]
        if len(set(candidate)) != len(candidate):
            raise AssemblyError("duplicate_id", "Extension class is already mounted")
        bindings, _, _, _ = self._resolve_configuration(candidate)
        self._extension_types = candidate
        self._bindings = bindings
        return self

    def unuse(self, *extension_types: type[Extension]) -> Harness:
        """从局部配置移除类，下一次运行不再创建它；当前运行使用的快照不受影响。

        下一次 build 不再登记该 owner 的工具或 Hook；已构建的 Run 独立关闭资源。
        """
        # 重放剩余配置，使卸载 B 后恢复 A；若 A 也已卸载则回退到默认策略。
        if not extension_types:
            raise ValueError("unuse() requires at least one Extension class")
        candidate = self._extension_types.copy()
        for extension_type in extension_types:
            candidate.remove(extension_type)
        bindings, _, _, _ = self._resolve_configuration(candidate)
        self._extension_types = candidate
        self._bindings = bindings
        return self

    def explain_bindings(self):
        """返回下一次构建的端口→提供者/版本/原因/替换链，不创建任何实例。"""
        return deepcopy(self._resolve_configuration(self._extension_types)[3])

    async def build(self) -> HarnessRun:
        """构造一次任务的私有会话；显式使用时调用方需 close 或使用 async with。

        构造、工具登记或 owner 校验失败时关闭所有已成功构造的组件。
        构造函数自己抛错前分配的资源，仍需由该构造函数自行清理。
        """
        if self._active_run is not None:
            raise RuntimeError("Harness already has an open run; close it before building another")
        self.last_proposals = ()
        bindings, factories, extensions, report = self._resolve_configuration(self._extension_types)
        run = HarnessRun(self, extensions, bindings, factories, report)
        self._active_run = run
        try:
            run._prepare()
            return run
        except BaseException as primary:
            try:
                await run.close()
            except BaseException as cleanup:
                raise primary from cleanup
            raise

    async def close(self) -> None:
        """关闭当前已构建且未执行中的会话；重复关闭空 Harness 是空操作。"""
        if self._active_run is not None:
            await self._active_run.close()

    async def run(self, user_input: str) -> str:
        """便捷入口：自动 build → 执行 → close，清理成功后才公布提案。"""
        async with await self.build() as run:
            answer = await run.run(user_input)
        self.last_proposals = run.proposals
        return answer


class ResourceCloseError(RuntimeError):
    """兼容 Python 3.9 的清理错误集合；所有组件都尝试关闭后再报告。"""

    def __init__(self, errors: tuple[BaseException, ...]) -> None:
        self.errors = errors
        super().__init__("Resource cleanup failed: " + "; ".join(str(error) for error in errors))


class HarnessRun:
    """一次用户任务的资源作用域：工具、Hook 和组件实例都属于这个 Run。

    build 后配置已固定；run 只允许执行一次；close 撤销入口并逆序释放资源。
    同一 Harness 只允许一个打开的 Run，同一 Agent 仍不支持跨 Harness 并发执行。
    """

    def __init__(self, harness: Harness, extension_types, bindings, factories, report) -> None:
        self._harness = harness
        self._extension_types = extension_types
        self._bindings = bindings
        self._factories = factories
        self._binding_report = deepcopy(report)
        self._instances = {}
        self._components = []
        self._hooks: dict[str, dict[str, Extension]] = {}
        self._tools: OwnedToolPort | None = None
        self._state = "building"
        self.proposals: tuple[LearningProposal, ...] = ()

    @property
    def closed(self) -> bool:
        return self._state == "closed"

    def explain_bindings(self):
        """本次已解析的报告；后续 use/unuse 不改动它，关闭后仍可核对。"""
        return deepcopy(self._binding_report)

    @property
    def tool_owners(self) -> dict[str, str]:
        """诊断副本，不暴露可修改的内部登记表。"""
        return self._tools.owners() if self._tools is not None else {}

    @property
    def tool_metadata(self):
        """P2.1 展示本次工具声明，未知值保留；不代表已经执行权限检查。"""
        return self._tools.metadata() if self._tools is not None else {}

    @property
    def hook_owners(self) -> dict[str, tuple[str, ...]]:
        return {hook: tuple(owners) for hook, owners in self._hooks.items()}

    def _prepare(self) -> None:
        self._tools = OwnedToolPort(self._harness._runner.agent.ports.tools)
        factories = self._factories
        owners = set()
        # 构造前固定声明，use/unuse 仅影响后续 build，不热改当前会话。
        declarations = [(factory, getattr(factory, "id", "runtime.context"),
                         tuple(getattr(factory, "hooks", ()))) for factory in factories]
        for factory, owner, hooks in declarations:
            if owner in owners:
                raise ValueError(f"Duplicate component owner: {owner}")
            owners.add(owner)
            instance = factory()
            self._instances[factory] = instance
            # 先登记资源归属，再调用 tools()；工具定义失败也能关闭这个实例。
            self._components.append((owner, instance))
            tool_provider = getattr(instance, "tools", None)
            if tool_provider is not None:
                self._tools.register(owner, tool_provider())
            for hook in hooks:
                self._hooks.setdefault(hook, {})[owner] = instance
        self._state = "ready"

    async def __aenter__(self) -> HarnessRun:
        if self._state != "ready":
            raise RuntimeError("Run is not ready")
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> bool:
        try:
            await self.close()
        except BaseException as cleanup:
            # 原始运行异常保持类型和对象身份，清理错误作为原因链保留。
            if exc is not None:
                raise exc.with_traceback(traceback) from cleanup
            raise
        return False

    async def close(self) -> None:
        """入口先注销、资源后关闭；逆序尝试所有 close，即使其中一个失败。"""
        if self.closed:
            return
        if self._state in ("running", "closing"):
            raise RuntimeError("Cannot close a running/closing session; cancel and await the task first")
        self._state = "closing"
        self._hooks.clear()
        if self._tools is not None:
            self._tools.close()
        components = self._components
        self._components = []
        self._instances.clear()
        self._bindings.clear()
        errors = []
        try:
            for owner, component in reversed(components):
                closer = getattr(component, "close", None)
                if closer is not None:
                    try:
                        await closer()
                    except BaseException as error:
                        errors.append(error)
        finally:
            self._state = "closed"
            if self._harness._active_run is self:
                self._harness._active_run = None
        if errors:
            # 取消仍是取消；普通资源错误统一保留供诊断，不遗漏后续组件的清理。
            cancellation = next((error for error in errors if not isinstance(error, Exception)), None)
            if cancellation is not None:
                raise cancellation
            raise ResourceCloseError(tuple(errors))

    async def run(self, user_input: str) -> str:
        if self._state != "ready":
            raise RuntimeError("Run must be ready and can execute only once")
        self._state = "running"
        try:
            return await self._execute(user_input)
        finally:
            self._state = "finished"

    async def _execute(self, user_input: str) -> str:
        bindings, instances = self._bindings, self._instances
        policy = instances[bindings["context.policy"]]
        prompt = instances[bindings["prompt.policy"]] if "prompt.policy" in bindings else None
        skills = ()
        if "skill.policy" in bindings:
            skills = await instances[bindings["skill.policy"]].select(user_input)
            if (not isinstance(skills, tuple)
                    or any(not isinstance(text, str) or not text.strip() for text in skills)):
                raise TypeError("SkillPolicy.select() must return tuple[str, ...] with non-empty text")
        request_hooks = list(self._hooks.get("build_request", {}).values())
        answer = await self._harness._runner.run(
            user_input, context=_ExtensionContext(request_hooks, policy, prompt, skills), tools=self._tools,
        )
        proposals: tuple[LearningProposal, ...] = ()
        if "learning.policy" in bindings:
            proposals = await instances[bindings["learning.policy"]].propose(LearningInput(user_input, answer))
            if (not isinstance(proposals, tuple)
                    or any(not isinstance(item, LearningProposal) or not isinstance(item.text, str)
                           or not item.text.strip() for item in proposals)):
                raise TypeError("LearningPolicy.propose() must return tuple[LearningProposal, ...] with non-empty text")
        event = AfterRunEvent(user_input=user_input, answer=answer)
        for extension in self._hooks.get("after_run", {}).values():
            await extension.after_run(event)
        self.proposals = proposals
        return answer
