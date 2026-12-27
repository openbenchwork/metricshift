from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "experiments") not in sys.path:
    sys.path.insert(0, str(ROOT / "experiments"))


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def catalog() -> dict:
    return json.loads((ROOT / "reports" / "catalog.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def reports() -> dict[str, dict]:
    names = [
        "s1_catalog_check.json",
        "repro.json",
        "rewrites.json",
        "promtool_results.json",
        "controls.json",
        "holdout_results.json",
        "holdout_manifest.json",
        "gate.json",
    ]
    return {
        name: json.loads((ROOT / "reports" / name).read_text(encoding="utf-8"))
        for name in names
    }
