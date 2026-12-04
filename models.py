"""最简 Agent Loop 的核心数据结构（协议中立）。

设计要点：
- 系统内部只流转这三个纯数据对象，不出现任何 OpenAI / Anthropic 专属字段。
- 这样 loop.py、tools.py 以及未来的插件/论文模块都完全不需要关心底层用的是哪家模型 API。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCall:
    """模型在一次回复中发起的单个工具调用请求。"""

    id: str                                            # 调用唯一标识，回写 tool 结果时必须一一对应
    name: str                                          # 要调用的工具名（对应 ToolRegistry 中的注册名）
    arguments: dict[str, Any] = field(default_factory=dict)  # 已解析好的工具入参字典


@dataclass
class Message:
    """统一的对话消息结构，供 OpenAI 与 Anthropic 适配器共用。

    三种角色分工：
    - "user"     : 用户输入（仅填 content）
    - "assistant": 模型回复（可能同时包含文本 content 和工具调用列表 tool_calls）
    - "tool"     : 工具执行结果（填 content 与对应的 tool_call_id）
    """

    role: str
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None


@dataclass
class LLMResponse:
    """模型单步推理的标准化输出。

    - 若 tool_calls 为空，说明模型已给出最终回复，主循环可以结束。
    - 若 tool_calls 非空，主循环会逐个执行工具并把结果写回 messages 后继续下一轮。
    """

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
