"""Deterministic schema-drift evaluation for pinned typed queries."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Iterable

from ._json import ContractError, array, fields, load_json, require
from .bindings import DialectMatrix, load_default_dialect_matrix
from .queries import referenced_columns
from .snapshot import (
    Snapshot,
    parse_snapshot_candidate,
    refresh_snapshot_digest,
    snapshot_identity,
    validate_constraints,
    validate_ordinals,
    verify_snapshot,
)


DRIFT_SCHEMA = "keel.sql.drift-cases.v1"
REASON_CODES = frozenset(
    {
        "table_missing",
        "column_missing",
        "type_changed",
        "native_type_changed",
        "nullability_changed",
        "dialect_changed",
        "snapshot_identity_changed",
    }
)


def _find_table_mutable(snapshot: dict[str, Any], name: str) -> dict[str, Any]:
    for table in snapshot["tables"]:
        if table["name"] == name:
            return table
    raise ContractError(f"drift mutation: table {name!r} does not exist")


def _find_column_mutable(table: dict[str, Any], name: str) -> dict[str, Any]:
    for column in table["columns"]:
        if column["name"] == name:
            return column
    raise ContractError(f"drift mutation: column {table['name']}.{name} does not exist")


def apply_mutation(snapshot: dict[str, Any], mutation: dict[str, Any]) -> None:
    operation = mutation["op"]
    if operation == "add_table":
        table = mutation["table"]
        require(
            all(item["name"] != table["name"] for item in snapshot["tables"]),
            f"drift mutation: table {table['name']} already exists",
        )
        snapshot["tables"].append(copy.deepcopy(table))
        return
    if operation == "set_dialect":
        snapshot["dialect"] = mutation["dialect"]
        return
    if operation == "set_server_version":
        snapshot["server_version"] = mutation["server_version"]
        return
    if operation == "set_database":
        snapshot["database"] = mutation["database"]
        return
    if operation not in {
        "add_column",
        "add_index",
        "remove_table",
        "remove_column",
        "rename_column",
        "set_nullable",
        "set_type",
        "set_native_type",
    }:
        raise ContractError(f"drift mutation: unsupported operation {operation!r}")

    table = _find_table_mutable(snapshot, mutation["table"])
    if operation == "add_column":
        column = mutation["column"]
        require(
            all(item["name"] != column["name"] for item in table["columns"]),
            f"drift mutation: column {table['name']}.{column['name']} already exists",
        )
        table["columns"].append(copy.deepcopy(column))
    elif operation == "add_index":
        index = mutation["index"]
        require(
            all(item["name"] != index["name"] for item in table["indexes"]),
            f"drift mutation: index {table['name']}.{index['name']} already exists",
        )
        table["indexes"].append(copy.deepcopy(index))
    elif operation == "remove_table":
        snapshot["tables"].remove(table)
    elif operation == "remove_column":
        table["columns"].remove(_find_column_mutable(table, mutation["column"]))
    elif operation == "rename_column":
        old = mutation["from"]
        new = mutation["to"]
        column = _find_column_mutable(table, old)
        require(
            all(item["name"] != new for item in table["columns"]),
            f"drift mutation: column {table['name']}.{new} already exists",
        )
        column["name"] = new
        table["primary_key"] = [new if name == old else name for name in table["primary_key"]]
        table["unique"] = [
            [new if name == old else name for name in group]
            for group in table["unique"]
        ]
        for index in table["indexes"]:
            index["columns"] = [new if name == old else name for name in index["columns"]]
        for key in table["foreign_keys"]:
            key["columns"] = [new if name == old else name for name in key["columns"]]
        for other in snapshot["tables"]:
            for key in other["foreign_keys"]:
                if key["references"]["table"] == table["name"]:
                    key["references"]["columns"] = [
                        new if name == old else name
                        for name in key["references"]["columns"]
                    ]
    elif operation == "set_nullable":
        _find_column_mutable(table, mutation["column"])["nullable"] = mutation["nullable"]
    elif operation == "set_type":
        column = _find_column_mutable(table, mutation["column"])
        column["type"] = copy.deepcopy(mutation["type"])
        column["native_type"] = mutation["native_type"]
    elif operation == "set_native_type":
        _find_column_mutable(table, mutation["column"])["native_type"] = mutation["native_type"]


def mutated_snapshot(
    snapshot: dict[str, Any],
    mutations: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    candidate = copy.deepcopy(snapshot)
    for mutation in mutations:
        apply_mutation(candidate, mutation)
    refresh_snapshot_digest(candidate)
    return candidate


def _reason(query: str, code: str, table: str = "", column: str = "") -> dict[str, str]:
    value = {"query": query, "code": code}
    if table:
        value["table"] = table
    if column:
        value["column"] = column
    return value


def _reason_key(reason: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        reason["query"],
        reason["code"],
        reason.get("table", ""),
        reason.get("column", ""),
    )


def _query_list(queries: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(queries, dict):
        value = queries.get("queries")
        require(isinstance(value, list), "queries: expected a query list or matrix")
        queries = value
    result = list(queries)
    for query in result:
        require(isinstance(query, dict) and isinstance(query.get("id"), str), "queries: invalid query")
    return result


def check_drift(
    base: Snapshot,
    candidate: Snapshot,
    queries: Iterable[dict[str, Any]],
    matrix: DialectMatrix | None = None,
) -> dict[str, Any]:
    """Compare a verified base snapshot with a digest-valid drift candidate."""

    matrix = matrix or load_default_dialect_matrix()
    base_snapshot = verify_snapshot(base, matrix)
    candidate_snapshot = parse_snapshot_candidate(candidate)
    query_list = sorted(_query_list(queries), key=lambda query: query["id"])

    reasons: list[dict[str, str]] = []
    if candidate_snapshot["dialect"] != base_snapshot["dialect"]:
        reasons = [_reason(query["id"], "dialect_changed") for query in query_list]
    elif snapshot_identity(candidate_snapshot) != snapshot_identity(base_snapshot):
        reasons = [
            _reason(query["id"], "snapshot_identity_changed")
            for query in query_list
        ]
    else:
        candidate_tables = {
            table["name"]: table for table in candidate_snapshot["tables"]
        }
        base_tables = {table["name"]: table for table in base_snapshot["tables"]}
        for query in query_list:
            query_id = query["id"]
            for table_name, column_name in sorted(referenced_columns(query)):
                old_table = base_tables[table_name]
                new_table = candidate_tables.get(table_name)
                if new_table is None:
                    reasons.append(_reason(query_id, "table_missing", table_name))
                    continue
                old_column = next(
                    (column for column in old_table["columns"] if column["name"] == column_name),
                    None,
                )
                new_column = next(
                    (column for column in new_table["columns"] if column["name"] == column_name),
                    None,
                )
                if old_column is None or new_column is None:
                    reasons.append(
                        _reason(query_id, "column_missing", table_name, column_name)
                    )
                    continue
                if old_column["type"] != new_column["type"]:
                    reasons.append(
                        _reason(query_id, "type_changed", table_name, column_name)
                    )
                elif old_column["native_type"] != new_column["native_type"]:
                    reasons.append(
                        _reason(query_id, "native_type_changed", table_name, column_name)
                    )
                if old_column["nullable"] != new_column["nullable"]:
                    reasons.append(
                        _reason(query_id, "nullability_changed", table_name, column_name)
                    )

    unique_reasons = {_reason_key(reason): reason for reason in reasons}
    reasons = sorted(unique_reasons.values(), key=_reason_key)
    if not reasons:
        validate_ordinals(candidate_snapshot)
        validate_constraints(candidate_snapshot)
    affected = sorted({reason["query"] for reason in reasons})
    return {
        "decision": "reject" if reasons else "accept",
        "affected_queries": affected,
        "reasons": reasons,
    }


def _validate_expected(value: Any, path: str) -> None:
    fields(value, ("decision", "affected_queries", "reasons"), path)
    require(value["decision"] in {"accept", "reject"}, f"{path}.decision: invalid")
    affected = array(value["affected_queries"], f"{path}.affected_queries")
    require(
        all(isinstance(item, str) for item in affected),
        f"{path}.affected_queries: expected text",
    )
    require(
        len(affected) == len(set(affected)),
        f"{path}.affected_queries: duplicate query",
    )
    reasons = array(value["reasons"], f"{path}.reasons")
    for index, reason in enumerate(reasons):
        reason_path = f"{path}.reasons[{index}]"
        fields(reason, ("query", "code"), reason_path, optional=("table", "column"))
        require(isinstance(reason["query"], str), f"{reason_path}.query: expected text")
        require(reason["code"] in REASON_CODES, f"{reason_path}.code: invalid")
        for name in ("table", "column"):
            if name in reason:
                require(
                    isinstance(reason[name], str) and reason[name],
                    f"{reason_path}.{name}: expected nonempty text",
                )


def _validate_mutation(mutation: Any, path: str) -> None:
    require(isinstance(mutation, dict), f"{path}: expected an object")
    operation = mutation.get("op")
    require(isinstance(operation, str), f"{path}.op: expected text")
    if operation == "add_table":
        fields(mutation, ("op", "table"), path)
    elif operation == "set_dialect":
        fields(mutation, ("op", "dialect"), path)
        require(
            mutation["dialect"] in {"postgresql", "mysql", "sqlite"},
            f"{path}.dialect: invalid",
        )
    elif operation == "set_server_version":
        fields(mutation, ("op", "server_version"), path)
        require(isinstance(mutation["server_version"], str), f"{path}.server_version: expected text")
    elif operation == "add_column":
        fields(mutation, ("op", "table", "column"), path)
    elif operation == "add_index":
        fields(mutation, ("op", "table", "index"), path)
    elif operation in {"remove_table", "remove_column"}:
        required = ("op", "table", "column") if operation == "remove_column" else ("op", "table")
        fields(mutation, required, path)
    elif operation == "rename_column":
        fields(mutation, ("op", "table", "from", "to"), path)
    elif operation == "set_nullable":
        fields(mutation, ("op", "table", "column", "nullable"), path)
        require(type(mutation["nullable"]) is bool, f"{path}.nullable: expected boolean")
    elif operation == "set_type":
        fields(mutation, ("op", "table", "column", "type", "native_type"), path)
    elif operation == "set_native_type":
        fields(mutation, ("op", "table", "column", "native_type"), path)
    else:
        raise ContractError(f"{path}: unsupported mutation {operation!r}")


def load_drift_cases(path: str | Path) -> dict[str, Any]:
    fixture = load_json(path)
    fields(fixture, ("schema", "version", "base_snapshot", "cases"), "drift cases")
    require(fixture["schema"] == DRIFT_SCHEMA, f"drift cases: expected schema {DRIFT_SCHEMA}")
    require(fixture["version"] == "0.5.0", "drift cases: expected version 0.5.0")
    require(
        fixture["base_snapshot"] in {"postgresql", "mysql", "sqlite"},
        "drift cases: invalid base_snapshot",
    )
    cases = array(fixture["cases"], "drift cases.cases", nonempty=True)
    require(len(cases) >= 10, "drift cases: expected at least ten cases")
    ids: set[str] = set()
    for index, case in enumerate(cases):
        path_name = f"drift cases.cases[{index}]"
        fields(case, ("id", "mutations", "expected"), path_name)
        require(isinstance(case["id"], str) and case["id"] not in ids, f"{path_name}.id: invalid or duplicate")
        ids.add(case["id"])
        mutations = array(case["mutations"], f"{path_name}.mutations", nonempty=True)
        for mutation_index, mutation in enumerate(mutations):
            _validate_mutation(mutation, f"{path_name}.mutations[{mutation_index}]")
        _validate_expected(case["expected"], f"{path_name}.expected")
    return fixture


def verify_drift_cases(
    snapshots: dict[str, dict[str, Any]],
    queries: Iterable[dict[str, Any]],
    fixture: dict[str, Any],
    matrix: DialectMatrix | None = None,
) -> dict[str, Any]:
    matrix = matrix or load_default_dialect_matrix()
    base = snapshots[fixture["base_snapshot"]]
    query_list = _query_list(queries)
    decisions = {"accept": 0, "reject": 0}
    results: list[dict[str, Any]] = []
    for case in fixture["cases"]:
        candidate = mutated_snapshot(base, case["mutations"])
        actual = check_drift(base, candidate, query_list, matrix)
        expected = case["expected"]
        expected_reasons = sorted(expected["reasons"], key=_reason_key)
        require(
            actual["reasons"] == expected_reasons,
            f"drift case {case['id']}: reasons differ\n"
            f"actual={actual['reasons']}\nexpected={expected_reasons}",
        )
        require(
            actual["affected_queries"] == expected["affected_queries"],
            f"drift case {case['id']}: affected queries differ",
        )
        require(
            actual["decision"] == expected["decision"],
            f"drift case {case['id']}: decision differs",
        )
        decisions[actual["decision"]] += 1
        results.append({"id": case["id"], **actual})
    return {
        "count": len(results),
        "decisions": decisions,
        "cases": results,
    }
