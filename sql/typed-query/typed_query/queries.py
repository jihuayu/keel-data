"""Typed-query matrix validation and explicit projection checks."""

from __future__ import annotations

import copy
from pathlib import Path
import re
from typing import Any, Iterable

from ._json import ContractError, array, fields, identifier, load_json, require
from .bindings import DialectMatrix, load_default_dialect_matrix, portable_kind
from .snapshot import column_index, find_column, find_table, verify_snapshot
from .sqlparse import SqlAnalysis, analyze_sql, normalize_placeholders


QUERY_SCHEMA = "keel.sql.query-matrix.v1"
QUERY_ID = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")


def referenced_columns(query: dict[str, Any]) -> frozenset[tuple[str, str]]:
    """Return every table/column reference declared by a typed query."""

    refs: set[tuple[str, str]] = set()
    for group in ("reads", "writes"):
        refs.update((item["table"], item["column"]) for item in query[group])
    for result in query["result"]:
        refs.add((result["source"]["table"], result["source"]["column"]))
    for parameter in query["parameters"]:
        if "binds_to" in parameter:
            refs.add((parameter["binds_to"]["table"], parameter["binds_to"]["column"]))
    return frozenset(refs)


def _ref_array(value: Any, path: str) -> tuple[dict[str, str], ...]:
    items = array(value, path)
    refs: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(items):
        item_path = f"{path}[{index}]"
        fields(item, ("table", "column"), item_path)
        table = identifier(item["table"], f"{item_path}.table")
        column = identifier(item["column"], f"{item_path}.column")
        key = (table, column)
        require(key not in seen, f"{item_path}: duplicate column reference {table}.{column}")
        seen.add(key)
        refs.append({"table": table, "column": column})
    return tuple(refs)


def _parameters(value: Any) -> tuple[dict[str, Any], ...]:
    result: list[dict[str, Any]] = []
    names: set[str] = set()
    for index, parameter in enumerate(array(value, "query.parameters")):
        path = f"query.parameters[{index}]"
        fields(parameter, ("name", "type", "nullable"), path, optional=("binds_to",))
        name = identifier(parameter["name"], f"{path}.name")
        require(name not in names, f"{path}: duplicate parameter {name}")
        names.add(name)
        portable_kind(parameter["type"])
        require(type(parameter["nullable"]) is bool, f"{path}.nullable: expected boolean")
        if "binds_to" in parameter:
            bind = parameter["binds_to"]
            fields(bind, ("table", "column"), f"{path}.binds_to")
            identifier(bind["table"], f"{path}.binds_to.table")
            identifier(bind["column"], f"{path}.binds_to.column")
        result.append(parameter)
    return tuple(result)


def _results(value: Any) -> tuple[dict[str, Any], ...]:
    result: list[dict[str, Any]] = []
    names: set[str] = set()
    for index, column in enumerate(array(value, "query.result")):
        path = f"query.result[{index}]"
        fields(
            column,
            ("name", "type", "nullable", "source", "nullability"),
            path,
        )
        name = identifier(column["name"], f"{path}.name")
        require(name not in names, f"{path}: duplicate result column {name}")
        names.add(name)
        portable_kind(column["type"])
        require(type(column["nullable"]) is bool, f"{path}.nullable: expected boolean")
        nullability = column["nullability"]
        require(
            isinstance(nullability, str) and nullability in {"column", "outer_join"},
            f"{path}.nullability: expected column or outer_join",
        )
        source = column["source"]
        fields(source, ("table", "column"), f"{path}.source")
        identifier(source["table"], f"{path}.source.table")
        identifier(source["column"], f"{path}.source.column")
        result.append(column)
    return tuple(result)


def _dialect_specs(value: Any, dialect_names: Iterable[str]) -> dict[str, dict[str, Any]]:
    expected = tuple(dialect_names)
    fields(value, expected, "query.dialects")
    result: dict[str, dict[str, Any]] = {}
    for dialect in expected:
        spec = value[dialect]
        path = f"query.dialects.{dialect}"
        fields(spec, ("sql", "parameter_order", "placeholder_count"), path)
        require(isinstance(spec["sql"], str) and spec["sql"], f"{path}.sql: expected SQL text")
        order = array(spec["parameter_order"], f"{path}.parameter_order")
        for position, name in enumerate(order):
            identifier(name, f"{path}.parameter_order[{position}]")
        require(
            type(spec["placeholder_count"]) is int and spec["placeholder_count"] >= 0,
            f"{path}.placeholder_count: expected a nonnegative integer",
        )
        result[dialect] = spec
    return result


def _columns_by_table(snapshot: dict[str, Any]) -> dict[str, set[str]]:
    return {
        table["name"]: set(column_index(table))
        for table in snapshot["tables"]
    }


