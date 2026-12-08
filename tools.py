"""极简工具注册表与 3 个入门内置工具（read_file / write_file / run_shell）。

设计要点：
- Tool 只描述“工具长什么样（Schema）”以及“怎么执行（handler）”。
- P2.1 增加与模型 Schema 分开的 owner/effects/资源解析器声明，缺省语义保持未知。
- ToolRegistry 负责统一导出 Schema 给模型，并在执行时兜底捕获异常——
  把错误以字符串形式返回给模型，而不是直接抛异常崩掉整个 Agent 循环，让模型有机会自我修正。
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass, replace
import inspect
from pathlib import Path
from typing import Any, Awaitable, Callable, Union

from runtime.gateways import ToolArgumentSchema

# 工具处理函数既可以是普通同步函数，也可以是 async 异步函数
ToolHandler = Callable[..., Union[str, Awaitable[str]]]
# P2.1 描述接口，P2.2 只校验参数；规范化资源和权限裁决留给后续步骤。
ResourceResolver = Callable[[dict[str, Any]], tuple[str, ...]]
EFFECT_NAMES = frozenset({"read", "write", "exec", "network", "message"})


@dataclass
class Tool:
    """暴露给大模型调用的单个工具定义。"""

    name: str                    # 工具名称（模型通过该名称发起调用）
    description: str             # 工具用途说明（直接影响模型何时选择它）
    parameters: dict[str, Any]   # JSON Schema 格式的入参定义
    handler: ToolHandler         # 实际执行的 Python 函数
    owner: str = "caller"       # P1.8 归属；不发送给模型，也不等同于权限授权
    effects: frozenset[str] | None = None
    resource_resolver: ResourceResolver | None = None

    def __post_init__(self) -> None:
        """检查定义元数据，而非模型调用参数；不调用 handler 或资源解析器。

        None 表示 effects 未声明，绝不能当作只读；空集合明确声明无副作用。
        接受 set 便于扩展编写，立即复制为 frozenset，避免外部修改原集合。
        """
        if not isinstance(self.owner, str) or not self.owner.strip():
            raise ValueError("Tool owner must be a non-empty string")
        if self.effects is not None:
            if (not isinstance(self.effects, (set, frozenset))
                    or any(not isinstance(effect, str) or effect not in EFFECT_NAMES for effect in self.effects)):
                raise ValueError("Tool effects must be None or a set of read/write/exec/network/message")
            self.effects = frozenset(self.effects)
        if self.resource_resolver is not None and (
            not callable(self.resource_resolver) or inspect.iscoroutinefunction(self.resource_resolver)
        ):
            raise ValueError("Tool resource_resolver must be a synchronous callable or None")

    def metadata(self) -> dict[str, Any]:
        """诊断副本，与发给模型的 Schema 分开；声明不代表执行安全或已获授权。"""
        return {
            "owner": self.owner,
            "effects": sorted(self.effects) if self.effects is not None else None,
            "has_resource_resolver": self.resource_resolver is not None,
        }

    def schema(self) -> dict[str, Any]:
        """导出协议中立的工具 Schema，具体协议转换交给 llm.py 完成。"""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRegistry:
    """工具注册表：管理可用工具、导出 Schema 并安全执行工具调用。"""

    def __init__(self, tools: list[Tool] | None = None, *, owner: str | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        self._argument_schemas: dict[str, ToolArgumentSchema] = {}
        for tool in tools or []:
            self.register(tool, owner=owner)

    def register(self, tool: Tool, *, owner: str | None = None) -> None:
        """严格注册：同名报错；装配器传入的 owner 覆盖工具自报的归属。"""
        if (not isinstance(tool, Tool) or not isinstance(tool.name, str) or not tool.name.strip()
                or not isinstance(tool.description, str) or not isinstance(tool.parameters, dict)
                or not callable(tool.handler)):
            raise ValueError("Tool requires a name, description, parameter schema and callable handler")
        if tool.name in self._tools:
            raise ValueError(f"Tool name conflict: {tool.name}")
        definition = replace(tool, parameters=deepcopy(tool.parameters), owner=owner or tool.owner)
        argument_schema = ToolArgumentSchema(definition.parameters)
        # 定义和 Schema 均通过检查才提交，不留下半注册工具。
        self._tools[tool.name] = definition
        self._argument_schemas[tool.name] = argument_schema

    def tools(self) -> tuple[Tool, ...]:
        """导出定义副本；复制 Schema，保留本次运行 handler 的对象绑定。"""
        return tuple(replace(tool, parameters=deepcopy(tool.parameters)) for tool in self._tools.values())

    def owners(self) -> dict[str, str]:
        return {name: tool.owner for name, tool in self._tools.items()}

    def metadata(self) -> dict[str, dict[str, Any]]:
        """缺失声明保留为 None/False，不根据工具名或 Schema 补成安全结论。"""
        return {name: tool.metadata() for name, tool in self._tools.items()}

    def unregister_owner(self, owner: str) -> None:
        """只注销指定 owner 的定义，不影响同一 Registry 中的其他 owner。"""
        self._tools = {name: tool for name, tool in self._tools.items() if tool.owner != owner}
        self._argument_schemas = {name: schema for name, schema in self._argument_schemas.items() if name in self._tools}

    def snapshot(self) -> ToolRegistry:
        """为当前 Run 固定定义；不复制 handler 所依赖的外部资源。"""
        return ToolRegistry(list(self.tools()))

    def schemas(self) -> list[dict[str, Any]]:
        """导出当前所有已注册工具的 Schema 列表，传给 LLMClient。"""
        return deepcopy([tool.schema() for tool in self._tools.values()])

    async def execute(self, name: str, arguments: dict[str, Any], *, tool_call_id: str | None = None) -> str:
        """按名称查找并执行工具；任何异常都转为错误文本回传给模型，不中断主循环。"""
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: unknown tool '{name}'"
        failure = self._argument_schemas[name].validate(
            arguments, tool_name=name, tool_call_id=tool_call_id,
        )
        if failure is not None:
            return failure.to_text()
        try:
            result = tool.handler(**arguments)
            # 统一兼容同步函数与 async 异步函数
            if inspect.isawaitable(result):
                result = await result
            return str(result)
        except Exception as exc:
            return f"Error executing '{name}': {exc}"


# ─── 入门内置工具（最小可用集合） ─────────────────────────────────


def _read_file(file_path: str) -> str:
    """读取本地 UTF-8 文本文件；遇到非 UTF-8 字节用替换字符兜底。"""
    path = Path(file_path).expanduser()
    if not path.is_file():
        return f"Error: file not found: {file_path}"
    return path.read_text(encoding="utf-8", errors="replace")


def _write_file(file_path: str, content: str) -> str:
    """写入本地文本文件；父目录不存在时自动创建。"""
    path = Path(file_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return f"Wrote {len(content)} chars to {file_path}"


async def _run_shell(command: str, timeout: float = 30.0) -> str:
    """异步执行 Shell 命令并捕获 stdout/stderr，带超时强杀保护。"""
    proc = await asyncio.create_subprocess_shell(
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        # 超时后杀掉子进程并回收，防止僵尸进程残留
        proc.kill()
        await proc.wait()
        return f"Error: command timed out after {timeout}s"

    output = stdout.decode("utf-8", errors="replace")
    err = stderr.decode("utf-8", errors="replace")
    combined = f"{output}{err}".strip()
    if proc.returncode != 0:
        return f"Exit code {proc.returncode}\n{combined}".strip()
    return combined or "(no output)"


def create_default_tools() -> ToolRegistry:
    """构建 Phase 0 默认工具集（文件读、文件写、命令执行）。"""
    return ToolRegistry(
        [
            Tool(
                name="read_file",
                description="Read UTF-8 text content from a local file.",
                parameters={
                    "type": "object",
                    "properties": {
                        "file_path": {"type": "string", "description": "Path to the file"},
                    },
                    "required": ["file_path"],
                    "additionalProperties": False,
                },
                handler=_read_file,
                effects=frozenset({"read"}),
            ),
            Tool(
                name="write_file",
                description="Write text content to a file, creating parent directories if needed.",
                parameters={
                    "type": "object",
                    "properties": {
                        "file_path": {"type": "string", "description": "Path to the file"},
                        "content": {"type": "string", "description": "Full text content to write"},
                    },
                    "required": ["file_path", "content"],
                    "additionalProperties": False,
                },
                handler=_write_file,
                effects=frozenset({"write"}),
            ),
            Tool(
                name="run_shell",
                description="Run a shell command and return stdout/stderr.",
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": "Shell command to run"},
                        "timeout": {"type": "number", "description": "Timeout in seconds (default 30)"},
                    },
                    "required": ["command"],
                    "additionalProperties": False,
                },
                handler=_run_shell,
                # 任意 Shell 命令可能读写文件、启动进程或联网，不伪装成完整已知效果集。
                # 资源解析器也先留空，后续网关必须显式处理未知语义。
                effects=None,
            ),
        ]
    )
