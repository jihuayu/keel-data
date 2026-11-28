# keel-data

Database and messaging packages for Keel.

| Package | Provides |
| --- | --- |
| `x.sql` | SQL parameter rewriting, URI parsing, retry policies, and generic connection pools |
| `x.sqlite` | SQLite queries, prepared statements, transactions, backups, incremental BLOBs, and reader/writer pools |
| `x.pg` | PostgreSQL client and pool with TLS, prepared statements, COPY, and notifications |
| `x.mysql` | MySQL client and pool with TLS, prepared statements, and streaming results |
| `x.redis` | Redis client and pool with RESP, TLS, and pipelining |
| `x.kafka` | Kafka producer and consumer groups with broker discovery and record-batch compression |

## Requirements

Use a Keel toolchain with the public arena, bytes, text, and synchronization
APIs. It needs to include the standard library and native runtime. On macOS
or Linux, install a C compiler and a shared SQLite 3 library. The SQLite
package compiles its C bridge through `x/sqlite/build.keel` and loads SQLite
at runtime. Kafka's gzip, LZ4, and Zstandard codecs use shared libraries
when available.

## Tests

Run the suite from the repository root.

```sh
KEELC=/path/to/keelc ./scripts/test.sh
```

Omit `KEELC` to use `keelc` from `PATH`. The Bash runner builds the SQLite
native archive and runs all 11 fixtures, including the SQL pools and the
loopback mock-server tests for PostgreSQL, MySQL, Redis, and Kafka.

Use these commands to build the SQLite library or run its demo individually.

```sh
keelc build x/sqlite -o libsqlite.a
keelc run tests/fixtures/x_sqlite_demo.keel
```
