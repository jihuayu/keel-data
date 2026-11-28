from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent


class ContractError(AssertionError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(message)


def load_json(path: Path | str) -> Any:
    target = Path(path)
    if not target.is_absolute():
        target = ROOT / target
    try:
        with target.open("r", encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, json.JSONDecodeError) as error:
        raise ContractError(f"{target.relative_to(ROOT)}: {error}") from error


def read_text(path: Path | str) -> str:
    target = Path(path)
    if not target.is_absolute():
        target = ROOT / target
    try:
        return target.read_text(encoding="utf-8")
    except OSError as error:
        raise ContractError(f"{target.relative_to(ROOT)}: {error}") from error


def read_hex(path: Path | str) -> bytes:
    text = read_text(path).strip()
    if not re.fullmatch(r"(?:[0-9a-f]{2})*", text):
        raise ContractError(f"{path}: expected lowercase, whitespace-free hexadecimal bytes")
    return bytes.fromhex(text)


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_bytes(canonical_json(value))
