"""默认执行入口：P1.2 委托原 Loop，P1.4 可选接入请求级 Context。

参考 kitagent-proto/src/agent_runtime/core/engine/base.py 的 ExecutionEngine：
外层调用者通过执行边界启动任务，具体执行实现负责完成编排。
这里只借鉴职责划分，不迁移其 ExecutionContext、RunOutcome、事件总线或恢复协议。
当前仍沿用 Agent.run(str) -> str，后续阶段再按需要扩展公共契约。
"""

from __future__ import annotations

from loop import Agent
from runtime.context import ContextModel
from runtime.ports import ContextPolicy, RunPorts, ToolPort


class DefaultRunner:
    """默认 Wrapper：持有调用方装配好的 Agent，将请求交给原 Loop 执行。

    使用组合而非继承，保持依赖方向为 Runner -> Agent；Agent 无需知道 Runner。
    复用同一个 Agent，因此连续调用会保留其消息历史。Runner 不另建消息列表，
    不重置上下文，也不自动重试；清空历史仍由调用方显式调用 agent.clear()。
    可选 Context 只装饰本次模型请求，不改变上述历史归属。
    """

    def __init__(self, agent: Agent) -> None:
        # 模型、工具、提示和回调已由调用方配置好，这里只保存现有 Agent 引用。
        self.agent = agent

    async def run(
        self, user_input: str, *, context: ContextPolicy | None = None,
        tools: ToolPort | None = None,
    ) -> str:
        """执行一次完整用户请求，原样返回回答，并让原异常向上传播。"""
        # 只委托一次：工具循环与 max_turns 保护都由 Agent.run() 负责。
        # 此处 await 完整请求，避免把一次用户任务误拆成多个模型推理轮次。
        if context is None and tools is None:
            return await self.agent.run(user_input)

        # P1.4 在本次运行中包装模型；P1.8 可注入本次私有工具视图。
        # 未传 tools 时保留原工具端口，不修改调用方 Registry。
        # Agent 不感知 Context；同一 Agent 不支持并发运行，与既有消息历史边界一致。
        original_ports = self.agent.ports
        model = ContextModel(original_ports.model, context) if context is not None else original_ports.model
        self.agent.ports = RunPorts(model, tools if tools is not None else original_ports.tools)
        try:
            return await self.agent.run(user_input)
        finally:
            # 成功、异常和取消都恢复原端口，防止包装层叠加或影响下一次裸 Agent 调用。
            self.agent.ports = original_ports
