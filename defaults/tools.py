"""P1.8 默认工具提供者，显式挂载，不隐式扩充 bare 的工具集合。"""

from harness import Extension
from tools import Tool, create_default_tools


class DefaultTools(Extension):
    """复用 P0 的文件/Shell 定义；由 Harness 统一登记 owner 与执行生命周期。

    仅在需要时导入本模块；不从 defaults/__init__.py 反向导入 Harness。
    """

    id = "default.tools"

    def tools(self) -> tuple[Tool, ...]:
        return create_default_tools().tools()
