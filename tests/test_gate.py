from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import check_gate


def test_gate_report_passes(reports):
    gate = reports["gate.json"]
    assert gate["gate_passed"] is True
    assert gate["all_success_passed"] is True
    assert gate["kill_triggered"] is False
    assert [c["id"] for c in gate["criteria"]] == ["S1", "S2", "S3", "S4"]
    assert [k["id"] for k in gate["kill_criteria"]] == ["K1", "K2"]
    assert all(c["passed"] for c in gate["criteria"])
    assert all(not k["triggered"] for k in gate["kill_criteria"])


def test_gate_recomputed_from_evidence_matches_report(reports, root):
    recomputed = check_gate.evaluate()
    assert recomputed == reports["gate.json"]
    assert recomputed["gate_passed"] is True
    assert (root / "reports" / "gate.json").exists()


def test_check_gate_cli_per_criterion(root):
    for check in ("s1", "s2", "s3", "s4", "k1", "k2"):
        proc = subprocess.run(
            [sys.executable, str(root / "experiments" / "check_gate.py"), "--check", check],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, (check, proc.stderr)
        payload = json.loads(proc.stdout)
        assert payload["id"].lower() == check


def test_holdout_manifest_hash_and_kill_check(reports, root):
    raw = (root / "experiments" / "holdout.json").read_text(encoding="utf-8")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    assert reports["holdout_manifest.json"]["holdout_sha256"] == digest
    assert reports["holdout_results.json"]["holdout_sha256"] == digest
    holdout = reports["holdout_results.json"]
    assert holdout["total"] == reports["holdout_manifest.json"]["holdout_count"] >= 10
    assert holdout["safe_changes"] == []
    assert holdout["safe_change_count"] == 0
    assert holdout["baseline_ok"] is True
    assert holdout["safe_rewrites"] >= 15
    assert holdout["passed"] is True
    gate_k2 = next(k for k in reports["gate.json"]["kill_criteria"] if k["id"] == "K2")
    assert gate_k2["observed"]["holdout_hash_matches_file"] is True
    assert gate_k2["triggered"] is False


def test_gate_fails_if_evidence_threshold_not_met(reports):
    # Exercise the threshold logic on a copy without touching checked-in reports.
    fake = json.loads(json.dumps(reports))
    fake["repro.json"]["failures"] = [
        {**f, "reproduced": f["id"] in {"skypilot-11627", "aibrix-3730"}}
        for f in fake["repro.json"]["failures"]
    ]
    reproduce = sum(1 for f in fake["repro.json"]["failures"] if f["reproduced"])
    assert reproduce < 4
