"""最简裸 Agent Loop：用户输入 -> 模型推理 -> 执行工具 -> 结果回写 -> 循环。

设计原则：
- 这里只做“调度循环”这一件事，不耦合任何 UI 打印、磁盘存储、权限判断、记忆或上下文折叠；
- 模型与工具通过 runtime 端口接入，机制与策略在循环外装配。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from models import Message, ToolCall
from runtime.adapters import adapt_ports
from runtime.ports import RunPorts

if TYPE_CHECKING:
    from llm import LLMClient
    from tools import ToolRegistry

DEFAULT_SYSTEM_PROMPT = (
    "You are vk-agent, a concise and capable coding assistant. "
    "Use the available tools when you need to inspect or modify files or run commands."
)


class Agent:
    """协议无关的最简裸 Agent。

    内部状态极其克制，只维护一个 `self.messages` 对话历史列表：
    - 模型与工具仅通过 `self.ports` 调用；旧接口由外部适配器转换
    - 外部观察（如 CLI 打印）通过可选回调 `on_tool_call / on_tool_result` 解耦
    """

    def __init__(
        self,
        llm: LLMClient | None = None,
        tools: ToolRegistry | None = None,
        *,
        ports: RunPorts | None = None,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        max_turns: int = 20,
        on_tool_call: Callable[[ToolCall], None] | None = None,
        on_tool_result: Callable[[ToolCall, str], None] | None = None,
    ) -> None:
        # P1.1 支持外部直接注入端口，也兼容 P0 的 llm/tools 构造方式。
        # 两套依赖不能混用，避免调用方传入的某个对象被悄悄忽略。
        if ports is not None:
            if llm is not None or tools is not None:
                raise ValueError("Pass either ports or llm/tools, not both")
            self.ports = ports
        else:
            if llm is None:
                raise ValueError("Agent requires llm or ports")
            # 兼容分支仅做接口适配，run() 内统一使用端口，不维护两套循环。
            self.ports = adapt_ports(llm, tools)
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
            # P1.1 只将 complete() 改为端口 infer()，输入仍是原消息与系统提示。
            # 借鉴 pi 的外部推理函数注入；本步尚未加入其上下文变换或流式处理。
            response = await self.ports.model.infer(
                messages=self.messages,
                tools=self.ports.tools.schemas(),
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

                # 端口接收完整 ToolCall；旧 Registry 所需的拆参交给外部适配器。
                # 回调、执行、结果回写的顺序保持 P0 行为。
                result = await self.ports.tools.execute(call)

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
