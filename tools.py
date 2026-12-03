"""Minimal tool registry and starter built-in tools."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import inspect
from pathlib import Path
from typing import Any, Awaitable, Callable, Union

ToolHandler = Callable[..., Union[str, Awaitable[str]]]


@dataclass
class Tool:
    """A callable tool exposed to the model."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler

    def schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }


class ToolRegistry:
    """Holds tools, exports schemas, and executes tool calls safely."""

    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self._tools.values()]

    async def execute(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: unknown tool '{name}'"
        try:
            result = tool.handler(**arguments)
            if inspect.isawaitable(result):
                result = await result
            return str(result)
        except Exception as exc:
            return f"Error executing '{name}': {exc}"


# ─── Starter built-in tools (minimal subset) ───────────────────


def _read_file(file_path: str) -> str:
    path = Path(file_path).expanduser()
    if not path.is_file():
        return f"Error: file not found: {file_path}"
    return path.read_text(encoding="utf-8", errors="replace")


def _write_file(file_path: str, content: str) -> str:
    path = Path(file_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return f"Wrote {len(content)} chars to {file_path}"


async def _run_shell(command: str, timeout: float = 30.0) -> str:
    proc = await asyncio.create_subprocess_shell(
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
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
    """Create a minimal starter registry with read_file, write_file, and run_shell."""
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
                },
                handler=_read_file,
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
                },
                handler=_write_file,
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
                },
                handler=_run_shell,
            ),
        ]
    )
