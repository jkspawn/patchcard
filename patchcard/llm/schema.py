"""pydantic JSON 스키마를 함수 선언용 스키마로 바꾼다.

$ref를 펼치고, title·default처럼 제공자가 쓰지 않는 키를 빼고,
Optional(anyOf + null)은 nullable로 바꾼다. 타입은 Gemini Schema enum에 맞춰 대문자로 쓴다.
"""
from __future__ import annotations

from typing import Any

_KEEP = {"type", "description", "properties", "required", "items", "enum", "minimum", "maximum",
         "minItems", "maxItems", "minLength", "maxLength", "nullable"}


def to_function_schema(schema: dict[str, Any], *, upper_types: bool = True) -> dict[str, Any]:
    defs = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, list):
            return [resolve(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            target = defs[node["$ref"].split("/")[-1]]
            merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
            return resolve(merged)
        if "anyOf" in node:
            options = [o for o in node["anyOf"] if o.get("type") != "null"]
            nullable = len(options) < len(node["anyOf"])
            base = resolve(options[0]) if len(options) == 1 else {"type": "string"}
            extra = {k: v for k, v in node.items() if k != "anyOf"}
            out = {**base, **resolve(extra)}
            if nullable:
                out["nullable"] = True
            return out
        if "const" in node:
            node = {**node, "enum": [node["const"]]}
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k not in _KEEP:
                continue
            if k == "properties":
                out[k] = {name: resolve(sub) for name, sub in v.items()}
            elif k == "items":
                out[k] = resolve(v)
            elif k == "type" and isinstance(v, str):
                out[k] = v.upper() if upper_types else v
            else:
                out[k] = v
        if "enum" in out and "type" not in out:
            out["type"] = "STRING" if upper_types else "string"
        return out

    return resolve({k: v for k, v in schema.items() if k != "$defs"})
