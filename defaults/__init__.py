"""P1.6 的最小默认组合：这里只保存类，不共享活动实例或可变状态。"""

from defaults.context import DefaultContext
from defaults.prompt import DefaultPrompt

# 单一装配清单；本步只有 Prompt 和 Context，不代表全部默认能力已实现。
# tuple 保留固定顺序，每个 Harness 再复制为自己的基础绑定表。
DEFAULT_COMPONENTS = (
    ("prompt.policy", DefaultPrompt),
    ("context.policy", DefaultContext),
)
