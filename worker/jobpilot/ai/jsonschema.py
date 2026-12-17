"""A small JSON Schema validator plus provider-specific schema transforms (no `jsonschema` dependency).

Why our own: the subset we use is small (type/properties/required/additionalProperties/items/enum/const/anyOf/
min/max/length/items counts/pattern), and each provider accepts a *different* subset on the wire:

- Anthropic structured outputs reject numeric and string constraints (`minimum`, `maxLength`, ...), `maxItems`,
  `minItems` above 1 and any `additionalProperties` other than false (400 error), and do not guarantee enum casing.
- Gemini `responseJsonSchema` accepts most keywords but silently ignores length constraints.

So the full schema is always enforced *locally* after parsing; the wire schema is a relaxed copy with the
constraints moved into `description` hints so the model still sees them.
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any

_ANTHROPIC_DROP = ("minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                   "multipleOf", "maxItems", "uniqueItems", "minProperties", "maxProperties", "contains",
                   "minContains", "maxContains", "pattern", "examples", "$schema", "nullable", "propertyOrdering")
_GEMINI_DROP = ("$schema", "pattern", "uniqueItems", "examples", "contains", "minContains", "maxContains",
                "minProperties", "maxProperties", "multipleOf", "nullable")
_GEMINI_FORMATS = ("date-time", "date", "time")


def _types(schema: dict) -> list[str]:
    t = schema.get("type")
    if t is None:
        return []
    return list(t) if isinstance(t, list) else [t]


def _is_type(value: Any, t: str) -> bool:
    if t == "null":
        return value is None
    if t == "boolean":
        return isinstance(value, bool)
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if t == "string":
        return isinstance(value, str)
    if t == "array":
        return isinstance(value, list)
    if t == "object":
        return isinstance(value, dict)
    return True


def _tname(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def validate(schema: dict | None, value: Any, path: str = "$") -> list[str]:
    """Return a list of human-readable errors ('$.claims[0].about: ...'); empty means valid."""
    if not isinstance(schema, dict) or not schema:
        return []
    branches = schema.get("anyOf") or schema.get("oneOf")
    if branches:
        if not any(not validate(b, value, path) for b in branches):
            return [f"{path}: does not match any allowed shape"]
        return []
    errs: list[str] = []
    for sub in schema.get("allOf") or []:
        errs += validate(sub, value, path)
    types = _types(schema)
    if types and not any(_is_type(value, t) for t in types):
        return errs + [f"{path}: expected {'/'.join(types)}, got {_tname(value)}"]
    if "const" in schema and value != schema["const"]:
        errs.append(f"{path}: must equal {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errs.append(f"{path}: shorter than {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errs.append(f"{path}: longer than {schema['maxLength']} characters")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errs.append(f"{path}: does not match pattern {schema['pattern']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append(f"{path}: {value} is below the minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errs.append(f"{path}: {value} is above the maximum {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errs.append(f"{path}: {value} must be > {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            errs.append(f"{path}: {value} must be < {schema['exclusiveMaximum']}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errs.append(f"{path}: needs at least {schema['minItems']} items, got {len(value)}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errs.append(f"{path}: allows at most {schema['maxItems']} items, got {len(value)}")
        items = schema.get("items")
        if isinstance(items, dict):
            for i, item in enumerate(value):
                errs += validate(items, item, f"{path}[{i}]")
    if isinstance(value, dict):
        props: dict = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if key not in value:
                errs.append(f"{path}: missing required property '{key}'")
        for key, sub in props.items():
            if key in value:
                errs += validate(sub, value[key], f"{path}.{key}")
        extra = [k for k in value if k not in props]
        addl = schema.get("additionalProperties", True)
        if addl is False and extra:
            errs.append(f"{path}: unexpected properties {extra}")
        elif isinstance(addl, dict):
            for k in extra:
                errs += validate(addl, value[k], f"{path}.{k}")
    return errs


def coerce(schema: dict | None, value: Any) -> Any:
    """Lossless-ish repairs applied before validation.

    - enum strings matched case-insensitively are replaced by the canonical value (Anthropic does not guarantee
      enum casing);
    - integral floats become ints where an integer is expected;
    - strings over `maxLength` and arrays over `maxItems` are trimmed (both providers may ignore those limits).
    Numeric range violations are *not* clamped: changing a number would silently change meaning.
    """
    if not isinstance(schema, dict) or not schema:
        return value
    branches = schema.get("anyOf") or schema.get("oneOf")
    if branches:
        for b in branches:
            c = coerce(b, value)
            if not validate(b, c):
                return c
        return value
    types = _types(schema)
    if isinstance(value, str) and "enum" in schema and value not in schema["enum"]:
        want = value.strip().lower()
        for option in schema["enum"]:
            if isinstance(option, str) and option.lower() == want:
                value = option
                break
    if "integer" in types and isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and "maxLength" in schema and len(value) > schema["maxLength"]:
        limit = int(schema["maxLength"])
        cut = value[: max(limit - 1, 0)]
        if " " in cut[-40:]:
            cut = cut.rsplit(" ", 1)[0]
        value = (cut.rstrip() + "…")[:limit]
    if isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            value = [coerce(items, v) for v in value]
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            value = value[: schema["maxItems"]]
    if isinstance(value, dict):
        props: dict = schema.get("properties") or {}
        value = {k: (coerce(props[k], v) if k in props else v) for k, v in value.items()}
        if schema.get("additionalProperties") is False:
            value = {k: v for k, v in value.items() if k in props} if props else value
    return value


def _hint(schema: dict) -> str:
    bits = []
    if "minLength" in schema:
        bits.append(f"at least {schema['minLength']} characters")
    if "maxLength" in schema:
        bits.append(f"at most {schema['maxLength']} characters")
    if "minimum" in schema:
        bits.append(f">= {schema['minimum']}")
    if "maximum" in schema:
        bits.append(f"<= {schema['maximum']}")
    if "minItems" in schema and schema["minItems"] > 1:
        bits.append(f"at least {schema['minItems']} items")
    if "maxItems" in schema:
        bits.append(f"at most {schema['maxItems']} items")
    return "; ".join(bits)


_SUB_SCHEMA = ("items", "additionalProperties", "not")
_SUB_LISTS = ("anyOf", "oneOf", "allOf", "prefixItems")
_SUB_MAPS = ("properties", "$defs", "definitions")


def _walk(schema: Any, fn) -> Any:
    """Apply `fn` bottom-up to every (sub)schema; property-name maps are walked per value, never as schemas."""
    if not isinstance(schema, dict):
        return schema
    out = dict(schema)
    for key in _SUB_SCHEMA:
        if isinstance(out.get(key), dict):
            out[key] = _walk(out[key], fn)
    for key in _SUB_LISTS:
        if isinstance(out.get(key), list):
            out[key] = [_walk(x, fn) for x in out[key]]
    for key in _SUB_MAPS:
        if isinstance(out.get(key), dict):
            out[key] = {name: _walk(x, fn) for name, x in out[key].items()}
    return fn(out)


def for_anthropic(schema: dict) -> dict:
    """Wire schema for Anthropic `output_config.format`: unsupported constraints become description hints."""
    def fix(s: dict) -> dict:
        hint = _hint(s)
        if "oneOf" in s and "anyOf" not in s:
            s["anyOf"] = s.pop("oneOf")
        if "anyOf" in s:
            s.pop("type", None)
        for key in _ANTHROPIC_DROP:
            s.pop(key, None)
        if isinstance(s.get("minItems"), int) and s["minItems"] > 1:
            s["minItems"] = 1
        if "object" in _types(s) or "properties" in s:
            s["additionalProperties"] = False
            s.setdefault("properties", {})
        if hint:
            s["description"] = (s.get("description", "") + f" ({hint})").strip()
        return s
    return _walk(copy.deepcopy(schema), fix)


def for_gemini(schema: dict) -> dict:
    """Wire schema for Gemini `responseJsonSchema` (drops keywords the API rejects; keeps enforced ones)."""
    def fix(s: dict) -> dict:
        hint = _hint({k: s[k] for k in ("minLength", "maxLength") if k in s})
        for key in _GEMINI_DROP:
            s.pop(key, None)
        if s.get("format") and s["format"] not in _GEMINI_FORMATS:
            s.pop("format")
        if "anyOf" in s or "oneOf" in s:
            s.pop("type", None)
        if hint:
            s["description"] = (s.get("description", "") + f" ({hint})").strip()
        return s
    return _walk(copy.deepcopy(schema), fix)


def complexity(schema: dict) -> tuple[int, int]:
    """(optional parameters, union-typed parameters) — Anthropic allows at most 24 and 16 per request."""
    optional = unions = 0

    def visit(s: Any) -> None:
        nonlocal optional, unions
        if not isinstance(s, dict):
            return
        props = s.get("properties") or {}
        required = set(s.get("required") or [])
        for name, sub in props.items():
            if name not in required:
                optional += 1
            if isinstance(sub, dict) and (isinstance(sub.get("type"), list) or "anyOf" in sub or "oneOf" in sub):
                unions += 1
            visit(sub)
        if isinstance(s.get("items"), dict):
            visit(s["items"])
        for b in (s.get("anyOf") or []) + (s.get("oneOf") or []):
            visit(b)

    visit(schema)
    return optional, unions
