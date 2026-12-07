"""Loop 所需的最小端口；不绑定模型供应商、Registry、Hook 或存储。

P1.1 参考 pi-proto/packages/agent/src/types.ts 的 AgentLoopConfig：
借鉴从外部显式传入能力的方式；此处仅抽取模型推理与工具执行两个接口。
P1.4 进一步借鉴 transformContext，增加请求级 ContextPolicy；流式调用和
convertToLlm 仍不在当前实现范围内。
P1.7 增加最小 Prompt、Skill 选择、学习输入/提案契约，尚非完整论文 SDK。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from models import LLMResponse, Message, ToolCall


class ModelPort(Protocol):
    """模型能力契约：接收已有消息与工具说明，返回协议中立的完整响应。

    Protocol 按方法形状约定接口，实现方无需继承它；它不自动校验运行时参数。
    对照 pi 的 agent-loop.ts 中外部传入的 streamFn，本步简化为非流式 infer。
    """

    async def infer(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
        system: str,
    ) -> LLMResponse: ...


class ToolPort(Protocol):
    """整个工具集合的入口：提供 Schema，并按 ToolCall 执行目标工具。

    参考 pi 的 AgentTool.execute，但 pi 的接口属于单个工具；这里保留原有
    Registry 按名称分派的方式。结果仍为字符串，暂不引入结构化结果或取消信号。
    """

    def schemas(self) -> list[dict[str, Any]]: ...

    async def execute(self, call: ToolCall) -> str: ...


@dataclass
class ModelRequest:
    """请求模型所需的现有字段；Context 处理副本，不直接编辑会话历史。

    消息仍使用协议中立的 Message，工具仍是 Schema，未引入目标设计的 services。
    """

    messages: list[Message]
    tools: list[dict[str, Any]]
    system: str


class ContextPolicy(Protocol):
    """每次推理前构造模型请求；默认透传，也可返回修改后的请求。

    参考 pi 的 transformContext，本步将变换范围表示为 ModelRequest。
    异常按本项目策略向上传播，不采用 pi 的静默安全回退约定。
    """

    async def build(self, request: ModelRequest) -> ModelRequest: ...


class PromptPolicy(Protocol):
    """P1.7 最小同步渲染接口，兼容 P1.6 固定渲染器；未引入制品或 services。"""

    def render(self, system: str) -> str: ...


class SkillPolicy(Protocol):
    """每个用户任务选择一次文本片段，由请求构造层注入模型上下文。

    当前仅用于验证能力装配，不读取 SKILL.md、不做目录发现或真实技能检索。
    """

    async def select(self, query: str) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class LearningInput:
    """成功任务的只读学习输入；本步只有输入与回答，不是完整 Trace。"""

    user_input: str
    answer: str


@dataclass(frozen=True)
class LearningProposal:
    """内存中的文本提案，不代表已评测、已写入或已发布的 Skill。"""

    text: str


class LearningPolicy(Protocol):
    """每个成功任务提出一次建议，仅返回数据，采用与发布留给后续阶段。"""

    async def propose(self, view: LearningInput) -> tuple[LearningProposal, ...]: ...


@dataclass
class RunPorts:
    """集中保存 Loop 的两个依赖，便于外部装配真实实现或 Fake 实现。

    仅保存对象引用，不负责创建或关闭资源，也不保证这些对象在不同 Run 间隔离。
    """

    model: ModelPort
    tools: ToolPort
