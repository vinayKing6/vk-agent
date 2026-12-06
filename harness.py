"""P1.3：通过显式类引用挂载第一个观察扩展，不扫描目录或建立全局 registry。

参考 pi-proto/packages/coding-agent/src/core/extensions/types.ts 的
ExtensionFactory 与 ExtensionAPI.on：外部提供扩展入口，并显式订阅事件。
本项目按设计 §3.5 使用类入口和 hooks 声明；本步仅实现 after_run(event)，
尚未实现目标 SDK 的 trace/services、端口替换、工具注册或资源关闭协议。
"""

from __future__ import annotations

from dataclasses import dataclass

from loop import Agent
from runtime.runner import DefaultRunner


@dataclass(frozen=True)
class AfterRunEvent:
    """成功完成一次用户任务的只读通知，不暴露 Agent 或可变消息历史。

    当前字段均为不可变字符串；该事件是最小观察接口，不是完整轨迹。
    """

    user_input: str
    answer: str


class Extension:
    """轻量扩展基类：子类提供非空 id，并显式声明需要的 hooks。

    hooks 为空时扩展不订阅事件；仅定义同名方法不会自动启用该能力。
    本步只接受无参构造的扩展类，实例在每次 Harness.run() 内创建。
    """

    id: str = ""
    hooks: tuple[str, ...] = ()

    async def after_run(self, event: AfterRunEvent) -> None:
        """可选的成功结束观察回调；默认空操作，返回值不参与回答生成。"""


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

    def use(self, extension_type: type[Extension]) -> Harness:
        """显式挂载扩展类并返回自身以便链式调用，此时不创建扩展实例。"""
        if not isinstance(extension_type, type) or not issubclass(extension_type, Extension):
            raise TypeError("use() requires an Extension class, not an instance")
        if not isinstance(extension_type.id, str) or not extension_type.id.strip():
            raise ValueError("Extension requires a non-empty id")
        # 只开放本阶段真正有消费方的事件，避免配置看似成功却没有效果。
        if extension_type.hooks not in ((), ("after_run",)):
            raise ValueError("P1.3 only supports hooks=() or ('after_run',)")
        if extension_type in self._extension_types:
            raise ValueError("Extension class is already mounted")
        self._extension_types.append(extension_type)
        return self

    async def run(self, user_input: str) -> str:
        """委托完整任务，成功后按挂载顺序各通知一次，最后返回原回答。"""
        # 固定本次挂载快照并构造私有实例；不复用上次请求的扩展可变状态。
        extensions = [extension_type() for extension_type in tuple(self._extension_types)]
        answer = await self._runner.run(user_input)
        event = AfterRunEvent(user_input=user_input, answer=answer)
        for extension in extensions:
            if "after_run" in extension.hooks:
                # 每个用户任务通知一次，不随工具轮次重复；回调返回值不覆盖回答。
                # 回调异常直接传播，后续观察者不再执行；不重试已完成的任务。
                await extension.after_run(event)
        return answer
