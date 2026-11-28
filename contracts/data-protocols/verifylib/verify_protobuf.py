from __future__ import annotations

from . import protobuf as pb
from .schema import assert_supported, validate
from .util import ROOT, load_json, require


FIXTURES = ROOT / "protobuf" / "fixtures"
SCHEMA = ROOT / "schemas" / "protobuf-interop.v1.schema.json"


def _check_canonical(fields: list[pb.Field], wire: bytes, label: str) -> None:
    encoded = b"".join(pb.encode_field(field) for field in fields)
    require(encoded == wire, f"{label}: message does not have canonical protobuf encoding")


def _presence() -> int:
    fixture = load_json(FIXTURES / "presence.json")
    validate(fixture, load_json(SCHEMA))
    count = 0
    for case in fixture["cases"]:
        label = f"protobuf presence {case['id']}"
        wire, fields = pb.parse_hex(case["wire_hex"], label)
        _check_canonical(fields, wire, label)
        require(
            sorted({field.number for field in fields}) == case["wire_fields"],
            f"{label}: wire field numbers differ",
        )

        explicit_i64 = pb.one(fields, 1, 0)
        actual_explicit_i64 = None if explicit_i64 is None else pb.as_int64(explicit_i64.value)
        require(actual_explicit_i64 == case["explicit_i64"], f"{label}: explicit_i64 presence/value")

        implicit_i64 = pb.one(fields, 2, 0)
        actual_implicit_i64 = 0 if implicit_i64 is None else pb.as_int64(implicit_i64.value)
        require(actual_implicit_i64 == case["implicit_i64"], f"{label}: implicit_i64 value")

        explicit_text_field = pb.one(fields, 3, 2)
        actual_explicit_text = None
        if explicit_text_field is not None:
            actual_explicit_text = explicit_text_field.value.decode("utf-8")
        require(actual_explicit_text == case["explicit_text"], f"{label}: explicit_text presence/value")

        implicit_text = pb.optional_string(fields, 4, "implicit_text")
        require((implicit_text or "") == case["implicit_text"], f"{label}: implicit_text value")

        samples = [pb.as_int32(value) for value in pb.decode_packed_varints(fields, 5)]
        require(samples == case["samples"], f"{label}: repeated samples")
        count += 1
    return count


def _evolution() -> int:
    fixture = load_json(FIXTURES / "evolution.json")
    validate(fixture, load_json(SCHEMA))
    count = 0
    for case in fixture["cases"]:
        label = f"protobuf evolution {case['id']}"
        wire, fields = pb.parse_hex(case["source_wire_hex"], label)
        _check_canonical(fields, wire, label)
        reader = case["reader_message"]
        message_id = pb.required_string(fields, 1, "id")
        revision_field = pb.one(fields, 2, 0)
        require(revision_field is not None, f"{label}: missing revision")
        revision = pb.as_int32(revision_field.value)
        decoded: dict[str, object] = {"id": message_id, "revision": revision}
        known = {1, 2}
        known_wire = pb.string_field(1, message_id) + pb.varint_field(2, revision & ((1 << 64) - 1))

        if reader.endswith("EvolutionV2"):
            label_value = pb.optional_string(fields, 3, "label")
            shards = pb.decode_packed_varints(fields, 4)
            archived_field = pb.one(fields, 1000, 0)
            archived = None if archived_field is None else archived_field.value != 0
            decoded.update({"label": label_value, "shards": shards, "archived": archived})
            known = {1, 2, 3, 4, 1000}
            if label_value is not None:
                known_wire += pb.string_field(3, label_value)
            if shards:
                packed = b"".join(pb.encode_varint(value) for value in shards)
                known_wire += pb.bytes_field(4, packed)
            if archived is not None:
                known_wire += pb.bool_field(1000, archived)

        require(decoded == case["decoded"], f"{label}: decoded values differ")
        unknown = pb.unknown_raw(fields, known)
        require(
            [field.hex() for field in unknown] == case["unknown_fields_hex"],
            f"{label}: unknown field slices differ",
        )
        require(
            (known_wire + b"".join(unknown)).hex() == case["reserialized_hex"],
            f"{label}: reserialized message differs",
        )
        count += 1
    return count


def _unknown_fields() -> int:
    fixture = load_json(FIXTURES / "unknown-fields.json")
    validate(fixture, load_json(SCHEMA))
    count = 0
    for case in fixture["cases"]:
        label = f"protobuf unknown fields {case['id']}"
        wire, fields = pb.parse_hex(case["wire_hex"], label)
        _check_canonical(fields, wire, label)
        name = pb.required_string(fields, 1, "name")
        require(name == case["known"]["name"], f"{label}: known field differs")
        unknown = pb.unknown_raw(fields, {1})
        require(
            [field.hex() for field in unknown] == case["unknown_fields_hex"],
            f"{label}: unknown slices differ",
        )
        require(
            (pb.string_field(1, name) + b"".join(unknown)).hex() == case["reserialized_hex"],
            f"{label}: reserialized message differs",
        )
        unknown_wire_types = {
            field.wire_type for field in fields if field.number not in {1}
        }
        require(
            unknown_wire_types == {0, 1, 2, 3, 5},
            f"{label}: fixture must exercise every supported wire type",
        )
        count += 1
    return count


def verify() -> dict[str, int]:
    schema = load_json(SCHEMA)
    assert_supported(schema)
    presence = _presence()
    evolution = _evolution()
    unknown = _unknown_fields()
    require((presence, evolution, unknown) == (6, 3, 1), "protobuf fixture coverage changed unexpectedly")
    return {"presence": presence, "evolution": evolution, "unknown_fields": unknown}
