#!/usr/bin/env python3
"""Run the standalone SQL typed-query verifier."""

from __future__ import annotations

from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from typed_query.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
