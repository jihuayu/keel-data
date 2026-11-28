"""Command-line entry point for the standalone typed-query verifier."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from ._json import ContractError
from .contract import verify_contract


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify the offline Keel SQL dialect, snapshot, query, and drift contract",
    )
    parser.add_argument(
        "--contracts",
        "--root",
        dest="contracts",
        help="path to contracts/data-protocols, its sql directory, or the repository root",
    )
    parser.add_argument("--json", action="store_true", help="emit a machine-readable summary")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        contract = verify_contract(args.contracts)
    except ContractError as error:
        if args.json:
            print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, sort_keys=True))
        else:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1

    summary = contract.summary()
    if args.json:
        print(
            json.dumps(
                {"ok": True, **summary},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0

    print(f"PASS SQL dialect matrix: {summary['portable_types']} portable types, {summary['dialects']} dialects")
    print(f"PASS SQL snapshots: {summary['snapshots']} canonical snapshots")
    print(f"PASS typed-query matrix: {summary['queries']} queries with explicit projections")
    decisions = summary["drift_decisions"]
    print(
        f"PASS schema drift: {summary['drift_cases']} cases "
        f"({decisions['accept']} accept, {decisions['reject']} reject)"
    )
    print(f"PASS typed-query SQL contract v{summary['version']}: 100%, 0 skipped")
    return 0
