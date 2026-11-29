# Offline schema snapshots

Pass a confined `std.fs.OsFs` and the ordered up-migration paths to
`build_sql_schema`. The builder reads those local files and applies their
DDL to an in-memory catalog. The order you supply is the migration order.

```keel
let files = ["001_accounts.sql", "002_preferences.sql"]
let schema = try build_sql_schema(fs, files[0..2], 1_048_576, MigrateDialect.Postgres)
defer schema.destroy()
try schema.save(fs, SQL_SCHEMA_FILENAME)
```

`SqlSchema.load(fs, SQL_SCHEMA_FILENAME, max_bytes)` reads the versioned
`keel.sql-schema.json` file. The JSON preserves table and column order and
includes column names and their declared nullability.

The builder covers concrete `CREATE TABLE` declarations, column additions,
drops and renames, table renames and drops, and `SET/DROP NOT NULL`. It
recognizes primary keys and accounts for SQLite rowid tables that permit NULL
in some primary keys. Basic index and schema declarations are accepted
because they leave table column metadata intact. Use DDL-only up files and
explicit column definitions. Unsupported statements, such as
`CREATE TABLE AS SELECT`, fail snapshot generation.
