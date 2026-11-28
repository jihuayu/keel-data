"""End-to-end verification of the pinned SQL dialect contract."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._json import ContractError, require
from .bindings import PORTABLE_KINDS, DialectMatrix, default_contract_root, load_dialect_matrix
from .drift import load_drift_cases, verify_drift_cases
from .queries import load_query_matrix
from .snapshot import load_snapshots


@dataclass(frozen=True)
class Contract:
    root: Path
    matrix: DialectMatrix
    snapshots: dict[str, dict[str, Any]]
    queries: list[dict[str, Any]]
    drift_fixture: dict[str, Any]
    drift_result: dict[str, Any]

    def summary(self) -> dict[str, Any]:
        return {
            "version": self.matrix.version,
            "portable_types": len(self.matrix.portable_types),
            "dialects": len(self.matrix.dialects),
            "snapshots": len(self.snapshots),
            "queries": len(self.queries),
            "drift_cases": self.drift_result["count"],
            "drift_decisions": dict(self.drift_result["decisions"]),
        }


def resolve_contract_root(root: str | Path | None = None) -> Path:
    candidate = Path(root) if root is not None else default_contract_root()
    if (candidate / "sql" / "dialects.json").is_file():
        return candidate.resolve()
    if (candidate / "dialects.json").is_file() and (candidate / "fixtures").is_dir():
        return candidate.parent.resolve()
    nested = candidate / "contracts" / "data-protocols"
    if (nested / "sql" / "dialects.json").is_file():
        return nested.resolve()
    raise ContractError(f"{candidate}: SQL contract root not found")


def verify_contract(root: str | Path | None = None) -> Contract:
    contract_root = resolve_contract_root(root)
    version_file = contract_root / "VERSION"
    try:
        bundle_version = version_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as error:
        raise ContractError(f"{version_file}: {error}") from error
    require(bundle_version == "0.5.0", f"contract bundle VERSION is {bundle_version!r}, expected 0.5.0")
    sql_root = contract_root / "sql"
    fixtures = sql_root / "fixtures"
    matrix = load_dialect_matrix(sql_root / "dialects.json")
    snapshots = load_snapshots(fixtures / "schema-snapshots.json", matrix)
    queries = load_query_matrix(fixtures / "typed-query-matrix.json", snapshots, matrix)
    drift_fixture = load_drift_cases(fixtures / "drift-cases.json")
    drift_result = verify_drift_cases(snapshots, queries, drift_fixture, matrix)

    require(matrix.portable_types == PORTABLE_KINDS, "contract portable type order differs")
    require(len(matrix.portable_types) == 10, "contract must define ten portable types")
    require(set(matrix.dialects) == {"postgresql", "mysql", "sqlite"}, "contract dialect coverage differs")
    require(set(snapshots) == set(matrix.dialects), "contract snapshot coverage differs")
    require(len(queries) == 4, "contract must define four typed queries")
    require(drift_result["count"] == 12, "contract must define twelve drift cases")
    require(
        drift_result["decisions"] == {"accept": 4, "reject": 8},
        "contract drift decision coverage differs",
    )
    return Contract(
        root=contract_root,
        matrix=matrix,
        snapshots=snapshots,
        queries=queries,
        drift_fixture=drift_fixture,
        drift_result=drift_result,
    )
