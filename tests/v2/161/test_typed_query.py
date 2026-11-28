"""Contract and negative tests for the standalone SQL typed-query verifier."""

from __future__ import annotations

import copy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[3]
PACKAGE = REPO / "sql" / "typed-query"
CONTRACT = REPO / "contracts" / "data-protocols"
SQL = CONTRACT / "sql"
FIXTURES = SQL / "fixtures"
if str(PACKAGE) not in sys.path:
    sys.path.insert(0, str(PACKAGE))

from typed_query import (
    ContractError,
    analyze_sql,
    apply_mutation,
    canonical_json,
    check_drift,
    decode,
    encode,
    load_dialect_matrix,
    load_drift_cases,
    load_json,
    load_query_matrix,
    load_snapshots,
    mutated_snapshot,
    parse_json,
    parse_snapshot,
    referenced_columns,
    refresh_snapshot_digest,
    snapshot_digest,
    validate_query_matrix,
    verify_contract,
    verify_drift_cases,
    verify_snapshot,
)


def sample_type(kind):
    return {
        "bool": {"kind": "bool"},
        "integer": {"kind": "integer", "bits": 64, "signed": True},
        "float": {"kind": "float", "bits": 64},
        "decimal": {"kind": "decimal", "precision": 19, "scale": 4},
        "text": {"kind": "text"},
        "bytes": {"kind": "bytes"},
        "uuid": {"kind": "uuid"},
        "date": {"kind": "date"},
        "timestamp": {"kind": "timestamp", "timezone": "utc"},
        "json": {"kind": "json"},
    }[kind]


class TypedQueryContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matrix = load_dialect_matrix(SQL / "dialects.json")
        cls.snapshots = load_snapshots(FIXTURES / "schema-snapshots.json", cls.matrix)
        cls.queries = load_query_matrix(
            FIXTURES / "typed-query-matrix.json",
            cls.snapshots,
            cls.matrix,
        )
        cls.drift_fixture = load_drift_cases(FIXTURES / "drift-cases.json")
        cls.raw_dialects = load_json(SQL / "dialects.json")
        cls.raw_snapshots = load_json(FIXTURES / "schema-snapshots.json")
        cls.raw_queries = load_json(FIXTURES / "typed-query-matrix.json")

    def assert_contract_error(self, callback, fragment=None):
        with self.assertRaises(ContractError) as raised:
            callback()
        if fragment is not None:
            self.assertIn(fragment.lower(), str(raised.exception).lower())
        return raised.exception

    def changed_queries(self, mutate):
        value = copy.deepcopy(self.raw_queries)
        mutate(value)
        return value

    def query_by_id(self, value, query_id):
        return next(query for query in value["queries"] if query["id"] == query_id)

    def adapt_sql(self, query, sql):
        for dialect, spec in query["dialects"].items():
            spec["sql"] = sql if dialect == "postgresql" else re.sub(r"\$[0-9]+", "?", sql)

    def test_dialect_matrix_matches_every_fixture_binding(self):
        expected_kinds = tuple(entry["kind"] for entry in self.raw_dialects["portable_types"])
        self.assertEqual(self.matrix.portable_types, expected_kinds)
        self.assertEqual(expected_kinds, (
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
        ))
        self.assertEqual(set(self.matrix.dialects), {"postgresql", "mysql", "sqlite"})
        for entry in self.raw_dialects["portable_types"]:
            portable = sample_type(entry["kind"])
            for dialect in ("postgresql", "mysql", "sqlite"):
                raw = entry["mappings"][dialect]
                expected = raw["native_type_template"]
                if entry["kind"] == "decimal":
                    expected = expected.replace("{precision}", "19").replace("{scale}", "4")
                self.assertEqual(
                    self.matrix.native_type(dialect, portable),
                    expected,
                    f"{entry['kind']}/{dialect}",
                )
                binding = self.matrix.binding(dialect, portable)
                self.assertEqual(binding.codec, raw["codec"])
                self.assertTrue(binding.lossless)

        decimal = sample_type("decimal")
        timestamp = sample_type("timestamp")
        self.assertEqual(self.matrix.native_type("postgresql", decimal), "numeric(19,4)")
        self.assertEqual(self.matrix.native_type("postgresql", {"kind": "uuid"}), "uuid")
        self.assertEqual(self.matrix.native_type("postgresql", {"kind": "json"}), "jsonb")
        self.assertEqual(self.matrix.native_type("postgresql", timestamp), "timestamptz")
        self.assertEqual(self.matrix.native_type("mysql", timestamp), "DATETIME(6)")
        self.assertEqual(self.matrix.binding("mysql", timestamp).codec, "utc_datetime6")
        self.assertEqual(self.matrix.native_type("sqlite", decimal), "TEXT")
        self.assertEqual(self.matrix.binding("sqlite", decimal).codec, "decimal_ascii")
        self.assertEqual(self.matrix.native_type("sqlite", timestamp), "TEXT")
        self.assertEqual(self.matrix.binding("sqlite", timestamp).codec, "rfc3339_utc")
        self.assertEqual(self.matrix.dialects["postgresql"].placeholder(0), "$1")
        self.assertEqual(self.matrix.dialects["mysql"].placeholder(0), "?")

    def test_snapshot_bundle_matches_every_pinned_digest_and_order(self):
        self.assertEqual(
            set(self.snapshots),
            {"postgresql", "mysql", "sqlite"},
        )
        for raw in self.raw_snapshots["snapshots"]:
            parsed = verify_snapshot(raw, self.matrix)
            self.assertEqual(parsed["snapshot_digest"], raw["snapshot_digest"])
            self.assertEqual(snapshot_digest(parsed), raw["snapshot_digest"])
            self.assertEqual(
                [table["name"] for table in parsed["tables"]],
                [table["name"] for table in raw["tables"]],
            )
            for table, raw_table in zip(parsed["tables"], raw["tables"]):
                self.assertEqual(
                    [column["name"] for column in table["columns"]],
                    [column["name"] for column in raw_table["columns"]],
                )
                self.assertEqual(
                    [column["ordinal"] for column in table["columns"]],
                    list(range(1, len(table["columns"]) + 1)),
                )
                for column in table["columns"]:
                    self.assertEqual(
                        column["native_type"],
                        self.matrix.native_type(parsed["dialect"], column["type"]),
                    )
        self.assertEqual(len(self.snapshots), 3)

    def test_typed_query_matrix_matches_every_fixture_projection(self):
        self.assertEqual([query["id"] for query in self.queries], [
            "accounts.lookup",
            "accounts.orders",
            "orders.page",
            "audit.record",
        ])
        validated = validate_query_matrix(
            copy.deepcopy(self.raw_queries),
            self.snapshots,
            self.matrix,
        )
        self.assertEqual(validated, self.raw_queries["queries"])
        for query in validated:
            for dialect in ("postgresql", "mysql", "sqlite"):
                self.assertIn(dialect, query["dialects"])
        accounts_orders = next(query for query in validated if query["id"] == "accounts.orders")
        columns = {
            table["name"]: {column["name"] for column in table["columns"]}
            for table in self.snapshots["postgresql"]["tables"]
        }
        analysis = analyze_sql(
            accounts_orders["dialects"]["postgresql"]["sql"],
            "postgresql",
            columns,
        )
        self.assertEqual(analysis.outer_tables, {"orders"})
        self.assertEqual(
            analysis.refs,
            set(referenced_columns(accounts_orders)),
        )

    def test_drift_fixture_matches_every_expected_decision(self):
        result = verify_drift_cases(
            self.snapshots,
            self.queries,
            self.drift_fixture,
            self.matrix,
        )
        self.assertEqual(result["count"], 12)
        self.assertEqual(result["decisions"], {"accept": 4, "reject": 8})
        raw_cases = self.drift_fixture["cases"]
        self.assertEqual([item["id"] for item in result["cases"]], [item["id"] for item in raw_cases])
        for actual, case in zip(result["cases"], raw_cases):
            expected = case["expected"]
            self.assertEqual(actual["decision"], expected["decision"], case["id"])
            self.assertEqual(
                actual["affected_queries"],
                expected["affected_queries"],
                case["id"],
            )
            self.assertEqual(actual["reasons"], expected["reasons"], case["id"])
            for reason in actual["reasons"]:
                self.assertIn("query", reason)
                self.assertIn("code", reason)
        rejected = next(item for item in result["cases"] if item["id"] == "reject-type-change")
        self.assertEqual(
            rejected["reasons"],
            [
                {
                    "query": "accounts.orders",
                    "code": "type_changed",
                    "table": "orders",
                    "column": "total",
                },
                {
                    "query": "orders.page",
                    "code": "type_changed",
                    "table": "orders",
                    "column": "total",
                },
            ],
        )

    def test_lossless_codecs_round_trip(self):
        decimal = sample_type("decimal")
        for dialect in ("postgresql", "mysql", "sqlite"):
            encoded = self.matrix.encode(dialect, decimal, Decimal("12.34"))
            self.assertEqual(encoded, "12.3400")
            self.assertEqual(
                self.matrix.decode(dialect, decimal, encoded),
                Decimal("12.3400"),
            )
        self.assert_contract_error(
            lambda: self.matrix.encode("sqlite", decimal, Decimal("1.23456")),
            "precision or scale",
        )

        instant = datetime(
            2024,
            1,
            2,
            3,
            4,
            5,
            123456,
            tzinfo=timezone(timedelta(hours=8)),
        )
        utc_instant = datetime(2024, 1, 1, 19, 4, 5, 123456, tzinfo=timezone.utc)
        pg_text = self.matrix.encode("postgresql", sample_type("timestamp"), instant)
        sqlite_text = self.matrix.encode("sqlite", sample_type("timestamp"), instant)
        self.assertEqual(pg_text, "2024-01-01T19:04:05.123456Z")
        self.assertEqual(sqlite_text, pg_text)
        self.assertEqual(
            self.matrix.decode("postgresql", sample_type("timestamp"), pg_text),
            utc_instant,
        )
        self.assertEqual(
            self.matrix.decode("sqlite", sample_type("timestamp"), sqlite_text),
            utc_instant,
        )

        mysql_value = self.matrix.encode("mysql", sample_type("timestamp"), instant)
        self.assertIsInstance(mysql_value, datetime)
        self.assertIsNone(mysql_value.tzinfo)
        self.assertEqual(mysql_value, datetime(2024, 1, 1, 19, 4, 5, 123456))
        self.assertEqual(
            self.matrix.decode("mysql", sample_type("timestamp"), mysql_value),
            utc_instant,
        )
        self.assertEqual(
            self.matrix.encode(
                "mysql",
                sample_type("timestamp"),
                "2024-01-02T03:04:05.123456+08:00",
            ),
            mysql_value,
        )
        self.assert_contract_error(
            lambda: self.matrix.encode(
                "mysql",
                sample_type("timestamp"),
                datetime(2024, 1, 1),
            ),
            "timezone-aware",
        )
        self.assert_contract_error(
            lambda: self.matrix.encode(
                "sqlite",
                sample_type("timestamp"),
                "2024-01-01T00:00:00+00:99",
            ),
            "timestamp",
        )

        uuid_type = {"kind": "uuid"}
        encoded_uuid = self.matrix.encode(
            "postgresql",
            uuid_type,
            "550E8400-E29B-41D4-A716-446655440000",
        )
        self.assertEqual(encoded_uuid, "550e8400-e29b-41d4-a716-446655440000")
        self.assertEqual(self.matrix.decode("sqlite", uuid_type, encoded_uuid), encoded_uuid)

        json_type = {"kind": "json"}
        encoded_json = self.matrix.encode("sqlite", json_type, {"z": "é", "a": 1})
        self.assertEqual(encoded_json, '{"a":1,"z":"é"}')
        self.assertEqual(
            self.matrix.decode("postgresql", json_type, encoded_json),
            {"a": 1, "z": "é"},
        )
        self.assert_contract_error(
            lambda: self.matrix.encode("sqlite", json_type, '{"x":NaN}', serialized_json=True),
            "constant",
        )
        self.assert_contract_error(
            lambda: self.matrix.decode("sqlite", json_type, '{"x":0,"x":1}'),
            "duplicate",
        )
        self.assertEqual(
            self.matrix.encode("mysql", {"kind": "bool"}, True),
            1,
        )
        self.assertTrue(self.matrix.decode("sqlite", {"kind": "bool"}, 1))
        self.assertEqual(
            self.matrix.decode("postgresql", {"kind": "date"}, "2024-02-29"),
            date(2024, 2, 29),
        )

    def test_json_strings_round_trip_and_serialized_documents_are_explicit(self):
        json_type = sample_type("json")
        for dialect in self.matrix.dialects:
            for scalar in ("true", "null", "123", "[1]", '{"a":1}', "桨", ""):
                with self.subTest(dialect=dialect, scalar=scalar):
                    source = json.dumps(scalar, ensure_ascii=False)
                    decoded = decode(dialect, json_type, source, matrix=self.matrix)
                    self.assertEqual(decoded, scalar)
                    self.assertEqual(encode(dialect, json_type, decoded, matrix=self.matrix), source)
            self.assertEqual(
                encode(
                    dialect, json_type, b' { "z": 1, "a": 2 } ',
                    serialized_json=True, matrix=self.matrix,
                ),
                '{"a":2,"z":1}',
            )
            self.assertEqual(
                self.matrix.encode(dialect, json_type, "null", serialized_json=True),
                "null",
            )

    def test_every_portable_type_round_trips_across_dialects(self):
        values = {
            "bool": True,
            "integer": -(2**63),
            "float": 0.1,
            "decimal": Decimal("123456789012345.6700"),
            "text": "Keel 桨\x00",
            "bytes": b"x\x00\xff",
            "uuid": "275c71fa-a501-4a53-aa0f-a66c1b774127",
            "date": date(2024, 2, 29),
            "timestamp": datetime(2024, 2, 29, 23, 59, 59, 123456, tzinfo=timezone.utc),
            "json": {"桨": [True, None, 123456789012345678901234567890]},
        }
        for dialect in ("postgresql", "mysql", "sqlite"):
            for kind, value in values.items():
                with self.subTest(dialect=dialect, kind=kind):
                    portable = sample_type(kind)
                    encoded = self.matrix.encode(dialect, portable, value)
                    self.assertEqual(self.matrix.decode(dialect, portable, encoded), value)
                    self.assertIsNone(
                        self.matrix.encode(dialect, portable, None, nullable=True)
                    )
                    self.assertIsNone(
                        self.matrix.decode(dialect, portable, None, nullable=True)
                    )

    def test_canonical_json_is_compact_sorted_and_literal(self):
        self.assertEqual(
            canonical_json({"z": "é", "a": 1}),
            '{"a":1,"z":"é"}'.encode("utf-8"),
        )
        self.assert_contract_error(
            lambda: parse_json('{"a":1,"a":2}'),
            "duplicate",
        )
        self.assert_contract_error(lambda: parse_json('{"a":NaN}'), "constant")

    def test_mysql_rejects_unsupported_outer_join_and_nulls_order(self):
        columns = {
            table["name"]: {column["name"] for column in table["columns"]}
            for table in self.snapshots["mysql"]["tables"]
        }
        self.assert_contract_error(
            lambda: analyze_sql(
                "SELECT a.id FROM accounts AS a FULL OUTER JOIN orders AS o "
                "ON o.account_id = a.id",
                "mysql",
                columns,
            ),
            "full",
        )
        self.assert_contract_error(
            lambda: analyze_sql(
                "SELECT id FROM orders ORDER BY placed_at NULLS LAST",
                "mysql",
                columns,
            ),
            "nulls",
        )

    def test_bad_snapshot_digest_is_rejected(self):
        bad = copy.deepcopy(self.snapshots["postgresql"])
        bad["database"] = "other"
        self.assert_contract_error(
            lambda: parse_snapshot(bad, self.matrix),
            "snapshot_digest",
        )

        uppercase = copy.deepcopy(self.snapshots["postgresql"])
        uppercase["snapshot_digest"] = uppercase["snapshot_digest"].upper()
        self.assert_contract_error(
            lambda: parse_snapshot(uppercase, self.matrix),
            "lowercase",
        )

    def test_noncontiguous_ordinals_and_column_reordering_are_rejected(self):
        gap = copy.deepcopy(self.snapshots["postgresql"])
        gap["tables"][0]["columns"][1]["ordinal"] = 7
        refresh_snapshot_digest(gap)
        self.assert_contract_error(
            lambda: parse_snapshot(gap, self.matrix),
            "ordinals",
        )

        reordered = copy.deepcopy(self.snapshots["postgresql"])
        columns = reordered["tables"][0]["columns"]
        columns[0], columns[1] = columns[1], columns[0]
        refresh_snapshot_digest(reordered)
        self.assert_contract_error(
            lambda: parse_snapshot(reordered, self.matrix),
            "ordinals",
        )

    def test_table_order_is_semantic_for_the_digest(self):
        reordered = copy.deepcopy(self.snapshots["postgresql"])
        reordered["tables"].reverse()
        refresh_snapshot_digest(reordered)
        self.assertNotEqual(
            reordered["snapshot_digest"],
            self.snapshots["postgresql"]["snapshot_digest"],
        )
        parsed = parse_snapshot(reordered, self.matrix)
        self.assertEqual(
            [table["name"] for table in parsed["tables"]],
            [table["name"] for table in reversed(self.snapshots["postgresql"]["tables"])],
        )

    def test_select_star_and_qualified_star_are_rejected(self):
        def use_star(value):
            spec = self.query_by_id(value, "accounts.lookup")["dialects"]["postgresql"]
            spec["sql"] = spec["sql"].replace(
                "SELECT id, email",
                "SELECT *, email",
                1,
            )

        star = self.changed_queries(use_star)
        self.assert_contract_error(
            lambda: validate_query_matrix(star, self.snapshots, self.matrix),
            "wildcard",
        )

        def use_qualified_star(value):
            spec = self.query_by_id(value, "accounts.orders")["dialects"]["postgresql"]
            spec["sql"] = spec["sql"].replace(
                "SELECT a.id AS account_id",
                "SELECT a.*",
                1,
            )

        qualified = self.changed_queries(use_qualified_star)
        self.assert_contract_error(
            lambda: validate_query_matrix(qualified, self.snapshots, self.matrix),
            "wildcard",
        )

        commented = copy.deepcopy(self.raw_queries)
        for query in commented["queries"]:
            for spec in query["dialects"].values():
                spec["sql"] = "/* SELECT * */ " + spec["sql"]
        validate_query_matrix(commented, self.snapshots, self.matrix)

        executable = copy.deepcopy(self.raw_queries)
        spec = self.query_by_id(executable, "accounts.lookup")["dialects"]["mysql"]
        spec["sql"] = "/*! SELECT * */ " + spec["sql"]
        self.assert_contract_error(
            lambda: validate_query_matrix(executable, self.snapshots, self.matrix),
            "executable",
        )

    def test_projection_order_must_match_the_declared_result(self):
        def reorder_projection(value):
            spec = self.query_by_id(value, "accounts.lookup")["dialects"]["postgresql"]
            spec["sql"] = spec["sql"].replace(
                "SELECT id, email",
                "SELECT email, id",
                1,
            )

        bad = self.changed_queries(reorder_projection)
        self.assert_contract_error(
            lambda: validate_query_matrix(bad, self.snapshots, self.matrix),
            "projection",
        )

    def test_declared_references_must_match_the_sql(self):
        missing = copy.deepcopy(self.raw_queries)
        query = self.query_by_id(missing, "accounts.orders")
        query["reads"] = [
            item
            for item in query["reads"]
            if (item["table"], item["column"]) != ("orders", "placed_at")
        ]
        self.assert_contract_error(
            lambda: validate_query_matrix(missing, self.snapshots, self.matrix),
            "declared columns",
        )

        extra = copy.deepcopy(self.raw_queries)
        self.query_by_id(extra, "accounts.orders")["reads"].append(
            {"table": "orders", "column": "note"}
        )
        self.assert_contract_error(
            lambda: validate_query_matrix(extra, self.snapshots, self.matrix),
            "declared columns",
        )

    def test_where_input_column_hidden_by_result_alias_is_tracked_for_drift(self):
        value = copy.deepcopy(self.raw_queries)
        query = self.query_by_id(value, "accounts.lookup")
        self.adapt_sql(
            query,
            "SELECT id, email, display_name AS metadata, balance, created_at "
            "FROM accounts WHERE email = $1 AND metadata IS NULL",
        )
        query["result"][2]["name"] = "metadata"
        error = self.assert_contract_error(
            lambda: validate_query_matrix(value, self.snapshots, self.matrix),
            "declared columns",
        )
        self.assertIn("('accounts', 'metadata')", str(error))

        query["reads"].append({"table": "accounts", "column": "metadata"})
        validated = validate_query_matrix(value, self.snapshots, self.matrix)
        case = next(
            item for item in self.drift_fixture["cases"]
            if item["id"] == "safe-drop-unreferenced-column"
        )
        base = self.snapshots["postgresql"]
        candidate = mutated_snapshot(base, case["mutations"])
        result = check_drift(base, candidate, validated, self.matrix)
        self.assertEqual(result["decision"], "reject")
        self.assertEqual(result["affected_queries"], ["accounts.lookup"])
        self.assertEqual(result["reasons"], [{
            "query": "accounts.lookup",
            "code": "column_missing",
            "table": "accounts",
            "column": "metadata",
        }])

    def test_predicate_grammar_requires_a_complete_where_or_join_condition(self):
        value = copy.deepcopy(self.raw_queries)
        query = self.query_by_id(value, "accounts.lookup")
        prefix = "SELECT id, email, display_name, balance, created_at FROM accounts WHERE "
        for predicate in ("", "email = $1 AND", "email = $1 OR NOT", "email = $1 AND email =",
                          "email = $1 email IS NULL", "email IN ($1,)"):
            with self.subTest(predicate=predicate):
                self.adapt_sql(query, prefix + predicate)
                self.assert_contract_error(
                    lambda: validate_query_matrix(value, self.snapshots, self.matrix),
                    "SQL WHERE",
                )

        query["result"][2]["name"] = "public_name"
        self.adapt_sql(
            query,
            prefix.replace("display_name", "display_name AS public_name")
            + "(email IN ($1, 'sample') AND NOT (display_name IS NULL OR display_name LIKE '(')) "
            "ORDER BY public_name",
        )
        validate_query_matrix(value, self.snapshots, self.matrix)

        joined_query = self.query_by_id(value, "accounts.orders")
        sql = joined_query["dialects"]["postgresql"]["sql"]
        self.adapt_sql(joined_query, sql.replace("a.id WHERE", "a.id AND WHERE"))
        self.assert_contract_error(
            lambda: validate_query_matrix(value, self.snapshots, self.matrix),
            "SQL JOIN ON",
        )

    def test_outer_join_nullability_widens_nonnull_base_columns(self):
        def make_result_nullable_false(value):
            query = self.query_by_id(value, "accounts.orders")
            result = next(column for column in query["result"] if column["name"] == "order_total")
            result["nullable"] = False
            result["nullability"] = "column"

        bad = self.changed_queries(make_result_nullable_false)
        self.assert_contract_error(
            lambda: validate_query_matrix(bad, self.snapshots, self.matrix),
            "nullability",
        )

        def make_base_result_nullable(value):
            query = self.query_by_id(value, "accounts.lookup")
            result = next(column for column in query["result"] if column["name"] == "email")
            result["nullable"] = True

        bad_base = self.changed_queries(make_base_result_nullable)
        self.assert_contract_error(
            lambda: validate_query_matrix(bad_base, self.snapshots, self.matrix),
            "nullability",
        )

    def test_self_join_uses_projection_alias_for_nullability(self):
        matrix = copy.deepcopy(self.raw_queries)
        query = self.query_by_id(matrix, "accounts.lookup")
        self.adapt_sql(
            query,
            "SELECT a.id AS id, p.id AS peer_id FROM accounts AS a "
            "LEFT JOIN accounts AS p ON p.id = a.id WHERE a.email = $1",
        )
        query["result"] = [
            {
                "name": "id",
                "type": {"kind": "uuid"},
                "nullable": False,
                "source": {"table": "accounts", "column": "id"},
                "nullability": "column",
            },
            {
                "name": "peer_id",
                "type": {"kind": "uuid"},
                "nullable": True,
                "source": {"table": "accounts", "column": "id"},
                "nullability": "outer_join",
            },
        ]
        validate_query_matrix(matrix, self.snapshots, self.matrix)
        query["result"][0]["nullable"] = True
        self.assert_contract_error(
            lambda: validate_query_matrix(matrix, self.snapshots, self.matrix),
            "nullability",
        )

    def test_right_join_widens_the_left_projection_alias(self):
        matrix = copy.deepcopy(self.raw_queries)
        query = self.query_by_id(matrix, "accounts.orders")
        sql = query["dialects"]["postgresql"]["sql"].replace(
            "LEFT JOIN",
            "RIGHT OUTER JOIN",
        )
        self.adapt_sql(query, sql)
        for result in query["result"]:
            widened = result["source"]["table"] == "accounts"
            result["nullable"] = widened or result["nullable"]
            result["nullability"] = "outer_join" if widened else "column"
            if not widened:
                result["nullable"] = False
        validate_query_matrix(matrix, self.snapshots, self.matrix)
        query["result"][2]["nullable"] = True
        self.assert_contract_error(
            lambda: validate_query_matrix(matrix, self.snapshots, self.matrix),
            "nullability",
        )

    def test_parameter_order_placeholder_order_bind_types_and_result_types(self):
        def swap_declared_order(value):
            spec = self.query_by_id(value, "orders.page")["dialects"]["postgresql"]
            spec["parameter_order"] = list(reversed(spec["parameter_order"]))

        self.assert_contract_error(
            lambda: validate_query_matrix(
                self.changed_queries(swap_declared_order),
                self.snapshots,
                self.matrix,
            ),
            "parameter_order",
        )

        def swap_sql_placeholders(value):
            spec = self.query_by_id(value, "orders.page")["dialects"]["postgresql"]
            spec["sql"] = spec["sql"].replace("$1", "$TMP").replace("$2", "$1").replace("$TMP", "$2")

        self.assert_contract_error(
            lambda: validate_query_matrix(
                self.changed_queries(swap_sql_placeholders),
                self.snapshots,
                self.matrix,
            ),
            "placeholders",
        )

        def wrong_bind_type(value):
            query = self.query_by_id(value, "orders.page")
            query["parameters"][0]["type"] = {"kind": "text"}

        self.assert_contract_error(
            lambda: validate_query_matrix(
                self.changed_queries(wrong_bind_type),
                self.snapshots,
                self.matrix,
            ),
            "type differs",
        )

        def wrong_compared_column(value):
            spec = self.query_by_id(value, "accounts.lookup")["dialects"]["postgresql"]
            spec["sql"] = spec["sql"].replace(
                "WHERE email = $1",
                "WHERE display_name = $1",
            )

        self.assert_contract_error(
            lambda: validate_query_matrix(
                self.changed_queries(wrong_compared_column),
                self.snapshots,
                self.matrix,
            ),
            "binding differs",
        )

        def unknown_clause_column(value):
            spec = self.query_by_id(value, "accounts.lookup")["dialects"]["postgresql"]
            spec["sql"] = spec["sql"].replace(
                "WHERE email = $1",
                "WHERE email = $1 AND missing IS NULL",
            )

        self.assert_contract_error(
            lambda: validate_query_matrix(
                self.changed_queries(unknown_clause_column),
                self.snapshots,
                self.matrix,
            ),
            "unknown column",
        )

        def wrong_result_type(value):
            query = self.query_by_id(value, "orders.page")
            query["result"][0]["type"] = {"kind": "text"}

        self.assert_contract_error(
            lambda: validate_query_matrix(
                self.changed_queries(wrong_result_type),
                self.snapshots,
                self.matrix,
            ),
            "type differs",
        )

    def test_limit_parameter_must_be_a_non_nullable_integer(self):
        value = copy.deepcopy(self.raw_queries)
        page_size = self.query_by_id(value, "orders.page")["parameters"][1]
        for kind, nullable in (("bytes", False), ("integer", True)):
            with self.subTest(kind=kind, nullable=nullable):
                page_size["type"] = sample_type(kind)
                page_size["nullable"] = nullable
                self.assert_contract_error(
                    lambda: validate_query_matrix(value, self.snapshots, self.matrix),
                    "LIMIT parameter page_size",
                )

    def test_insert_requires_an_explicit_target_column_list(self):
        def remove_columns(value):
            spec = self.query_by_id(value, "audit.record")["dialects"]["postgresql"]
            spec["sql"] = re.sub(
                r"INSERT INTO audit_events \([^)]*\) VALUES",
                "INSERT INTO audit_events VALUES",
                spec["sql"],
            )

        self.assert_contract_error(
            lambda: validate_query_matrix(
                self.changed_queries(remove_columns),
                self.snapshots,
                self.matrix,
            ),
            "target column list",
        )

    def test_each_insert_values_separator_requires_a_complete_tuple(self):
        value = copy.deepcopy(self.raw_queries)
        query = self.query_by_id(value, "audit.record")
        sql = query["dialects"]["postgresql"]["sql"]
        second_tuple = "(1, '275c71fa-a501-4a53-aa0f-a66c1b774127', 'created', NULL, '2024-01-01')"
        self.adapt_sql(query, sql + ", " + second_tuple)
        validate_query_matrix(value, self.snapshots, self.matrix)

        for suffix in (",", ",;", ", " + second_tuple + ","):
            with self.subTest(suffix=suffix):
                self.adapt_sql(query, sql + suffix)
                self.assert_contract_error(
                    lambda: validate_query_matrix(value, self.snapshots, self.matrix),
                    "expected INSERT values tuple",
                )

    def test_drift_accepts_unreferenced_changes_and_rejects_database_identity(self):
        base = self.snapshots["postgresql"]
        unrelated = mutated_snapshot(
            base,
            [
                {
                    "op": "set_type",
                    "table": "accounts",
                    "column": "metadata",
                    "type": {"kind": "text"},
                    "native_type": "text",
                }
            ],
        )
        accepted = check_drift(base, unrelated, self.queries, self.matrix)
        self.assertEqual(accepted["decision"], "accept")
        self.assertEqual(accepted["reasons"], [])
        malformed = copy.deepcopy(unrelated)
        malformed["tables"][0]["columns"][5]["ordinal"] = 7
        refresh_snapshot_digest(malformed)
        self.assert_contract_error(
            lambda: check_drift(base, malformed, self.queries, self.matrix),
            "ordinals",
        )

        identity = mutated_snapshot(
            base,
            [{"op": "set_database", "database": "other_checkout"}],
        )
        rejected = check_drift(base, identity, self.queries, self.matrix)
        self.assertEqual(rejected["decision"], "reject")
        self.assertEqual(
            rejected["affected_queries"],
            ["accounts.lookup", "accounts.orders", "audit.record", "orders.page"],
        )
        self.assertEqual(
            {reason["code"] for reason in rejected["reasons"]},
            {"snapshot_identity_changed"},
        )
        self.assertTrue(all("table" not in reason for reason in rejected["reasons"]))

    def test_drift_candidate_digest_is_verified(self):
        base = self.snapshots["postgresql"]
        candidate = mutated_snapshot(
            base,
            [
                {
                    "op": "add_column",
                    "table": "accounts",
                    "column": {
                        "name": "last_seen_at",
                        "ordinal": 7,
                        "type": {"kind": "timestamp", "timezone": "utc"},
                        "native_type": "timestamptz",
                        "nullable": True,
                        "default_sql": None,
                        "generated": False,
                    },
                }
            ],
        )
        candidate["server_version"] = "17.0"
        self.assert_contract_error(
            lambda: check_drift(base, candidate, self.queries, self.matrix),
            "snapshot_digest",
        )

    def test_drift_reasons_are_independent_of_query_input_order(self):
        base = self.snapshots["postgresql"]
        case = next(
            item
            for item in self.drift_fixture["cases"]
            if item["id"] == "reject-type-change"
        )
        candidate = mutated_snapshot(base, case["mutations"])
        first = check_drift(base, candidate, self.queries, self.matrix)
        second = check_drift(
            base,
            candidate,
            list(reversed(self.queries)),
            self.matrix,
        )
        third = check_drift(base, candidate, self.raw_queries, self.matrix)
        self.assertEqual(first, second)
        self.assertEqual(first, third)
        self.assertEqual(first["decision"], "reject")
        self.assertEqual(
            first["affected_queries"],
            ["accounts.orders", "orders.page"],
        )

    def test_contract_entry_point_reports_complete_coverage(self):
        contract = verify_contract(CONTRACT)
        summary = contract.summary()
        self.assertEqual(summary["portable_types"], 10)
        self.assertEqual(summary["dialects"], 3)
        self.assertEqual(summary["snapshots"], 3)
        self.assertEqual(summary["queries"], 4)
        self.assertEqual(summary["drift_cases"], 12)
        self.assertEqual(summary["drift_decisions"], {"accept": 4, "reject": 8})

    def test_cli_returns_json_for_malformed_query_enums(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(SQL, root / "sql")
            shutil.copyfile(CONTRACT / "VERSION", root / "VERSION")
            query_file = root / "sql" / "fixtures" / "typed-query-matrix.json"
            for field, invalid in (("nullability", []), ("statement_kind", []), ("result_mode", {})):
                with self.subTest(field=field):
                    value = copy.deepcopy(self.raw_queries)
                    query = self.query_by_id(value, "accounts.lookup")
                    target = query["result"][0] if field == "nullability" else query
                    target[field] = invalid
                    query_file.write_text(json.dumps(value), encoding="utf-8")
                    result = subprocess.run(
                        [sys.executable, str(PACKAGE / "verify.py"), "--json", "--contracts", str(root)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertEqual(result.stderr, "")
                    response = json.loads(result.stdout)
                    self.assertIs(response["ok"], False)
                    self.assertIn(field, response["error"])

    def test_mutation_helper_is_deterministic_and_does_not_modify_base(self):
        base = self.snapshots["postgresql"]
        before = copy.deepcopy(base)
        mutation = self.drift_fixture["cases"][0]["mutations"]
        first = mutated_snapshot(base, mutation)
        second = mutated_snapshot(base, mutation)
        self.assertEqual(base, before)
        self.assertEqual(first, second)
        self.assertEqual(json.loads(json.dumps(first)), first)
        copy_for_apply = copy.deepcopy(base)
        for item in mutation:
            apply_mutation(copy_for_apply, item)
        refresh_snapshot_digest(copy_for_apply)
        self.assertEqual(copy_for_apply, first)


if __name__ == "__main__":
    unittest.main(verbosity=2)
