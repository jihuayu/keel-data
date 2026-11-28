"""Small SQL analyzer for the explicit projections used by the contract."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Iterable

from ._json import ContractError, require


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    normalized: str
    start: int
    end: int
    quoted: bool = False
    quote: str = ""


@dataclass(frozen=True)
class Relation:
    table: str
    alias: str
    outer: bool


@dataclass(frozen=True)
class Projection:
    source_table: str
    source_column: str
    output_name: str
    widened: bool


@dataclass(frozen=True)
class SqlAnalysis:
    dialect: str
    sql: str
    statement_kind: str
    projections: tuple[Projection, ...]
    relations: tuple[Relation, ...]
    refs: frozenset[tuple[str, str]]
    outer_tables: frozenset[str]
    placeholders: tuple[Token, ...]
    bindings: tuple[tuple[str, str] | None, ...]
    insert_table: str | None = None
    insert_columns: tuple[str, ...] = ()


RESERVED = frozenset(
    {
        "all",
        "and",
        "as",
        "asc",
        "between",
        "by",
        "case",
        "cast",
        "cross",
        "current_date",
        "current_time",
        "current_timestamp",
        "delete",
        "desc",
        "distinct",
        "else",
        "end",
        "except",
        "false",
        "first",
        "from",
        "full",
        "group",
        "having",
        "ilike",
        "in",
        "inner",
        "insert",
        "intersect",
        "into",
        "is",
        "join",
        "last",
        "left",
        "like",
        "limit",
        "not",
        "null",
        "nulls",
        "offset",
        "on",
        "or",
        "order",
        "outer",
        "returning",
        "right",
        "select",
        "set",
        "then",
        "true",
        "union",
        "update",
        "using",
        "values",
        "when",
        "where",
    }
)
NON_COLUMN_WORDS = RESERVED | frozenset(
    {
        "any",
        "array",
        "at",
        "bigint",
        "blob",
        "bool",
        "boolean",
        "bytea",
        "char",
        "collate",
        "current_catalog",
        "current_schema",
        "current_user",
        "date",
        "datetime",
        "decimal",
        "double",
        "escape",
        "exists",
        "extract",
        "float",
        "int",
        "integer",
        "interval",
        "json",
        "jsonb",
        "localtime",
        "localtimestamp",
        "numeric",
        "partition",
        "precision",
        "real",
        "session_user",
        "smallint",
        "some",
        "system_user",
        "text",
        "time",
        "timestamp",
        "timestamptz",
        "uuid",
        "varchar",
        "zone",
    }
)


def _is_ident_start(char: str) -> bool:
    return char == "_" or char.isalpha()


def _is_ident_continue(char: str) -> bool:
    return char == "_" or char == "$" or char.isalnum()


def tokenize(sql: str) -> list[Token]:
    require(isinstance(sql, str) and sql, "SQL text must be a nonempty string")
    tokens: list[Token] = []
    index = 0
    length = len(sql)
    while index < length:
        char = sql[index]
        if char.isspace():
            index += 1
            continue
        if sql.startswith("--", index):
            newline = sql.find("\n", index + 2)
            index = length if newline < 0 else newline + 1
            continue
        if sql.startswith("/*", index):
            start = index
            if sql.startswith("/*!", index):
                raise ContractError("SQL: executable comments are not permitted")
            index += 2
            depth = 1
            while index < length and depth:
                if sql.startswith("/*", index):
                    depth += 1
                    index += 2
                elif sql.startswith("*/", index):
                    depth -= 1
                    index += 2
                else:
                    index += 1
            require(depth == 0, f"SQL: unterminated block comment at offset {start}")
            continue
        if char == "'":
            start = index
            index += 1
            value: list[str] = []
            while index < length:
                if sql[index] == "'":
                    if index + 1 < length and sql[index + 1] == "'":
                        value.append("'")
                        index += 2
                        continue
                    index += 1
                    break
                if sql[index] == "\\" and index + 1 < length:
                    value.append(sql[index + 1])
                    index += 2
                    continue
                value.append(sql[index])
                index += 1
            else:
                raise ContractError(f"SQL: unterminated string literal at offset {start}")
            tokens.append(Token("string", "".join(value), "".join(value), start, index))
            continue
        if char in {'"', "`"}:
            quote = char
            start = index
            index += 1
            value = []
            while index < length:
                if sql[index] == quote:
                    if index + 1 < length and sql[index + 1] == quote:
                        value.append(quote)
                        index += 2
                        continue
                    index += 1
                    break
                value.append(sql[index])
                index += 1
            else:
                raise ContractError(f"SQL: unterminated quoted identifier at offset {start}")
            identifier = "".join(value)
            tokens.append(
                Token(
                    "ident",
                    identifier,
                    identifier,
                    start,
                    index,
                    quoted=True,
                    quote=quote,
                )
            )
            continue
        if char == "$" and index + 1 < length and sql[index + 1].isdigit():
            start = index
            index += 2
            while index < length and sql[index].isdigit():
                index += 1
            value = sql[start:index]
            tokens.append(Token("placeholder", value, value, start, index))
            continue
        if char == "?":
            tokens.append(Token("placeholder", "?", "?", index, index + 1))
            index += 1
            continue
        if _is_ident_start(char):
            start = index
            index += 1
            while index < length and _is_ident_continue(sql[index]):
                index += 1
            value = sql[start:index]
            tokens.append(Token("ident", value, value.lower(), start, index))
            continue
        if char.isdigit():
            start = index
            index += 1
            while index < length and (sql[index].isdigit() or sql[index] == "."):
                index += 1
            value = sql[start:index]
            tokens.append(Token("number", value, value, start, index))
            continue
        if index + 1 < length and sql[index : index + 2] in {
            "<=",
            ">=",
            "<>",
            "!=",
            "||",
            "::",
        }:
            value = sql[index : index + 2]
            tokens.append(Token("operator", value, value, index, index + 2))
            index += 2
            continue
        tokens.append(Token("operator", char, char, index, index + 1))
        index += 1
    return tokens


def _is_keyword(token: Token, *names: str) -> bool:
    return token.kind == "ident" and not token.quoted and token.normalized in names


def _strip_terminator(tokens: list[Token]) -> list[Token]:
    while tokens and tokens[-1].kind == "operator" and tokens[-1].value == ";":
        tokens = tokens[:-1]
    require(
        all(token.value != ";" for token in tokens),
        "SQL: multiple statements are not permitted",
    )
    return tokens


def _top_level_keyword(
    tokens: list[Token],
    names: Iterable[str],
    start: int = 0,
    end: int | None = None,
) -> int | None:
    words = set(names)
    depth = 0
    for index in range(start, len(tokens) if end is None else end):
        token = tokens[index]
        if depth == 0 and token.kind == "ident" and not token.quoted and token.normalized in words:
            return index
        if token.value == "(":
            depth += 1
        elif token.value == ")":
            depth -= 1
            require(depth >= 0, "SQL: unmatched closing parenthesis")
    require(depth == 0, "SQL: unmatched opening parenthesis")
    return None


def _split_ranges(tokens: list[Token], start: int, end: int) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    depth = 0
    item_start = start
    for index in range(start, end):
        value = tokens[index].value
        if value == "(":
            depth += 1
        elif value == ")":
            depth -= 1
            require(depth >= 0, "SQL: unmatched closing parenthesis")
        elif value == "," and depth == 0:
            require(index > item_start, "SQL: empty list item")
            ranges.append((item_start, index))
            item_start = index + 1
    require(depth == 0, "SQL: unmatched parenthesis")
    require(end > item_start, "SQL: empty list item")
    ranges.append((item_start, end))
    return ranges


def _parse_name(tokens: list[Token], cursor: int) -> tuple[list[str], int]:
    require(cursor < len(tokens) and tokens[cursor].kind == "ident", f"SQL: expected identifier at token {cursor}")
    parts = [tokens[cursor].normalized]
    cursor += 1
    while cursor + 1 < len(tokens) and tokens[cursor].value == "." and tokens[cursor + 1].kind == "ident":
        parts.append(tokens[cursor + 1].normalized)
        cursor += 2
    require(len(parts) <= 3, f"SQL: qualified name has too many components: {'.'.join(parts)}")
    return parts, cursor


def _parse_relation(
    tokens: list[Token],
    cursor: int,
    *,
    outer: bool,
    skip: set[int],
) -> tuple[Relation, int]:
    parts, cursor = _parse_name(tokens, cursor)
    table = parts[-1]
    for index in range(cursor - (2 * len(parts) - 1), cursor):
        skip.add(index)
    alias = table
    if cursor < len(tokens) and _is_keyword(tokens[cursor], "as"):
        skip.add(cursor)
        cursor += 1
        require(cursor < len(tokens) and tokens[cursor].kind == "ident", "SQL: AS must be followed by an alias")
        alias = tokens[cursor].normalized
        skip.add(cursor)
        cursor += 1
    elif cursor < len(tokens) and tokens[cursor].kind == "ident" and not (
        tokens[cursor].quoted is False and tokens[cursor].normalized in RESERVED
    ):
        alias = tokens[cursor].normalized
        skip.add(cursor)
        cursor += 1
    return Relation(table=table, alias=alias, outer=outer), cursor


def _join_start(tokens: list[Token], cursor: int) -> bool:
    if cursor >= len(tokens):
        return False
    token = tokens[cursor]
    if token.value == ",":
        return True
    return _is_keyword(token, "join", "left", "right", "full", "inner", "cross")


def _consume_join(tokens: list[Token], cursor: int) -> tuple[str, int]:
    token = tokens[cursor]
    if _is_keyword(token, "join"):
        return "inner", cursor + 1
    if _is_keyword(token, "inner", "cross"):
        cursor += 1
        require(cursor < len(tokens) and _is_keyword(tokens[cursor], "join"), "SQL: expected JOIN")
        return token.normalized, cursor + 1
    if _is_keyword(token, "left", "right", "full"):
        mode = token.normalized
        cursor += 1
        if cursor < len(tokens) and _is_keyword(tokens[cursor], "outer"):
            cursor += 1
        require(cursor < len(tokens) and _is_keyword(tokens[cursor], "join"), "SQL: expected JOIN")
        return mode, cursor + 1
    raise ContractError(f"SQL: unsupported join syntax at token {cursor}")


def _parse_from(
    tokens: list[Token],
    start: int,
    end: int,
    dialect: str,
) -> tuple[tuple[Relation, ...], set[int]]:
    cursor = start
    skip: set[int] = set()
    relations: list[Relation] = []
    first, cursor = _parse_relation(tokens, cursor, outer=False, skip=skip)
    relations.append(first)
    while cursor < end:
        depth = 0
        while cursor < end:
            if depth == 0 and _join_start(tokens, cursor):
                break
            if tokens[cursor].value == "(":
                depth += 1
            elif tokens[cursor].value == ")":
                depth -= 1
                require(depth >= 0, "SQL: unmatched closing parenthesis in FROM")
            cursor += 1
        require(depth == 0, "SQL: unmatched parenthesis in FROM")
        if cursor >= end:
            break
        if tokens[cursor].value == ",":
            relation, cursor = _parse_relation(tokens, cursor + 1, outer=False, skip=skip)
            relations.append(relation)
            continue

        prior = tuple(relations)
        mode, cursor = _consume_join(tokens, cursor)
        require(
            mode != "full" or dialect != "mysql",
            "SQL/mysql: FULL OUTER JOIN is not supported",
        )
        relation, cursor = _parse_relation(
            tokens,
            cursor,
            outer=mode in {"left", "full"},
            skip=skip,
        )
        relations.append(relation)
        if mode != "cross":
            require(
                cursor < end and _is_keyword(tokens[cursor], "on", "using"),
                "SQL: JOIN requires an ON or USING clause",
            )
        if mode in {"right", "full"}:
            relations = [
                Relation(item.table, item.alias, True) if item in prior else item
                for item in relations
            ]
    aliases: set[str] = set()
    for relation in relations:
        require(relation.alias not in aliases, f"SQL: duplicate table alias {relation.alias}")
        aliases.add(relation.alias)
    return tuple(relations), skip


def _resolve_relation(
    relations: tuple[Relation, ...],
    qualifier: str,
    *,
    path: str,
) -> Relation:
    matches = [
        relation
        for relation in relations
        if relation.alias == qualifier
    ]
    require(matches, f"{path}: unknown table qualifier {qualifier!r}")
    require(len(matches) == 1, f"{path}: ambiguous table qualifier {qualifier!r}")
    return matches[0]


def _resolve_column_parts(
    parts: list[str],
    relations: tuple[Relation, ...],
    columns_by_table: dict[str, set[str]],
    path: str,
    *,
    unique_unqualified: bool,
) -> tuple[Relation, str]:
    require(parts and len(parts) <= 3, f"{path}: malformed column reference")
    if len(parts) == 1:
        matches = [
            (relation, parts[0])
            for relation in relations
            if columns_by_table.get(relation.table) is None
            or parts[0] in columns_by_table[relation.table]
        ]
        if unique_unqualified:
            require(len(matches) == 1, f"{path}: unqualified column is missing or ambiguous")
            return matches[0]
        require(len(relations) == 1, f"{path}: unqualified column in a multi-table query")
        relation = relations[0]
        column = parts[0]
    else:
        relation = _resolve_relation(relations, parts[-2], path=path)
        column = parts[-1]
    columns = columns_by_table.get(relation.table)
    if columns is not None:
        require(column in columns, f"{path}: unknown column {relation.table}.{column}")
    return relation, column


def _column_ref(
    tokens: list[Token],
    start: int,
    end: int,
    relations: tuple[Relation, ...],
    columns_by_table: dict[str, set[str]],
    path: str,
) -> tuple[Relation, str]:
    parts: list[str] = []
    last_was_part = False
    for index in range(start, end):
        token = tokens[index]
        if token.value == "*":
            raise ContractError(f"{path}: wildcard projections are forbidden")
        if (index - start) % 2 == 0:
            require(token.kind == "ident", f"{path}: projection must be an explicit column reference")
            parts.append(token.normalized)
            last_was_part = True
        else:
            require(token.value == ".", f"{path}: projection must be an explicit column reference")
            last_was_part = False
    require(last_was_part, f"{path}: malformed column reference")
    require(1 <= len(parts) <= 3, f"{path}: projection must be an explicit column reference")
    return _resolve_column_parts(
        parts,
        relations,
        columns_by_table,
        path,
        unique_unqualified=False,
    )


_COMPARISONS = frozenset({"=", "!=", "<>", "<", "<=", ">", ">="})
_WORD_COMPARISONS = frozenset({"like", "ilike"})


def _parts_before(tokens: list[Token], end: int) -> list[str] | None:
    index = end - 1
    if index < 0 or tokens[index].kind != "ident":
        return None
    parts = [tokens[index].normalized]
    index -= 1
    while index >= 1 and tokens[index].value == "." and tokens[index - 1].kind == "ident":
        parts.insert(0, tokens[index - 1].normalized)
        index -= 2
    return parts if len(parts) <= 3 else None


def _parts_after(tokens: list[Token], start: int) -> list[str] | None:
    index = start
    if index >= len(tokens) or tokens[index].kind != "ident":
        return None
    parts = [tokens[index].normalized]
    index += 1
    while index + 1 < len(tokens) and tokens[index].value == "." and tokens[index + 1].kind == "ident":
        parts.append(tokens[index + 1].normalized)
        index += 2
    return parts if len(parts) <= 3 else None


def _in_list_parts(tokens: list[Token], closing_index: int) -> list[str] | None:
    index = closing_index
    depth = 0
    while index >= 0:
        value = tokens[index].value
        if value == ")":
            depth += 1
        elif value == "(":
            if depth == 0:
                in_index = index - 1
                if in_index >= 0 and _is_keyword(tokens[in_index], "in"):
                    start = in_index
                    if in_index >= 1 and _is_keyword(tokens[in_index - 1], "not"):
                        start -= 1
                    return _parts_before(tokens, start)
                return None
            depth -= 1
        index -= 1
    return None


def _binding_for_placeholder(
    tokens: list[Token],
    index: int,
    relations: tuple[Relation, ...],
    columns_by_table: dict[str, set[str]],
) -> tuple[str, str] | None:
    previous = index - 1
    if previous >= 0:
        token = tokens[previous]
        if token.value in _COMPARISONS or (
            token.kind == "ident" and not token.quoted and token.normalized in _WORD_COMPARISONS
        ):
            operator_index = previous
            if (
                token.kind == "ident"
                and operator_index >= 1
                and _is_keyword(tokens[operator_index - 1], "not")
            ):
                operator_index -= 1
            parts = _parts_before(tokens, operator_index)
            if parts is not None:
                relation, column = _resolve_column_parts(
                    parts,
                    relations,
                    columns_by_table,
                    "SQL parameter binding",
                    unique_unqualified=True,
                )
                return relation.table, column
        if token.value in {"(", ","}:
            parts = _in_list_parts(tokens, previous)
            if parts is not None:
                relation, column = _resolve_column_parts(
                    parts,
                    relations,
                    columns_by_table,
                    "SQL parameter binding",
                    unique_unqualified=True,
                )
                return relation.table, column

    following = index + 1
    if following < len(tokens):
        token = tokens[following]
        if token.value in _COMPARISONS or (
            token.kind == "ident" and not token.quoted and token.normalized in _WORD_COMPARISONS
        ):
            parts = _parts_after(tokens, following + 1)
            if parts is not None:
                relation, column = _resolve_column_parts(
                    parts,
                    relations,
                    columns_by_table,
                    "SQL parameter binding",
                    unique_unqualified=True,
                )
                return relation.table, column
    return None


def _select_bindings(
    tokens: list[Token],
    relations: tuple[Relation, ...],
    columns_by_table: dict[str, set[str]],
) -> tuple[tuple[str, str] | None, ...]:
    return tuple(
        _binding_for_placeholder(tokens, index, relations, columns_by_table)
        for index, token in enumerate(tokens)
        if token.kind == "placeholder"
    )


def _parse_projections(
    tokens: list[Token],
    start: int,
    end: int,
    relations: tuple[Relation, ...],
    columns_by_table: dict[str, set[str]],
) -> tuple[Projection, ...]:
    projections: list[Projection] = []
    for item_index, (item_start, item_end) in enumerate(_split_ranges(tokens, start, end)):
        path = f"SQL projection {item_index + 1}"
        require(item_start < item_end, f"{path}: empty projection")
        for token in tokens[item_start:item_end]:
            require(token.value != "*", f"{path}: wildcard projections are forbidden")

        alias: str | None = None
        expression_start, expression_end = item_start, item_end
        as_index = _top_level_keyword(tokens, {"as"}, item_start, item_end)
        if as_index is not None:
            require(as_index > item_start, f"{path}: missing expression before AS")
            require(as_index + 2 == item_end, f"{path}: malformed alias")
            require(tokens[as_index + 1].kind == "ident", f"{path}: malformed alias")
            alias = tokens[as_index + 1].normalized
            expression_end = as_index
        else:
            try:
                _column_ref(tokens, item_start, item_end, relations, columns_by_table, path)
            except ContractError:
                if item_end - item_start >= 2 and tokens[item_end - 1].kind == "ident":
                    _column_ref(
                        tokens,
                        item_start,
                        item_end - 1,
                        relations,
                        columns_by_table,
                        path,
                    )
                    alias = tokens[item_end - 1].normalized
                    expression_end = item_end - 1
                else:
                    raise

        relation, column = _column_ref(
            tokens,
            expression_start,
            expression_end,
            relations,
            columns_by_table,
            path,
        )
        projections.append(
            Projection(
                relation.table,
                column,
                alias or column,
                relation.outer,
            )
        )
    return tuple(projections)


def _collect_refs(
    tokens: list[Token],
    skip: set[int],
    relations: tuple[Relation, ...],
    columns_by_table: dict[str, set[str]],
    output_names: set[str],
    projection_refs: set[tuple[str, str]],
) -> set[tuple[str, str]]:
    refs = set(projection_refs)
    alias_by_name: dict[str, Relation] = {}
    for relation in relations:
        alias_by_name[relation.alias] = relation

    for index, token in enumerate(tokens):
        if index in skip or token.kind != "ident":
            continue
        if index > 0 and tokens[index - 1].value == ".":
            continue
        if index + 1 < len(tokens) and tokens[index + 1].value == ".":
            if index + 2 < len(tokens) and tokens[index + 2].kind == "ident":
                relation = alias_by_name.get(token.normalized)
                if relation is not None:
                    column = tokens[index + 2].normalized
                    columns = columns_by_table.get(relation.table)
                    if columns is not None:
                        require(
                            column in columns,
                            f"SQL: unknown column {relation.table}.{column}",
                        )
                    refs.add((relation.table, column))
                elif not (
                    index + 3 < len(tokens)
                    and tokens[index + 3].value == "."
                ):
                    raise ContractError(f"SQL: unknown table qualifier {token.normalized!r}")
            continue
        if not token.quoted and token.normalized in NON_COLUMN_WORDS:
            continue
        if index + 1 < len(tokens) and tokens[index + 1].value == "(":
            continue
        if token.normalized in output_names or token.normalized in alias_by_name:
            continue
        matches: list[tuple[str, str]] = []
        for relation in relations:
            columns = columns_by_table.get(relation.table)
            if columns is not None and token.normalized in columns:
                matches.append((relation.table, token.normalized))
        if len(matches) == 1:
            refs.add(matches[0])
        elif len(matches) > 1:
            raise ContractError(f"SQL: unqualified column {token.normalized!r} is ambiguous")
        else:
            raise ContractError(f"SQL: unknown column {token.normalized!r}")
    return refs


def _analyze_select(
    sql: str,
    dialect: str,
    tokens: list[Token],
    columns_by_table: dict[str, set[str]],
) -> SqlAnalysis:
    require(
        dialect != "mysql"
        or not any(_is_keyword(token, "nulls") for token in tokens),
        "SQL/mysql: NULLS FIRST/LAST is not supported",
    )
    require(
        _top_level_keyword(tokens, {"union", "except", "intersect"}, 1) is None,
        "SQL: compound SELECT statements are not supported",
    )
    from_index = _top_level_keyword(tokens, {"from"}, 1)
    require(from_index is not None, "SQL: SELECT requires FROM")
    projection_start = 1
    if projection_start < from_index and _is_keyword(tokens[projection_start], "distinct", "all"):
        projection_start += 1
    require(projection_start < from_index, "SQL: SELECT requires an explicit projection")

    clause = _top_level_keyword(
        tokens,
        {
            "where",
            "group",
            "having",
            "order",
            "limit",
            "offset",
            "union",
            "except",
            "intersect",
            "returning",
        },
        from_index + 1,
    )
    from_end = len(tokens) if clause is None else clause
    relations, relation_skip = _parse_from(tokens, from_index + 1, from_end, dialect)
    projections = _parse_projections(
        tokens,
        projection_start,
        from_index,
        relations,
        columns_by_table,
    )
    projection_refs = {
        (projection.source_table, projection.source_column) for projection in projections
    }
    output_names = {projection.output_name for projection in projections}
    skip = set(range(projection_start, from_index)) | relation_skip
    refs = _collect_refs(
        tokens,
        skip,
        relations,
        columns_by_table,
        output_names,
        projection_refs,
    )
    placeholders = tuple(token for token in tokens if token.kind == "placeholder")
    bindings = _select_bindings(tokens, relations, columns_by_table)
    return SqlAnalysis(
        dialect=dialect,
        sql=sql,
        statement_kind="select",
        projections=projections,
        relations=relations,
        refs=frozenset(refs),
        outer_tables=frozenset(relation.table for relation in relations if relation.outer),
        placeholders=placeholders,
        bindings=bindings,
    )


def _analyze_insert(
    sql: str,
    dialect: str,
    tokens: list[Token],
    columns_by_table: dict[str, set[str]],
) -> SqlAnalysis:
    cursor = 1
    if cursor < len(tokens) and _is_keyword(tokens[cursor], "into"):
        cursor += 1
    parts, cursor = _parse_name(tokens, cursor)
    table = parts[-1]
    require(
        cursor < len(tokens) and tokens[cursor].value == "(",
        "SQL: INSERT requires an explicit target column list",
    )
    closing = None
    depth = 0
    for index in range(cursor, len(tokens)):
        if tokens[index].value == "(":
            depth += 1
        elif tokens[index].value == ")":
            depth -= 1
            if depth == 0:
                closing = index
                break
    require(closing is not None, "SQL: INSERT column list is not closed")
    columns: list[str] = []
    for start, end in _split_ranges(tokens, cursor + 1, closing):
        require(end - start == 1 and tokens[start].kind == "ident", "SQL: invalid INSERT column")
        columns.append(tokens[start].normalized)
    require(len(columns) == len(set(columns)), "SQL: duplicate INSERT column")
    cursor = closing + 1
    require(
        cursor < len(tokens) and _is_keyword(tokens[cursor], "values"),
        "SQL: INSERT must use an explicit VALUES list",
    )
    cursor += 1
    value_bindings: dict[int, tuple[str, str]] = {}
    while cursor < len(tokens):
        require(tokens[cursor].value == "(", "SQL: expected INSERT values tuple")
        depth = 0
        closing = None
        for index in range(cursor, len(tokens)):
            if tokens[index].value == "(":
                depth += 1
            elif tokens[index].value == ")":
                depth -= 1
                if depth == 0:
                    closing = index
                    break
        require(closing is not None, "SQL: INSERT values tuple is not closed")
        values = _split_ranges(tokens, cursor + 1, closing)
        require(len(values) == len(columns), "SQL: INSERT values count differs from its column list")
        for value_index, (start, end) in enumerate(values):
            if end - start == 1 and tokens[start].kind == "placeholder":
                value_bindings[tokens[start].start] = (table, columns[value_index])
        cursor = closing + 1
        if cursor < len(tokens) and tokens[cursor].value == ",":
            cursor += 1
            continue
        break
    require(cursor == len(tokens), "SQL: unsupported text after INSERT values")
    columns_set = columns_by_table.get(table)
    if columns_set is not None:
        for column in columns:
            require(column in columns_set, f"SQL: unknown INSERT column {table}.{column}")
    placeholders = tuple(token for token in tokens if token.kind == "placeholder")
    bindings = tuple(value_bindings.get(token.start) for token in placeholders)
    return SqlAnalysis(
        dialect=dialect,
        sql=sql,
        statement_kind="insert",
        projections=(),
        relations=(Relation(table, table, False),),
        refs=frozenset((table, column) for column in columns),
        outer_tables=frozenset(),
        placeholders=placeholders,
        bindings=bindings,
        insert_table=table,
        insert_columns=tuple(columns),
    )


def analyze_sql(
    sql: str,
    dialect: str,
    columns_by_table: dict[str, set[str]],
) -> SqlAnalysis:
    tokens = _strip_terminator(tokenize(sql))
    require(tokens, "SQL text is empty")
    expected_quote = "`" if dialect == "mysql" else '"'
    for token in tokens:
        require(
            not token.quoted or token.quote == expected_quote,
            f"SQL/{dialect}: identifiers must use {expected_quote!r} quoting",
        )
    require(tokens[0].kind == "ident", "SQL: expected SELECT or INSERT")
    if _is_keyword(tokens[0], "select"):
        return _analyze_select(sql, dialect, tokens, columns_by_table)
    if _is_keyword(tokens[0], "insert"):
        return _analyze_insert(sql, dialect, tokens, columns_by_table)
    raise ContractError("SQL: only SELECT and INSERT statements are supported")


def normalize_placeholders(sql: str, dialect: str) -> str:
    """Normalize PostgreSQL numbered placeholders to positional ones."""

    tokens = tokenize(sql)
    replacements: list[tuple[int, int]] = []
    for token in tokens:
        if token.kind != "placeholder":
            continue
        if dialect == "postgresql":
            require(re.fullmatch(r"\$[1-9][0-9]*", token.value) is not None, "SQL: invalid PostgreSQL placeholder")
            replacements.append((token.start, token.end))
        else:
            require(token.value == "?", f"SQL/{dialect}: numbered placeholders are not permitted")
    normalized = sql
    for start, end in reversed(replacements):
        normalized = normalized[:start] + "?" + normalized[end:]
    return normalized
