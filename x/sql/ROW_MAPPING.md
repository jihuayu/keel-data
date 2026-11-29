# SQL row mapping

Put model declarations in a file such as `models.keel.in`. Import
`x.sql.{sql}` for field annotations. Run the generator from the project root
and compile the resulting `.keel` file with the rest of the package.

```sh
python3 x/sql/derive_sql_row.py src/models.keel.in src/models.keel --keelc keelc
```

Keel 0.2 has a fixed set of built-in derive recipes. The generator reads
typed field metadata from `keelc check --emit-analysis` and emits ordinary
`SqlRowModel` implementations. Keep calls to the generated implementations
outside the declaration input so the compiler can analyze it before generation.

```keel
@derive(Json)
pub struct Payload { pub n: i64 }

pub struct Account {
    @sql(name: "account_id") pub id: i64,
    pub note: Option[String],
}

@derive(SqlRow)
pub struct Model {
    @sql(flatten: true) pub account: Account,
    @sql(json: true) pub detail: Null[Payload],
}
```

Bind `SqlRowMapping[Model]` to the first `sql_row` view or use `bind_header`
with the result's column count and name accessor. Call `decode` on each view
from that same result and `destroy` when finished. PostgreSQL, MySQL, and
SQLite expose this view through their existing `sql_row` methods. A missing
or ambiguous column fails binding. A SQL NULL fails decoding for required
fields and produces an empty `Option` or `Null` for nullable fields.
Text and bytes follow the ownership rules of the driver's row view.

Flattening expands a concrete nested struct into the same header. A JSON
field decodes text, UTF-8 bytes, or PostgreSQL binary jsonb (version 1)
through its type's `from_json(String)` method. `Option` and `Null` can wrap
JSON field types.
