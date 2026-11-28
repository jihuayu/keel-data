from __future__ import annotations

import copy
import re
from typing import Any

from .schema import assert_supported, validate
from .util import ContractError, ROOT, load_json, require, sha256_json


SCHEMAS = ROOT / "schemas"
SQL = ROOT / "sql"
FIXTURES = SQL / "fixtures"

TYPE_ORDER = [
    "bool",
    "integer",
    "float",
    "decimal",
    "text",
    "bytes",
    "uuid",
    "date",
    "timestamp",
    "json",
]


def _native_type(portable_type: dict[str, Any], template: str) -> str:
    return template.replace("{precision}", str(portable_type.get("precision", ""))).replace(
        "{scale}", str(portable_type.get("scale", ""))
    )


def _columns(table: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {column["name"]: column for column in table["columns"]}


def _find_table(snapshot: dict[str, Any], name: str) -> dict[str, Any]:
    for table in snapshot["tables"]:
        if table["name"] == name:
            return table
    raise ContractError(f"SQL drift: table {name!r} does not exist")


def _find_column(table: dict[str, Any], name: str) -> dict[str, Any]:
    for column in table["columns"]:
        if column["name"] == name:
            return column
    raise ContractError(f"SQL drift: column {table['name']}.{name} does not exist")


def _require_indexable(
    dialect: str,
    table: str,
    column: dict[str, Any],
    constraint: str,
) -> None:
    if dialect != "mysql":
        return
    native_type = column["native_type"].upper()
    if re.match(r"^(?:TINY|MEDIUM|LONG)?(?:TEXT|BLOB)\b", native_type) or re.match(
        r"^JSON\b", native_type
    ):
        raise ContractError(
            f"SQL {dialect}.{table}: {constraint} column {column['name']} uses "
            f"{column['native_type']!r}, which requires an index prefix; use a bounded type"
        )


def _refresh_digest(snapshot: dict[str, Any]) -> None:
    body = {name: value for name, value in snapshot.items() if name != "snapshot_digest"}
    snapshot["snapshot_digest"] = sha256_json(body)


def _dialects() -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    schema = load_json(SCHEMAS / "sql-dialects.v1.schema.json")
    assert_supported(schema)
    fixture = load_json(SQL / "dialects.json")
    validate(fixture, schema)
    require(fixture["version"] == "0.5.0", "SQL dialect matrix version must be 0.5.0")
    kinds = [mapping["kind"] for mapping in fixture["portable_types"]]
    require(kinds == TYPE_ORDER, f"portable type order/coverage differs: {kinds}")
    portable = {mapping["kind"]: mapping for mapping in fixture["portable_types"]}

    expected = {
        "postgresql": ("numbered", "$N", 1, "\"", "UTF8"),
        "mysql": ("positional", "?", 0, "`", "utf8mb4"),
        "sqlite": ("positional", "?", 0, "\"", "UTF-8"),
    }
    for dialect, values in expected.items():
        entry = fixture["dialects"][dialect]
        actual = (
            entry["placeholder"]["style"],
            entry["placeholder"]["token"],
            entry["placeholder"]["start"],
            entry["identifier_quote"],
            entry["default_charset"],
        )
        require(actual == values, f"SQL dialect {dialect} metadata differs")
        require(entry["nullability"] == {
            "ddl": "NULL | NOT NULL",
            "enforced": True,
            "outer_join_widens": True,
        }, f"SQL dialect {dialect} nullability rules differ")
    return fixture["dialects"], portable


def _snapshots(
    dialects: dict[str, dict[str, Any]],
    portable: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], int]:
    schema = load_json(SCHEMAS / "sql-snapshot.v1.schema.json")
    assert_supported(schema)
    aggregate = load_json(FIXTURES / "schema-snapshots.json")
    validate(aggregate, schema)
    snapshots: dict[str, dict[str, Any]] = {}
    for snapshot in aggregate["snapshots"]:
        dialect = snapshot["dialect"]
        require(dialect not in snapshots, f"duplicate SQL snapshot for {dialect}")
        expected_digest = sha256_json(
            {name: value for name, value in snapshot.items() if name != "snapshot_digest"}
        )
        require(
            snapshot["snapshot_digest"] == expected_digest,
            f"SQL {dialect} snapshot digest is not canonical",
        )
        table_names: set[str] = set()
        for table in snapshot["tables"]:
            require(table["name"] not in table_names, f"SQL {dialect}: duplicate table {table['name']}")
            table_names.add(table["name"])
            columns = _columns(table)
            require(
                [column["ordinal"] for column in table["columns"]] == list(range(1, len(columns) + 1)),
                f"SQL {dialect}.{table['name']}: ordinals must be contiguous and ordered",
            )
            require(len(columns) == len(table["columns"]), f"SQL {dialect}.{table['name']}: duplicate column")
            for column in table["columns"]:
                kind = column["type"]["kind"]
                require(kind in portable, f"SQL {dialect}: unknown portable type {kind}")
                template = portable[kind]["mappings"][dialect]["native_type_template"]
                expected_native = _native_type(column["type"], template)
                require(
                    column["native_type"] == expected_native,
                    f"SQL {dialect}.{table['name']}.{column['name']}: native type {column['native_type']!r} "
                    f"does not match {expected_native!r}",
                )
            for name in table["primary_key"]:
                require(name in columns, f"SQL {dialect}.{table['name']}: primary-key column {name} is missing")
                _require_indexable(dialect, table["name"], columns[name], "primary-key")
            for group in table["unique"]:
                for name in group:
                    require(name in columns, f"SQL {dialect}.{table['name']}: unique column {name} is missing")
                    _require_indexable(dialect, table["name"], columns[name], "unique")
            for index in table["indexes"]:
                for name in index["columns"]:
                    require(name in columns, f"SQL {dialect}.{table['name']}: index column {name} is missing")
                    _require_indexable(dialect, table["name"], columns[name], "index")
            for foreign_key in table["foreign_keys"]:
                local = [_find_column(table, name) for name in foreign_key["columns"]]
                target_table = _find_table(snapshot, foreign_key["references"]["table"])
                target = [_find_column(target_table, name) for name in foreign_key["references"]["columns"]]
                require(
                    [column["type"] for column in local] == [column["type"] for column in target],
                    f"SQL {dialect}.{table['name']}: foreign-key types do not match",
                )
        snapshots[dialect] = snapshot
    require(set(snapshots) == set(dialects), "SQL snapshots must cover exactly the dialect matrix")
    return snapshots, len(snapshots)


