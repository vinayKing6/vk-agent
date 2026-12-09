"""Loop 所需的最小端口；不绑定模型供应商、Registry、Hook 或存储。

P1.1 参考 pi-proto/packages/agent/src/types.ts 的 AgentLoopConfig：
借鉴从外部显式传入能力的方式；此处仅抽取模型推理与工具执行两个接口。
P1.4 进一步借鉴 transformContext，增加请求级 ContextPolicy；流式调用和
convertToLlm 仍不在当前实现范围内。
P1.7 增加最小 Prompt、Skill 选择、学习输入/提案契约，尚非完整论文 SDK。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
from typing import Any, Callable, Protocol

from models import LLMResponse, Message, ToolCall


# P2.3：默认适配器与论文工具共用这一契约，但各自解释自己的参数。
# 返回的是资源标识，不是授权结论；没有解析器与显式返回空 tuple 的含义不同。
ResourceResolver = Callable[[dict[str, Any]], tuple[str, ...]]


@dataclass(frozen=True)
class EffectRequest:
    """一次已通过 Schema 校验的工具调用，供后续权限层消费的统一请求。

    tool_call_id 关联模型调用与回执；owner 来自 Registry 的真实登记归属。
    effects=None / resources=None 分别表示副作用或目标资源未知；空集合/空 tuple
    则表示工具作者明确声明没有相应内容。未知不能被下游当成 read 或自动允许。

    arguments_json 保存解析前已验证参数的独立 JSON 快照。只冻结 dataclass 中的
    dict 并不能阻止深层修改，所以内部保存不可变字符串，arguments 属性每次返回
    新副本；资源解析器、调用方或未来策略都不能通过修改副本改变待执行的参数。
    文件资源由默认适配器产出 file:///... URI；论文资源可以使用自己的稳定命名。
    此对象只是声明，尚不代表 Host 校验、审批或沙箱隔离已经完成。
    """

    tool_call_id: str | None
    tool_name: str
    owner: str
    effects: frozenset[str] | None
    resources: tuple[str, ...] | None
    arguments_json: str

    @property
    def arguments(self) -> dict[str, Any]:
        """按需解出独立参数副本；handler 使用与本请求绑定的这一份值。"""
        return json.loads(self.arguments_json)


class PermissionDecision(str, Enum):
    """P2.4 公共裁决词汇；策略给出意见，执行网关以后负责消费。

    使用 str + Enum 保留 Python 3.9 离线测试兼容性。ABSTAIN 表示“本策略不适用”，
    绝不是允许；供后续 owner 策略使用，默认权限策略自己不会返回 ABSTAIN。
    枚举的定义顺序不代表优先级，P2.6 再显式实现裁决合并。
    """

    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"
    ABSTAIN = "abstain"


@dataclass(frozen=True)
class PermissionVerdict:
    """单个策略的只读裁决与原因码，不是可重复使用的审批凭证。

    reason 使用稳定短码，方便测试、后续 Trace 与 UI 区分未知效果、只读拒绝、
    缺少授权等原因；不附带工具参数，避免为了说明原因而复制敏感内容。
    """

    decision: PermissionDecision
    reason: str


class PermissionPolicy(Protocol):
    """只判断已解析请求，不执行工具、不调用审批 UI，也不签发 Host 能力。

    本步默认策略不做 I/O，但沿用异步策略形状，后续 owner 策略或外部审查实现
    可以异步判断。P2.4 先直接消费此契约做测试，尚未加入 Harness 装配槽位。
    """

    async def decide(self, request: EffectRequest) -> PermissionVerdict: ...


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
