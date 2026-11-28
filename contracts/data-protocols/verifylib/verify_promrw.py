from __future__ import annotations

import math
import re
import struct
from typing import Any

from . import protobuf as pb
from .schema import assert_supported, validate
from .snappy import compress_literal, decompress_block
from .util import ContractError, ROOT, load_json, require, sha256_bytes


PROMRW = ROOT / "promrw"
SCHEMAS = ROOT / "schemas"

METADATA_TYPES = [
    "unknown",
    "counter",
    "gauge",
    "histogram",
    "gaugehistogram",
    "summary",
    "info",
    "stateset",
]

LABEL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
METRIC_NAME = re.compile(r"^[A-Za-z_:][A-Za-z0-9_:]*$")


def _label_list(fields: list[pb.Field], number: int) -> list[dict[str, str]]:
    labels = []
    for data in pb.values(fields, number):
        require(data.wire_type == 2, "PromRW: label must be length-delimited")
        assert isinstance(data.value, bytes)
        label = pb.parse(data.value)
        labels.append({
            "name": pb.required_string(label, 1, "label.name"),
            "value": pb.required_string(label, 2, "label.value"),
        })
    return labels


def _decode_double(fields: list[pb.Field], number: int, label: str) -> float:
    field = pb.one(fields, number, 1)
    if field is None:
        raise ContractError(f"PromRW: missing {label}")
    assert isinstance(field.value, bytes)
    return struct.unpack("<d", field.value)[0]


def _encode_labels(labels: list[dict[str, str]]) -> bytes:
    return b"".join(
        pb.bytes_field(
            1,
            pb.string_field(1, label["name"]) + pb.string_field(2, label["value"]),
        )
        for label in labels
    )


def _encode_write_request(value: dict[str, Any]) -> bytes:
    encoded_series = []
    for series in value["timeseries"]:
        wire = bytearray(_encode_labels(series["labels"]))
        for sample in series["samples"]:
            wire.extend(
                pb.bytes_field(
                    2,
                    pb.fixed64_field(1, struct.pack("<d", sample["value"]))
                    + pb.varint_field(2, sample["timestamp_ms"]),
                )
            )
        for exemplar in series["exemplars"]:
            wire.extend(
                pb.bytes_field(
                    3,
                    _encode_labels(exemplar["labels"])
                    + pb.fixed64_field(2, struct.pack("<d", exemplar["value"]))
                    + pb.varint_field(3, exemplar["timestamp_ms"]),
                )
            )
        encoded_series.append(pb.bytes_field(1, bytes(wire)))
    encoded_metadata = []
    for metadata in value["metadata"]:
        encoded_metadata.append(
            pb.bytes_field(
                3,
                pb.varint_field(1, METADATA_TYPES.index(metadata["type"]))
                + pb.string_field(2, metadata["family_name"])
                + pb.string_field(4, metadata["help"])
                + pb.string_field(5, metadata["unit"]),
            )
        )
    return b"".join(encoded_series + encoded_metadata)


def _decode_write_request(data: bytes) -> dict[str, Any]:
    fields = pb.parse(data)
    require(
        b"".join(pb.encode_field(field) for field in fields) == data,
        "PromRW: WriteRequest is not canonically encoded",
    )
    require(
        all(field.number in {1, 3} for field in fields),
        "PromRW: unexpected top-level WriteRequest field",
    )
    timeseries = []
    for field in pb.values(fields, 1):
        require(field.wire_type == 2, "PromRW: TimeSeries must be length-delimited")
        assert isinstance(field.value, bytes)
        series_fields = pb.parse(field.value)
        labels = _label_list(series_fields, 1)
        samples = []
        for sample_field in pb.values(series_fields, 2):
            require(sample_field.wire_type == 2, "PromRW: Sample must be length-delimited")
            assert isinstance(sample_field.value, bytes)
            sample = pb.parse(sample_field.value)
            timestamp = pb.one(sample, 2, 0)
            if timestamp is None:
                raise ContractError("PromRW: sample timestamp is missing")
            samples.append({
                "value": _decode_double(sample, 1, "sample.value"),
                "timestamp_ms": pb.as_int64(timestamp.value),
            })
        exemplars = []
        for exemplar_field in pb.values(series_fields, 3):
            require(exemplar_field.wire_type == 2, "PromRW: Exemplar must be length-delimited")
            assert isinstance(exemplar_field.value, bytes)
            exemplar = pb.parse(exemplar_field.value)
            timestamp = pb.one(exemplar, 3, 0)
            if timestamp is None:
                raise ContractError("PromRW: exemplar timestamp is missing")
            exemplars.append({
                "labels": _label_list(exemplar, 1),
                "value": _decode_double(exemplar, 2, "exemplar.value"),
                "timestamp_ms": pb.as_int64(timestamp.value),
            })
        timeseries.append({"labels": labels, "samples": samples, "exemplars": exemplars})

    metadata = []
    for field in pb.values(fields, 3):
        require(field.wire_type == 2, "PromRW: MetricMetadata must be length-delimited")
        assert isinstance(field.value, bytes)
        item = pb.parse(field.value)
        metadata_type = pb.one(item, 1, 0)
        if metadata_type is None or metadata_type.value >= len(METADATA_TYPES):
            raise ContractError("PromRW: metric metadata type is missing or unknown")
        metadata.append({
            "type": METADATA_TYPES[metadata_type.value],
            "family_name": pb.required_string(item, 2, "metadata.family_name"),
            "help": pb.required_string(item, 4, "metadata.help"),
            "unit": pb.required_string(item, 5, "metadata.unit"),
        })
    return {"timeseries": timeseries, "metadata": metadata}


