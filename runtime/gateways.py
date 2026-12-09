"""P2.2/P2.3：执行前先校验入参，再构建标准资源请求，暂不接权限或审批。

参考 kitagent 的 invocation.py 中 model_validate/schema_error 分支：先校验，
失败则返回错误而不调用工具。本项目工具已有 JSON Schema，因此使用 jsonschema
Draft 2020-12，保留字符串工具结果接口，让现有 Loop 可把错误回写给模型修正。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import inspect
import json
import math
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry

from runtime.ports import EffectRequest, ResourceResolver


@dataclass(frozen=True)
class SchemaFailure:
    tool_call_id: str | None
    tool_name: str
    message: str
    path: tuple[str | int, ...] = ()

    def to_text(self) -> str:
        """不改变 ToolPort 的 str 返回契约，错误仍可按 JSON 字段识别。"""
        return json.dumps({
            "error": "schema_error", "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name, "message": self.message, "path": self.path,
        }, ensure_ascii=False)


@dataclass(frozen=True)
class ResourceFailure:
    """解析器失败的工具回执：与 Schema 错误区分，仍由原 Loop 回写给模型。"""

    tool_call_id: str | None
    tool_name: str
    message: str

    def to_text(self) -> str:
        return json.dumps({
            "error": "resource_error", "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name, "message": self.message,
        }, ensure_ascii=False)


def build_effect_request(
    *, tool_name: str, tool_call_id: str | None, owner: str,
    effects: frozenset[str] | None, arguments: dict[str, Any],
    resolver: ResourceResolver | None,
) -> EffectRequest | ResourceFailure:
    """把已验证参数和工具元数据组装为统一请求，不认识具体工具的业务字段。

    调用者必须先完成 ToolArgumentSchema.validate。解析器拿到参数副本，只解释资源，
    不允许借解析过程偷偷改写 handler 参数。论文资源如 memory:paper-a/item-1
    保留其原语义；通用网关不会把任意字符串误认为文件路径或猜测 Shell 影响范围。
    未声明解析器时保留 resources=None，并保持旧工具可执行的兼容行为。
    """
    try:
        arguments_json = json.dumps(arguments, ensure_ascii=False, sort_keys=True, allow_nan=False)
        resources = None
        if resolver is not None:
            resolved = resolver(json.loads(arguments_json))
            # 可调用对象可能伪装为同步函数却返回协程，不能把它当资源或偷偷 await。
            # 关闭本次创建的协程，避免未 await 的 RuntimeWarning；取消仍向上传播。
            if inspect.iscoroutine(resolved):
                resolved.close()
            if (not isinstance(resolved, tuple)
                    or any(not isinstance(item, str) or not item.strip() for item in resolved)):
                raise ValueError("resource_resolver must return tuple of non-empty resource strings")
            # 重复资源只保留一次，顺序稳定；不改写作者定义的资源命名空间。
            resources = tuple(dict.fromkeys(resolved))
        return EffectRequest(tool_call_id, tool_name, owner, effects, resources, arguments_json)
    except Exception as error:
        # 资源没有成功解释就停止，不降级成“资源未知”后执行，否则会掩盖解析器故障。
        # BaseException（例如取消）不捕获，沿已有运行清理路径传播。
        return ResourceFailure(tool_call_id, tool_name, f"Resource resolution failed: {error}")


def _check_json_value(value: Any) -> None:
    """拒绝 Python 特有值、非字符串键及 NaN/Infinity，不做类型强制转换。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            _check_json_value(item)
    elif isinstance(value, list):
        for item in value:
            _check_json_value(item)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON numbers must be finite")
    elif value is not None and not isinstance(value, (str, bool, int)):
        raise ValueError("Tool arguments must contain only JSON values")


class ToolArgumentSchema:
    """固定一份工具 Schema；本步只支持显式/缺省 Draft 2020-12。

    定义错误在注册/构建时报错；调用错误返回 SchemaFailure。Registry() 不配置
    外部检索，因此 $ref 不会隐式发 HTTP 请求或读取文件。本地 $defs/$ref 可使用。
    format 按此 Draft 的默认注解语义处理，未额外启用格式断言。
    """

    def __init__(self, parameters: dict[str, Any]) -> None:
        if not isinstance(parameters, dict):
            raise ValueError("Tool parameters must be a JSON Schema object")
        schema = deepcopy(parameters)
        _check_json_value(schema)
        dialect = schema.get("$schema")
        if dialect not in (None, "https://json-schema.org/draft/2020-12/schema",
                           "https://json-schema.org/draft/2020-12/schema#"):
            raise ValueError("Only JSON Schema Draft 2020-12 is supported")
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as error:
            raise ValueError(f"Invalid tool parameter schema: {error.message}") from error
        self._validator = Draft202012Validator(schema, registry=Registry())

    def validate(
        self, arguments: Any, *, tool_name: str, tool_call_id: str | None = None,
    ) -> SchemaFailure | None:
        # handler 使用 **arguments，即使 Schema 为 {}，顶层也必须是对象。
        if not isinstance(arguments, dict):
            return SchemaFailure(tool_call_id, tool_name, "Tool arguments must be an object")
        try:
            _check_json_value(arguments)
            error = next(self._validator.iter_errors(arguments), None)
            if error is not None:
                return SchemaFailure(tool_call_id, tool_name, error.message, tuple(error.absolute_path))
        except Exception as error:
            # 包括不可解析的引用：校验未完成就失败，不降级成绕过校验执行。
            # 同步校验不吞掉 BaseException，取消/退出语义仍向上传播。
            return SchemaFailure(tool_call_id, tool_name, f"Schema validation failed: {error}")
        return None
