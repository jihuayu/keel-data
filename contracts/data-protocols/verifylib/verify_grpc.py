from __future__ import annotations

import math
import re
import urllib.parse
from typing import Any

from . import protobuf as pb
from .schema import assert_supported, validate
from .util import ContractError, ROOT, load_json, require


FIXTURES = ROOT / "grpc" / "fixtures"
INTEROP = FIXTURES / "interop.json"
STATUSES = ROOT / "grpc" / "status-codes.json"
INTEROP_SCHEMA = ROOT / "schemas" / "grpc-interop.v1.schema.json"
STATUS_SCHEMA = ROOT / "schemas" / "grpc-status-codes.v1.schema.json"

EXPECTED_STATUS = [
    (0, "OK", 200, False),
    (1, "CANCELLED", 499, False),
    (2, "UNKNOWN", 500, False),
    (3, "INVALID_ARGUMENT", 400, False),
    (4, "DEADLINE_EXCEEDED", 504, False),
    (5, "NOT_FOUND", 404, False),
    (6, "ALREADY_EXISTS", 409, False),
    (7, "PERMISSION_DENIED", 403, False),
    (8, "RESOURCE_EXHAUSTED", 429, True),
    (9, "FAILED_PRECONDITION", 400, False),
    (10, "ABORTED", 409, False),
    (11, "OUT_OF_RANGE", 400, False),
    (12, "UNIMPLEMENTED", 501, False),
    (13, "INTERNAL", 500, False),
    (14, "UNAVAILABLE", 503, True),
    (15, "DATA_LOSS", 500, False),
    (16, "UNAUTHENTICATED", 401, False),
]

_DEADLINE_NS = {
    "H": 3_600_000_000_000,
    "M": 60_000_000_000,
    "S": 1_000_000_000,
    "m": 1_000_000,
    "u": 1_000,
    "n": 1,
}

HTTP2_CANCEL = 8
GRPC_CANCELLED = 1


def _status_registry() -> tuple[dict[int, dict[str, Any]], int]:
    fixture = load_json(STATUSES)
    validate(fixture, load_json(STATUS_SCHEMA))
    actual = [
        (entry["code"], entry["name"], entry["http_status"], entry["retryable"])
        for entry in fixture["codes"]
    ]
    require(actual == EXPECTED_STATUS, "gRPC status registry differs from the pinned mapping")
    return {entry["code"]: entry for entry in fixture["codes"]}, len(actual)


def _deadline_ms(wire: str) -> int:
    match = re.fullmatch(r"([0-9]+)([HMSmun])", wire)
    if match is None:
        raise ContractError(f"gRPC deadline {wire!r} is malformed")
    value = int(match.group(1))
    nanoseconds = value * _DEADLINE_NS[match.group(2)]
    return max(1, math.ceil(nanoseconds / 1_000_000))


def _check_message(message: dict[str, Any], direction: str, label: str) -> int:
    frame = bytes.fromhex(message["frame_hex"])
    payload = bytes.fromhex(message["payload_hex"])
    require(len(frame) >= 5, f"{label}: gRPC frame is shorter than its prefix")
    flag = frame[0]
    length = int.from_bytes(frame[1:5], "big")
    require(message["compressed"] is False, f"{label}: only uncompressed frames are pinned")
    require(flag == 0, f"{label}: compressed flag is {flag}, expected identity (0)")
    require(length == len(payload), f"{label}: frame length {length} != payload length {len(payload)}")
    require(frame[5:] == payload, f"{label}: frame payload differs from payload_hex")
    require(length <= 4 * 1024 * 1024, f"{label}: message exceeds the 4 MiB default limit")

    fields = pb.parse(payload)
    text = pb.one(fields, 1, 2)
    require(text is not None, f"{label}: missing text field")
    require(bool(text.value), f"{label}: text field must not be empty")
    sequence = pb.one(fields, 2, 0)
    require(sequence is not None, f"{label}: missing sequence field")
    pb.decode_uint32(sequence.value)
    if direction == "client":
        payload_field = pb.one(fields, 3, 2)
        if payload_field is not None:
            require(isinstance(payload_field.value, bytes), f"{label}: invalid payload field")
    else:
        delivered = pb.one(fields, 3, 0)
        require(delivered is not None, f"{label}: missing delivered field")
        pb.decode_uint64(delivered.value)
    return len(frame)


