# keel-data

Standalone database, cache, and messaging packages for the [Keel](https://github.com/jihuayu/keel) programming language.

All packages depend strictly on public `std.*` APIs (zero `std.internal` imports and zero Keel source-tree dependency).

## Packages

| Package | Description |
| :--- | :--- |
| `x.sql` | Parameterized SQL rewriting, URI/DSN parsing, retry/backoff policies, and generic connection pooling (`SqlConnPool`) |
| `x.sqlite` | SQLite client with prepared statements, transactions, online backups, incremental BLOB I/O, and reader/writer pools |
| `x.pg` | PostgreSQL wire-protocol client and pool with TLS, prepared statements, pipelined batches, `COPY`, and `LISTEN`/`NOTIFY` |
| `x.mysql` | MySQL wire-protocol client and pool with TLS, prepared statements, and streaming result sets |
| `x.redis` | Redis RESP2/RESP3 client and pool with TLS, pipelining, and Pub/Sub |
| `x.kafka` | Kafka producer and consumer-group client with broker discovery and record-batch compression |

## Requirements

- An installed `keelc` toolchain (`>= 0.2.0`) providing the standard library and native runtime (`libkeel_rt`).
- On macOS or Linux, a C compiler (`cc`/`clang`/`gcc`) and a system SQLite 3 shared library (`libsqlite3`). `x/sqlite` compiles its self-contained C bridge via `x/sqlite/build.keel` and loads `libsqlite3` dynamically at runtime.
- Optional shared libraries for Kafka record-batch codecs (`zlib`, `lz4`, `zstd`) are probed dynamically when available.

## Building & Running Tests

Run the full standalone verification suite from the repository root:

```sh
KEELC=/path/to/keelc ./scripts/test.sh
```

Omit `KEELC` to use `keelc` from `PATH`. The runner builds the `x/sqlite` native C archive via `build.keel`, runs all 11 package and mock-server test suites (including `SqlConnPool`, driver pools, SQLite, PostgreSQL, MySQL, Redis, and Kafka), and asserts zero `std.internal` or `keel/runtime/` header references.

To build or run `x/sqlite` individually:

```sh
keelc build x/sqlite -o libsqlite.a
keelc run tests/fixtures/x_sqlite_demo.keel
```
