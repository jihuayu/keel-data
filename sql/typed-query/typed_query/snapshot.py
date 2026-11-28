"""Canonical snapshot digests, ordering, bindings, and constraint checks."""

from __future__ import annotations

import copy
from hashlib import sha256
from pathlib import Path
import re
from typing import Any

from ._json import (
    ContractError,
    array,
    canonical_json,
    envelope,
    fields,
    identifier,
    load_json,
    parse_json,
    require,
)
from .bindings import DialectMatrix, load_default_dialect_matrix, portable_kind


Snapshot = dict[str, Any]
SNAPSHOT_SCHEMA = "keel.sql.snapshot.v1"
SNAPSHOTS_SCHEMA = "keel.sql.snapshots.v1"
SNAPSHOT_FIELDS = (
    "schema",
    "dialect",
    "server_version",
    "database",
    "snapshot_digest",
    "tables",
)
TABLE_FIELDS = ("name", "primary_key", "unique", "indexes", "foreign_keys", "columns")
COLUMN_FIELDS = (
    "name",
    "ordinal",
    "type",
    "native_type",
    "nullable",
    "default_sql",
    "generated",
)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_SERVER_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,2}")
_MYSQL_PREFIX_REQUIRED = re.compile(r"(?:(?:TINY|MEDIUM|LONG)?(?:TEXT|BLOB)|JSON)\b", re.I)


def snapshot_digest(snapshot: dict[str, Any]) -> str:
    """Return the sha256-prefixed canonical digest of a snapshot body."""

    require(isinstance(snapshot, dict), "snapshot: expected an object")
    body = {key: value for key, value in snapshot.items() if key != "snapshot_digest"}
    return "sha256:" + sha256(canonical_json(body)).hexdigest()


def verify_snapshot_digest(snapshot: dict[str, Any]) -> str:
    require(isinstance(snapshot, dict), "snapshot: expected an object")
    expected = snapshot.get("snapshot_digest")
    require(
        isinstance(expected, str) and _DIGEST.fullmatch(expected) is not None,
        "snapshot_digest must be lowercase sha256:<64 hex>",
    )
    actual = snapshot_digest(snapshot)
    require(
        expected == actual,
        f"snapshot_digest does not match canonical JSON: expected {actual}, found {expected}",
    )
    return actual


def refresh_snapshot_digest(snapshot: dict[str, Any]) -> str:
    digest = snapshot_digest(snapshot)
    snapshot["snapshot_digest"] = digest
    return digest


def snapshot_identity(snapshot: dict[str, Any]) -> tuple[str, str, str]:
    """Return identity fields that are not relational schema content or dialect."""

    return (
        snapshot["schema"],
        snapshot["server_version"],
        snapshot["database"],
    )


def _source_document(source: Any, label: str) -> Any:
    if isinstance(source, dict):
        return copy.deepcopy(source)
    if isinstance(source, Path):
        return load_json(source)
    if isinstance(source, (str, bytes)):
        try:
            return parse_json(source)
        except ContractError as error:
            if isinstance(source, str) and Path(source).is_file():
                return load_json(source)
            raise ContractError(f"{label}: {error}") from error
    raise ContractError(f"{label}: expected a snapshot object, JSON text, bytes, or path")


