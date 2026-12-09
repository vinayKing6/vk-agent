"""P2.4 默认权限基线：只解释 EffectRequest 并返回裁决，不接工具执行。

参考 kitagent permissions/policy.py 的 PermissionDecision/evaluate 分离，以及
Claude Code strict settings 中明确区分 ask/deny 的配置方式。readonly/ask/auto
的以下规则为本项目设计，不复制工具名白名单或 Shell 正则，不声称已有沙箱。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from runtime.ports import EffectRequest, PermissionDecision, PermissionVerdict
from tools import EFFECT_NAMES


@dataclass(frozen=True)
class PermissionGrant:
    """auto 模式的一条明确授权，由调用方配置，不由模型参数或工具自己签发。

    一条规则必须同时覆盖真实 owner、精确工具名、全部 effects 和全部 resources。
    资源是 P2.3 已解析的稳定标识；本步只做字面集合匹配，不解释路径前缀、glob、
    URL 层级或论文业务 ID。需要写两个文件时，不能只命中其中一个就允许整个调用。
    不合并多条零散规则为一次更大的授权，避免无意组合出原来没有批准的能力。

    此配置不是 Host Envelope，也没有 call ID/参数 hash/有效期等审批绑定能力。
    后续网关仍需合并其他策略、审批和 Host 检查；单个 ALLOW 不能替代那些步骤。
    """

    owner: str
    tool_name: str
    effects: frozenset[str]
    resources: frozenset[str]

    def __post_init__(self) -> None:
        """配置错误尽早拒绝；复制集合，避免原始 set 在判断期间被外部修改。"""
        if (not isinstance(self.owner, str) or not self.owner.strip()
                or not isinstance(self.tool_name, str) or not self.tool_name.strip()):
            raise ValueError("PermissionGrant requires a non-empty owner and tool_name")
        if (not isinstance(self.effects, (set, frozenset)) or not self.effects
                or any(not isinstance(effect, str) or effect not in EFFECT_NAMES for effect in self.effects)):
            raise ValueError("PermissionGrant effects must be a non-empty set of known effects")
        if (not isinstance(self.resources, (set, frozenset))
                or any(not isinstance(resource, str) or not resource.strip() for resource in self.resources)):
            raise ValueError("PermissionGrant resources must be a set of non-empty strings")
        object.__setattr__(self, "effects", frozenset(self.effects))
        object.__setattr__(self, "resources", frozenset(self.resources))

    def covers(self, request: EffectRequest) -> bool:
        """未知不匹配授权；覆盖必须完整，效果或资源任一缺项都不算命中。"""
        return (
            request.effects is not None and request.resources is not None
            and request.owner == self.owner and request.tool_name == self.tool_name
            and request.effects <= self.effects
            and frozenset(request.resources) <= self.resources
        )


@dataclass(frozen=True)
class DefaultPermission:
    """三个模式共用已知只读基线：effects 为 read 的子集，且资源不是未知。

    readonly：只读或明确无副作用可 ALLOW；write/exec/network/message 与未知均 DENY。
    ask：只读可 ALLOW；其余有效请求 ASK，包括未知效果/资源；不会在这里获取确认。
    auto：只读可 ALLOW；其余已知请求必须完整匹配一条 grant 才 ALLOW，否则 ASK。
    auto 也不能靠 grant 自动放行未知，必须先解释清楚请求再裁决。

    “允许只读”是本策略的基线意见，不是“任何路径都已得到宿主授权”。未来 Host
    会对读取范围继续检查。P2.4 不把本类挂进 Harness.default，也不改 Registry.execute，
    避免在 P2.6 统一合并网关尚未实现时制造已全局拦截的假象。
    """

    mode: Literal["readonly", "ask", "auto"] = "ask"
    grants: tuple[PermissionGrant, ...] = ()

    def __post_init__(self) -> None:
        if self.mode not in ("readonly", "ask", "auto"):
            raise ValueError("Permission mode must be readonly, ask or auto")
        if not isinstance(self.grants, tuple) or any(not isinstance(grant, PermissionGrant) for grant in self.grants):
            raise ValueError("Permission grants must be tuple[PermissionGrant, ...]")

    async def decide(self, request: EffectRequest) -> PermissionVerdict:
        """纯判断：先确认声明可解释，再检查只读基线，最后按模式判断授权。

        ToolRegistry 已验证正常工具定义，但本策略也支持独立调用，所以直接手写
        EffectRequest 时的坏声明必须明确拒绝。未知 None 是有效状态，与拼错效果名、
        错误容器等非法声明不同；后者始终 DENY，不能靠模式或 grant 放宽。
        """
        if not isinstance(request, EffectRequest):
            raise TypeError("Permission policy requires an EffectRequest")
        if (not isinstance(request.owner, str) or not request.owner.strip()
                or not isinstance(request.tool_name, str) or not request.tool_name.strip()):
            return PermissionVerdict(PermissionDecision.DENY, "invalid_identity")
        if request.effects is not None and (
            not isinstance(request.effects, frozenset)
            or any(not isinstance(effect, str) or effect not in EFFECT_NAMES for effect in request.effects)
        ):
            return PermissionVerdict(PermissionDecision.DENY, "invalid_effects")
        if request.resources is not None and (
            not isinstance(request.resources, tuple)
            or any(not isinstance(resource, str) or not resource.strip() for resource in request.resources)
        ):
            return PermissionVerdict(PermissionDecision.DENY, "invalid_resources")

        # None 不能用 `or ()` 等写法抹平，否则未知 Shell 会变成“明确无影响”。
        # readonly 没有审批后执行的例外；ask/auto 则要求后续审批或补全声明。
        if request.effects is None or request.resources is None:
            decision = PermissionDecision.DENY if self.mode == "readonly" else PermissionDecision.ASK
            reason = "unknown_effects" if request.effects is None else "unknown_resources"
            return PermissionVerdict(decision, reason)

        # 必须检查整个集合：{read, write} 也包含 read，但不能因此算只读。
        # 空集合是作者明确声明无副作用，属于只读基线；此时资源也必须已知。
        if request.effects <= frozenset({"read"}):
            return PermissionVerdict(PermissionDecision.ALLOW, "readonly_baseline")
        if self.mode == "readonly":
            return PermissionVerdict(PermissionDecision.DENY, "readonly_effect_denied")
        if self.mode == "ask":
            return PermissionVerdict(PermissionDecision.ASK, "confirmation_required")

        # 只有 auto 走授权匹配；readonly 不会被 grant 解锁，ask 不会跳过确认。
        if any(grant.covers(request) for grant in self.grants):
            return PermissionVerdict(PermissionDecision.ALLOW, "explicit_grant")
        return PermissionVerdict(PermissionDecision.ASK, "grant_required")