def _validate_placeholders(
    query_id: str,
    dialect: str,
    spec: dict[str, Any],
    parameter_names: list[str],
    analysis: SqlAnalysis,
) -> None:
    path = f"SQL {query_id}/{dialect}"
    require(
        spec["parameter_order"] == parameter_names,
        f"{path}: parameter_order differs from the typed parameters",
    )
    require(
        spec["placeholder_count"] == len(parameter_names),
        f"{path}: placeholder_count differs from the typed parameters",
    )
    values = [token.value for token in analysis.placeholders]
    require(len(values) == len(parameter_names), f"{path}: placeholder count differs")
    if dialect == "postgresql":
        require(
            values == [f"${index}" for index in range(1, len(parameter_names) + 1)],
            f"{path}: PostgreSQL placeholders must occur in order as $1..${len(parameter_names)}",
        )
    else:
        require(
            all(value == "?" for value in values),
            f"{path}: positional placeholders must all be ?",
        )


def _validate_parameter_bindings(
    query_id: str,
    dialect: str,
    query: dict[str, Any],
    analysis: SqlAnalysis,
) -> None:
    path = f"SQL {query_id}/{dialect}"
    parameters = query["parameters"]
    require(
        len(analysis.bindings) == len(parameters),
        f"{path}: parameter binding count differs",
    )
    for index, (parameter, inferred) in enumerate(zip(parameters, analysis.bindings)):
        declared = (
            (parameter["binds_to"]["table"], parameter["binds_to"]["column"])
            if "binds_to" in parameter
            else None
        )
        if declared is not None:
            require(
                inferred == declared,
                f"{path}: parameter {parameter['name']} binding differs from SQL "
                f"{'.'.join(inferred) if inferred else 'an unresolved expression'}",
            )
        else:
            require(
                inferred is None,
                f"{path}: parameter {parameter['name']} unexpectedly binds to "
                f"{'.'.join(inferred) if inferred else 'an unresolved expression'} in SQL",
            )
        if index == analysis.limit_parameter:
            require(
                parameter["type"]["kind"] == "integer" and not parameter["nullable"],
                f"{path}: LIMIT parameter {parameter['name']} must be a non-nullable signed 64-bit integer",
            )


def _validate_projection(
    query: dict[str, Any],
    dialect: str,
    analysis: SqlAnalysis,
) -> None:
    query_id = query["id"]
    path = f"SQL {query_id}/{dialect}"
    refs = referenced_columns(query)
    sql_tables = {relation.table for relation in analysis.relations}
    metadata_tables = {table for table, _ in refs}
    require(
        sql_tables == metadata_tables,
        f"{path}: SQL tables {sorted(sql_tables)} differ from referenced tables {sorted(metadata_tables)}",
    )
    require(
        analysis.refs == refs,
        f"{path}: SQL columns {sorted(analysis.refs)} differ from declared columns {sorted(refs)}",
    )

    if query["statement_kind"] == "select":
        require(
            len(analysis.projections) == len(query["result"]),
            f"{path}: projection count differs from the result list",
        )
        for index, (projection, result) in enumerate(zip(analysis.projections, query["result"])):
            require(
                projection.output_name == result["name"],
                f"{path}: result[{index}] name {result['name']!r} does not match "
                f"projection name {projection.output_name!r}",
            )
            require(
                (projection.source_table, projection.source_column)
                == (result["source"]["table"], result["source"]["column"]),
                f"{path}: result[{index}] source differs from its projection",
            )
    else:
        write_list = [(item["table"], item["column"]) for item in query["writes"]]
        require(write_list, f"{path}: INSERT must declare writes")
        require(
            analysis.insert_table == write_list[0][0],
            f"{path}: INSERT target table differs from writes",
        )
        require(
            len({table for table, _ in write_list}) == 1,
            f"{path}: INSERT writes must target one table",
        )
        require(
            analysis.insert_columns == tuple(column for _, column in write_list),
            f"{path}: INSERT target column list differs from writes",
        )