def _parameter_names(query: dict[str, Any]) -> list[str]:
    return [parameter["name"] for parameter in query["parameters"]]


def _refs(query: dict[str, Any]) -> set[tuple[str, str]]:
    refs: set[tuple[str, str]] = set()
    for group in ("reads", "writes"):
        refs.update((item["table"], item["column"]) for item in query[group])
    refs.update((item["source"]["table"], item["source"]["column"]) for item in query["result"])
    for parameter in query["parameters"]:
        if "binds_to" in parameter:
            refs.add((parameter["binds_to"]["table"], parameter["binds_to"]["column"]))
    return refs


def _outer_join_tables(sql: str) -> set[str]:
    return {
        match.group(1).lower()
        for match in re.finditer(
            r"\bLEFT\s+(?:OUTER\s+)?JOIN\s+([A-Za-z_][A-Za-z0-9_]*)",
            sql,
            re.IGNORECASE,
        )
    }


def _queries(
    snapshots: dict[str, dict[str, Any]],
    dialects: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    schema = load_json(SCHEMAS / "sql-query-matrix.v1.schema.json")
    assert_supported(schema)
    fixture = load_json(FIXTURES / "typed-query-matrix.json")
    validate(fixture, schema)
    ids: set[str] = set()
    for query in fixture["queries"]:
        query_id = query["id"]
        require(query_id not in ids, f"SQL query id {query_id} is duplicated")
        ids.add(query_id)
        parameter_names = _parameter_names(query)
        require(len(parameter_names) == len(set(parameter_names)), f"SQL {query_id}: duplicate parameter")
        result_names = [column["name"] for column in query["result"]]
        require(len(result_names) == len(set(result_names)), f"SQL {query_id}: duplicate result column")

        if query["result_mode"] == "rows":
            require(query["result"], f"SQL {query_id}: row-returning query needs a result")
        else:
            require(not query["result"], f"SQL {query_id}: rows-affected query must not declare columns")
        if query["statement_kind"] == "insert":
            require(query["writes"], f"SQL {query_id}: insert must declare writes")
        else:
            require(not query["writes"], f"SQL {query_id}: select must not declare writes")

        normalized: dict[str, str] = {}
        for dialect, sql_spec in query["dialects"].items():
            sql = sql_spec["sql"]
            outer_join_tables = _outer_join_tables(sql)
            require("select *" not in sql.lower(), f"SQL {query_id}: SELECT * is forbidden")
            require(
                sql_spec["parameter_order"] == parameter_names,
                f"SQL {query_id}/{dialect}: parameter_order differs from the typed parameters",
            )
            require(
                sql_spec["placeholder_count"] == len(parameter_names),
                f"SQL {query_id}/{dialect}: placeholder_count differs from the typed parameters",
            )
            if dialect == "postgresql":
                placeholders = [int(value) for value in re.findall(r"\$([0-9]+)", sql)]
                require(
                    placeholders == list(range(1, len(parameter_names) + 1)),
                    f"SQL {query_id}: PostgreSQL placeholders must be ordered $1..${len(parameter_names)}",
                )
                normalized[dialect] = re.sub(r"\$[0-9]+", "?", sql)
            else:
                require("$" not in sql, f"SQL {query_id}/{dialect}: numbered placeholders are not permitted")
                require(
                    sql.count("?") == len(parameter_names),
                    f"SQL {query_id}/{dialect}: positional placeholder count differs",
                )
                normalized[dialect] = sql
            for table, column in _refs(query):
                require(
                    re.search(rf"\b{re.escape(table)}\b", sql, re.IGNORECASE) is not None,
                    f"SQL {query_id}/{dialect}: table {table} does not appear in SQL",
                )
                require(
                    re.search(rf"\b{re.escape(column)}\b", sql, re.IGNORECASE) is not None,
                    f"SQL {query_id}/{dialect}: column {column} does not appear in SQL",
                )
        require(
            normalized["postgresql"] == normalized["mysql"] == normalized["sqlite"],
            f"SQL {query_id}: dialects differ beyond placeholder syntax",
        )

        for dialect, snapshot in snapshots.items():
            require(dialect in dialects, f"SQL {query_id}: missing dialect {dialect}")
            for parameter in query["parameters"]:
                if "binds_to" not in parameter:
                    continue
                table = _find_table(snapshot, parameter["binds_to"]["table"])
                column = _find_column(table, parameter["binds_to"]["column"])
                require(
                    parameter["type"] == column["type"],
                    f"SQL {query_id}/{dialect}: parameter {parameter['name']} type differs from its column",
                )
                require(
                    parameter["nullable"] == column["nullable"],
                    f"SQL {query_id}/{dialect}: parameter {parameter['name']} nullability differs from its column",
                )
            for reference in _refs(query):
                table = _find_table(snapshot, reference[0])
                _find_column(table, reference[1])
            for result in query["result"]:
                table = _find_table(snapshot, result["source"]["table"])
                column = _find_column(table, result["source"]["column"])
                require(
                    result["type"] == column["type"],
                    f"SQL {query_id}/{dialect}: result {result['name']} type drift",
                )
                source_is_outer = result["source"]["table"].lower() in outer_join_tables
                expected_nullability = "outer_join" if source_is_outer else "column"
                require(
                    result["nullability"] == expected_nullability,
                    f"SQL {query_id}/{dialect}: result {result['name']} nullability source drift",
                )
                expected_nullable = True if source_is_outer else column["nullable"]
                require(
                    result["nullable"] == expected_nullable,
                    f"SQL {query_id}/{dialect}: result {result['name']} nullability drift",
                )
    return fixture["queries"], len(fixture["queries"])


def _apply_mutation(snapshot: dict[str, Any], mutation: dict[str, Any]) -> None:
    operation = mutation["op"]
    if operation == "add_table":
        require(
            all(table["name"] != mutation["table"]["name"] for table in snapshot["tables"]),
            f"SQL drift: table {mutation['table']['name']} already exists",
        )
        snapshot["tables"].append(copy.deepcopy(mutation["table"]))
        return
    if operation == "set_dialect":
        snapshot["dialect"] = mutation["dialect"]
        return
    if operation == "set_server_version":
        snapshot["server_version"] = mutation["server_version"]
        return

    table = _find_table(snapshot, mutation["table"])
    if operation == "add_column":
        require(
            all(column["name"] != mutation["column"]["name"] for column in table["columns"]),
            f"SQL drift: column {table['name']}.{mutation['column']['name']} already exists",
        )
        table["columns"].append(copy.deepcopy(mutation["column"]))
    elif operation == "add_index":
        table["indexes"].append(copy.deepcopy(mutation["index"]))
    elif operation == "remove_table":
        snapshot["tables"].remove(table)
    elif operation == "remove_column":
        column = _find_column(table, mutation["column"])
        table["columns"].remove(column)
    elif operation == "rename_column":
        column = _find_column(table, mutation["from"])
        column["name"] = mutation["to"]
        table["primary_key"] = [mutation["to"] if name == mutation["from"] else name for name in table["primary_key"]]
        table["unique"] = [
            [mutation["to"] if name == mutation["from"] else name for name in group]
            for group in table["unique"]
        ]
        for index in table["indexes"]:
            index["columns"] = [
                mutation["to"] if name == mutation["from"] else name for name in index["columns"]
            ]
        for foreign_key in table["foreign_keys"]:
            foreign_key["columns"] = [
                mutation["to"] if name == mutation["from"] else name for name in foreign_key["columns"]
            ]
        for other in snapshot["tables"]:
            for foreign_key in other["foreign_keys"]:
                if foreign_key["references"]["table"] == table["name"]:
                    foreign_key["references"]["columns"] = [
                        mutation["to"] if name == mutation["from"] else name
                        for name in foreign_key["references"]["columns"]
                    ]
    elif operation == "set_nullable":
        _find_column(table, mutation["column"])["nullable"] = mutation["nullable"]
    elif operation == "set_type":
        column = _find_column(table, mutation["column"])
        column["type"] = copy.deepcopy(mutation["type"])
        column["native_type"] = mutation["native_type"]
    elif operation == "set_native_type":
        _find_column(table, mutation["column"])["native_type"] = mutation["native_type"]
    else:
        raise ContractError(f"SQL drift: unsupported mutation {operation}")


def _reason_key(reason: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        reason["query"],
        reason["code"],
        reason.get("table", ""),
        reason.get("column", ""),
    )


def _drift(
    snapshots: dict[str, dict[str, Any]],
    queries: list[dict[str, Any]],
) -> tuple[int, dict[str, int]]:
    schema = load_json(SCHEMAS / "sql-drift-cases.v1.schema.json")
    assert_supported(schema)
    fixture = load_json(FIXTURES / "drift-cases.json")
    validate(fixture, schema)
    base = snapshots[fixture["base_snapshot"]]
    decisions = {"accept": 0, "reject": 0}
    for case in fixture["cases"]:
        mutated = copy.deepcopy(base)
        for mutation in case["mutations"]:
            _apply_mutation(mutated, mutation)
        _refresh_digest(mutated)
        require(
            mutated["snapshot_digest"] != base["snapshot_digest"] or not case["mutations"],
            f"SQL drift {case['id']}: mutation did not change the snapshot digest",
        )
        reasons: set[tuple[str, str, str, str]] = set()
        identity_changed = mutated["server_version"] != base["server_version"]
        dialect_changed = mutated["dialect"] != base["dialect"]
        if identity_changed or dialect_changed:
            code = "dialect_changed" if dialect_changed else "snapshot_identity_changed"
            for query in queries:
                reasons.add((query["id"], code, "", ""))
        else:
            for query in queries:
                for table_name, column_name in sorted(_refs(query)):
                    old_table = next(
                        (table for table in base["tables"] if table["name"] == table_name),
                        None,
                    )
                    new_table = next(
                        (table for table in mutated["tables"] if table["name"] == table_name),
                        None,
                    )
                    if new_table is None:
                        reasons.add((query["id"], "table_missing", table_name, ""))
                        continue
                    old_column = next(
                        (column for column in old_table["columns"] if column["name"] == column_name),
                        None,
                    ) if old_table is not None else None
                    new_column = next(
                        (column for column in new_table["columns"] if column["name"] == column_name),
                        None,
                    )
                    if old_column is None or new_column is None:
                        reasons.add((query["id"], "column_missing", table_name, column_name))
                        continue
                    if old_column["type"] != new_column["type"]:
                        reasons.add((query["id"], "type_changed", table_name, column_name))
                    elif old_column["native_type"] != new_column["native_type"]:
                        reasons.add((query["id"], "native_type_changed", table_name, column_name))
                    if old_column["nullable"] != new_column["nullable"]:
                        reasons.add((query["id"], "nullability_changed", table_name, column_name))

        actual_reasons = [
            {
                "query": query,
                "code": code,
                **({"table": table} if table else {}),
                **({"column": column} if column else {}),
            }
            for query, code, table, column in sorted(reasons)
        ]
        expected_reasons = sorted(case["expected"]["reasons"], key=_reason_key)
        actual_affected = sorted({reason["query"] for reason in actual_reasons})
        require(
            actual_reasons == expected_reasons,
            f"SQL drift {case['id']}: reasons differ\nactual={actual_reasons}\nexpected={expected_reasons}",
        )
        require(
            actual_affected == case["expected"]["affected_queries"],
            f"SQL drift {case['id']}: affected queries differ",
        )
        decision = "reject" if actual_reasons else "accept"
        require(decision == case["expected"]["decision"], f"SQL drift {case['id']}: decision differs")
        decisions[decision] += 1
    return len(fixture["cases"]), decisions


def verify() -> dict[str, Any]:
    dialects, portable = _dialects()
    snapshots, snapshot_count = _snapshots(dialects, portable)
    queries, query_count = _queries(snapshots, dialects)
    drift_count, decisions = _drift(snapshots, queries)
    require(query_count == 4, "SQL query matrix must pin four representative queries")
    require(drift_count == 12, "SQL drift matrix must pin twelve decisions")
    require(decisions == {"accept": 4, "reject": 8}, "SQL drift decision coverage changed")
    return {
        "portable_types": len(portable),
        "snapshots": snapshot_count,
        "queries": query_count,
        "drift_cases": drift_count,
    }
