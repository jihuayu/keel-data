# Data-protocol interop contract v0.5.0

The key words MUST, MUST NOT, SHOULD, and MAY are normative. Fixture paths are
relative to this directory. The verifier is the executable interpretation of
this document.

## 1. Versioning and canonical data

- This bundle is version `0.5.0`. A breaking fixture, schema, status mapping, or
  rule change MUST use a new bundle version.
- JSON fixtures MUST be UTF-8 and use the member names defined by their schemas.
  Unknown members are rejected unless a schema explicitly permits them.
- Wire hex MUST contain lowercase hexadecimal bytes with no internal whitespace.
  A trailing newline in a `.hex` file MAY be ignored.
- Canonical JSON means sorted object keys, no insignificant whitespace, literal
  non-ASCII characters, and no NaN or infinity.

## 2. Protobuf wire format

- `protobuf/interop.proto` freezes field numbers and wire types. A released
  field number MUST NOT be reused for another field or type.
- Proto3 scalar fields without `optional` do not expose presence. `optional`
  scalars and message fields do. Presence MUST be represented separately from
  the decoded value so that a present default differs from an absent field.
- A reader MUST accept fields it does not know, including varint, fixed32,
  fixed64, length-delimited, and group wire types. It MUST retain the complete
  unknown slice, including both tags of a group, in original order.
- An unmarshal/marshal cycle MUST preserve every unknown field byte-for-byte.
  Implementations MAY reorder known fields, but the canonical fixtures require
  exact reserialization.
- Schema evolution MUST add fields rather than change existing tags or wire
  types. `EvolutionV1` reading `EvolutionV2` data and `EvolutionV2` reading
  `EvolutionV1` data are both required compatibility directions.
- Malformed tags, truncated values, varint overflow, unexpected end-group tags,
  invalid UTF-8 for string fields, and singular scalar duplication MUST fail
  decoding.

## 3. gRPC calls

- A gRPC message frame is a one-byte compressed flag followed by a four-byte
  big-endian message length. Flag `0` means identity encoding. The default
  maximum message size is 4 MiB.
- `grpc/interop.proto` and `grpc/fixtures/interop.json` freeze unary,
  client-streaming, server-streaming, and bidirectional calls.
- Request headers MUST include `:method: POST`, `:scheme: https`, `:path`,
  `:authority`, an `application/grpc` content type, `te: trailers`, and a valid
  `grpc-timeout` when a deadline is set. Deadline units are hours, minutes,
  seconds, milliseconds, microseconds, and nanoseconds (`HMSmun`).
- A successful call has `grpc-status: 0`. A non-OK remote status MUST be read
  from trailers, including trailers-only responses. A missing `grpc-status` is
  malformed. `grpc-message` is percent-encoded UTF-8.
- The complete status registry is `grpc/status-codes.json`. The status number,
  canonical name, HTTP fallback status, and default retryability MUST match it.
  Unknown status numbers are treated as `UNKNOWN`.
- Client cancellation MUST terminate locally with `CANCELLED` and MUST NOT
  synthesize remote trailers. Deadline expiry MUST not be reported as `OK`.
- Streaming implementations MUST enforce HTTP/2 flow control. A sender MUST
  pause when the next frame exceeds the available stream window, MUST apply
  `WINDOW_UPDATE` increments without exceeding the 31-bit window, and MUST
  resume without dropping or reordering messages.
- Authentication metadata, compression configuration, and arbitrary size
  limits are transport policy outside these fixtures; when changed they MUST
  remain visible in call diagnostics.

## 4. SQL dialect and snapshot format

- `sql/dialects.json` maps ten portable types to PostgreSQL, MySQL, and SQLite.
  A snapshot MUST use the exact rendered native type from that matrix.
- SQLite exact decimals and UTC timestamps use text codecs so the portable type
  remains lossless. MySQL `DATETIME(6)` is interpreted as UTC by the adapter.
- A schema snapshot is canonical JSON with object keys sorted, no whitespace,
  and SHA-256 `snapshot_digest` computed over the snapshot without the digest
  member. Column ordinals MUST be contiguous and ordered.
- A snapshot MUST identify its dialect, server version, database, tables,
  columns, primary keys, uniqueness constraints, indexes, and foreign keys.
  Every constraint column MUST exist, and foreign-key local and target column
  types MUST agree. Primary-key, unique, and index columns MUST use a native
  type that can index the full value without a prefix; MySQL `TEXT`, `BLOB`,
  and `JSON` constraints are rejected in favor of a bounded type such as
  `VARCHAR(320)`.