def _validate_one(
    query: dict[str, Any],
    snapshots: dict[str, dict[str, Any]],
) -> None:
    fields(
        query,
        (
            "id",
            "statement_kind",
            "result_mode",
            "parameters",
            "reads",
            "writes",
            "result",
            "dialects",
        ),
        "query",
    )
    query_id = query["id"]
    require(
        isinstance(query_id, str) and QUERY_ID.fullmatch(query_id) is not None,
        f"query: invalid id {query_id!r}",
    )
    statement_kind = query["statement_kind"]
    result_mode = query["result_mode"]
    require(
        isinstance(statement_kind, str) and statement_kind in {"select", "insert"},
        f"SQL {query_id}: invalid statement_kind",
    )
    require(
        isinstance(result_mode, str) and result_mode in {"rows", "rows_affected"},
        f"SQL {query_id}: invalid result_mode",
    )
    _parameters(query["parameters"])
    _results(query["result"])
    _ref_array(query["reads"], f"SQL {query_id}.reads")
    _ref_array(query["writes"], f"SQL {query_id}.writes")

    parameter_names = [parameter["name"] for parameter in query["parameters"]]
    if query["statement_kind"] == "select":
        require(query["result_mode"] == "rows", f"SQL {query_id}: SELECT must return rows")
        require(query["result"], f"SQL {query_id}: row-returning query needs a result")
        require(not query["writes"], f"SQL {query_id}: SELECT must not declare writes")
    else:
        require(query["result_mode"] == "rows_affected", f"SQL {query_id}: INSERT must affect rows")
        require(not query["result"], f"SQL {query_id}: rows-affected query must not declare columns")
        require(query["writes"], f"SQL {query_id}: INSERT must declare writes")
        require(
            len({item["table"] for item in query["writes"]}) == 1,
            f"SQL {query_id}: INSERT writes must target one table",
        )

    spec_by_dialect = _dialect_specs(query["dialects"], snapshots.keys())
    require(
        set(spec_by_dialect) == set(snapshots),
        f"SQL {query_id}: dialect coverage differs from the snapshots",
    )
    analyses: dict[str, SqlAnalysis] = {}
    normalized: dict[str, str] = {}
    for dialect, spec in spec_by_dialect.items():
        analysis = analyze_sql(
            spec["sql"],
            dialect,
            _columns_by_table(snapshots[dialect]),
        )
        analyses[dialect] = analysis
        _validate_placeholders(query_id, dialect, spec, parameter_names, analysis)
        _validate_parameter_bindings(query_id, dialect, query, analysis)
        normalized[dialect] = normalize_placeholders(spec["sql"], dialect)
        _validate_projection(query, dialect, analysis)
    require(
        len(set(normalized.values())) == 1,
        f"SQL {query_id}: dialects differ beyond placeholder syntax",
    )
    if query["statement_kind"] == "select":
        widening = tuple(
            projection.widened
            for projection in analyses["postgresql"].projections
        )
        for dialect, analysis in analyses.items():
            require(
                tuple(projection.widened for projection in analysis.projections) == widening,
                f"SQL {query_id}/{dialect}: outer-join projection set differs",
            )
    else:
        widening = ()

    refs = referenced_columns(query)
    for dialect, snapshot in snapshots.items():
        for table_name, column_name in refs:
            try:
                table = find_table(snapshot, table_name)
                find_column(table, column_name)
            except ContractError as error:
                raise ContractError(f"SQL {query_id}/{dialect}: {error}") from error
        for parameter in query["parameters"]:
            if "binds_to" not in parameter:
                continue
            bind = parameter["binds_to"]
            table = find_table(snapshot, bind["table"])
            column = find_column(table, bind["column"])
            require(
                parameter["type"] == column["type"],
                f"SQL {query_id}/{dialect}: parameter {parameter['name']} type differs from its column",
            )
            require(
                parameter["nullable"] == column["nullable"],
                f"SQL {query_id}/{dialect}: parameter {parameter['name']} nullability differs from its column",
            )
        for result_index, result in enumerate(query["result"]):
            table = find_table(snapshot, result["source"]["table"])
            column = find_column(table, result["source"]["column"])
            require(
                result["type"] == column["type"],
                f"SQL {query_id}/{dialect}: result {result['name']} type differs from its source",
            )
            source_is_outer = widening[result_index]
            expected_mode = "outer_join" if source_is_outer else "column"
            require(
                result["nullability"] == expected_mode,
                f"SQL {query_id}/{dialect}: result {result['name']} nullability source differs",
            )
            expected_nullable = True if source_is_outer else column["nullable"]
            require(
                result["nullable"] == expected_nullable,
                f"SQL {query_id}/{dialect}: result {result['name']} nullability differs",
            )


def validate_query_matrix(
    value: Any,
    snapshots: dict[str, dict[str, Any]],
    matrix: DialectMatrix | None = None,
) -> list[dict[str, Any]]:
    matrix = matrix or load_default_dialect_matrix()
    require(
        set(snapshots) == {"postgresql", "mysql", "sqlite"},
        "query matrix: snapshots must cover PostgreSQL, MySQL, and SQLite",
    )
    snapshots = {
        dialect: verify_snapshot(snapshot, matrix)
        for dialect, snapshot in snapshots.items()
    }
    require(isinstance(value, dict), "query matrix: expected an object")
    fields(value, ("schema", "version", "queries"), "query matrix")
    require(value["schema"] == QUERY_SCHEMA, f"query matrix: expected schema {QUERY_SCHEMA}")
    require(value["version"] == "0.5.0", "query matrix: expected version 0.5.0")
    queries = array(value["queries"], "query matrix.queries", nonempty=True)
    require(len(queries) >= 4, "query matrix: expected at least four queries")
    ids: set[str] = set()
    for query in queries:
        require(isinstance(query, dict), "query matrix: query must be an object")
        query_id = query.get("id")
        require(isinstance(query_id, str), "query matrix: query id must be text")
        require(query_id not in ids, f"query matrix: duplicate query id {query_id}")
        ids.add(query_id)
        _validate_one(query, snapshots)
    return queries


def load_query_matrix(
    path: str | Path,
    snapshots: dict[str, dict[str, Any]],
    matrix: DialectMatrix | None = None,
) -> list[dict[str, Any]]:
    return validate_query_matrix(copy.deepcopy(load_json(path)), snapshots, matrix)
