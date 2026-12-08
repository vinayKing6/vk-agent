"""P1.8：运行私有工具视图，组合调用方工具与扩展工具，不修改原 Registry。"""

from copy import deepcopy

from models import ToolCall
from runtime.ports import ToolPort
from runtime.gateways import ToolArgumentSchema
from tools import Tool, ToolRegistry


class OwnedToolPort:
    def __init__(self, base: ToolPort) -> None:
        # Registry 适配器支持定义快照；其他注入端口仅固定 Schema 和可调用名称，
        # 其内部状态与实际执行仍由调用方管理，不声称能复制任意外部执行后端。
        snapshot = getattr(base, "snapshot", None)
        self._base = snapshot() if snapshot is not None else base
        self._schemas = deepcopy(self._base.schemas())
        self._names = [schema["name"] for schema in self._schemas]
        if len(set(self._names)) != len(self._names):
            raise ValueError("Tool name conflict in caller schemas")
        # 自定义 ToolPort 也不能通过这层入口绕过已公开的参数 Schema。
        self._argument_schemas = {
            schema["name"]: ToolArgumentSchema(schema["parameters"]) for schema in self._schemas
        }
        owners = getattr(self._base, "owners", None)
        self._owners = owners() if owners is not None else {name: "caller" for name in self._names}
        metadata = getattr(self._base, "metadata", None)
        self._metadata = deepcopy(metadata()) if metadata is not None else {}
        # 兼容旧的自定义 ToolPort：没有声明就保留未知，不通过名称推断副作用。
        for name in self._names:
            self._metadata.setdefault(name, {
                "owner": self._owners.get(name, "caller"), "effects": None,
                "has_resource_resolver": False,
            })
        self._registry = ToolRegistry()
        self.closed = False

    def register(self, owner: str, definitions: tuple[Tool, ...]) -> None:
        if self.closed:
            raise RuntimeError("Tool port is closed")
        if not isinstance(definitions, tuple):
            raise TypeError("tools() must return tuple[Tool, ...]")
        for tool in definitions:
            if not isinstance(tool, Tool):
                raise TypeError("tools() must return tuple[Tool, ...]")
            if tool.name in self._names:
                raise ValueError(f"Tool name conflict: {tool.name} ({owner} vs caller)")
            self._registry.register(tool, owner=owner)

    def owners(self) -> dict[str, str]:
        return {**self._owners, **self._registry.owners()}

    def metadata(self):
        return deepcopy({**self._metadata, **self._registry.metadata()})

    def schemas(self):
        if self.closed:
            raise RuntimeError("Tool port is closed")
        return deepcopy(self._schemas + self._registry.schemas())

    async def execute(self, call: ToolCall) -> str:
        if self.closed:
            raise RuntimeError("Tool port is closed")
        if call.name in self._registry.owners():
            return await self._registry.execute(call.name, call.arguments, tool_call_id=call.id)
        if call.name in self._names:
            failure = self._argument_schemas[call.name].validate(
                call.arguments, tool_name=call.name, tool_call_id=call.id,
            )
            if failure is not None:
                return failure.to_text()
            return await self._base.execute(call)
        return f"Error: unknown tool '{call.name}'"

    def close(self) -> None:
        # 先撤销工具入口，再关闭其依赖资源；调用方自己的工具和资源不归这里销毁。
        for owner in set(self._registry.owners().values()):
            self._registry.unregister_owner(owner)
        self._owners.clear()
        self._metadata.clear()
        self._schemas.clear()
        self._names.clear()
        self._argument_schemas.clear()
        self._base = None
        self.closed = True