def _label_error(
    labels: list[dict[str, str]],
    require_sorted: bool = True,
    require_metric_name: bool = True,
) -> str | None:
    names = [label["name"] for label in labels]
    name_values = [label["value"] for label in labels if label["name"] == "__name__"]
    if require_metric_name:
        if not name_values:
            return "missing_metric_name"
        if not name_values[0]:
            return "empty_metric_name"
        if METRIC_NAME.fullmatch(name_values[0]) is None:
            return "invalid_metric_name"
    if len(names) != len(set(names)):
        return "duplicate_label_name"
    if any(LABEL_NAME.fullmatch(name) is None for name in names):
        return "invalid_label_name"
    if require_sorted and names != sorted(names):
        return "labels_not_sorted"
    return None


def _verify_contract() -> tuple[dict[str, Any], int]:
    schema = load_json(SCHEMAS / "promrw-contract.v1.schema.json")
    assert_supported(schema)
    contract = load_json(PROMRW / "contract.json")
    validate(contract, schema)
    headers = contract["http"]["headers"]
    require(headers["Content-Encoding"] == "snappy", "PromRW: Content-Encoding must be snappy")
    require(
        headers["Content-Type"] == "application/x-protobuf",
        "PromRW: Content-Type must be application/x-protobuf",
    )
    require(
        headers["X-Prometheus-Remote-Write-Version"] == "0.1.0",
        "PromRW: protocol version header differs",
    )
    batching = contract["batching"]
    overload = contract["overload"]
    retry = contract["retry"]
    require(
        batching["max_bytes_per_send"] <= contract["http"]["max_request_bytes"],
        "PromRW: batch byte limit exceeds the HTTP request limit",
    )
    require(
        batching["max_samples_per_send"] <= overload["queue_capacity_samples"],
        "PromRW: batch sample limit exceeds queue capacity",
    )
    require(
        overload["min_inflight_requests"] <= overload["max_inflight_requests"],
        "PromRW: inflight bounds are invalid",
    )
    require(
        set(retry["retry_statuses"]).isdisjoint(retry["no_retry_statuses"]),
        "PromRW: retry and terminal status sets overlap",
    )
    require(
        set(retry["retry_statuses"]).isdisjoint(contract["http"]["success_statuses"]),
        "PromRW: retry and success status sets overlap",
    )
    require(retry["max_attempts"] == 6, "PromRW: retry cases pin six attempts")
    return contract, len(retry["retry_statuses"]) + len(retry["no_retry_statuses"])


