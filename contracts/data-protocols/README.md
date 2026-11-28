# Keel data-protocol contracts v0.5.0

This standalone module pins the interoperability boundary between the Keel data
packages and independent Protobuf, gRPC, SQL, OpenTelemetry, and Prometheus
implementations. It contains JSON Schemas, canonical wire and JSON fixtures,
normative rules, and a runnable verifier. It has no third-party Python or
network dependency and does not import the Keel runtime.

## Verify

```sh
python3 contracts/data-protocols/verify.py
# or
contracts/data-protocols/run_tests.sh
```

Useful scoped commands:

```sh
python3 contracts/data-protocols/verify.py --domain protobuf
python3 contracts/data-protocols/verify.py --json
```

The complete run validates 15 JSON Schemas and all five protocol groups:

- Protobuf presence, unknown-field preservation, and schema evolution.
- gRPC unary and streaming calls, trailers/status, deadlines, cancellation,
  and flow-control backpressure.
- PostgreSQL, MySQL, and SQLite schema snapshots, typed queries, nullability,
  and schema-drift decisions.
- OTLP/HTTP JSON, OTLP/HTTP protobuf, and OTLP/gRPC traces, metrics, and logs.
- Prometheus Remote Write Snappy payloads, labels, retry, and overload rules.

## Layout

| Path | Contents |
| --- | --- |
| `CONTRACT.md` | Normative cross-domain requirements |
| `schemas/` | Draft 2020-12 JSON Schemas for every fixture family |
| `protobuf/` | Frozen `.proto`, presence/evolution/unknown-field fixtures |
| `grpc/` | Status registry and unary/streaming/backpressure fixtures |
| `sql/` | Dialect matrix, three snapshots, typed queries, drift cases |
| `otlp/` | OTLP signal matrix, JSON requests, protobuf wire, responses |
| `promrw/` | Remote Write contract, Snappy payload, labels, retry cases |
| `verifylib/` | Stdlib schema, protobuf, and Snappy validators |

All hexadecimal fixtures are lowercase, contain no internal whitespace, and
represent bytes exactly. A trailing newline in a `.hex` file is ignored.

## Change control

Field numbers and wire types never change within a pinned Protobuf message. SQL
snapshot digests, SQL text, parameter order, result nullability, OTLP endpoints,
and PromRW headers are contract data, not implementation suggestions. A change
to any of them requires a new fixture version and a corresponding verifier
update. The v0.5.0 bundle is intentionally versioned independently from package
implementation progress.

See `CONTRACT.md` for the normative rules.
