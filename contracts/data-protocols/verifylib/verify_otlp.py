from __future__ import annotations

import math
import struct
from typing import Any

from . import protobuf as pb
from .schema import assert_supported, validate
from .util import ContractError, ROOT, load_json, read_hex, require, sha256_bytes


OTLP = ROOT / "otlp"
SCHEMAS = ROOT / "schemas"

SIGNALS = ("traces", "metrics", "logs")
SERVICES = {
    "traces": ("trace.v1.TraceService", "ExportTraceService"),
    "metrics": ("metrics.v1.MetricsService", "ExportMetricsService"),
    "logs": ("logs.v1.LogsService", "ExportLogsService"),
}
HTTP_PATHS = {
    "traces": "/v1/traces",
    "metrics": "/v1/metrics",
    "logs": "/v1/logs",
}
REQUEST_TYPES = {
    "traces": (
        "opentelemetry.proto.collector.trace.v1.ExportTraceServiceRequest",
        "opentelemetry.proto.collector.trace.v1.ExportTraceServiceResponse",
    ),
    "metrics": (
        "opentelemetry.proto.collector.metrics.v1.ExportMetricsServiceRequest",
        "opentelemetry.proto.collector.metrics.v1.ExportMetricsServiceResponse",
    ),
    "logs": (
        "opentelemetry.proto.collector.logs.v1.ExportLogsServiceRequest",
        "opentelemetry.proto.collector.logs.v1.ExportLogsServiceResponse",
    ),
}


def _required_bytes(fields: list[pb.Field], number: int, label: str) -> bytes:
    field = pb.one(fields, number, 2)
    if field is None:
        raise ContractError(f"OTLP protobuf: missing {label}")
    assert isinstance(field.value, bytes)
    return field.value


def _optional_bytes(fields: list[pb.Field], number: int, label: str) -> bytes | None:
    field = pb.one(fields, number, 2)
    if field is None:
        return None
    assert isinstance(field.value, bytes)
    return field.value


def _repeated_bytes(fields: list[pb.Field], number: int) -> list[bytes]:
    out = []
    for field in pb.values(fields, number):
        require(field.wire_type == 2, f"OTLP protobuf: field {number} must be length-delimited")
        assert isinstance(field.value, bytes)
        out.append(field.value)
    return out


def _fixed64(fields: list[pb.Field], number: int, label: str) -> int:
    field = pb.one(fields, number, 1)
    if field is None:
        raise ContractError(f"OTLP protobuf: missing {label}")
    assert isinstance(field.value, bytes)
    return struct.unpack("<Q", field.value)[0]


def _fixed_double(fields: list[pb.Field], number: int, label: str) -> float:
    field = pb.one(fields, number, 1)
    if field is None:
        raise ContractError(f"OTLP protobuf: missing {label}")
    assert isinstance(field.value, bytes)
    return struct.unpack("<d", field.value)[0]


def _any_value(data: bytes) -> dict[str, Any]:
    fields = pb.parse(data)
    string_value = pb.optional_string(fields, 1, "AnyValue.string_value")
    if string_value is not None:
        return {"stringValue": string_value}
    integer = pb.one(fields, 3, 0)
    if integer is not None:
        assert isinstance(integer.value, int)
        return {"intValue": str(pb.as_int64(integer.value))}
    boolean = pb.one(fields, 2, 0)
    if boolean is not None:
        return {"boolValue": boolean.value != 0}
    double = pb.one(fields, 4, 1)
    if double is not None:
        assert isinstance(double.value, bytes)
        return {"doubleValue": struct.unpack("<d", double.value)[0]}
    raise ContractError("OTLP protobuf: unsupported AnyValue kind")


def _attributes(fields: list[pb.Field], number: int) -> list[dict[str, Any]]:
    result = []
    for data in _repeated_bytes(fields, number):
        item = pb.parse(data)
        key = pb.required_string(item, 1, "KeyValue.key")
        value_data = _required_bytes(item, 2, "KeyValue.value")
        result.append({"key": key, "value": _any_value(value_data)})
    return result