def _verify_write_request(contract: dict[str, Any]) -> int:
    schema = load_json(SCHEMAS / "promrw-write-request.v1.schema.json")
    assert_supported(schema)
    fixture = load_json(PROMRW / "fixtures" / "write-request.json")
    validate(fixture, schema)
    uncompressed = bytes.fromhex(fixture["uncompressed_hex"])
    compressed = bytes.fromhex(fixture["snappy_hex"])
    require(sha256_bytes(uncompressed) == fixture["uncompressed_sha256"], "PromRW: uncompressed digest differs")
    require(sha256_bytes(compressed) == fixture["snappy_sha256"], "PromRW: Snappy digest differs")
    require(decompress_block(compressed) == uncompressed, "PromRW: Snappy payload does not decode")
    require(
        compress_literal(uncompressed) == compressed,
        "PromRW: payload is not the canonical Snappy literal block",
    )
    require(
        len(compressed) <= contract["http"]["max_request_bytes"],
        "PromRW: compressed request exceeds max_request_bytes",
    )
    require(
        len(uncompressed) <= contract["batching"]["max_bytes_per_send"],
        "PromRW: batch exceeds max_bytes_per_send",
    )
    decoded = _decode_write_request(uncompressed)
    require(decoded["timeseries"] == fixture["timeseries"], "PromRW: decoded TimeSeries differ")
    require(decoded["metadata"] == fixture["metadata"], "PromRW: decoded metadata differs")
    require(
        _encode_write_request(fixture) == uncompressed,
        "PromRW: canonical re-encoding differs",
    )

    sample_count = 0
    series_keys: list[tuple[tuple[str, str], ...]] = []
    for series in fixture["timeseries"]:
        require(_label_error(series["labels"]) is None, "PromRW: time-series labels violate the contract")
        series_keys.append(tuple((label["name"], label["value"]) for label in series["labels"]))
        sample_count += len(series["samples"])
        for sample in series["samples"]:
            require(math.isfinite(sample["value"]), "PromRW: sample value must be finite")
            require(sample["timestamp_ms"] >= 0, "PromRW: sample timestamp must be non-negative")
        for exemplar in series["exemplars"]:
            require(
                _label_error(exemplar["labels"], require_metric_name=False) is None,
                "PromRW: exemplar labels violate the contract",
            )
            require(math.isfinite(exemplar["value"]), "PromRW: exemplar value must be finite")
    require(series_keys == sorted(series_keys), "PromRW: time series are not lexicographically ordered")
    require(
        sample_count <= contract["batching"]["max_samples_per_send"],
        "PromRW: sample count exceeds max_samples_per_send",
    )
    return sample_count


def _verify_labels() -> tuple[int, int]:
    schema = load_json(SCHEMAS / "promrw-label-cases.v1.schema.json")
    assert_supported(schema)
    fixture = load_json(PROMRW / "fixtures" / "label-cases.json")
    validate(fixture, schema)
    for case in fixture["valid"]:
        require(
            _label_error(case["labels"]) is None,
            f"PromRW labels {case['id']}: expected valid canonical labels",
        )
    for case in fixture["invalid"]:
        actual = _label_error(case["labels"])
        require(
            actual == case["reason"],
            f"PromRW labels {case['id']}: got {actual!r}, expected {case['reason']!r}",
        )
    return len(fixture["valid"]), len(fixture["invalid"])


def _retry_decision(contract: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    retry = contract["retry"]
    overload = contract["overload"]
    if case["queue_full"]:
        return {
            "decision": "fail_fast",
            "next_inflight": case["inflight"],
            "retry": False,
            "backoff_ms": None,
        }
    status = case["http_status"]
    if status in contract["http"]["success_statuses"]:
        return {
            "decision": "success",
            "next_inflight": case["inflight"],
            "retry": False,
            "backoff_ms": None,
        }
    if status == 413:
        return {
            "decision": "split",
            "next_inflight": case["inflight"],
            "retry": False,
            "backoff_ms": None,
        }
    if status not in retry["retry_statuses"]:
        return {
            "decision": "reject",
            "next_inflight": case["inflight"],
            "retry": False,
            "backoff_ms": None,
        }
    if case["attempt"] >= retry["max_attempts"]:
        return {
            "decision": "exhausted",
            "next_inflight": case["inflight"],
            "retry": False,
            "backoff_ms": None,
        }
    next_inflight = case["inflight"]
    if status == 429:
        next_inflight = max(overload["min_inflight_requests"], case["inflight"] // 2)
    base = min(
        retry["initial_backoff_ms"] * (retry["multiplier"] ** (case["attempt"] - 1)),
        retry["max_backoff_ms"],
    )
    if case["retry_after_ms"] is not None:
        delay = min(max(int(base), case["retry_after_ms"]), retry["retry_after_max_ms"])
    else:
        delay = int(base * case["random_fraction"])
    return {
        "decision": "retry",
        "next_inflight": next_inflight,
        "retry": True,
        "backoff_ms": delay,
    }


def _verify_retry(contract: dict[str, Any]) -> int:
    schema = load_json(SCHEMAS / "promrw-retry-cases.v1.schema.json")
    assert_supported(schema)
    fixture = load_json(PROMRW / "fixtures" / "retry-cases.json")
    validate(fixture, schema)
    for case in fixture["cases"]:
        actual = _retry_decision(contract, case)
        require(
            actual == case["expected"],
            f"PromRW retry {case['id']}: got {actual}, expected {case['expected']}",
        )
    return len(fixture["cases"])


def verify() -> dict[str, Any]:
    contract, http_status_count = _verify_contract()
    samples = _verify_write_request(contract)
    valid_labels, invalid_labels = _verify_labels()
    retry_cases = _verify_retry(contract)
    require(retry_cases == 11, "PromRW retry matrix must pin eleven decisions")
    return {
        "http_statuses": http_status_count,
        "samples": samples,
        "valid_label_cases": valid_labels,
        "invalid_label_cases": invalid_labels,
        "retry_cases": retry_cases,
    }
