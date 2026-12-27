#!/usr/bin/env python3
"""Prove rewrite cases with real `promtool test rules` runs."""

from __future__ import annotations

import concurrent.futures
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from case_lib import build_promtool_files  # noqa: E402
from fetch_sources import BIN, fetch  # noqa: E402

REPORTS = ROOT / "reports"
RUNTIME = ROOT / ".runtime"
PROMTOOL = BIN / "promtool"


def run_one(case: dict, scenario: str, promtool: Path) -> tuple[bool, str]:
    rules_yaml, test_yaml = build_promtool_files(case, scenario)
    with tempfile.TemporaryDirectory(dir=RUNTIME, prefix="pt_") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "rules.yml").write_text(rules_yaml, encoding="utf-8")
        (tmp_path / "test.yml").write_text(test_yaml, encoding="utf-8")
        proc = subprocess.run(
            [str(promtool), "test", "rules", "test.yml"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        ok = proc.returncode == 0
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return ok, out[:1200]


def main() -> int:
    fetch(verbose=False)
    rewrites = json.loads((REPORTS / "rewrites.json").read_text(encoding="utf-8"))
    cases = rewrites["cases"]
    RUNTIME.mkdir(exist_ok=True)

    results: dict[str, dict] = {}
    jobs = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for case in cases:
            for scenario in ("old", "new", "mixed"):
                jobs.append((case, scenario))
        future_map = {
            pool.submit(run_one, case, scenario, PROMTOOL): (case["id"], scenario)
            for case, scenario in jobs
        }
        for fut in concurrent.futures.as_completed(future_map):
            cid, scenario = future_map[fut]
            ok, out = fut.result()
            results.setdefault(cid, {})[scenario] = {"passed": ok, "output": out}

    case_results = []
    counts = {"old": 0, "new": 0, "mixed": 0, "identical": 0}
    for case in cases:
        cid = case["id"]
        r = results[cid]
        old_ok = r["old"]["passed"]
        new_ok = r["new"]["passed"]
        mixed_ok = r["mixed"]["passed"]
        identical = old_ok and new_ok and mixed_ok
        counts["old"] += int(old_ok)
        counts["new"] += int(new_ok)
        counts["mixed"] += int(mixed_ok)
        counts["identical"] += int(identical)
        entry = {
            "id": cid,
            "unit_changed": case["rule"]["unit_changed"],
            "source_format": case["source_format"],
            "old_passed": old_ok,
            "new_passed": new_ok,
            "mixed_passed": mixed_ok,
            "identical": identical,
        }
        if not identical:
            entry["failures"] = {
                k: r[k]["output"] for k in ("old", "new", "mixed") if not r[k]["passed"]
            }
        case_results.append(entry)

    total = len(cases)
    unit_cases = sum(1 for c in cases if c["rule"]["unit_changed"])
    rate = counts["identical"] / total if total else 0.0
    report = {
        "schema_version": 1,
        "promtool_version": json.loads((ROOT / "sources.lock.json").read_text(encoding="utf-8"))["promtool"]["version"],
        "total_cases": total,
        "unit_change_cases": unit_cases,
        "minimum_cases": 150,
        "minimum_unit_cases": 40,
        "required_rate": 0.98,
        "counts": counts,
        "identical_rate": rate,
        "holdout_safe_changes": None,
        "passed": (
            total >= 150
            and unit_cases >= 40
            and rate >= 0.98
        ),
        "cases": case_results,
    }
    (REPORTS / "promtool_results.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    # Save a small, deterministic sample of real promtool inputs under reports/promtool/.
    sample_dir = REPORTS / "promtool"
    if sample_dir.exists():
        shutil.rmtree(sample_dir)
    sample_dir.mkdir(parents=True)
    sample_ids = {cases[0]["id"], cases[len(cases) // 2]["id"], cases[-1]["id"]}
    index = []
    for case in cases:
        if case["id"] not in sample_ids:
            continue
        for scenario in ("old", "new", "mixed"):
            rules_yaml, test_yaml = build_promtool_files(case, scenario)
            (sample_dir / f"{case['id']}-{scenario}-rules.yml").write_text(rules_yaml, encoding="utf-8")
            (sample_dir / f"{case['id']}-{scenario}-test.yml").write_text(test_yaml, encoding="utf-8")
            index.append({"case": case["id"], "scenario": scenario, "passed": results[case["id"]][scenario]["passed"]})
    (sample_dir / "index.json").write_text(
        json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    print(
        f"promtool: cases={total} unit={unit_cases} identical={counts['identical']}/{total} "
        f"({rate:.4%}) old={counts['old']} new={counts['new']} mixed={counts['mixed']}"
    )
    if counts["identical"] != total:
        for entry in case_results:
            if not entry["identical"]:
                print("FAILED", entry["id"], list(entry.get("failures", {}).keys()))
                for k, v in entry.get("failures", {}).items():
                    print(k, v[:500])
                break
    return 0


if __name__ == "__main__":
    sys.exit(main())
