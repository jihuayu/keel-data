from __future__ import annotations

import math
import re
from typing import Any

from .util import ContractError, canonical_json


_ANNOTATIONS = {
    "$schema",
    "$id",
    "$comment",
    "$defs",
    "title",
    "description",
    "default",
    "examples",
    "deprecated",
    "readOnly",
    "writeOnly",
}

_VALIDATION = {
    "$ref",
    "type",
    "const",
    "enum",
    "required",
    "properties",
    "additionalProperties",
    "minProperties",
    "maxProperties",
    "items",
    "minItems",
    "maxItems",
    "uniqueItems",
    "minLength",
    "maxLength",
    "pattern",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "allOf",
    "anyOf",
    "oneOf",
    "not",
    "if",
    "then",
    "else",
}


class SchemaFailure(ContractError):
    pass


def _join(path: str, part: str | int) -> str:
    if isinstance(part, int):
        return f"{path}[{part}]"
    return f"{path}.{part}"


def _pointer(root: dict[str, Any], reference: str) -> dict[str, Any]:
    if not reference.startswith("#/"):
        raise SchemaFailure(f"unsupported non-local $ref {reference!r}")
    node: Any = root
    for token in reference[2:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or token not in node:
            raise SchemaFailure(f"unresolved $ref {reference!r}")
        node = node[token]
    if not isinstance(node, (dict, bool)):
        raise SchemaFailure(f"$ref {reference!r} does not address a schema")
    return node


def assert_supported(schema: Any, path: str = "$schema") -> None:
    if isinstance(schema, bool):
        return
    if not isinstance(schema, dict):
        raise SchemaFailure(f"{path}: schema must be an object or boolean")
    unknown = set(schema) - _ANNOTATIONS - _VALIDATION
    if unknown:
        raise SchemaFailure(f"{path}: unsupported schema keywords {sorted(unknown)}")
    if "$ref" in schema and len(set(schema) - _ANNOTATIONS - {"$ref"}) > 0:
        raise SchemaFailure(f"{path}: $ref must not be combined with validation keywords")
    for keyword in ("properties", "patternProperties"):
        values = schema.get(keyword)
        if values is not None:
            if not isinstance(values, dict):
                raise SchemaFailure(f"{path}.{keyword}: expected an object")
            for name, child in values.items():
                assert_supported(child, f"{path}.{keyword}[{name!r}]")
    for keyword in ("additionalProperties", "items", "not", "if", "then", "else", "contains"):
        if keyword in schema:
            assert_supported(schema[keyword], f"{path}.{keyword}")
    for keyword in ("allOf", "anyOf", "oneOf"):
        values = schema.get(keyword)
        if values is not None:
            if not isinstance(values, list) or not values:
                raise SchemaFailure(f"{path}.{keyword}: expected a non-empty array")
            for index, child in enumerate(values):
                assert_supported(child, f"{path}.{keyword}[{index}]")
    defs = schema.get("$defs")
    if defs is not None:
        if not isinstance(defs, dict):
            raise SchemaFailure(f"{path}.$defs: expected an object")
        for name, child in defs.items():
            assert_supported(child, f"{path}.$defs[{name!r}]")


def _is_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    raise SchemaFailure(f"unsupported type {expected!r}")


def validate(instance: Any, schema: dict[str, Any], root: dict[str, Any] | None = None, path: str = "$") -> None:
    root = root or schema
    if schema is True:
        return
    if schema is False:
        raise SchemaFailure(f"{path}: schema is false")
    if not isinstance(schema, dict):
        raise SchemaFailure(f"{path}: invalid schema node")

    if "$ref" in schema:
        validate(instance, _pointer(root, schema["$ref"]), root, path)
        return

    if "type" in schema:
        expected = schema["type"]
        types = expected if isinstance(expected, list) else [expected]
        if not any(_is_type(instance, item) for item in types):
            raise SchemaFailure(f"{path}: expected {' or '.join(types)}, got {type(instance).__name__}")

    if "const" in schema and instance != schema["const"]:
        raise SchemaFailure(f"{path}: expected constant {schema['const']!r}")

    if "enum" in schema and instance not in schema["enum"]:
        raise SchemaFailure(f"{path}: {instance!r} is not in enum {schema['enum']!r}")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            raise SchemaFailure(f"{path}: string is shorter than {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            raise SchemaFailure(f"{path}: string is longer than {schema['maxLength']}")
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            raise SchemaFailure(f"{path}: string does not match {schema['pattern']!r}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if not math.isfinite(instance):
            raise SchemaFailure(f"{path}: number must be finite")
        if "minimum" in schema and instance < schema["minimum"]:
            raise SchemaFailure(f"{path}: number is below minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            raise SchemaFailure(f"{path}: number is above maximum {schema['maximum']}")
        if "exclusiveMinimum" in schema and instance <= schema["exclusiveMinimum"]:
            raise SchemaFailure(f"{path}: number must exceed {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and instance >= schema["exclusiveMaximum"]:
            raise SchemaFailure(f"{path}: number must be below {schema['exclusiveMaximum']}")
        if "multipleOf" in schema:
            divisor = schema["multipleOf"]
            if divisor <= 0 or not math.isclose(instance / divisor, round(instance / divisor), abs_tol=1e-12):
                raise SchemaFailure(f"{path}: number is not a multiple of {divisor}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            raise SchemaFailure(f"{path}: array has fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            raise SchemaFailure(f"{path}: array has more than {schema['maxItems']} items")
        if schema.get("uniqueItems"):
            seen: set[bytes] = set()
            for index, item in enumerate(instance):
                encoded = canonical_json(item)
                if encoded in seen:
                    raise SchemaFailure(f"{path}: duplicate array item at index {index}")
                seen.add(encoded)
        if "items" in schema:
            for index, item in enumerate(instance):
                validate(item, schema["items"], root, _join(path, index))

    if isinstance(instance, dict):
        required = schema.get("required", [])
        for name in required:
            if name not in instance:
                raise SchemaFailure(f"{path}: missing required property {name!r}")
        properties = schema.get("properties", {})
        for name, value in instance.items():
            if name in properties:
                validate(value, properties[name], root, _join(path, name))
                continue
            additional = schema.get("additionalProperties", True)
            if additional is False:
                raise SchemaFailure(f"{path}: unexpected property {name!r}")
            if isinstance(additional, dict):
                validate(value, additional, root, _join(path, name))
        if "minProperties" in schema and len(instance) < schema["minProperties"]:
            raise SchemaFailure(f"{path}: object has fewer than {schema['minProperties']} properties")
        if "maxProperties" in schema and len(instance) > schema["maxProperties"]:
            raise SchemaFailure(f"{path}: object has more than {schema['maxProperties']} properties")

    for child in schema.get("allOf", []):
        validate(instance, child, root, path)

    if "anyOf" in schema:
        failures = []
        for child in schema["anyOf"]:
            try:
                validate(instance, child, root, path)
                break
            except SchemaFailure as error:
                failures.append(str(error))
        else:
            raise SchemaFailure(f"{path}: value does not satisfy anyOf: {'; '.join(failures)}")

    if "oneOf" in schema:
        matches = 0
        failures = []
        for child in schema["oneOf"]:
            try:
                validate(instance, child, root, path)
                matches += 1
            except SchemaFailure as error:
                failures.append(str(error))
        if matches != 1:
            detail = "; ".join(failures) if matches == 0 else "more than one branch matched"
            raise SchemaFailure(f"{path}: value must satisfy exactly one oneOf branch ({detail})")

    if "not" in schema:
        try:
            validate(instance, schema["not"], root, path)
        except SchemaFailure:
            pass
        else:
            raise SchemaFailure(f"{path}: value satisfies a forbidden schema")

    if "if" in schema:
        try:
            validate(instance, schema["if"], root, path)
            branch = "then"
        except SchemaFailure:
            branch = "else"
        if branch in schema:
            validate(instance, schema[branch], root, path)
