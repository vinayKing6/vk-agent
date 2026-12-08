"""P1.4：通过模型端口装饰器接入 Context，Agent Loop 无需识别扩展。

参考 pi-proto/packages/agent/src/agent-loop.ts 的 streamAssistantResponse：
先执行 transformContext，再请求模型。这里使用 ContextPolicy.build()，
并隔离请求副本，避免临时提示或扩展的原地编辑污染真实会话历史。
"""

from copy import deepcopy
from typing import Any

from models import LLMResponse, Message
from runtime.ports import ContextPolicy, ModelPort, ModelRequest


class PassThroughContext:
    """最小默认策略：原样返回收到的请求，不增加提示或裁剪消息。"""

    id = "runtime.context"
    version = "0.1.0"

    async def build(self, request: ModelRequest) -> ModelRequest:
        return request


class ContextModel:
    """仍满足 ModelPort 的包装对象，在每次 infer() 前调用 ContextPolicy。"""

    def __init__(self, model: ModelPort, context: ContextPolicy) -> None:
        self.model = model
        self.context = context

    async def infer(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        system: str,
    ) -> LLMResponse:
        # Message、ToolCall.arguments 和 Schema 都含可变数据，浅拷贝不足以隔离。
        request = deepcopy(ModelRequest(messages=messages, tools=tools, system=system))
        request = await self.context.build(request)
        if not isinstance(request, ModelRequest):
            raise TypeError("ContextPolicy.build() must return ModelRequest")
        # 只变换模型看到的请求，响应与异常继续沿用原模型端口的语义。
        return await self.model.infer(
            messages=request.messages, tools=request.tools, system=request.system,
        )