def _header_map(headers: list[dict[str, str]], label: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for header in headers:
        name = header["name"].lower()
        require(name not in out, f"{label}: duplicate request header {name}")
        out[name] = header["value"]
    require(out.get(":method") == "POST", f"{label}: :method must be POST")
    require(out.get(":scheme") == "https", f"{label}: :scheme must be https")
    require(out.get(":authority"), f"{label}: :authority is required")
    require(
        out.get("content-type", "").startswith("application/grpc"),
        f"{label}: content-type must be application/grpc",
    )
    require(out.get("te") == "trailers", f"{label}: te header must be exactly trailers")
    return out


def _decode_grpc_message(value: str, label: str) -> str:
    try:
        decoded = urllib.parse.unquote_to_bytes(value).decode("utf-8")
    except UnicodeDecodeError as error:
        raise ContractError(f"{label}: grpc-message is not valid UTF-8 after percent-decoding") from error
    require(not any(ord(char) < 0x20 and char != "\t" for char in decoded), f"{label}: grpc-message contains controls")
    return decoded


def _check_scenario(
    scenario: dict[str, Any],
    statuses: dict[int, dict[str, Any]],
    frame_lengths: dict[str, list[int]],
) -> None:
    label = f"gRPC {scenario['id']}"
    headers = _header_map(scenario["request_headers"], label)
    require(headers.get(":path") == scenario["method"], f"{label}: :path differs from method")
    require(
        headers.get("grpc-timeout") == scenario["deadline"]["wire"],
        f"{label}: grpc-timeout differs from deadline.wire",
    )
    require(
        _deadline_ms(scenario["deadline"]["wire"]) == scenario["deadline"]["milliseconds"],
        f"{label}: deadline wire value and milliseconds differ",
    )

    client_lengths = [
        _check_message(message, "client", f"{label} request {index}")
        for index, message in enumerate(scenario["client_messages"])
    ]
    server_lengths = [
        _check_message(message, "server", f"{label} response {index}")
        for index, message in enumerate(scenario["server_messages"])
    ]
    frame_lengths[scenario["id"]] = server_lengths

    kind = scenario["kind"]
    expected = scenario["expected"]
    if kind in {"unary", "server_streaming"}:
        require(len(client_lengths) == 1, f"{label}: {kind} requires exactly one request message")
    if kind in {"unary", "client_streaming"}:
        if expected["outcome"] == "complete":
            require(len(server_lengths) == 1, f"{label}: {kind} requires exactly one response message")
    if kind in {"server_streaming", "bidi_streaming"} and expected["outcome"] == "complete":
        require(len(server_lengths) >= 2, f"{label}: streaming fixture must contain multiple responses")

    seen_client: list[int] = []
    seen_server: list[int] = []
    half_close = 0
    headers_seen = 0
    trailers_seen = 0
    trailers_only = 0
    trailer_status: int | None = None
    reset_code: int | None = None
    deadline_event = False

    for event in scenario["events"]:
        direction = event["direction"]
        event_type = event["type"]
        if event_type == "message":
            index = event["message_index"]
            if direction == "client":
                require(index == len(seen_client), f"{label}: client messages must be emitted in order")
                require(index < len(client_lengths), f"{label}: client message index out of range")
                seen_client.append(index)
            else:
                require(index == len(seen_server), f"{label}: server messages must be emitted in order")
                require(index < len(server_lengths), f"{label}: server message index out of range")
                seen_server.append(index)
        elif event_type == "half_close":
            require(direction == "client", f"{label}: only the client half-closes its request")
            half_close += 1
        elif event_type == "headers":
            require(direction == "server", f"{label}: response headers come from the server")
            require(trailers_only == 0, f"{label}: headers cannot follow trailers-only")
            require(event["http_status"] == 200, f"{label}: response :status must be 200")
            headers_seen += 1
        elif event_type in {"trailers", "trailers_only"}:
            require(direction == "server", f"{label}: trailers come from the server")
            status = event["grpc_status"]
            require(status in statuses, f"{label}: trailer grpc-status is not a known code")
            require(trailer_status is None, f"{label}: duplicate trailer status")
            trailer_status = status
            if event_type == "trailers":
                trailers_seen += 1
            else:
                trailers_only += 1
                require(not seen_server, f"{label}: trailers-only cannot follow a response message")
            if "grpc_message" in event:
                _decode_grpc_message(event["grpc_message"], label)
        elif event_type == "reset":
            require(direction == "client", f"{label}: client reset must be outbound")
            require(reset_code is None, f"{label}: duplicate reset event")
            reset_code = event["error_code"]
        elif event_type == "deadline_expired":
            deadline_event = True
        else:
            raise ContractError(f"{label}: unsupported event type {event_type}")

    require(seen_client == list(range(len(client_lengths))), f"{label}: not every request message was emitted")
    require(seen_server == list(range(len(server_lengths))), f"{label}: not every response message was emitted")
    early_stop = expected["outcome"] in {"deadline_exceeded", "cancelled"}
    require(
        half_close == 1 or (kind == "bidi_streaming" and early_stop),
        f"{label}: missing request half-close",
    )
    require(headers_seen + trailers_only == 1, f"{label}: expected exactly one response header block")
    require(trailers_seen + trailers_only <= 1, f"{label}: expected at most one trailer block")

    status = statuses[expected["status_code"]]
    require(len(server_lengths) == expected["response_message_count"], f"{label}: response count differs")
    if expected["status_source"] == "remote":
        require(trailers_seen + trailers_only == 1, f"{label}: remote status requires trailers")
        require(trailer_status == expected["status_code"], f"{label}: trailer status differs from expected")
        require(expected["status_code"] == 0 or expected["outcome"] != "complete", f"{label}: non-OK status marked complete")
        require(reset_code is None, f"{label}: remote status cannot also carry a client reset")
    else:
        require(trailers_seen == 0 and trailers_only == 0, f"{label}: local status must not invent trailers")
        require(
            expected["status_code"] == GRPC_CANCELLED,
            f"{label}: local status must be CANCELLED ({GRPC_CANCELLED})",
        )
        require(
            reset_code == HTTP2_CANCEL,
            f"{label}: client cancellation must use HTTP/2 CANCEL ({HTTP2_CANCEL})",
        )
    require(
        expected["trailers_received"] == (expected["status_source"] == "remote"),
        f"{label}: trailers_received is inconsistent with status_source",
    )

    outcome_status = {
        "complete": 0,
        "remote_error": expected["status_code"],
        "deadline_exceeded": 4,
        "cancelled": GRPC_CANCELLED,
    }[expected["outcome"]]
    require(outcome_status == expected["status_code"], f"{label}: outcome/status mismatch")
    if expected["outcome"] == "deadline_exceeded":
        require(deadline_event, f"{label}: DEADLINE_EXCEEDED requires a deadline event")
    else:
        require(not deadline_event, f"{label}: unexpected deadline event")
    if expected["outcome"] == "cancelled":
        require(status["name"] == "CANCELLED", f"{label}: cancellation must map to CANCELLED")
        require(reset_code == HTTP2_CANCEL, f"{label}: cancellation must use HTTP/2 CANCEL")
    require(status["name"] != "OK" or expected["outcome"] == "complete", f"{label}: OK status used for failure")


def _check_flow_control(scenario: dict[str, Any], frame_lengths: list[int]) -> None:
    flow = scenario["flow_control"]
    window = flow["initial_window"]
    sent: set[int] = set()
    next_message = 0
    saw_pause = False
    saw_update = False
    saw_resume = False
    for step in flow["steps"]:
        action = step["action"]
        if action == "send":
            index = step["message"]
            require(index < len(frame_lengths), "gRPC backpressure: message index out of range")
            require(index == next_message, "gRPC backpressure: messages must be sent in order")
            require(index not in sent, "gRPC backpressure: message sent twice")
            cost = frame_lengths[index]
            require(window >= cost, f"gRPC backpressure: send {index} exceeds window {window} by {cost - window}")
            window -= cost
            require(window == step["window_after"], "gRPC backpressure: window_after mismatch")
            sent.add(index)
            next_message += 1
        elif action == "pause":
            next_index = step["next_message"]
            require(next_index < len(frame_lengths), "gRPC backpressure: paused message index out of range")
            require(next_index == next_message, "gRPC backpressure: pause must refer to the next message")
            require(step["available_window"] == window, "gRPC backpressure: pause window mismatch")
            require(step["required_window"] == frame_lengths[next_index], "gRPC backpressure: required window mismatch")
            require(window < step["required_window"], "gRPC backpressure: paused without insufficient window")
            saw_pause = True
        elif action == "window_update":
            window += step["increment"]
            require(window == step["window_after"], "gRPC backpressure: WINDOW_UPDATE arithmetic mismatch")
            require(window <= (1 << 31) - 1, "gRPC backpressure: stream window overflow")
            saw_update = True
        elif action == "resume":
            saw_resume = True
        else:
            raise ContractError(f"gRPC backpressure: unsupported action {action}")
    require(saw_pause and saw_update and saw_resume, "gRPC backpressure: incomplete pause/update/resume sequence")
    require(sent == set(range(len(frame_lengths))), "gRPC backpressure: not every response was eventually sent")


def verify() -> dict[str, int]:
    interop_schema = load_json(INTEROP_SCHEMA)
    status_schema = load_json(STATUS_SCHEMA)
    assert_supported(interop_schema)
    assert_supported(status_schema)
    statuses, status_count = _status_registry()
    fixture = load_json(INTEROP)
    validate(fixture, interop_schema)
    frame_lengths: dict[str, list[int]] = {}
    for scenario in fixture["scenarios"]:
        _check_scenario(scenario, statuses, frame_lengths)
    require(len(frame_lengths) == 7, "gRPC fixture must contain seven distinct scenarios")
    require(
        any("flow_control" in scenario for scenario in fixture["scenarios"]),
        "gRPC fixture must pin backpressure",
    )
    for scenario in fixture["scenarios"]:
        if "flow_control" in scenario:
            _check_flow_control(scenario, frame_lengths[scenario["id"]])
    return {"status_codes": status_count, "scenarios": len(fixture["scenarios"])}
