#!/usr/bin/env python3
"""Evaluate the pre-registered metricshift gate and emit reports/gate.json."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"


def _load(name: str) -> dict:
    path = REPORTS / name
    return json.loads(path.read_text(encoding="utf-8"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def evaluate() -> dict:
    s1 = _load("s1_catalog_check.json")
    catalog = json.loads((REPORTS / "catalog.json").read_text(encoding="utf-8"))
    repro = _load("repro.json")
    rewrites = _load("rewrites.json")
    prom = _load("promtool_results.json")
    controls = _load("controls.json")
    holdout = _load("holdout_results.json")
    manifest = _load("holdout_manifest.json")

    vllm_count = len(catalog["products"]["vllm"]["releases"])
    sglang_count = len(catalog["products"]["sglang"]["releases"])
    dcgm_count = len(catalog["products"]["dcgm-exporter"]["releases"])
    csv_checks = s1["dcgm-exporter"].get("csv_checks", [])
    dcgm_exact = bool(
        s1["dcgm-exporter"].get("csv_exact_match")
        and csv_checks
        and all(c.get("passed") is True for c in csv_checks)
        and len(csv_checks) == dcgm_count
    )
    s1_passed = vllm_count >= 8 and sglang_count >= 4 and dcgm_count >= 3 and dcgm_exact
    s1_criterion = {
        "id": "S1",
        "description": (
            "Catalogs cover >=8 vLLM, >=4 SGLang and >=3 dcgm-exporter releases; "
            "dcgm names match shipped counter CSVs exactly."
        ),
        "threshold": {
            "vllm_releases": ">=8",
            "sglang_releases": ">=4",
            "dcgm_exporter_releases": ">=3",
            "dcgm_csv_exact_match": True,
        },
        "observed": {
            "vllm_releases": vllm_count,
            "sglang_releases": sglang_count,
            "dcgm_exporter_releases": dcgm_count,
            "dcgm_csv_exact_match": dcgm_exact,
            "dcgm_csv_releases_checked": sorted(c["release"] for c in csv_checks),
        },
        "passed": s1_passed,
    }

    failures = repro.get("failures", [])
    reproduced_ids = [f["id"] for f in failures if f.get("reproduced") is True]
    reproduced_count = len(reproduced_ids)
    s2_passed = reproduced_count >= 5
    s2_criterion = {
        "id": "S2",
        "description": (
            "Reproduce >=5 of 6 failures at pinned pre-fix commits: SkyPilot #11627, "
            "AIBrix #3730, odh #1024, llm-d #2779, llm-d-benchmark #2185, rocm-cli #77."
        ),
        "threshold": ">=5 of 6 failures reproduced",
        "observed": {
            "total": len(failures),
            "reproduced": reproduced_count,
            "reproduced_ids": reproduced_ids,
        },
        "passed": s2_passed,
    }

    case_ids = [c["id"] for c in rewrites.get("cases", [])]
    prom_cases = prom.get("cases", [])
    total_cases = len(prom_cases)
    unit_cases = sum(
        1
        for c in prom_cases
        if c.get("unit_changed") is True
    )
    identical = sum(
        1
        for c in prom_cases
        if c.get("old_passed") is True
        and c.get("new_passed") is True
        and c.get("mixed_passed") is True
    )
    rate = (identical / total_cases) if total_cases else 0.0
    ids_match = sorted(case_ids) == sorted(c["id"] for c in prom_cases)
    s3_passed = (
        total_cases >= 150 and unit_cases >= 40 and rate >= 0.98 and ids_match
    )
    s3_criterion = {
        "id": "S3",
        "description": (
            ">=150 rewrite cases, >=40 with unit changes; >=98% fire identically via "
            "`promtool test rules` on old/new/mixed series."
        ),
        "threshold": {
            "rewrite_cases": ">=150",
            "unit_change_cases": ">=40",
            "identical_fire_rate": ">=0.98",
        },
        "observed": {
            "rewrite_cases": total_cases,
            "unit_change_cases": unit_cases,
            "identical_fire_cases": identical,
            "identical_fire_rate": round(rate, 6),
            "promtool_version": prom.get("promtool_version"),
            "rewrite_ids_match_promtool_results": ids_match,
        },
        "passed": s3_passed,
    }

    control_entries = controls.get("controls", [])
    control_total = len(control_entries)
    false_positives = sum(1 for c in control_entries if c.get("false_positive") is True)
    fp_rate = (false_positives / control_total) if control_total else 1.0
    s4_passed = control_total >= 50 and fp_rate <= 0.02
    s4_criterion = {
        "id": "S4",
        "description": "<=2% false positives on >=50 unaffected queries.",
        "threshold": {"controls": ">=50", "false_positive_rate": "<=0.02"},
        "observed": {
            "controls": control_total,
            "false_positives": false_positives,
            "false_positive_rate": round(fp_rate, 6),
        },
        "passed": s4_passed,
    }

    holdout_path = ROOT / "experiments" / "holdout.json"
    holdout_hash_ok = manifest.get("holdout_sha256") == _sha(holdout_path)
    holdout_safe_changes = [
        c["id"]
        for c in holdout.get("cases", [])
        if c.get("rewrite_safe") is True and c.get("safe_change") is True
    ]
    k1_triggered = reproduced_count < 4
    k2_triggered = len(holdout_safe_changes) > 0
    kill_criteria = [
        {
            "id": "K1",
            "description": "Fewer than 4 failures reproduce.",
            "observed": {"reproduced": reproduced_count, "total": len(failures)},
            "triggered": k1_triggered,
        },
        {
            "id": "K2",
            "description": (
                "Any holdout rewrite marked safe changes when an alert fires."
            ),
            "observed": {
                "holdout_total": len(holdout.get("cases", [])),
                "safe_rewrites": sum(
                    1 for c in holdout.get("cases", []) if c.get("rewrite_safe") is True
                ),
                "safe_changes": len(holdout_safe_changes),
                "safe_change_ids": holdout_safe_changes,
                "holdout_sha256": manifest.get("holdout_sha256"),
                "holdout_hash_matches_file": holdout_hash_ok,
            },
            "triggered": k2_triggered,
        },
    ]

    criteria = [s1_criterion, s2_criterion, s3_criterion, s4_criterion]
    all_success_passed = all(c["passed"] for c in criteria)
    kill_triggered = any(k["triggered"] for k in kill_criteria)
    gate_passed = bool(all_success_passed and not kill_triggered and holdout_hash_ok)
    return {
        "schema_version": 1,
        "project": "metricshift",
        "criteria": criteria,
        "kill_criteria": kill_criteria,
        "all_success_passed": all_success_passed,
        "kill_triggered": kill_triggered,
        "holdout_hash_valid": holdout_hash_ok,
        "gate_passed": gate_passed,
        "gate_source": "GATE.md (batch-09-selected.md metricshift pre-registered gate)",
        "evidence_files": {
            "catalog": "reports/catalog.json",
            "s1": "reports/s1_catalog_check.json",
            "s2": "reports/repro.json",
            "s3": "reports/rewrites.json, reports/promtool_results.json, reports/promtool/",
            "s4": "reports/controls.json",
            "k2": "reports/holdout_results.json, reports/holdout_manifest.json",
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", choices=["s1", "s2", "s3", "s4", "k1", "k2"])
    args = parser.parse_args(argv)
    result = evaluate()
    if args.check:
        key = args.check
        if key.startswith("s"):
            item = next(c for c in result["criteria"] if c["id"].lower() == key)
            print(json.dumps(item, indent=2, sort_keys=True))
            return 0 if item["passed"] else 1
        item = next(k for k in result["kill_criteria"] if k["id"].lower() == key)
        print(json.dumps(item, indent=2, sort_keys=True))
        return 0 if not item["triggered"] else 1
    (REPORTS / "gate.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["gate_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
