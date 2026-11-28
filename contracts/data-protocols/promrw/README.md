# Prometheus Remote Write

The v0.1.0 request is a Snappy-compressed `prometheus.WriteRequest` protobuf sent
with `POST` and these required headers:

- `Content-Encoding: snappy`
- `Content-Type: application/x-protobuf`
- `X-Prometheus-Remote-Write-Version: 0.1.0`

HTTP 200 and 204 are success. A 413 means the batch must be split; it is not
retried unchanged. HTTP 429/500/502/503/504 are retryable. Other 4xx responses
are terminal. Retries honor `Retry-After`, otherwise use full-jitter exponential
backoff, and are bounded by attempt and elapsed-time limits. A 429 halves the
in-flight concurrency down to the configured minimum. A 503 holds that
concurrency and retries. A full local queue fails fast without sending.

Time-series labels are lexicographically ordered by name and contain exactly one
non-empty `__name__`. Label names match `[A-Za-z_][A-Za-z0-9_]*`; metric names
also allow `:`. Duplicate names are rejected. Time series are ordered by their
full label tuple. Exemplar labels follow the same name and ordering rules but do
not require `__name__`.

`fixtures/write-request.json` pins the uncompressed protobuf, its canonical
Snappy literal block, both SHA-256 digests, samples, exemplars, and metric
metadata. `fixtures/retry-cases.json` drives deterministic retry and overload
decisions.
