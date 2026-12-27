from __future__ import annotations

import json
import subprocess

import check_gate
import pytest
from fetch_sources import BIN, fetch
from run_promtool import run_one


@pytest.fixture(scope="module")
def promtool():
    fetch(verbose=False)
    binary = BIN / "promtool"
    assert binary.exists()
    return binary


@pytest.mark.live
def test_promtool_binary_version_and_real_rules(promtool):
    proc = subprocess.run(
        [str(promtool), "--version"], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0
    assert "3.17.0" in proc.stdout


@pytest.mark.live
def test_promtool_catches_bad_unit_rewrite_and_accepts_real_one(promtool, root):
    rewrites = json.loads((root / "reports" / "rewrites.json").read_text(encoding="utf-8"))
    case = next(
        c
        for c in rewrites["cases"]
        if c["rule"]["unit_changed"]
        and c["old_metric_token"] == "DCGM_FI_DEV_GPU_UTIL"
        and c["template"] == "selector"
    )
    for scenario in ("old", "new", "mixed"):
        ok, output = run_one(case, scenario, promtool)
        assert ok, (case["id"], scenario, output)
    # Deliberately drop the unit conversion from the new-mode alert: real promtool must fail.
    broken = json.loads(json.dumps(case))
    broken["alert_expr_new"] = broken["alert_expr_old"].replace(
        case["old_metric_token"], case["new_metric_token"]
    )
    broken["id"] = case["id"] + "broken"
    ok, _ = run_one(broken, "new", promtool)
    assert ok is False


@pytest.mark.live
def test_live_gate_evidence_passes(promtool):
    result = check_gate.evaluate()
    assert result["gate_passed"] is True
    assert result["all_success_passed"] is True
    assert result["kill_triggered"] is False