def _resource(data: bytes) -> list[dict[str, Any]]:
    return _attributes(pb.parse(data), 1)


def _scope(data: bytes) -> dict[str, str]:
    fields = pb.parse(data)
    return {
        "name": pb.required_string(fields, 1, "InstrumentationScope.name"),
        "version": pb.required_string(fields, 2, "InstrumentationScope.version"),
    }


def _resource_value(attributes: list[dict[str, Any]], key: str) -> str:
    matches = [item for item in attributes if item["key"] == key]
    require(len(matches) == 1, f"OTLP: resource attribute {key} must appear exactly once")
    value = matches[0]["value"]
    require("stringValue" in value, f"OTLP: resource attribute {key} must be a string")
    return value["stringValue"]


def _wire_semantics(signal: str, data: bytes) -> dict[str, Any]:
    fields = pb.parse(data)
    require(fields, "OTLP protobuf: empty export request")
    require(
        all(field.number == 1 and field.wire_type == 2 for field in fields),
        "OTLP protobuf: every top-level field must be repeated field 1",
    )
    envelope = pb.parse(_repeated_bytes(fields, 1)[0])
    resource = _resource(_required_bytes(envelope, 1, "resource"))
    scope_container = pb.parse(_required_bytes(envelope, 2, {"traces": "scope_spans", "metrics": "scope_metrics", "logs": "scope_logs"}[signal]))
    scope_value = _scope(_required_bytes(scope_container, 1, "scope"))
    schema_url = pb.required_string(envelope, 3, "schema_url")
    scope_schema_url = pb.required_string(scope_container, 3, "scope_schema_url")

    semantic: dict[str, Any] = {
        "resource": resource,
        "scope": scope_value,
        "schema_url": schema_url,
        "scope_schema_url": scope_schema_url,
    }
    if signal == "traces":
        span = pb.parse(_repeated_bytes(scope_container, 2)[0])
        trace_id = _required_bytes(span, 1, "trace_id")
        span_id = _required_bytes(span, 2, "span_id")
        require(len(trace_id) == 16, "OTLP trace: trace_id must be 16 bytes")
        require(len(span_id) == 8, "OTLP trace: span_id must be 8 bytes")
        kind_field = pb.one(span, 6, 0)
        require(kind_field is not None, "OTLP trace: missing span kind")
        status = pb.parse(_required_bytes(span, 15, "status"))
        status_code = pb.one(status, 3, 0)
        require(status_code is not None, "OTLP trace: missing status code")
        flags = pb.one(span, 16, 5)
        semantic["payload"] = {
            "traceId": trace_id.hex(),
            "spanId": span_id.hex(),
            "name": pb.required_string(span, 5, "span.name"),
            "kind": kind_field.value,
            "startTimeUnixNano": str(_fixed64(span, 7, "start_time_unix_nano")),
            "endTimeUnixNano": str(_fixed64(span, 8, "end_time_unix_nano")),
            "attributes": _attributes(span, 9),
            "status": {"code": status_code.value},
            "flags": int.from_bytes(flags.value, "little") if flags is not None else 0,
        }
    elif signal == "metrics":
        metric = pb.parse(_repeated_bytes(scope_container, 2)[0])
        gauge = pb.parse(_required_bytes(metric, 5, "gauge"))
        point = pb.parse(_repeated_bytes(gauge, 1)[0])
        semantic["payload"] = {
            "name": pb.required_string(metric, 1, "metric.name"),
            "description": pb.required_string(metric, 2, "metric.description"),
            "unit": pb.required_string(metric, 3, "metric.unit"),
            "attributes": _attributes(point, 7),
            "startTimeUnixNano": str(_fixed64(point, 2, "start_time_unix_nano")),
            "timeUnixNano": str(_fixed64(point, 3, "time_unix_nano")),
            "asDouble": _fixed_double(point, 4, "as_double"),
        }
    else:
        record = pb.parse(_repeated_bytes(scope_container, 2)[0])
        semantic["payload"] = {
            "timeUnixNano": str(_fixed64(record, 1, "time_unix_nano")),
            "severityNumber": pb.one(record, 2, 0).value,
            "severityText": pb.required_string(record, 3, "severity_text"),
            "body": _any_value(_required_bytes(record, 5, "body")),
            "attributes": _attributes(record, 6),
            "traceId": _required_bytes(record, 9, "trace_id").hex(),
            "spanId": _required_bytes(record, 10, "span_id").hex(),
        }
    return semantic


