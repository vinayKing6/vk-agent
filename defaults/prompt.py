"""P1.6：已有系统指令的最小固定渲染器。

参考 pi-proto/packages/coding-agent/src/core/system-prompt.ts 的
buildSystemPromptSections：先组织指令片段，再渲染。本步仅保留一个固定位置的
已有 system 片段，不加载项目文件、Skill 或环境信息，也不引入完整 PromptPolicy。
"""


class DefaultPrompt:
    """保持调用方提供的指令原文；不覆盖自定义提示或为裸 Agent 增加内容。"""

    id = "default.prompt"
    version = "0.1.0"

    def render(self, system: str) -> str:
        # 当前只有一个片段，渲染结果与原文一致（包括空串和首尾空白）。
        # 不在这里重写 Loop 的默认文本，避免出现两份内容不同步的指令。
        sections = (system,)
        return "\n\n".join(sections)
