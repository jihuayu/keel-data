"""Strict JSON and contract-shape helpers shared by the verifier."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Iterable


class ContractError(AssertionError, ValueError):
    """An input violates the offline SQL contract."""


VerificationError = ContractError


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(message)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        require(key not in value, f"duplicate JSON member {key!r}")
        value[key] = item
    return value


def _invalid_constant(token: str) -> Any:
    raise ContractError(f"invalid JSON constant {token}")


def parse_json(source: str | bytes) -> Any:
    """Parse UTF-8 JSON while rejecting duplicate keys and non-JSON constants."""

    try:
        if isinstance(source, bytes):
            source = source.decode("utf-8")
        require(isinstance(source, str), "JSON source must be text or UTF-8 bytes")
        return json.loads(
            source,
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
    except ContractError:
        raise
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ContractError(f"invalid UTF-8 JSON: {error}") from error


def load_json(path: str | Path) -> Any:
    target = Path(path)
    try:
        return parse_json(target.read_bytes())
    except ContractError as error:
        raise ContractError(f"{target}: {error}") from error
    except OSError as error:
        raise ContractError(f"{target}: {error}") from error


def canonical_json(value: Any) -> bytes:
    """Encode compact UTF-8 JSON with sorted keys and literal non-ASCII."""

    try:
        return json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ContractError(f"cannot encode canonical JSON: {error}") from error


def fields(
    value: Any,
    required: Iterable[str],
    path: str,
    optional: Iterable[str] = (),
) -> None:
    require(isinstance(value, dict), f"{path}: expected an object")
    required_names = set(required)
    allowed = required_names | set(optional)
    missing = required_names - value.keys()
    extra = value.keys() - allowed
    require(not missing, f"{path}: missing members {sorted(missing)}")
    require(not extra, f"{path}: unknown members {sorted(extra)}")


def array(value: Any, path: str, *, nonempty: bool = False) -> list[Any]:
    require(isinstance(value, list), f"{path}: expected an array")
    require(value or not nonempty, f"{path}: expected a nonempty array")
    return value


def identifier(value: Any, path: str) -> str:
    require(
        isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]*", value) is not None,
        f"{path}: invalid identifier {value!r}",
    )
    return value


def envelope(value: Any, schema: str, member: str) -> list[Any]:
    fields(value, ("schema", "version", member), "contract")
    require(value["schema"] == schema, f"contract: expected schema {schema}")
    require(value["version"] == "0.5.0", f"{schema}: expected version 0.5.0")
    return array(value[member], f"{schema}.{member}", nonempty=True)
