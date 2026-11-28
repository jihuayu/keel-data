from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .util import ContractError, require


MAX_FIELD_NUMBER = (1 << 29) - 1


@dataclass(frozen=True)
class Field:
    number: int
    wire_type: int
    value: int | bytes | list["Field"]
    raw: bytes


def encode_varint(value: int) -> bytes:
    value &= (1 << 64) - 1
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _read_varint(data: bytes, offset: int, end: int) -> tuple[int, int]:
    value = 0
    for index in range(10):
        if offset >= end:
            raise ContractError(f"protobuf: truncated varint at byte {offset}")
        byte = data[offset]
        offset += 1
        if index == 9 and byte > 1:
            raise ContractError(f"protobuf: varint overflow at byte {offset - 1}")
        value |= (byte & 0x7F) << (index * 7)
        if byte < 0x80:
            return value, offset
    raise ContractError(f"protobuf: varint exceeds ten bytes at byte {offset}")


def _parse_fields(data: bytes, offset: int, end: int, group: int | None = None) -> tuple[list[Field], int]:
    fields: list[Field] = []
    while offset < end:
        start = offset
        key, offset = _read_varint(data, offset, end)
        number = key >> 3
        wire_type = key & 7
        if number == 0 or number > MAX_FIELD_NUMBER:
            raise ContractError(f"protobuf: invalid field number {number} at byte {start}")
        if wire_type == 0:
            value: int | bytes | list[Field]
            value, offset = _read_varint(data, offset, end)
        elif wire_type == 1:
            if offset + 8 > end:
                raise ContractError(f"protobuf: truncated fixed64 field {number}")
            value = data[offset : offset + 8]
            offset += 8
        elif wire_type == 2:
            length, offset = _read_varint(data, offset, end)
            if length > end - offset:
                raise ContractError(f"protobuf: truncated length-delimited field {number}")
            value = data[offset : offset + length]
            offset += length
        elif wire_type == 3:
            value, offset = _parse_fields(data, offset, end, number)
        elif wire_type == 4:
            if group is None:
                raise ContractError(f"protobuf: unexpected end-group tag {number} at byte {start}")
            if number != group:
                raise ContractError(f"protobuf: group {group} closed by field {number}")
            return fields, offset
        elif wire_type == 5:
            if offset + 4 > end:
                raise ContractError(f"protobuf: truncated fixed32 field {number}")
            value = data[offset : offset + 4]
            offset += 4
        else:
            raise ContractError(f"protobuf: invalid wire type {wire_type}")
        fields.append(Field(number, wire_type, value, data[start:offset]))
    if group is not None:
        raise ContractError(f"protobuf: unterminated group {group}")
    return fields, offset


def parse(data: bytes) -> list[Field]:
    fields, offset = _parse_fields(data, 0, len(data))
    if offset != len(data):
        raise ContractError("protobuf: parser did not consume the whole message")
    return fields


def parse_hex(text: str, label: str = "wire") -> tuple[bytes, list[Field]]:
    if not re.fullmatch(r"(?:[0-9a-f]{2})*", text):
        raise ContractError(f"{label}: expected lowercase, whitespace-free hexadecimal bytes")
    data = bytes.fromhex(text)
    return data, parse(data)


def key(number: int, wire_type: int) -> bytes:
    require(0 < number <= MAX_FIELD_NUMBER, f"protobuf: invalid field number {number}")
    require(wire_type in (0, 1, 2, 3, 4, 5), f"protobuf: invalid wire type {wire_type}")
    return encode_varint((number << 3) | wire_type)


def varint_field(number: int, value: int) -> bytes:
    return key(number, 0) + encode_varint(value)


def bool_field(number: int, value: bool) -> bytes:
    return varint_field(number, 1 if value else 0)


def fixed64_field(number: int, value: bytes) -> bytes:
    require(len(value) == 8, "protobuf: fixed64 requires eight bytes")
    return key(number, 1) + value


def fixed32_field(number: int, value: bytes) -> bytes:
    require(len(value) == 4, "protobuf: fixed32 requires four bytes")
    return key(number, 5) + value


def bytes_field(number: int, value: bytes) -> bytes:
    return key(number, 2) + encode_varint(len(value)) + value


def string_field(number: int, value: str) -> bytes:
    return bytes_field(number, value.encode("utf-8"))


def group_field(number: int, children: bytes) -> bytes:
    return key(number, 3) + children + key(number, 4)


def as_int64(value: int) -> int:
    return value - (1 << 64) if value >= (1 << 63) else value


def as_int32(value: int) -> int:
    value &= (1 << 32) - 1
    return value - (1 << 32) if value >= (1 << 31) else value


def decode_uint32(value: int) -> int:
    require(value <= (1 << 32) - 1, "protobuf: uint32 overflow")
    return value


def decode_uint64(value: int) -> int:
    require(0 <= value < (1 << 64), "protobuf: uint64 out of range")
    return value


def values(fields: Iterable[Field], number: int) -> list[Field]:
    return [field for field in fields if field.number == number]


def one(fields: Iterable[Field], number: int, wire_type: int | None = None) -> Field | None:
    matches = values(fields, number)
    if not matches:
        return None
    require(len(matches) == 1, f"protobuf: singular field {number} appears {len(matches)} times")
    field = matches[0]
    if wire_type is not None:
        require(field.wire_type == wire_type, f"protobuf: field {number} has wire type {field.wire_type}, expected {wire_type}")
    return field


def required_string(fields: Iterable[Field], number: int, label: str) -> str:
    field = one(fields, number, 2)
    require(field is not None, f"protobuf: missing {label}")
    assert isinstance(field.value, bytes)
    try:
        return field.value.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ContractError(f"protobuf: {label} is not UTF-8") from error


def optional_string(fields: Iterable[Field], number: int, label: str) -> str | None:
    field = one(fields, number, 2)
    if field is None:
        return None
    assert isinstance(field.value, bytes)
    try:
        return field.value.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ContractError(f"protobuf: {label} is not UTF-8") from error


def decode_packed_varints(fields: Iterable[Field], number: int) -> list[int]:
    out: list[int] = []
    for field in values(fields, number):
        if field.wire_type == 0:
            assert isinstance(field.value, int)
            out.append(field.value)
        elif field.wire_type == 2:
            assert isinstance(field.value, bytes)
            offset = 0
            while offset < len(field.value):
                value, offset = _read_varint(field.value, offset, len(field.value))
                out.append(value)
        else:
            raise ContractError(f"protobuf: field {number} is not packed-compatible")
    return out


def unknown_raw(fields: Iterable[Field], known_numbers: set[int]) -> list[bytes]:
    return [field.raw for field in fields if field.number not in known_numbers]


def encode_field(field: Field) -> bytes:
    if field.wire_type == 0:
        assert isinstance(field.value, int)
        return varint_field(field.number, field.value)
    if field.wire_type == 1:
        assert isinstance(field.value, bytes)
        return fixed64_field(field.number, field.value)
    if field.wire_type == 2:
        assert isinstance(field.value, bytes)
        return bytes_field(field.number, field.value)
    if field.wire_type == 3:
        assert isinstance(field.value, list)
        children = b"".join(encode_field(child) for child in field.value)
        return group_field(field.number, children)
    if field.wire_type == 5:
        assert isinstance(field.value, bytes)
        return fixed32_field(field.number, field.value)
    raise ContractError(f"protobuf: cannot encode wire type {field.wire_type}")
