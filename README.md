# kovar-data

Standalone database, cache, and messaging packages for the [Kovar](https://github.com/jihuayu/kovar) programming language.

All packages depend strictly on public `std.*` APIs (zero `std.internal` imports and zero Kovar source-tree dependency).

## Packages

| Package | Description |
| :--- | :--- |
| `x.sql` | Parameterized SQL rewriting, URI/DSN parsing, retry/backoff policies, and generic connection pooling (`SqlConnPool`) |
| `x.sqlite` | SQLite client with prepared statements, transactions, online backups, incremental BLOB I/O, and reader/writer pools |
| `x.pg` | PostgreSQL wire-protocol client and pool with TLS, prepared statements, pipelined batches, `COPY`, and `LISTEN`/`NOTIFY` |
| `x.mysql` | MySQL wire-protocol client and pool with TLS, prepared statements, streaming results, RSA authentication, and zlib/zstd compression |
| `x.redis` | Redis RESP2/RESP3 client and pool with TLS, pipelining, Pub/Sub, Cluster and Sentinel discovery, Lua script caching, and cursor-based scans |
| `x.kafka` | Kafka producer and consumer-group client with broker discovery and record-batch compression |
| `x.s3` | S3-compatible object client with SigV4 request and presigned-URL signing, TLS, listings, and multipart uploads |
| `x.nats` | NATS Core client with authentication, queue subscriptions, and request/reply |
| `x.amqp` | AMQP 0-9-1 client with channels, delivery reassembly, heartbeats, and consumer cancellation |
| `x.docker` | Docker Engine API client (`unix://`, `tcp://`, `http://`, `https://`) with `X-Registry-Auth`, containers, 8-byte multiplexed log/exec demuxing, streaming image pulls, volumes, networks, and daemon events |

## Session time zones

MySQL renders `TIMESTAMP` values in the session time zone. On a fresh or reset
connection, call `set_time_zone_offset(offset_seconds)` or
`with_time_zone_offset(offset_seconds)` before scanning `TIMESTAMP` values.
Either helper updates the server session and records the offset on subsequent
result sets. Typed `TIMESTAMP` scans return `ScanErr.UnknownTimeZone` until
the offset is set. The scanner treats `DATETIME` values as UTC wall-clock times.

## Requirements

- An installed `kovar` toolchain (`>= 0.3.0`) providing the standard library and native runtime (`libkovar_rt`).
- On macOS or Linux, a C compiler (`cc`/`clang`/`gcc`) and a system SQLite 3 shared library (`libsqlite3`). `x/sqlite` compiles its self-contained C bridge via `x/sqlite/build.kova` and loads `libsqlite3` dynamically at runtime.
- Optional shared libraries for Kafka record-batch codecs (`zlib`, `lz4`, `zstd`) are probed dynamically when available.

## Building & Running Tests

Run the full standalone verification suite from the repository root:

```sh
KOVAR_BIN=/path/to/kovar ./scripts/test.sh
```

Omit `KOVAR_BIN` to use `kovar` from `PATH`. The runner builds the `x/sql` and
`x/sqlite` native archives, runs 21 fixtures covering SQL types and scanning,
connection pools, SQLite, PostgreSQL, MySQL protocol and compression, Redis
Cluster/Sentinel/scripting/scans, Kafka, S3, NATS, AMQP, and Docker, and asserts zero
`std.internal` or `kovar/runtime/` header references.

To build or run `x/sqlite` individually:

```sh
kovar build x/sqlite -o libsqlite.a
kovar run tests/fixtures/x_sqlite_demo.kova
```
