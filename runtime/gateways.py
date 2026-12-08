"""P2.2：工具执行前的入参 Schema 网关，暂不接权限、恢复或重试。

参考 kitagent 的 invocation.py 中 model_validate/schema_error 分支：先校验，
失败则返回错误而不调用工具。本项目工具已有 JSON Schema，因此使用 jsonschema
Draft 2020-12，保留字符串工具结果接口，让现有 Loop 可把错误回写给模型修正。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import math
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry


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
