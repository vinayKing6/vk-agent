"""将现有 complete/Registry 接口适配为 Loop 端口，原样传递输入输出。"""

from __future__ import annotations

from typing import Any

from llm import LLMClient
from models import LLMResponse, Message, ToolCall
from runtime.ports import EffectRequest, RunPorts
from runtime.gateways import ResourceFailure, SchemaFailure
from tools import ToolRegistry


class LLMAdapter:
    """将已有 complete() 接到 ModelPort，供应商协议转换仍留在 llm.py。"""

    def __init__(self, client: LLMClient) -> None:
        self.client = client

    async def infer(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        system: str,
    ) -> LLMResponse:
        # 原样委托：不复制或改写消息、不包装响应，也不吞掉模型异常。
        # 这样增加端口后，模型收到的输入和 Loop 读到的输出仍与 P0 一致。
        return await self.client.complete(messages=messages, tools=tools, system=system)


class ToolRegistryAdapter:
    """将集合级工具端口接到已有 Registry，复用其分派与错误处理。"""

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    def schemas(self) -> list[dict[str, Any]]:
        # 每次读取当前 Registry，保证适配后新增的工具也能出现在模型请求中。
        return self.registry.schemas()

    def owners(self) -> dict[str, str]:
        return self.registry.owners()

    def metadata(self) -> dict[str, dict[str, Any]]:
        return self.registry.metadata()

    def snapshot(self) -> ToolRegistryAdapter:
        """P1.8 固定本次工具定义，后续注册不改变活动 Run。"""
        return ToolRegistryAdapter(self.registry.snapshot())

    def resolve_effects(self, call: ToolCall) -> EffectRequest | SchemaFailure | ResourceFailure:
        """P2.3 显式查看标准请求；不执行工具，也不更改 Loop 的最小 ToolPort。"""
        return self.registry.resolve_effects(call.name, call.arguments, tool_call_id=call.id)

    async def execute(self, call: ToolCall) -> str:
        # 名称和参数用于执行，ID 透传给 Schema 错误；Loop 仍用同一 ID 关联结果。
        # 同步/异步 handler、未知工具及异常转错误文本的行为继续由 Registry 负责。
        return await self.registry.execute(call.name, call.arguments, tool_call_id=call.id)


def adapt_ports(llm: LLMClient, tools: ToolRegistry | None = None) -> RunPorts:
    """兼容原来的 Agent(llm, tools) 装配；空工具集仍属于每个 Agent。"""
    # 未传工具时为本次装配创建空 Registry；传入的 Registry 原样保留。
    # 此处只包装现有对象，权限、Hook 和存储不属于 P1.1 的适配职责。
    return RunPorts(LLMAdapter(llm), ToolRegistryAdapter(tools if tools is not None else ToolRegistry()))