def _parse_snapshot_shape(source: Any, label: str = "snapshot") -> dict[str, Any]:
    value = _source_document(source, label)
    fields(value, SNAPSHOT_FIELDS, label)
    require(value["schema"] == SNAPSHOT_SCHEMA, f"{label}: expected schema {SNAPSHOT_SCHEMA}")
    dialect = value["dialect"]
    require(isinstance(dialect, str) and dialect in {"postgresql", "mysql", "sqlite"}, f"{label}: unsupported dialect {dialect!r}")
    version = value["server_version"]
    require(
        isinstance(version, str) and _SERVER_VERSION.fullmatch(version) is not None,
        f"{label}: invalid server_version {version!r}",
    )
    identifier(value["database"], f"{label}.database")
    require(isinstance(value["tables"], list), f"{label}.tables: expected an array")

    table_names: set[str] = set()
    for table_index, table in enumerate(value["tables"]):
        path = f"{label}.tables[{table_index}]"
        fields(table, TABLE_FIELDS, path)
        table_name = identifier(table["name"], f"{path}.name")
        require(table_name not in table_names, f"{label}: duplicate table {table_name}")
        table_names.add(table_name)
        require(isinstance(table["columns"], list) and table["columns"], f"{path}.columns: expected a nonempty array")
        require(isinstance(table["primary_key"], list), f"{path}.primary_key: expected an array")
        require(isinstance(table["unique"], list), f"{path}.unique: expected an array")
        require(isinstance(table["indexes"], list), f"{path}.indexes: expected an array")
        require(isinstance(table["foreign_keys"], list), f"{path}.foreign_keys: expected an array")

        column_names: set[str] = set()
        for column_index, column in enumerate(table["columns"]):
            column_path = f"{path}.columns[{column_index}]"
            fields(column, COLUMN_FIELDS, column_path)
            column_name = identifier(column["name"], f"{column_path}.name")
            require(column_name not in column_names, f"{path}: duplicate column {column_name}")
            column_names.add(column_name)
            require(type(column["ordinal"]) is int and column["ordinal"] > 0, f"{column_path}.ordinal: invalid")
            portable_kind(column["type"])
            require(
                isinstance(column["native_type"], str) and column["native_type"],
                f"{column_path}.native_type: invalid",
            )
            require(type(column["nullable"]) is bool, f"{column_path}.nullable: expected boolean")
            require(type(column["generated"]) is bool, f"{column_path}.generated: expected boolean")
            require(
                column["default_sql"] is None or isinstance(column["default_sql"], str),
                f"{column_path}.default_sql: expected SQL text or null",
            )

        for index, index_spec in enumerate(table["indexes"]):
            index_path = f"{path}.indexes[{index}]"
            fields(index_spec, ("name", "columns", "unique"), index_path)
            identifier(index_spec["name"], f"{index_path}.name")
            array(index_spec["columns"], f"{index_path}.columns", nonempty=True)
            for name in index_spec["columns"]:
                identifier(name, f"{index_path}.columns")
            require(type(index_spec["unique"]) is bool, f"{index_path}.unique: expected boolean")

        for index, key in enumerate(table["foreign_keys"]):
            key_path = f"{path}.foreign_keys[{index}]"
            fields(key, ("name", "columns", "references", "on_delete"), key_path)
            identifier(key["name"], f"{key_path}.name")
            array(key["columns"], f"{key_path}.columns", nonempty=True)
            for name in key["columns"]:
                identifier(name, f"{key_path}.columns")
            references = key["references"]
            fields(references, ("table", "columns"), f"{key_path}.references")
            identifier(references["table"], f"{key_path}.references.table")
            array(references["columns"], f"{key_path}.references.columns", nonempty=True)
            for name in references["columns"]:
                identifier(name, f"{key_path}.references.columns")
            require(
                key["on_delete"] in {"restrict", "cascade", "set_null", "no_action"},
                f"{key_path}.on_delete: invalid action",
            )

        for index, group in enumerate(table["unique"]):
            group_path = f"{path}.unique[{index}]"
            array(group, group_path, nonempty=True)
            for name in group:
                identifier(name, group_path)
        for name in table["primary_key"]:
            identifier(name, f"{path}.primary_key")

    verify_snapshot_digest(value)
    return value


