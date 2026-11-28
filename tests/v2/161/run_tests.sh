#!/usr/bin/env bash
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)
suite="$repo/tests/v2/161"
package="$repo/sql/typed-query"

export PYTHONDONTWRITEBYTECODE=1
export PYTHONHASHSEED=0

python3 "$suite/test_typed_query.py"
python3 "$package/verify.py" --contracts "$repo/contracts/data-protocols"
summary=$(python3 "$package/verify.py" --contracts "$repo/contracts/data-protocols" --json)
python3 - "$summary" <<'PY'
import json
import sys

summary = json.loads(sys.argv[1])
assert summary == {
    "dialects": 3,
    "drift_cases": 12,
    "drift_decisions": {"accept": 4, "reject": 8},
    "ok": True,
    "portable_types": 10,
    "queries": 4,
    "snapshots": 3,
    "version": "0.5.0",
}, summary
PY

printf '\nPASS DWU 161 typed-query verifier (0 skipped)\n'
