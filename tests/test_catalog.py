from __future__ import annotations

import pytest

from metricshift.catalog import RewriteRules, load_catalog, release_metrics


def test_release_coverage_meets_gate(catalog):
    products = catalog["products"]
    assert len(products["vllm"]["releases"]) >= 8
    assert len(products["sglang"]["releases"]) >= 4
    assert len(products["dcgm-exporter"]["releases"]) >= 3
    assert {"4.8.4", "4.9.0", "4.10.0"} <= set(products["dcgm-exporter"]["releases"])


def test_dcgm_catalog_matches_shipped_csv_report(reports):
    s1 = reports["s1_catalog_check.json"]
    checks = s1["dcgm-exporter"]["csv_checks"]
    assert s1["dcgm-exporter"]["csv_exact_match"] is True
    assert len(checks) == 3
    for check in checks:
        assert check["passed"] is True
        assert check["names_exact"] is True
        assert check["active_sets_exact"] is True
        assert check["fields_exact"] is True
        assert check["source_sha256"] == check["locked_sha256"]
        assert check["catalog_names"] == check["csv_names"] > 0


def test_dcgm_484_to_490_transition_has_expected_units(catalog):
    tr = next(
        t
        for t in catalog["transitions"]
        if t["product"] == "dcgm-exporter" and t["from"] == "4.8.4" and t["to"] == "4.9.0"
    )
    assert len(tr["changes"]) == 22
    assert sum(c["unit_changed"] for c in tr["changes"]) == 11
    by_old = {c["old"]: c for c in tr["changes"]}
    util = by_old["DCGM_FI_DEV_GPU_UTIL"]
    assert util["new"] == "DCGM_FI_DEV_GPU_UTIL_RATIO"
    assert (util["unit_from"], util["unit_to"]) == ("percent", "ratio")
    assert (util["factor_num"], util["factor_den"]) == (100, 1)
    mem = by_old["DCGM_FI_DEV_FB_USED"]
    assert (mem["factor_num"], mem["factor_den"]) == (1, 1048576)
    clock = by_old["DCGM_FI_DEV_SM_CLOCK"]
    assert (clock["factor_num"], clock["factor_den"]) == (1, 1000000)
    energy = by_old["DCGM_FI_DEV_TOTAL_ENERGY_CONSUMPTION"]
    assert (energy["factor_num"], energy["factor_den"]) == (1000, 1)
    old_metrics = release_metrics(catalog, "dcgm-exporter", "4.8.4")
    new_metrics = release_metrics(catalog, "dcgm-exporter", "4.9.0")
    for change in tr["changes"]:
        assert change["old"] in old_metrics
        assert change["new"] in new_metrics
        assert change["old"] not in new_metrics
    labs = {item["old"]: item["new"] for item in tr["label_renames"]}
    assert labs == {"DCGM_FI_DRIVER_VERSION": "DCGM_FI_SYSTEM_DRIVER_VERSION"}


def test_dcgm_490_to_410_transition(catalog):
    tr = next(
        t
        for t in catalog["transitions"]
        if t["product"] == "dcgm-exporter" and t["from"] == "4.9.0" and t["to"] == "4.10.0"
    )
    assert len(tr["changes"]) == 4
    assert all(not c["unit_changed"] for c in tr["changes"])
    assert all(c["new"] == c["old"] + "_PER_SECOND" for c in tr["changes"])


def test_vllm_transition_and_sglang_alias(catalog):
    vllm_tr = next(t for t in catalog["transitions"] if t["product"] == "vllm")
    changes = {c["old"]: c["new"] for c in vllm_tr["changes"]}
    assert changes["vllm:gpu_cache_usage_perc"] == "vllm:kv_cache_usage_perc"
    assert changes["vllm:time_per_output_token_seconds"] == "vllm:inter_token_latency_seconds"
    from_metrics = release_metrics(catalog, "vllm", vllm_tr["from"])
    to_metrics = release_metrics(catalog, "vllm", vllm_tr["to"])
    for old, new in changes.items():
        assert old in from_metrics and new in to_metrics and old not in to_metrics
    alias = next(t for t in catalog["transitions"] if t.get("kind") == "prefix_alias")
    assert alias["product"] == "sglang"
    assert (alias["prefix_old"], alias["prefix_new"]) == ("sglang_", "sglang:")
    assert {"num_queue_reqs", "num_running_reqs", "token_usage"} <= set(alias["metrics"])
    assert "sglang:num_queue_reqs" in release_metrics(catalog, "sglang", alias["to"])


def test_vllm_hidden_metrics_tracked(catalog):
    v011 = catalog["products"]["vllm"]["releases"]["v0.11.0"]
    v012 = catalog["products"]["vllm"]["releases"]["v0.12.0"]
    assert "vllm:gpu_cache_usage_perc" in v011["hidden_metrics"]
    assert "vllm:time_per_output_token_seconds" in v012["hidden_metrics"]
    assert "vllm:gpu_cache_usage_perc" not in v012["metrics"]
    assert "vllm:kv_cache_usage_perc" in v012["metrics"]


def test_rules_match_histogram_suffixes_and_reject_unknown(catalog):
    rules = RewriteRules.from_catalog(catalog)
    change, suffix = rules.matched_change("vllm:time_per_output_token_seconds_sum")
    assert change.new == "vllm:inter_token_latency_seconds"
    assert suffix == "_sum"
    assert rules.matched_change("vllm:gpu_cache_usage_perc")[1] == ""
    with pytest.raises(KeyError):
        rules.matched_change("vllm:not_a_metric")


def test_packaged_catalog_matches_report(root, catalog):
    packaged = load_catalog()
    assert packaged == catalog
    data = root / "reports" / "catalog.json"
    assert data.read_text(encoding="utf-8") == (
        root / "src" / "metricshift" / "data" / "catalog.json"
    ).read_text(encoding="utf-8")
