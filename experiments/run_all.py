#!/usr/bin/env python3
"""Regenerate all checked-in catalog and report evidence deterministically."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPTS = [
    "experiments/fetch_sources.py",
    "experiments/build_catalog.py",
    "experiments/run_repro.py",
    "experiments/generate_cases.py",
    "experiments/run_promtool.py",
    "experiments/run_holdout.py",
    "experiments/check_gate.py",
]


def main() -> int:
    for script in SCRIPTS:
        print(f"==> {script}", flush=True)
        proc = subprocess.run([sys.executable, str(ROOT / script)], cwd=ROOT, check=False)
        if proc.returncode != 0:
            print(f"{script} failed with exit code {proc.returncode}", file=sys.stderr)
            return proc.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
