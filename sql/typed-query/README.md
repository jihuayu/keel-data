# Offline SQL typed-query verifier

This directory is a standalone, standard-library-only verifier for the frozen
`contracts/data-protocols/sql/` contract. It does not import `verifylib`, does
not need a database server, and reads the contract fixtures as immutable
evidence.

## Verify

```sh
python3 sql/typed-query/verify.py
python3 sql/typed-query/verify.py --json
bash tests/v2/161/run_tests.sh
```

The default contract root is `contracts/data-protocols`. Pass
`--contracts <path>` to use that directory, its `sql/` directory, or a
repository root explicitly.

## What is checked

- Snapshot JSON is parsed with unique object keys and no `NaN`/`Infinity`.
- `snapshot_digest` is the lowercase SHA-256 of compact UTF-8 JSON with sorted
  keys, literal non-ASCII, and the digest member removed.
- Table order is preserved and column ordinals are contiguous and ordered for
  pinned snapshots.
- Every portable type renders exactly to the PostgreSQL, MySQL, and SQLite
  native type in `dialects.json`.
- PostgreSQL binds `numeric`, `uuid`, `jsonb`, and `timestamptz`; MySQL
  `DATETIME(6)` converts to and from UTC; SQLite stores exact decimals and UTC
  timestamps as lossless text.
- Every query has an explicit projection, explicit read/write/reference lists,
  exact parameter order and placeholder count, and result types/nullability
  derived from its source columns.
- Results sourced from the null-extended side of an outer join are nullable even
  when the base column is `NOT NULL`.
- Drift compares only query-referenced objects. Additive unreferenced tables,
  columns, and indexes are accepted; referenced removal, type, native type,
  nullability, dialect, or snapshot-identity changes are rejected with
  deterministically ordered query/object reasons.

## Python API

Add `sql/typed-query` to `sys.path` and import `typed_query`:

```python
from typed_query import (
    check_drift,
    load_dialect_matrix,
    load_query_matrix,
    load_snapshots,
    mutated_snapshot,
    parse_snapshot,
    verify_contract,
)
```

`parse_snapshot` / `verify_snapshot` enforce the pinned contract. Drift
candidates use the stricter-digest but looser shape path so a referenced-column
removal is reported as `column_missing` instead of failing early on the ordinal
gap it creates. `check_drift` still verifies the base snapshot fully and both
snapshot digests.

The JSON codec encodes Python strings as JSON string scalars. To bind an
already serialized JSON document, pass its text or UTF-8 bytes to `encode`
with `serialized_json=True`. This also supports the JSON document `null`.
With the default options, Python `None` denotes SQL NULL for nullable values.