- Offline typed queries MUST list parameters, referenced reads and writes, and
  every result column with source, portable type, and nullability. `SELECT *`
  is forbidden.
- PostgreSQL uses `$1`-style numbered placeholders. MySQL and SQLite use `?`.
  Placeholder count and parameter order MUST match the typed parameter list.
  Dialects MUST differ only in placeholder syntax for the pinned queries.
- A parameter bound to a column MUST have the same portable type and
  nullability. A result column MUST match its source type. A base-column result
  MUST match the source nullability. Every result from the nullable side of an
  outer join MUST be nullable.
- Schema drift is evaluated against the previous pinned snapshot. Additive
  unreferenced tables, columns, and indexes are accepted. Removal of a
  referenced table or column, any portable or native type change on a referenced
  column, any referenced nullability change, a dialect change, or a snapshot
  identity change is rejected with `table_missing`, `column_missing`,
  `type_changed`, `native_type_changed`, `nullability_changed`,
  `dialect_changed`, or `snapshot_identity_changed`.
- A rejection reasons list MUST identify every affected query and object in the
  canonical ordering used by `verify.py`. Codegen MUST NOT silently adapt a
  drifted query.

## 5. OTLP signals

- `otlp/signal-matrix.json` MUST cover traces, metrics, and logs for
  OTLP/HTTP+protobuf, OTLP/HTTP+JSON, and OTLP/gRPC+protobuf.
- OTLP/HTTP uses `POST` to `/v1/traces`, `/v1/metrics`, or `/v1/logs` and
  `application/x-protobuf` or `application/json`. Success is HTTP 200. The
  response body uses the request encoding.
- OTLP/gRPC uses `TraceService/Export`, `MetricsService/Export`, or
  `LogsService/Export`, `application/grpc`, and status `0` for success.
- HTTP 429/502/503/504 and gRPC `RESOURCE_EXHAUSTED`/`UNAVAILABLE` are retryable.
  Other relevant HTTP 4xx and gRPC statuses are terminal by default. Retries
  honor `Retry-After`, otherwise use full-jitter exponential backoff, and are
  bounded by attempts and maximum delay.
- Partial success remains transport success. It carries only the signal-specific
  field: `rejectedSpans`, `rejectedDataPoints`, or `rejectedLogRecords`.
  A positive rejection count requires a non-empty `errorMessage`.
- The canonical protobuf requests and HTTP JSON requests MUST describe the same
  resource, scope, schema URL, and signal identity. Their SHA-256 and semantic
  markers are pinned in `otlp/fixtures/wire/index.json`.
- Backend queryability is part of production acceptance, but this offline
  contract only proves request bytes, endpoints, statuses, and partial/retry
  semantics.

## 6. Prometheus Remote Write

- The request is a Snappy-compressed `prometheus.WriteRequest` protobuf sent by
  `POST`, with `Content-Encoding: snappy`,
  `Content-Type: application/x-protobuf`, and
  `X-Prometheus-Remote-Write-Version: 0.1.0`.
- HTTP 200 and 204 are success. Every requested series MUST have exactly one
  non-empty `__name__`. Label names match `[A-Za-z_][A-Za-z0-9_]*`; metric names
  in `__name__` also allow `:`. Duplicate names are rejected.
- Time-series labels MUST be sorted lexicographically by name. Full time series
  MUST be sorted by their label tuples. Exemplar labels follow the same rules
  except they do not require `__name__`.
- A batch MUST respect configured sample and byte limits. A 413 response
  requires splitting the batch and MUST NOT retry the same oversized body.
- Remote Write 429/500/502/503/504 are retryable. 4xx statuses other than 429,
  and 501, are terminal unless the contract explicitly says otherwise. A 429
  halves in-flight concurrency down to the minimum. A 503 retains concurrency.
- A full local queue fails fast without sending. Retry delays honor
  `Retry-After`, otherwise use full jitter over exponential backoff, and never
  exceed the configured attempt, delay, or Retry-After caps.
- The canonical fixture pins the uncompressed protobuf, the canonical Snappy
  literal block, both SHA-256 values, samples, exemplars, and metric metadata.

## 7. Conformance and change control

- `verify.py` MUST pass without network access, a protobuf compiler, a SQL
  server, a telemetry collector, or non-stdlib Python packages.
- Every schema is Draft 2020-12. The bundled validator intentionally supports a
  strict subset and rejects unsupported schema keywords.
- Protocol fixtures are immutable evidence. Updating a status mapping, field
  number, SQL type, endpoint, label rule, or retry class requires updating the
  normative rule, schema, fixture, and verifier together.
