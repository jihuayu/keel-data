"""Portable SQL type metadata, native bindings, and offline codecs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Context, Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
import math
import re
from typing import Any
from uuid import UUID

from ._json import ContractError, canonical_json, fields, load_json, parse_json, require


PORTABLE_KINDS = (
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
)
DIALECT_NAMES = ("postgresql", "mysql", "sqlite")
EXPECTED_BINDINGS = {
    "bool": {
        "postgresql": ("boolean", "bool"),
        "mysql": ("TINYINT(1)", "bool_i64"),
        "sqlite": ("INTEGER", "bool_i64"),
    },
    "integer": {
        "postgresql": ("bigint", "i64"),
        "mysql": ("BIGINT", "i64"),
        "sqlite": ("INTEGER", "i64"),
    },
    "float": {
        "postgresql": ("double precision", "f64"),
        "mysql": ("DOUBLE", "f64"),
        "sqlite": ("REAL", "f64"),
    },
    "decimal": {
        "postgresql": ("numeric({precision},{scale})", "decimal_text"),
        "mysql": ("DECIMAL({precision},{scale})", "decimal_text"),
        "sqlite": ("TEXT", "decimal_ascii"),
    },
    "text": {
        "postgresql": ("text", "utf8"),
        "mysql": ("VARCHAR(320)", "utf8"),
        "sqlite": ("TEXT", "utf8"),
    },
    "bytes": {
        "postgresql": ("bytea", "bytes"),
        "mysql": ("BLOB", "bytes"),
        "sqlite": ("BLOB", "bytes"),
    },
    "uuid": {
        "postgresql": ("uuid", "uuid_text"),
        "mysql": ("CHAR(36)", "uuid_text"),
        "sqlite": ("TEXT", "uuid_text"),
    },
    "date": {
        "postgresql": ("date", "date_iso"),
        "mysql": ("DATE", "date_iso"),
        "sqlite": ("TEXT", "date_iso"),
    },
    "timestamp": {
        "postgresql": ("timestamptz", "rfc3339_utc"),
        "mysql": ("DATETIME(6)", "utc_datetime6"),
        "sqlite": ("TEXT", "rfc3339_utc"),
    },
    "json": {
        "postgresql": ("jsonb", "json_text"),
        "mysql": ("JSON", "json_text"),
        "sqlite": ("TEXT", "json_text"),
    },
}
EXPECTED_DIALECTS = {
    "postgresql": {
        "display_name": "PostgreSQL",
        "identifier_quote": '"',
        "default_charset": "UTF8",
        "timestamp_codec": "timestamptz_utc",
        "features": {
            "returning": True,
            "upsert_conflict_target": True,
            "nulls_last_syntax": True,
            "native_uuid": True,
            "native_json": True,
            "zone_aware_timestamp": True,
            "exact_decimal": True,
        },
    },
    "mysql": {
        "display_name": "MySQL",
        "identifier_quote": "`",
        "default_charset": "utf8mb4",
        "timestamp_codec": "datetime6_utc",
        "features": {
            "returning": False,
            "upsert_conflict_target": True,
            "nulls_last_syntax": False,
            "native_uuid": False,
            "native_json": True,
            "zone_aware_timestamp": False,
            "exact_decimal": True,
        },
    },
    "sqlite": {
        "display_name": "SQLite",
        "identifier_quote": '"',
        "default_charset": "UTF-8",
        "timestamp_codec": "rfc3339_utc",
        "features": {
            "returning": True,
            "upsert_conflict_target": True,
            "nulls_last_syntax": True,
            "native_uuid": False,
            "native_json": False,
            "zone_aware_timestamp": False,
            "exact_decimal": True,
        },
    },
}


@dataclass(frozen=True)
class TypeBinding:
    kind: str
    dialect: str
    native_type_template: str
    codec: str
    lossless: bool

    def render(self, portable_type: dict[str, Any]) -> str:
        kind = portable_kind(portable_type)
        require(kind == self.kind, f"{self.dialect}: binding kind mismatch for {kind}")
        rendered = self.native_type_template
        if self.kind == "decimal":
            rendered = rendered.replace("{precision}", str(portable_type["precision"]))
            rendered = rendered.replace("{scale}", str(portable_type["scale"]))
        require("{" not in rendered and "}" not in rendered, f"{self.dialect}: unresolved native template")
        return rendered


@dataclass(frozen=True)
class DialectInfo:
    name: str
    display_name: str
    placeholder_style: str
    placeholder_token: str
    placeholder_start: int
    identifier_quote: str
    default_charset: str
    timestamp_codec: str
    features: dict[str, bool]
    nullability: dict[str, Any]

    def placeholder(self, parameter_index: int) -> str:
        require(parameter_index >= 0, "placeholder index must be nonnegative")
        if self.placeholder_style == "numbered":
            return f"${parameter_index + self.placeholder_start}"
        require(self.placeholder_style == "positional", f"{self.name}: unsupported placeholder style")
        return self.placeholder_token


@dataclass(frozen=True)
class DialectMatrix:
    version: str
    portable_types: tuple[str, ...]
    dialects: dict[str, DialectInfo]
    bindings: dict[tuple[str, str], TypeBinding]

    @classmethod
    def from_data(cls, value: Any) -> "DialectMatrix":
        fields(value, ("schema", "version", "portable_types", "dialects"), "dialect matrix")
        require(
            value["schema"] == "keel.sql.dialect-matrix.v1",
            "dialect matrix: expected schema keel.sql.dialect-matrix.v1",
        )
        require(value["version"] == "0.5.0", "dialect matrix: expected version 0.5.0")
        entries = value["portable_types"]
        require(isinstance(entries, list), "dialect matrix.portable_types: expected an array")

        kinds: list[str] = []
        bindings: dict[tuple[str, str], TypeBinding] = {}
        for index, entry in enumerate(entries):
            path = f"dialect matrix.portable_types[{index}]"
            fields(entry, ("kind", "description", "mappings"), path)
            kind = entry["kind"]
            require(kind in PORTABLE_KINDS, f"{path}: unsupported portable type {kind!r}")
            require(kind not in kinds, f"{path}: duplicate portable type {kind!r}")
            require(isinstance(entry["description"], str) and entry["description"], f"{path}: empty description")
            mappings = entry["mappings"]
            fields(mappings, DIALECT_NAMES, f"{path}.mappings")
            kinds.append(kind)
            for dialect in DIALECT_NAMES:
                native = mappings[dialect]
                fields(
                    native,
                    ("native_type_template", "codec", "lossless"),
                    f"{path}.{dialect}",
                    optional=("note",),
                )
                require(
                    isinstance(native["native_type_template"], str) and native["native_type_template"],
                    f"{path}.{dialect}: empty native type template",
                )
                require(
                    isinstance(native["codec"], str) and native["codec"],
                    f"{path}.{dialect}: empty codec",
                )
                require(native["lossless"] is True, f"{path}.{dialect}: mapping must be lossless")
                if "note" in native:
                    require(
                        isinstance(native["note"], str) and native["note"],
                        f"{path}.{dialect}: note must be nonempty text",
                    )
                bindings[(kind, dialect)] = TypeBinding(
                    kind=kind,
                    dialect=dialect,
                    native_type_template=native["native_type_template"],
                    codec=native["codec"],
                    lossless=native["lossless"],
                )

        require(tuple(kinds) == PORTABLE_KINDS, f"dialect matrix: portable type order/coverage differs: {kinds}")
        for kind, mappings in EXPECTED_BINDINGS.items():
            for dialect, expected in mappings.items():
                binding = bindings[(kind, dialect)]
                actual = (binding.native_type_template, binding.codec)
                require(
                    actual == expected,
                    f"dialect matrix.{kind}.{dialect}: expected binding {expected}, found {actual}",
                )
        dialect_data = value["dialects"]
        fields(dialect_data, DIALECT_NAMES, "dialect matrix.dialects")
        dialects: dict[str, DialectInfo] = {}
        for name in DIALECT_NAMES:
            path = f"dialect matrix.dialects.{name}"
            item = dialect_data[name]
            fields(
                item,
                (
                    "display_name",
                    "placeholder",
                    "identifier_quote",
                    "default_charset",
                    "timestamp_codec",
                    "features",
                    "nullability",
                ),
                path,
            )
            placeholder = item["placeholder"]
            fields(placeholder, ("style", "token", "start"), f"{path}.placeholder")
            expected = {
                "postgresql": ("numbered", "$N", 1),
                "mysql": ("positional", "?", 0),
                "sqlite": ("positional", "?", 0),
            }[name]
            actual = (
                placeholder["style"],
                placeholder["token"],
                placeholder["start"],
            )
            require(
                isinstance(placeholder["style"], str)
                and isinstance(placeholder["token"], str)
                and type(placeholder["start"]) is int,
                f"{path}.placeholder: invalid member types",
            )
            require(actual == expected, f"{path}: placeholder metadata differs")
            nullability = item["nullability"]
            fields(nullability, ("ddl", "enforced", "outer_join_widens"), f"{path}.nullability")
            require(
                nullability
                == {
                    "ddl": "NULL | NOT NULL",
                    "enforced": True,
                    "outer_join_widens": True,
                },
                f"{path}: nullability rules differ",
            )
            features = item["features"]
            fields(
                features,
                (
                    "returning",
                    "upsert_conflict_target",
                    "nulls_last_syntax",
                    "native_uuid",
                    "native_json",
                    "zone_aware_timestamp",
                    "exact_decimal",
                ),
                f"{path}.features",
            )
            require(
                all(type(flag) is bool for flag in features.values()),
                f"{path}.features: values must be boolean",
            )
            expected_dialect = EXPECTED_DIALECTS[name]
            require(
                item["display_name"] == expected_dialect["display_name"],
                f"{path}: display_name differs from the pinned contract",
            )
            require(
                item["identifier_quote"] == expected_dialect["identifier_quote"],
                f"{path}: identifier_quote differs from the pinned contract",
            )
            require(
                item["default_charset"] == expected_dialect["default_charset"],
                f"{path}: default_charset differs from the pinned contract",
            )
            require(
                item["timestamp_codec"] == expected_dialect["timestamp_codec"],
                f"{path}: timestamp_codec differs from the pinned contract",
            )
            require(
                features == expected_dialect["features"],
                f"{path}.features: feature flags differ from the pinned contract",
            )
            dialects[name] = DialectInfo(
                name=name,
                display_name=item["display_name"],
                placeholder_style=placeholder["style"],
                placeholder_token=placeholder["token"],
                placeholder_start=placeholder["start"],
                identifier_quote=item["identifier_quote"],
                default_charset=item["default_charset"],
                timestamp_codec=item["timestamp_codec"],
                features=dict(features),
                nullability=dict(nullability),
            )
        return cls(
            version=value["version"],
            portable_types=tuple(kinds),
            dialects=dialects,
            bindings=bindings,
        )

    def binding(self, dialect: str, portable_type: dict[str, Any]) -> TypeBinding:
        require(dialect in self.dialects, f"unsupported dialect {dialect!r}")
        kind = portable_kind(portable_type)
        return self.bindings[(kind, dialect)]

    def native_type(self, dialect: str, portable_type: dict[str, Any]) -> str:
        return self.binding(dialect, portable_type).render(portable_type)

    def encode(
        self,
        dialect: str,
        portable_type: dict[str, Any],
        value: Any,
        *,
        nullable: bool = False,
        serialized_json: bool = False,
    ) -> Any:
        binding = self.binding(dialect, portable_type)
        if serialized_json:
            require(binding.codec == "json_text", "serialized_json requires a portable JSON type")
            return canonical_json(parse_json(value)).decode("utf-8")
        return _codec_value(
            binding,
            portable_type,
            value,
            decode=False,
            nullable=nullable,
        )

    def decode(
        self,
        dialect: str,
        portable_type: dict[str, Any],
        value: Any,
        *,
        nullable: bool = False,
    ) -> Any:
        return _codec_value(
            self.binding(dialect, portable_type),
            portable_type,
            value,
            decode=True,
            nullable=nullable,
        )


def load_dialect_matrix(path: str | Path) -> DialectMatrix:
    return DialectMatrix.from_data(load_json(path))


def default_contract_root() -> Path:
    return Path(__file__).resolve().parents[3] / "contracts" / "data-protocols"


@lru_cache(maxsize=1)
def load_default_dialect_matrix() -> DialectMatrix:
    return load_dialect_matrix(default_contract_root() / "sql" / "dialects.json")


def portable_kind(portable_type: Any) -> str:
    require(isinstance(portable_type, dict), f"invalid portable type {portable_type!r}")
    kind = portable_type.get("kind")
    require(isinstance(kind, str) and kind in PORTABLE_KINDS, f"invalid portable type {portable_type!r}")
    if kind == "decimal":
        fields(portable_type, ("kind", "precision", "scale"), "portable decimal type")
        precision = portable_type["precision"]
        scale = portable_type["scale"]
        require(
            type(precision) is int
            and type(scale) is int
            and 1 <= precision <= 38
            and 0 <= scale <= precision,
            f"invalid decimal precision/scale: {portable_type!r}",
        )
        return kind
    expected = {
        "integer": {"bits": 64, "signed": True},
        "float": {"bits": 64},
        "timestamp": {"timezone": "utc"},
    }.get(kind, {})
    fields(portable_type, ("kind", *expected), "portable type")
    for name, value in expected.items():
        require(
            type(portable_type[name]) is type(value) and portable_type[name] == value,
            f"invalid portable type {portable_type!r}",
        )
    return kind


def native_type(dialect: str, portable_type: dict[str, Any], matrix: DialectMatrix | None = None) -> str:
    return (matrix or load_default_dialect_matrix()).native_type(dialect, portable_type)


def binding_for(
    dialect: str,
    portable_type: dict[str, Any],
    matrix: DialectMatrix | None = None,
) -> TypeBinding:
    return (matrix or load_default_dialect_matrix()).binding(dialect, portable_type)


def encode(
    dialect: str,
    portable_type: dict[str, Any],
    value: Any,
    *,
    nullable: bool = False,
    serialized_json: bool = False,
    matrix: DialectMatrix | None = None,
) -> Any:
    return (matrix or load_default_dialect_matrix()).encode(
        dialect,
        portable_type,
        value,
        nullable=nullable,
        serialized_json=serialized_json,
    )


def decode(
    dialect: str,
    portable_type: dict[str, Any],
    value: Any,
    *,
    nullable: bool = False,
    matrix: DialectMatrix | None = None,
) -> Any:
    return (matrix or load_default_dialect_matrix()).decode(
        dialect,
        portable_type,
        value,
        nullable=nullable,
    )


_DECIMAL_TEXT = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_DATE_TEXT = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_CLOCK_TEXT = r"[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
_ZONED_TIMESTAMP = re.compile(
    rf"{_DATE_TEXT}[T ]{_CLOCK_TEXT}"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
_LOCAL_TIMESTAMP = re.compile(rf"{_DATE_TEXT}[T ]{_CLOCK_TEXT}")


def _decimal_value(value: Any, portable_type: dict[str, Any], *, sqlite_text: bool) -> Decimal:
    require(
        isinstance(value, Decimal)
        or isinstance(value, str)
        and _DECIMAL_TEXT.fullmatch(value) is not None,
        "expected a Decimal or exact decimal text",
    )
    if sqlite_text:
        require(isinstance(value, str), "SQLite exact decimal requires text")
    try:
        exact = Decimal(value)
    except InvalidOperation as error:
        raise ContractError("invalid decimal value") from error
    quantum = Decimal((0, (1,), -portable_type["scale"]))
    try:
        scaled = Context(prec=portable_type["precision"]).quantize(exact, quantum)
    except InvalidOperation as error:
        raise ContractError("decimal exceeds its declared precision or scale") from error
    require(
        exact.is_finite() and exact == scaled,
        "decimal exceeds its declared precision or scale",
    )
    return scaled


def _parse_datetime(value: Any, *, zoned: bool) -> datetime:
    if isinstance(value, str):
        pattern = _ZONED_TIMESTAMP if zoned else _LOCAL_TIMESTAMP
        require(pattern.fullmatch(value) is not None, "invalid timestamp text or precision")
        value = datetime.fromisoformat(value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value)
    require(isinstance(value, datetime), "expected a datetime or timestamp text")
    return value


def _encode_timestamp(value: Any, codec: str) -> Any:
    instant = _parse_datetime(value, zoned=isinstance(value, str))
    require(instant.utcoffset() is not None, "expected a timezone-aware timestamp")
    instant = instant.astimezone(timezone.utc)
    if codec == "utc_datetime6":
        return instant.replace(tzinfo=None)
    return instant.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _decode_timestamp(value: Any, codec: str) -> datetime:
    if codec == "utc_datetime6":
        instant = _parse_datetime(value, zoned=False)
        require(instant.tzinfo is None, "MySQL DATETIME(6) must not carry a time zone")
        return instant.replace(tzinfo=timezone.utc)
    instant = _parse_datetime(value, zoned=True)
    require(instant.utcoffset() is not None, "expected a timezone-aware timestamp")
    return instant.astimezone(timezone.utc)


def _codec_value(
    binding: TypeBinding,
    portable_type: dict[str, Any],
    value: Any,
    *,
    decode: bool,
    nullable: bool,
) -> Any:
    if value is None:
        require(nullable, "NULL is forbidden for a non-nullable value")
        return None

    codec = binding.codec
    try:
        if codec == "bool_i64":
            if decode:
                require(type(value) is int and value in (0, 1), "expected boolean 0 or 1")
                return bool(value)
            require(type(value) is bool, "expected a bool")
            return int(value)
        if codec == "bool":
            require(type(value) is bool, "expected a bool")
            return value
        if codec == "i64":
            require(
                type(value) is int and -(2**63) <= value < 2**63,
                "expected a signed 64-bit integer",
            )
            return value
        if codec == "f64":
            require(
                type(value) in (int, float) and math.isfinite(value),
                "expected a finite binary64 float",
            )
            return float(value)
        if codec in {"decimal_text", "decimal_ascii"}:
            exact = _decimal_value(
                value,
                portable_type,
                sqlite_text=codec == "decimal_ascii" and decode,
            )
            return exact if decode else format(exact, "f")
        if codec == "utf8":
            require(isinstance(value, str), "expected UTF-8 text")
            value.encode("utf-8")
            return value
        if codec == "bytes":
            require(isinstance(value, (bytes, bytearray)), "expected bytes")
            return bytes(value)
        if codec == "uuid_text":
            require(isinstance(value, (UUID, str)), "expected a UUID or UUID text")
            canonical = str(value if isinstance(value, UUID) else UUID(value))
            return canonical
        if codec == "date_iso":
            if isinstance(value, str):
                require(re.fullmatch(_DATE_TEXT, value) is not None, "expected ISO date text")
                civil = date.fromisoformat(value)
            else:
                require(type(value) is date, "expected a civil date")
                civil = value
            return civil if decode else civil.isoformat()
        if codec in {"utc_datetime6", "rfc3339_utc"}:
            if decode and binding.dialect == "sqlite":
                require(isinstance(value, str), "SQLite UTC timestamp requires text")
            return _decode_timestamp(value, codec) if decode else _encode_timestamp(value, codec)
        if codec == "json_text":
            if decode:
                require(isinstance(value, (str, bytes)), "JSON codec requires JSON text")
                return parse_json(value)
            return canonical_json(value).decode("utf-8")
        raise ContractError(f"{binding.dialect}: unsupported codec {codec!r}")
    except ContractError:
        raise
    except (UnicodeError, ValueError, OverflowError, TypeError) as error:
        raise ContractError(f"invalid {binding.dialect} {binding.kind} value: {error}") from error