def table_index(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {table["name"]: table for table in snapshot["tables"]}


def column_index(table: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {column["name"]: column for column in table["columns"]}


def find_table(snapshot: dict[str, Any], name: str) -> dict[str, Any]:
    for table in snapshot["tables"]:
        if table["name"] == name:
            return table
    raise ContractError(f"snapshot table {name!r} does not exist")


def find_column(table: dict[str, Any], name: str) -> dict[str, Any]:
    for column in table["columns"]:
        if column["name"] == name:
            return column
    raise ContractError(f"snapshot column {table['name']}.{name!r} does not exist")


def _constraint_types(
    names: Any,
    columns: dict[str, dict[str, Any]],
    path: str,
    *,
    mysql_index: bool,
) -> list[dict[str, Any]]:
    require(isinstance(names, list) and names, f"{path}: expected a nonempty array")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in names:
        identifier(name, path)
        require(name in columns, f"{path}: missing column {name}")
        require(name not in seen, f"{path}: duplicate column {name}")
        seen.add(name)
        column = columns[name]
        if mysql_index:
            require(
                _MYSQL_PREFIX_REQUIRED.match(column["native_type"]) is None,
                f"{path}: {name} uses {column['native_type']!r}, which requires an index prefix",
            )
        result.append(column["type"])
    return result


def _validate_constraints(snapshot: dict[str, Any], tables: dict[str, dict[str, Any]]) -> None:
    dialect = snapshot["dialect"]
    for table in snapshot["tables"]:
        columns = column_index(table)
        path = f"{dialect}.{table['name']}"
        _constraint_types(
            table["primary_key"],
            columns,
            f"{path}.primary_key",
            mysql_index=dialect == "mysql",
        )
        for position, group in enumerate(table["unique"]):
            _constraint_types(
                group,
                columns,
                f"{path}.unique[{position}]",
                mysql_index=dialect == "mysql",
            )
        index_names: set[str] = set()
        for index in table["indexes"]:
            require(index["name"] not in index_names, f"{path}: duplicate index {index['name']}")
            index_names.add(index["name"])
            _constraint_types(
                index["columns"],
                columns,
                f"{path}.{index['name']}",
                mysql_index=dialect == "mysql",
            )
        key_names: set[str] = set()
        for key in table["foreign_keys"]:
            require(key["name"] not in key_names, f"{path}: duplicate foreign key {key['name']}")
            key_names.add(key["name"])
            target_name = key["references"]["table"]
            require(target_name in tables, f"{path}.{key['name']}: missing referenced table {target_name}")
            local_types = _constraint_types(
                key["columns"],
                columns,
                f"{path}.{key['name']}",
                mysql_index=False,
            )
            target_types = _constraint_types(
                key["references"]["columns"],
                column_index(tables[target_name]),
                f"{path}.{key['name']}.references",
                mysql_index=False,
            )
            require(
                local_types == target_types,
                f"{path}.{key['name']}: foreign-key column types differ",
            )


def validate_ordinals(snapshot: dict[str, Any]) -> None:
    dialect = snapshot["dialect"]
    for table in snapshot["tables"]:
        require(
            [column["ordinal"] for column in table["columns"]]
            == list(range(1, len(table["columns"]) + 1)),
            f"{dialect}.{table['name']}: column ordinals must be contiguous and ordered",
        )


def validate_constraints(snapshot: dict[str, Any]) -> None:
    _validate_constraints(snapshot, table_index(snapshot))


def verify_snapshot(
    source: Any,
    matrix: DialectMatrix | None = None,
) -> dict[str, Any]:
    """Parse and fully verify a pinned snapshot, including native bindings."""

    matrix = matrix or load_default_dialect_matrix()
    snapshot = _parse_snapshot_shape(source)
    dialect = snapshot["dialect"]
    require(len(snapshot["tables"]) >= 3, f"{dialect}: snapshot must contain at least three tables")
    validate_ordinals(snapshot)
    for table in snapshot["tables"]:
        for column in table["columns"]:
            expected = matrix.native_type(dialect, column["type"])
            require(
                column["native_type"] == expected,
                f"{dialect}.{table['name']}.{column['name']}: native type "
                f"{column['native_type']!r} does not match {expected!r}",
            )
    validate_constraints(snapshot)
    return snapshot


def parse_snapshot(
    source: Any,
    matrix: DialectMatrix | None = None,
) -> dict[str, Any]:
    return verify_snapshot(source, matrix)


def parse_snapshot_candidate(source: Any) -> dict[str, Any]:
    """Parse a drift candidate without requiring pinned ordering or native bindings.

    Digest and object shapes are always verified. Ordinal gaps and constraint
    references are permitted because drift fixtures represent removals before
    the evaluator attributes the resulting rejection to affected queries.
    """

    return _parse_snapshot_shape(source, label="snapshot candidate")


def parse_snapshots(
    source: Any,
    matrix: DialectMatrix | None = None,
) -> dict[str, dict[str, Any]]:
    matrix = matrix or load_default_dialect_matrix()
    if isinstance(source, Path):
        bundle = load_json(source)
    elif isinstance(source, dict):
        bundle = copy.deepcopy(source)
    elif isinstance(source, (str, bytes)):
        try:
            bundle = parse_json(source)
        except ContractError as error:
            if isinstance(source, str) and Path(source).is_file():
                bundle = load_json(source)
            else:
                raise ContractError(f"snapshot bundle: {error}") from error
    else:
        raise ContractError("snapshot bundle: expected an object, JSON text, bytes, or path")

    snapshots: dict[str, dict[str, Any]] = {}
    for snapshot in envelope(bundle, SNAPSHOTS_SCHEMA, "snapshots"):
        verified = verify_snapshot(snapshot, matrix)
        dialect = verified["dialect"]
        require(dialect not in snapshots, f"duplicate snapshot for {dialect}")
        snapshots[dialect] = verified
    require(
        set(snapshots) == {"postgresql", "mysql", "sqlite"},
        "snapshot bundle must cover exactly PostgreSQL, MySQL, and SQLite",
    )
    return snapshots


def load_snapshots(
    path: str | Path,
    matrix: DialectMatrix | None = None,
) -> dict[str, dict[str, Any]]:
    return parse_snapshots(Path(path), matrix)
