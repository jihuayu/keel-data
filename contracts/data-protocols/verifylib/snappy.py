from __future__ import annotations

from .util import ContractError, require


def _read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for index in range(10):
        if offset >= len(data):
            raise ContractError("snappy: truncated uncompressed-length varint")
        byte = data[offset]
        offset += 1
        if index == 9 and byte > 1:
            raise ContractError("snappy: length varint overflow")
        value |= (byte & 0x7F) << (index * 7)
        if byte < 0x80:
            return value, offset
    raise ContractError("snappy: length varint exceeds ten bytes")


def decompress_block(data: bytes) -> bytes:
    expected, offset = _read_varint(data, 0)
    out = bytearray()
    while offset < len(data):
        tag = data[offset]
        offset += 1
        kind = tag & 0x03
        if kind == 0:
            length_code = tag >> 2
            if length_code < 60:
                length = length_code + 1
            else:
                width = length_code - 59
                require(offset + width <= len(data), "snappy: truncated literal length")
                length = int.from_bytes(data[offset : offset + width], "little") + 1
                offset += width
            require(offset + length <= len(data), "snappy: truncated literal")
            out.extend(data[offset : offset + length])
            offset += length
            continue

        if kind == 1:
            require(offset < len(data), "snappy: truncated copy-1 offset")
            length = 4 + ((tag >> 2) & 0x07)
            distance = ((tag & 0xE0) << 3) | data[offset]
            offset += 1
        elif kind == 2:
            require(offset + 2 <= len(data), "snappy: truncated copy-2 offset")
            length = 1 + (tag >> 2)
            distance = int.from_bytes(data[offset : offset + 2], "little")
            offset += 2
        else:
            require(offset + 4 <= len(data), "snappy: truncated copy-4 offset")
            length = 1 + (tag >> 2)
            distance = int.from_bytes(data[offset : offset + 4], "little")
            offset += 4

        require(1 <= distance <= len(out), "snappy: copy offset is outside produced output")
        for _ in range(length):
            out.append(out[-distance])
        require(len(out) <= expected, "snappy: output exceeds declared length")

    require(len(out) == expected, f"snappy: decoded {len(out)} bytes, expected {expected}")
    return bytes(out)


def _literal_tag(length: int) -> tuple[bytes, bytes]:
    require(1 <= length <= 65536, "snappy: literal chunk length out of range")
    encoded_length = length - 1
    if length <= 60:
        return bytes([encoded_length << 2]), b""
    width = max(1, (encoded_length.bit_length() + 7) // 8)
    return bytes([(59 + width) << 2]), encoded_length.to_bytes(width, "little")


def compress_literal(data: bytes) -> bytes:
    out = bytearray()
    value = len(data)
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    offset = 0
    while offset < len(data):
        chunk = data[offset : offset + 65536]
        tag, length = _literal_tag(len(chunk))
        out.extend(tag)
        out.extend(length)
        out.extend(chunk)
        offset += len(chunk)
    return bytes(out)