def _json_semantics(signal: str, value: dict[str, Any]) -> dict[str, Any]:
    root_key = {
        "traces": "resourceSpans",
        "metrics": "resourceMetrics",
        "logs": "resourceLogs",
    }[signal]
    envelope = value[root_key][0]
    scope_key = {
        "traces": "scopeSpans",
        "metrics": "scopeMetrics",
        "logs": "scopeLogs",
    }[signal]
    scope_container = envelope[scope_key][0]
    semantic: dict[str, Any] = {
        "resource": envelope["resource"]["attributes"],
        "scope": scope_container["scope"],
        "schema_url": envelope["schemaUrl"],
        "scope_schema_url": scope_container["schemaUrl"],
    }
    if signal == "traces":
        span = scope_container["spans"][0]
        semantic["payload"] = {
            "traceId": span["traceId"],
            "spanId": span["spanId"],
            "name": span["name"],
            "kind": span["kind"],
            "startTimeUnixNano": span["startTimeUnixNano"],
            "endTimeUnixNano": span["endTimeUnixNano"],
            "attributes": span["attributes"],
            "status": span["status"],
            "flags": span["flags"],
        }
    elif signal == "metrics":
        metric = scope_container["metrics"][0]
        point = metric["gauge"]["dataPoints"][0]
        semantic["payload"] = {
            "name": metric["name"],
            "description": metric["description"],
            "unit": metric["unit"],
            "attributes": point["attributes"],
            "startTimeUnixNano": point["startTimeUnixNano"],
            "timeUnixNano": point["timeUnixNano"],
            "asDouble": point["asDouble"],
        }
    else:
        record = scope_container["logRecords"][0]
        semantic["payload"] = {
            "timeUnixNano": record["timeUnixNano"],
            "severityNumber": record["severityNumber"],
            "severityText": record["severityText"],
            "body": record["body"],
            "attributes": record["attributes"],
            "traceId": record["traceId"],
            "spanId": record["spanId"],
        }
    return semantic


def _assert_same_semantics(wire: dict[str, Any], json_value: dict[str, Any], signal: str) -> None:
    require(wire["resource"] == json_value["resource"], f"OTLP {signal}: HTTP JSON and protobuf resources differ")
    require(wire["scope"] == json_value["scope"], f"OTLP {signal}: HTTP JSON and protobuf scopes differ")
    require(wire["schema_url"] == json_value["schema_url"], f"OTLP {signal}: schema URLs differ")
    require(
        wire["scope_schema_url"] == json_value["scope_schema_url"],
        f"OTLP {signal}: scope schema URLs differ",
    )
    left = wire["payload"]
    right = json_value["payload"]
    if signal == "metrics":
        require(
            math.isclose(left.pop("asDouble"), right.pop("asDouble"), rel_tol=0, abs_tol=1e-12),
            "OTLP metrics: asDouble differs",
        )
    require(left == right, f"OTLP {signal}: HTTP JSON and protobuf payloads differ")


