from __future__ import annotations


def test_repro_report_reproduces_at_least_five(reports):
    repro = reports["repro.json"]
    failures = {f["id"]: f for f in repro["failures"]}
    assert len(failures) == 6
    reproduced = [fid for fid, f in failures.items() if f["reproduced"]]
    assert len(reproduced) >= 5
    assert repro["reproduced_count"] == len(reproduced)
    assert failures["skypilot-11627"]["evidence"]["affected_queries"] > 0
    assert failures["aibrix-3730"]["evidence"]["mapped_name_in_v0_12_0"] is False
    assert failures["aibrix-3730"]["evidence"]["replacement_in_v0_12_0"] is True
    assert failures["odh-1024"]["evidence"]["standalone_old_queries"] >= 1
    assert failures["llmd-2779"]["evidence"]["affected_queries"] == 16
    assert failures["llmd-2779"]["evidence"]["queries_total"] == 16
    assert failures["llmd-benchmark-2185"]["evidence"]["old_name_occurrences"] == 3
    assert failures["llmd-benchmark-2185"]["evidence"]["pinned_vllm_openai_version"] == "v0.32.0"
    rocm = failures["rocm-cli-77"]["evidence"]
    assert len(rocm["affected_constants"]) == 3
    assert all(
        c["old_names_absent"] and c["replacements_present"] for c in rocm["target_checks"]
    )


def test_controls_report_has_low_false_positive_rate(reports):
    controls = reports["controls.json"]
    assert controls["total"] >= 50
    entries = controls["controls"]
    assert len(entries) == controls["total"]
    fp = [c for c in entries if c["false_positive"]]
    assert controls["false_positives"] == len(fp)
    assert controls["false_positive_rate"] <= 0.02
    assert controls["passed"] is True
    for c in entries:
        assert c["new_changed"] is False
        assert c["mixed_changed"] is False


def test_rewrites_report_counts_and_format_coverage(reports):
    rewrites = reports["rewrites.json"]
    cases = rewrites["cases"]
    assert rewrites["case_count"] == len(cases) >= 150
    unit_cases = [c for c in cases if c["rule"]["unit_changed"]]
    assert len(unit_cases) >= 40
    assert rewrites["unit_change_cases"] == len(unit_cases)
    formats = {c["source_format"] for c in cases}
    assert formats == {"prometheus_rules", "grafana", "keda", "prometheus_adapter"}
    for case in cases:
        assert case["document_rewrite"]["new_ok"] is True
        assert case["document_rewrite"]["mixed_ok"] is True
        assert case["value_expr_new"] != case["value_expr_old"]
        assert case["value_expr_mixed"] != case["value_expr_old"]
        if case["rule"]["unit_changed"]:
            assert "*" in case["value_expr_new"] or "/" in case["value_expr_new"]


def test_promtool_results_meet_thresholds(reports):
    prom = reports["promtool_results.json"]
    cases = prom["cases"]
    assert prom["total_cases"] == len(cases) >= 150
    unit_cases = sum(1 for c in cases if c["unit_changed"])
    assert unit_cases >= 40
    identical = [
        c
        for c in cases
        if c["old_passed"] and c["new_passed"] and c["mixed_passed"]
    ]
    assert len(identical) / len(cases) >= 0.98
    assert prom["counts"]["identical"] == len(identical)
    assert prom["holdout_safe_changes"] == 0
    assert prom["promtool_version"] == "3.17.0"
