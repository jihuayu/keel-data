# OTLP signal matrix

The matrix pins OTLP over HTTP (`protobuf` and `json` encodings) and OTLP over
gRPC for traces, metrics, and logs.

| Signal | HTTP path | gRPC method |
| --- | --- | --- |
| Traces | `/v1/traces` | `opentelemetry.proto.collector.trace.v1.TraceService/Export` |
| Metrics | `/v1/metrics` | `opentelemetry.proto.collector.metrics.v1.MetricsService/Export` |
| Logs | `/v1/logs` | `opentelemetry.proto.collector.logs.v1.LogsService/Export` |

OTLP/HTTP uses `POST`, `application/x-protobuf` or `application/json`, and a
200 response for success. OTLP/gRPC uses protobuf messages, `application/grpc`,
and `grpc-status: 0` for success. The HTTP response encoding matches the request
encoding.

Partial success is still a successful transport result. Traces report
`rejectedSpans`, metrics `rejectedDataPoints`, and logs `rejectedLogRecords`.
Every nonzero rejected count carries a non-empty `errorMessage`.

Retries are bounded and apply only to HTTP 429/502/503/504 or gRPC
`RESOURCE_EXHAUSTED`/`UNAVAILABLE`. A caller honors `Retry-After` when present,
uses full-jitter exponential backoff otherwise, and caps attempts.

The `fixtures/wire/*.hex` files are protobuf messages, not OTLP/JSON. Each file's
SHA-256 is pinned in `fixtures/wire/index.json`; the corresponding
`fixtures/http-json/*.json` files carry the same resource, scope, and signal
identity.