def _verify_matrix() -> tuple[dict[str, Any], dict[str, Any], int]:
    schema = load_json(SCHEMAS / "otlp-signal-matrix.v1.schema.json")
    assert_supported(schema)
    matrix = load_json(OTLP / "signal-matrix.json")
    validate(matrix, schema)
    entries: dict[tuple[str, str, str], dict[str, Any]] = {}
    for entry in matrix["entries"]:
        key = (entry["transport"], entry["encoding"], entry["signal"])
        require(key not in entries, f"OTLP matrix: duplicate entry {key}")
        entries[key] = entry
    expected = {
        *(("http", "protobuf", signal) for signal in SIGNALS),
        *(("http", "json", signal) for signal in SIGNALS),
        *(("grpc", "protobuf", signal) for signal in SIGNALS),
    }
    require(set(entries) == expected, "OTLP matrix: entries do not cover HTTP protobuf/json and gRPC")
    for (transport, encoding, signal), entry in entries.items():
        request_type, response_type = REQUEST_TYPES[signal]
        require(entry["request_type"] == request_type, f"OTLP {entry['id']}: request type differs")
        require(entry["response_type"] == response_type, f"OTLP {entry['id']}: response type differs")
        if transport == "http":
            require(entry["path"] == HTTP_PATHS[signal], f"OTLP {entry['id']}: HTTP path differs")
            expected_content = "application/json" if encoding == "json" else "application/x-protobuf"
            require(entry["content_type"] == expected_content, f"OTLP {entry['id']}: content type differs")
            expected_fixture = (
                f"fixtures/http-json/{signal}.json"
                if encoding == "json"
                else f"fixtures/wire/{signal}.hex"
            )
        else:
            service_suffix, _ = SERVICES[signal]
            service = "opentelemetry.proto.collector." + service_suffix
            expected_path = f"/{service}/Export"
            require(entry["path"] == expected_path, f"OTLP {entry['id']}: gRPC path differs")
            require(entry["rpc_service"] == service, f"OTLP {entry['id']}: service differs")
            require(entry["rpc_method"] == "Export", f"OTLP {entry['id']}: method differs")
            require(entry["content_type"] == "application/grpc", f"OTLP {entry['id']}: gRPC content type differs")
            expected_fixture = f"fixtures/wire/{signal}.hex"
        require(entry["fixture"] == expected_fixture, f"OTLP {entry['id']}: fixture path differs")

    retry = matrix["retry"]
    require(retry["max_attempts"] > 1, "OTLP retry: max_attempts must exceed one")
    require(
        retry["max_backoff_ms"] >= retry["initial_backoff_ms"] > 0,
        "OTLP retry: backoff bounds are invalid",
    )
    require(retry["multiplier"] >= 1, "OTLP retry: multiplier must be at least one")
    grpc_success = set(matrix["grpc"]["success_statuses"])
    grpc_retry = set(matrix["grpc"]["retryable_statuses"])
    grpc_terminal = set(matrix["grpc"]["non_retryable_statuses"])
    require(grpc_success == {0}, "OTLP gRPC: OK must be the sole success status")
    require(grpc_retry == {8, 14}, "OTLP gRPC: retry set differs")
    require(
        grpc_success | grpc_retry | grpc_terminal == set(range(17)),
        "OTLP gRPC: status classification must cover all 17 codes",
    )
    require(
        not (grpc_success & grpc_retry) and not (grpc_success & grpc_terminal) and not (grpc_retry & grpc_terminal),
        "OTLP gRPC: status classes must be disjoint",
    )
    require(
        set(matrix["http"]["retryable_statuses"]) == {429, 502, 503, 504},
        "OTLP HTTP: retry statuses differ",
    )
    return matrix, entries, len(entries)


