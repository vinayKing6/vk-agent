"""默认工具提供者与文件语义适配器，业务参数解释留在默认组件内。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from harness import Extension
from tools import Tool, create_default_tools


class FileToolAdapter:
    """P2.3：将默认工具的 file_path 解释成规范文件资源，并使用同样规则执行。
    """

    def __init__(
        self, *, base_path: str | Path | None,
        read_file: Callable[..., str], write_file: Callable[..., str],
    ) -> None:
        # 创建后固定基准，避免运行中 cwd 变化让同一相对路径解释成另一文件。
        self.base_path = Path(base_path).expanduser().resolve() if base_path is not None else Path.cwd().resolve()
        self._read_file = read_file
        self._write_file = write_file

    def canonical_path(self, file_path: str) -> Path:
        """展开 ~，补齐基准目录，解析 . / .. 和已存在的符号链接。

        strict=False 支持尚未创建的写入目标；不预先 mkdir 或读取文件内容。
        空串和 NUL 没有有效文件语义，解析时明确失败。路径不存在本身不是错误，
        读文件不存在等运行错误仍由原 handler 处理。解析后路径可能越过 base_path，
        本步不授权或拒绝它，未来 Host 负责真正的路径范围检查和竞态防护。
        """
        if not file_path or "\x00" in file_path:
            raise ValueError("file_path must be non-empty and contain no NUL")
        path = Path(file_path).expanduser()
        if not path.is_absolute():
            path = self.base_path / path
        return path.resolve(strict=False)

    def resolve_resources(self, arguments: dict[str, Any]) -> tuple[str, ...]:
        """file URI 是明确的资源命名，空格/中文等由 as_uri 统一编码。"""
        return (self.canonical_path(arguments["file_path"]).as_uri(),)

    def read_file(self, file_path: str) -> str:
        """执行也走 canonical_path，避免解析按基准目录、读取却按当前 cwd。"""
        return self._read_file(file_path=str(self.canonical_path(file_path)))

    def write_file(self, file_path: str, content: str) -> str:
        """保留原写入行为；父目录创建属于 handler，不属于资源解析。"""
        return self._write_file(file_path=str(self.canonical_path(file_path)), content=content)


class DefaultTools(Extension):
    """复用 P0 的文件/Shell 定义；由 Harness 统一登记 owner 与执行生命周期。

    仅在需要时导入本模块；不从 defaults/__init__.py 反向导入 Harness。
    """

    id = "default.tools"

    def tools(self) -> tuple[Tool, ...]:
        return create_default_tools().tools()
