"""P1.3：通过显式类引用挂载第一个观察扩展，不扫描目录或建立全局 registry。

参考 pi-proto/packages/coding-agent/src/core/extensions/types.ts 的
ExtensionFactory 与 ExtensionAPI.on：外部提供扩展入口，并显式订阅事件。
本项目按设计 §3.5 使用类入口和 hooks 声明；P1.4 新增 build_request(request)，
P1.5 仅增加 context.policy 单端口替换；其他端口、目标 SDK 的 trace/services、
工具注册与资源关闭协议仍未实现。
P1.6 用中央清单装配默认 Prompt 与 Context；P1.7 保持现有渲染调用形状，
P1.7 开放四个已知端口的最小契约：Prompt、Context、Skill 选择与学习提案。
Skill/学习仅验证调用链，未实现文件发现、候选存储或真实自进化算法。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from inspect import iscoroutinefunction
from types import MappingProxyType
from typing import Union

from defaults import DEFAULT_COMPONENTS, DefaultPrompt
from loop import Agent
from runtime.context import PassThroughContext
from runtime.ports import ContextPolicy, LearningInput, LearningProposal, ModelRequest, PromptPolicy
from runtime.runner import DefaultRunner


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
    hooks: tuple[str, ...] = ()
    # replaces 同时表示提供该端口；不同端口分别绑定，不移除同类的其他能力。
    provides: tuple[str, ...] = ()
    replaces: tuple[str, ...] = ()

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
            if "build_request" in extension.hooks:
                request = await extension.build_request(request)
                if not isinstance(request, ModelRequest):
                    raise TypeError("build_request() must return ModelRequest")
        return request


class Harness:
    """在默认 Runner 外派发扩展事件；不向 Loop 注入扩展判断。

    Harness 持有会话 Agent 与局部扩展类列表；Agent 历史可跨请求保留，
    扩展实例则属于单次运行。当前不负责并发运行或资源 build/close。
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
                    raise ValueError(f"{extension_type.id}: {field} must be a tuple of unique non-empty port names")
            ports = tuple(dict.fromkeys((*extension_type.provides, *extension_type.replaces)))
            for port in ports:
                if port not in _PORT_METHODS:
                    raise ValueError(f"{extension_type.id}: required port '{port}' has no consumer/interface contract")
            # 方法存在不等于启用能力；每个实现仍需声明所属端口。
            for port, (method_name, asynchronous) in _PORT_METHODS.items():
                method = getattr(extension_type, method_name)
                implemented = method is not getattr(Extension, method_name)
                if implemented and port not in ports:
                    raise ValueError(f"{extension_type.id}: {method_name}() requires provides/replaces=('{port}',)")
                if port not in ports:
                    continue
                if (not implemented or not callable(method)
                        or iscoroutinefunction(method) != asynchronous):
                    kind = "async " if asynchronous else "sync "
                    raise ValueError(f"{extension_type.id}: {port} requires an implemented {kind}{method_name}()")
                current = bindings.get(port)
                # bare 的透传 Context 是保底；其余正式提供者均需显式 replaces。
                if (current is not None and current is not PassThroughContext
                        and port not in extension_type.replaces):
                    raise ValueError(
                        f"{port} already provided by {current.id}; "
                        f"{extension_type.id} must declare replaces=('{port}',)"
                    )
                bindings[port] = extension_type
        return bindings

    def use(self, extension_type: type[Extension]) -> Harness:
        """显式挂载扩展类并返回自身以便链式调用，此时不创建扩展实例。"""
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
        if extension_type in self._extension_types:
            raise ValueError("Extension class is already mounted")
        candidate = [*self._extension_types, extension_type]
        bindings = self._resolve_bindings(candidate)
        self._extension_types = candidate
        self._bindings = bindings
        return self

    def unuse(self, extension_type: type[Extension]) -> Harness:
        """从局部配置移除类，下一次运行不再创建它；当前运行使用的快照不受影响。

        本步只移除请求/观察回调配置，没有工具归属注销或资源关闭等完整生命周期。
        """
        # 重放剩余配置，使卸载 B 后恢复 A；若 A 也已卸载则回退到默认策略。
        candidate = self._extension_types.copy()
        candidate.remove(extension_type)
        bindings = self._resolve_bindings(candidate)
        self._extension_types = candidate
        self._bindings = bindings
        return self

    async def run(self, user_input: str) -> str:
        """委托完整任务，成功后按挂载顺序各通知一次，最后返回原回答。"""
        # 固定本次挂载快照并构造私有实例；不复用上次请求的扩展可变状态。
        self.last_proposals = ()
        extension_types = tuple(self._extension_types)
        bindings = self._bindings.copy()
        # 默认组件和显式扩展都按本次运行构造；清单只保存类，不复用活动实例。
        factories = dict.fromkeys((*extension_types, *bindings.values()))
        instances = {factory: factory() for factory in factories}
        extensions = [instances[extension_type] for extension_type in extension_types]
        # 提供者与自身 Hook 复用同一个本次运行实例；只替换 build 能力，
        # 原提供者若仍挂载，其显式声明的观察/请求 Hook 继续保留。
        policy = instances[bindings["context.policy"]]
        prompt = instances[bindings["prompt.policy"]] if "prompt.policy" in bindings else None
        skills = ()
        if "skill.policy" in bindings:
            skills = await instances[bindings["skill.policy"]].select(user_input)
            if (not isinstance(skills, tuple)
                    or any(not isinstance(text, str) or not text.strip() for text in skills)):
                raise TypeError("SkillPolicy.select() must return tuple[str, ...] with non-empty text")
        # 同一批实例参与请求变换与结束观察，每次模型推理都重新构造请求。
        answer = await self._runner.run(user_input, context=_ExtensionContext(extensions, policy, prompt, skills))
        proposals: tuple[LearningProposal, ...] = ()
        if "learning.policy" in bindings:
            # 学习有自己的消费入口，不再由 after_run 自动重复调用；仅返回内存提案。
            proposals = await instances[bindings["learning.policy"]].propose(LearningInput(user_input, answer))
            if (not isinstance(proposals, tuple)
                    or any(not isinstance(item, LearningProposal) or not isinstance(item.text, str)
                           or not item.text.strip() for item in proposals)):
                raise TypeError("LearningPolicy.propose() must return tuple[LearningProposal, ...] with non-empty text")
        event = AfterRunEvent(user_input=user_input, answer=answer)
        for extension in extensions:
            if "after_run" in extension.hooks:
                # 每个用户任务通知一次，不随工具轮次重复；回调返回值不覆盖回答。
                # 回调异常直接传播，后续观察者不再执行；不重试已完成的任务。
                await extension.after_run(event)
        self.last_proposals = proposals
        return answer
