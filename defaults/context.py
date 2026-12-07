"""P1.6 默认 Context：明确装配的透传组件，暂不引入折叠或检索策略。"""

from runtime.context import PassThroughContext


class DefaultContext(PassThroughContext):
    """复用透传算法，同时用独立类型标识默认栈中可替换的 Context 提供者。

    bare 使用 PassThroughContext 作为执行保底；default 则显式绑定本组件。
    接管此默认组件需声明 replaces，遵守 P1.5 的单提供者规则。
    """

    id = "default.context"
