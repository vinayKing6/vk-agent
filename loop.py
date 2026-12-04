"""最简裸 Agent Loop：用户输入 -> 模型推理 -> 执行工具 -> 结果回写 -> 循环。

设计原则：
- 这里只做“调度循环”这一件事，不耦合任何 UI 打印、磁盘存储、权限判断、记忆或上下文折叠；
- 后续所有高级能力（Phase 1+）都通过外部 Extension 钩子挂载进来，保持本文件长期极简。
"""

from __future__ import annotations

from typing import Callable

from llm import LLMClient
from models import Message, ToolCall
from tools import ToolRegistry

DEFAULT_SYSTEM_PROMPT = (
    "You are vk-agent, a concise and capable coding assistant. "
    "Use the available tools when you need to inspect or modify files or run commands."
)


class Agent:
    """协议无关的最简裸 Agent。

    内部状态极其克制，只维护一个 `self.messages` 对话历史列表：
    - 模型协议差异隔离在 `self.llm`（llm.py）
    - 工具定义与执行隔离在 `self.tools`（tools.py）
    - 外部观察（如 CLI 打印）通过可选回调 `on_tool_call / on_tool_result` 解耦
    """

    def __init__(
        self,
        llm: LLMClient,
        tools: ToolRegistry | None = None,
        *,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        max_turns: int = 20,
        on_tool_call: Callable[[ToolCall], None] | None = None,
        on_tool_result: Callable[[ToolCall, str], None] | None = None,
    ) -> None:
        self.llm = llm
        self.tools = tools or ToolRegistry()
        self.system_prompt = system_prompt
        self.max_turns = max_turns
        self.on_tool_call = on_tool_call
        self.on_tool_result = on_tool_result
        self.messages: list[Message] = []  # 会话上下文的唯一真相源

    def clear(self) -> None:
        """清空当前对话历史（用于开启新话题）。"""
        self.messages.clear()

    async def run(self, user_input: str) -> str:
        """执行一轮完整用户请求，直到模型不再请求工具调用并返回最终回答。"""
        # 1. 将本轮用户输入追加到消息历史
        self.messages.append(Message(role="user", content=user_input))

        # 2. 进入 ReAct 主循环（用 max_turns 防止模型陷入死循环）
        for _ in range(self.max_turns):
            # 2a. 把当前完整历史 + 工具 Schema 发给模型做下一步推理
            response = await self.llm.complete(
                messages=self.messages,
                tools=self.tools.schemas(),
                system=self.system_prompt,
            )
            # 2b. 无论是否含工具调用，都要先把模型回复写入历史（后续 tool_result 需与之配对）
            self.messages.append(
                Message(
                    role="assistant",
                    content=response.content,
                    tool_calls=response.tool_calls,
                )
            )

            # 2c. 终止条件：模型没有发起工具调用，说明任务完成，直接返回最终文本
            if not response.tool_calls:
                return response.content

            # 2d. 逐个执行本轮请求的所有工具，并将结果以 role="tool" 写回历史供下一轮模型读取
            for call in response.tool_calls:
                if self.on_tool_call:
                    self.on_tool_call(call)

                result = await self.tools.execute(call.name, call.arguments)

                if self.on_tool_result:
                    self.on_tool_result(call, result)

                self.messages.append(
                    Message(
                        role="tool",
                        content=result,
                        tool_call_id=call.id,
                    )
                )

        # 超出最大轮次仍未收敛，显式报错而不是静默截断
        raise RuntimeError(f"Agent exceeded max_turns ({self.max_turns})")