def _verify_fixtures() -> tuple[int, int]:
    json_schema = load_json(SCHEMAS / "otlp-http-json.v1.schema.json")
    wire_schema = load_json(SCHEMAS / "otlp-wire-index.v1.schema.json")
    response_schema = load_json(SCHEMAS / "otlp-responses.v1.schema.json")
    for schema in (json_schema, wire_schema, response_schema):
        assert_supported(schema)
    wire_index = load_json(OTLP / "fixtures" / "wire" / "index.json")
    validate(wire_index, wire_schema)
    by_signal = {entry["signal"]: entry for entry in wire_index["fixtures"]}
    require(set(by_signal) == set(SIGNALS), "OTLP wire index must cover all three signals")
    json_values: dict[str, dict[str, Any]] = {}
    wire_values: dict[str, dict[str, Any]] = {}
    for signal in SIGNALS:
        index_entry = by_signal[signal]
        request_type, response_type = REQUEST_TYPES[signal]
        require(index_entry["message_type"] == request_type, f"OTLP {signal}: wire request type differs")
        require(index_entry["response_type"] == response_type, f"OTLP {signal}: wire response type differs")
        data = read_hex(OTLP / index_entry["file"])
        require(sha256_bytes(data) == index_entry["sha256"], f"OTLP {signal}: wire digest differs")
        fields = pb.parse(data)
        require(
            b"".join(pb.encode_field(field) for field in fields) == data,
            f"OTLP {signal}: protobuf encoding is not canonical",
        )
        wire_values[signal] = _wire_semantics(signal, data)
        marker_kind = index_entry["marker_kind"]
        marker_value = wire_values[signal]["payload"][{
            "span_name": "name",
            "metric_name": "name",
            "log_body": "body",
        }[marker_kind]]
        if marker_kind == "log_body":
            require(marker_value == {"stringValue": index_entry["marker"]}, f"OTLP {signal}: marker differs")
        else:
            require(marker_value == index_entry["marker"], f"OTLP {signal}: marker differs")

        json_value = load_json(OTLP / "fixtures" / "http-json" / f"{signal}.json")
        validate(json_value, json_schema)
        json_values[signal] = _json_semantics(signal, json_value)
        _assert_same_semantics(wire_values[signal], json_values[signal], signal)
        require(
            _resource_value(wire_values[signal]["resource"], "service.name") == "checkout-api",
            f"OTLP {signal}: service.name must be checkout-api",
        )
        require(
            wire_values[signal]["schema_url"] == "https://opentelemetry.io/schemas/1.25.0",
            f"OTLP {signal}: schema URL differs",
        )
        require(
            wire_values[signal]["scope_schema_url"] == "https://opentelemetry.io/schemas/1.25.0",
            f"OTLP {signal}: scope schema URL differs",
        )

    responses = load_json(OTLP / "fixtures" / "responses.json")
    validate(responses, response_schema)
    required_partial = {
        "traces": "rejectedSpans",
        "metrics": "rejectedDataPoints",
        "logs": "rejectedLogRecords",
    }
    partial_seen: set[str] = set()
    for response in responses["responses"]:
        body = response["body"]
        if not body:
            require(response["id"].endswith("-success"), "OTLP responses: only success responses may be empty")
            continue
        partial = body.get("partialSuccess")
        require(partial is not None, "OTLP responses: non-empty body must be partialSuccess")
        field = required_partial[response["signal"]]
        require(field in partial, f"OTLP responses: {response['signal']} partial success is missing {field}")
        foreign = set(required_partial.values()) - {field}
        require(not (set(partial) & foreign), "OTLP responses: partial success uses a foreign signal field")
        require(int(partial[field]) > 0, "OTLP responses: rejected count must be positive")
        require(partial.get("errorMessage"), "OTLP responses: partial success needs errorMessage")
        partial_seen.add(response["signal"])
    require(partial_seen == set(SIGNALS), "OTLP responses: partial success must cover every signal")
    return len(wire_values), len(responses["responses"])


def verify() -> dict[str, Any]:
    matrix, entries, entry_count = _verify_matrix()
    wire_count, response_count = _verify_fixtures()
    return {
        "matrix_entries": entry_count,
        "wire_signals": wire_count,
        "partial_success_responses": response_count,
        "transports": len({entry["transport"] for entry in entries.values()}),
    }
