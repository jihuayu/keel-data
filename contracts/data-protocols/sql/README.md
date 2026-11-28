# SQL dialect and snapshot contracts

The offline typed-query contract has three independent inputs:

1. A pinned schema snapshot for each target dialect.
2. A portable type mapping shared by PostgreSQL, MySQL, and SQLite.
3. A typed-query matrix with exact SQL, parameter order, result types, and
   nullability.

Snapshots are canonical JSON. `snapshot_digest` is the lowercase SHA-256 of the
UTF-8 JSON from which the digest member has been removed, with object keys
sorted, no whitespace, and literal non-ASCII characters. Table order and column
order are semantic; the verifier requires contiguous column ordinals.

SQLite stores exact decimals and UTC timestamps as text so that the portable
type remains lossless. MySQL `DATETIME(6)` has no zone, so the adapter converts
to and from UTC. PostgreSQL uses native `numeric`, `uuid`, `jsonb`, and
`timestamptz`.

Every query lists its referenced columns explicitly. `SELECT *` is forbidden.
An outer join widens every right-side result column to nullable even when the
base column is `NOT NULL`.

`fixtures/drift-cases.json` mutates the PostgreSQL snapshot and requires a
deterministic accept/reject decision. Additive changes to unreferenced objects,
indexes, and unrelated columns are accepted. A referenced table or column
removal, portable-type change, native-type change, nullability change, dialect
change, or snapshot identity change is rejected. Rejection reasons identify the
affected query and object.
