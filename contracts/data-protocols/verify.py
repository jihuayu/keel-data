#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys

from verifylib.schema import assert_supported
from verifylib.util import ContractError, ROOT, load_json
from verifylib.verify_grpc import verify as verify_grpc
from verifylib.verify_otlp import verify as verify_otlp
from verifylib.verify_promrw import verify as verify_promrw
from verifylib.verify_protobuf import verify as verify_protobuf
from verifylib.verify_sql import verify as verify_sql


DOMAINS = {
    "protobuf": verify_protobuf,
    "grpc": verify_grpc,
    "sql": verify_sql,
    "otlp": verify_otlp,
    "promrw": verify_promrw,
}


def preflight() -> int:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if version != "0.5.0":
        raise ContractError(f"VERSION is {version!r}, expected '0.5.0'")
    schema_files = sorted((ROOT / "schemas").glob("*.schema.json"))
    if len(schema_files) != 15:
        raise ContractError(f"expected 15 JSON Schemas, found {len(schema_files)}")
    for path in schema_files:
        schema = load_json(path)
        assert_supported(schema)
        if schema.get("$id") is None:
            raise ContractError(f"{path.relative_to(ROOT)}: missing $id")
    return len(schema_files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify the Keel data-protocol contracts")
    parser.add_argument(
        "--domain",
        choices=["all", *DOMAINS],
        default="all",
        help="run one protocol domain instead of the complete bundle",
    )
    parser.add_argument("--json", action="store_true", help="emit a machine-readable summary")
    args = parser.parse_args(argv)

    try:
        schema_count = preflight()
        selected = DOMAINS if args.domain == "all" else {args.domain: DOMAINS[args.domain]}
        results = {}
        for name, function in selected.items():
            results[name] = function()
    except ContractError as error:
        if args.json:
            print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, sort_keys=True))
        else:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1

    summary = {
        "ok": True,
        "version": "0.5.0",
        "schemas": schema_count,
        "domains": results,
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        for name, result in results.items():
            details = ", ".join(f"{key}={value}" for key, value in sorted(result.items()))
            print(f"PASS {name}: {details}")
        print(
            f"PASS data-protocols v0.5.0: {schema_count} schemas, "
            f"{len(results)} domain group(s), 100%"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
