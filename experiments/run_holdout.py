#!/usr/bin/env python3
"""Run the pre-registered holdout set through real promtool and enforce K2."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fetch_sources import BIN, fetch  # noqa: E402

from metricshift.catalog import RewriteRules, load_catalog  # noqa: E402
from metricshift.promql import rewrite_expression  # noqa: E402

REPORTS = ROOT / "reports"
RUNTIME = ROOT / ".runtime"
PROMTOOL = BIN / "promtool"
HOLDOUT = ROOT / "experiments" / "holdout.json"


def run_scenario(entry: dict, scenario: str, expr: str, expected_alerts: list[dict]) -> dict:
    hid = entry["id"]
    alert_name = f"MS_H_{hid}"
    alert_expr = f"({expr}) {entry['operator']} {entry['threshold']}"
    annotation = {"summary": f"metricshift holdout {hid}"}
    rules = {
        "groups": [
            {
                "name": f"ms_h_{hid}",
                "rules": [
                    {
                        "alert": alert_name,
                        "expr": alert_expr,
                        "labels": {"severity": "warning"},
                        "annotations": annotation,
                    }
                ],
            }
        ]
    }
    input_series = []
    for s in entry["series"].get(scenario, []):
        label_str = ",".join(f'{k}="{v}"' for k, v in sorted(s["labels"].items()))
        input_series.append(
            {"series": f"{s['metric']}{{{label_str}}}", "values": s["values"]}
        )
    exp_alerts = [
        {"exp_labels": labels, "exp_annotations": annotation} for labels in expected_alerts
    ]
    test = {
        "rule_files": ["rules.yml"],
        "evaluation_interval": "1m",
        "tests": [
            {
                "name": f"{hid}-{scenario}",
                "interval": "1m",
                "input_series": input_series,
                "alert_rule_test": [
                    {
                        "eval_time": "10m",
                        "alertname": alert_name,
                        "exp_alerts": exp_alerts,
                    }
                ],
            }
        ],
    }
    with tempfile.TemporaryDirectory(dir=RUNTIME, prefix="holdout_") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "rules.yml").write_text(yaml.safe_dump(rules, sort_keys=False), encoding="utf-8")
        (tmp_path / "test.yml").write_text(yaml.safe_dump(test, sort_keys=False), encoding="utf-8")
        proc = subprocess.run(
            [str(PROMTOOL), "test", "rules", "test.yml"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return {
            "passed": proc.returncode == 0,
            "output": (proc.stdout + "\n" + proc.stderr).strip()[:1500] if proc.returncode != 0 else "SUCCESS",
        }


def main() -> int:
    fetch(verbose=False)
    REPORTS.mkdir(exist_ok=True)
    RUNTIME.mkdir(exist_ok=True)
    catalog = load_catalog()
    rules = RewriteRules.from_catalog(catalog)
    raw = HOLDOUT.read_bytes()
    holdout = json.loads(raw)
    manifest = {
        "holdout_sha256": hashlib.sha256(raw).hexdigest(),
        "holdout_count": len(holdout["cases"]),
        "file": "experiments/holdout.json",
        "registered_before_scored_run": True,
    }
    (REPORTS / "holdout_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    results = []
    safe_changes = []
    for entry in holdout["cases"]:
        res = rewrite_expression(entry["value_expr"], rules)
        safe = bool(res.safe and res.changed)
        scenario_passed: dict[str, bool | None] = {}
        scenario_outputs: dict[str, str] = {}
        # Baseline old expression must pass the pre-registered expected alerts.
        for scenario, expr in [("old", entry["value_expr"]), ("new", res.new), ("mixed", res.mixed)]:
            if expr is None:
                scenario_passed[scenario] = None
                scenario_outputs[scenario] = res.reason or "mixed_not_supported"
                continue
            out = run_scenario(
                entry, scenario, expr, entry["expected_alerts"].get(scenario, [])
            )
            scenario_passed[scenario] = out["passed"]
            if not out["passed"]:
                scenario_outputs[scenario] = out["output"]
        safe_change = False
        if safe:
            if scenario_passed.get("new") is False or scenario_passed.get("mixed") is False:
                safe_change = True
                safe_changes.append(entry["id"])
        entry_result = {
            "id": entry["id"],
            "description": entry["description"],
            "rewrite_safe": safe,
            "rewrite_changed": res.changed,
            "mixed_safe": res.mixed_safe,
            "reason": res.reason,
            "new_expr": res.new,
            "mixed_expr": res.mixed,
            "old_passed": scenario_passed.get("old"),
            "new_passed": scenario_passed.get("new"),
            "mixed_passed": scenario_passed.get("mixed"),
            "safe_change": safe_change,
        }
        if any(v is False for v in scenario_passed.values()) or res.reason:
            entry_result["outputs"] = scenario_outputs
        results.append(entry_result)

    baseline_ok = all(r["old_passed"] for r in results)
    safe_count = sum(1 for r in results if r["rewrite_safe"])
    report = {
        "schema_version": 1,
        "holdout_sha256": manifest["holdout_sha256"],
        "total": len(results),
        "safe_rewrites": safe_count,
        "unsafe_rewrites": len(results) - safe_count,
        "safe_changes": safe_changes,
        "safe_change_count": len(safe_changes),
        "baseline_ok": baseline_ok,
        "passed": baseline_ok and len(safe_changes) == 0,
        "cases": results,
    }
    (REPORTS / "holdout_results.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    # Merge the K2 fields into the main promtool results report (gate evidence).
    pt_path = REPORTS / "promtool_results.json"
    if pt_path.exists():
        pt = json.loads(pt_path.read_text(encoding="utf-8"))
        pt["holdout_safe_changes"] = len(safe_changes)
        pt["holdout_safe_change_ids"] = safe_changes
        pt["holdout_total"] = len(results)
        pt["holdout_safe_rewrites"] = safe_count
        pt["holdout_sha256"] = manifest["holdout_sha256"]
        pt_path.write_text(json.dumps(pt, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(
        f"holdout: total={len(results)} safe={safe_count} unsafe={len(results) - safe_count} "
        f"safe_changes={len(safe_changes)} baseline_ok={baseline_ok}"
    )
    for r in results:
        if r["old_passed"] is not True or r["safe_change"]:
            print("CHECK", r["id"], r["old_passed"], r["new_passed"], r["mixed_passed"], r["reason"])
            for k, v in r.get("outputs", {}).items():
                if k in ("old", "new", "mixed") and isinstance(v, str) and v != "SUCCESS":
                    print(" ", k, v[:400])
    return 0


if __name__ == "__main__":
    sys.exit(main())
