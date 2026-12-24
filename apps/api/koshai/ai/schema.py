"""A deliberately small JSON-Schema checker for model output.

Model output is data: before anything downstream sees it, it must match the shape we asked
for. This covers the subset we actually send to models — ``type`` (incl. unions and
``null``), ``properties`` / ``required`` / ``additionalProperties``, ``items``, ``enum``,
``const``, numeric and length bounds, ``pattern`` and ``anyOf``. Unknown keywords are
ignored (never trusted to mean "valid" for a keyword we do know).
"""

from __future__ import annotations

import json
import re
from typing import Any

_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,), "array": (list,), "string": (str,), "boolean": (bool,), "null": (type(None),),
    "number": (int, float), "integer": (int,),
}
MAX_DEPTH = 32


def _is_type(value: Any, name: str) -> bool:
    if name in ("number", "integer") and isinstance(value, bool):
        return False
    if name == "integer" and isinstance(value, float):
        return value.is_integer()
    expected = _TYPES.get(name)
    return expected is not None and isinstance(value, expected)


def validate(instance: Any, schema: dict[str, Any], path: str = "$", depth: int = 0) -> list[str]:
    """Return human-readable violations (empty list = valid)."""
    if depth > MAX_DEPTH:
        return [f"{path}: nested too deeply"]
    errors: list[str] = []
    declared = schema.get("type")
    if declared is not None:
        names = declared if isinstance(declared, list) else [declared]
        if not any(_is_type(instance, n) for n in names):
            return [f"{path}: expected {' or '.join(names)}, got {type(instance).__name__}"]
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: {instance!r} is not one of the allowed values")
    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: must equal {schema['const']!r}")
    if "anyOf" in schema and not any(not validate(instance, s, path, depth + 1) for s in schema["anyOf"]):
        errors.append(f"{path}: matches none of the allowed shapes")

    if isinstance(instance, dict):
        props: dict[str, Any] = schema.get("properties") or {}
        for name in schema.get("required") or []:
            if name not in instance:
                errors.append(f"{path}.{name}: required")
        for name, value in instance.items():
            if name in props:
                errors.extend(validate(value, props[name], f"{path}.{name}", depth + 1))
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}.{name}: unexpected field")
            elif isinstance(schema.get("additionalProperties"), dict):
                errors.extend(validate(value, schema["additionalProperties"], f"{path}.{name}", depth + 1))
    elif isinstance(instance, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for index, value in enumerate(instance):
                errors.extend(validate(value, items, f"{path}[{index}]", depth + 1))
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: needs at least {schema['minItems']} items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: allows at most {schema['maxItems']} items")
    elif isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']} characters")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']} characters")
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            errors.append(f"{path}: does not match the required pattern")
    elif isinstance(instance, int | float) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: below the minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: above the maximum {schema['maximum']}")
    return errors


# --- Document AI extraction schemas ------------------------------------------------------

_EXTRACT_TYPES = frozenset({"string", "number", "integer", "boolean", "object", "array"})
EXTRACT_MAX_NESTING = 12
EXTRACT_MAX_BYTES = 1024 * 1024


def check_extraction_schema(schema: Any) -> list[str]:
    """Problems that would make Sarvam Document AI reject an Extract schema (contract §7c)."""
    problems: list[str] = []
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return ["root must be {\"type\": \"object\", \"properties\": {...}}"]
    if not isinstance(schema.get("properties"), dict) or not schema["properties"]:
        return ["root needs a non-empty 'properties' object"]

    def walk(node: Any, path: str, depth: int) -> None:
        if depth > EXTRACT_MAX_NESTING:
            problems.append(f"{path}: nested deeper than {EXTRACT_MAX_NESTING} levels")
            return
        if not isinstance(node, dict):
            problems.append(f"{path}: must be an object")
            return
        kind = node.get("type")
        if kind not in _EXTRACT_TYPES:
            problems.append(f"{path}: 'type' must be one of {sorted(_EXTRACT_TYPES)}")
            return
        if kind == "object":
            props = node.get("properties")
            if not isinstance(props, dict) or not props:
                problems.append(f"{path}: object fields need non-empty 'properties'")
                return
            for name, child in props.items():
                walk(child, f"{path}.{name}", depth + 1)
        elif kind == "array":
            if "items" not in node:
                problems.append(f"{path}: array fields need 'items'")
                return
            walk(node["items"], f"{path}[]", depth + 1)
        if "enum" in node and not (isinstance(node["enum"], list) and node["enum"]):
            problems.append(f"{path}: 'enum' must be a non-empty list")

    walk(schema, "$", 1)
    if len(json.dumps(schema, ensure_ascii=False).encode()) > EXTRACT_MAX_BYTES:
        problems.append("schema is larger than 1 MiB")
    return problems
