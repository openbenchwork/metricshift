from __future__ import annotations

from metricshift.catalog import RewriteRules, load_catalog
from metricshift.promql import rewrite_expression


def _rules() -> RewriteRules:
    return RewriteRules.from_catalog(load_catalog())


def test_percent_to_ratio_new_and_mixed():
    rules = _rules()
    res = rewrite_expression("DCGM_FI_DEV_GPU_UTIL > 90", rules)
    assert res.changed and res.safe and res.mixed is not None
    assert res.new == "(DCGM_FI_DEV_GPU_UTIL_RATIO * 100) > 90"
    assert res.mixed == "(DCGM_FI_DEV_GPU_UTIL or (DCGM_FI_DEV_GPU_UTIL_RATIO * 100)) > 90"


def test_mebibytes_to_bytes_uses_exact_division():
    rules = _rules()
    res = rewrite_expression('DCGM_FI_DEV_FB_USED{instance="gpu-1"} > 20000', rules)
    assert res.new == '(DCGM_FI_DEV_FB_USED_BYTES{instance="gpu-1"} / 1048576) > 20000'
    assert "or" in res.mixed
    assert '/ 1048576' in res.mixed


def test_label_rename_selector_and_grouping():
    rules = _rules()
    expr = 'DCGM_FI_DEV_GPU_TEMP{DCGM_FI_DRIVER_VERSION="550.54"} > 80'
    res = rewrite_expression(expr, rules)
    assert res.new == 'DCGM_FI_DEV_GPU_TEMP_CELSIUS{DCGM_FI_SYSTEM_DRIVER_VERSION="550.54"} > 80'
    assert 'DCGM_FI_DRIVER_VERSION="550.54"' in res.mixed
    assert 'DCGM_FI_SYSTEM_DRIVER_VERSION="550.54"' in res.mixed
    assert res.safe is True

    grouping = rewrite_expression(
        "avg by (DCGM_FI_DRIVER_VERSION) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)", rules
    )
    assert grouping.new == "avg by (DCGM_FI_SYSTEM_DRIVER_VERSION) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)"
    assert grouping.mixed is None
    assert grouping.mixed_safe is False
    assert grouping.safe is False
    assert "grouping" in (grouping.reason or "")


def test_histogram_suffix_rename():
    rules = _rules()
    res = rewrite_expression(
        "rate(vllm:time_per_output_token_seconds_bucket[5m])", rules
    )
    assert "vllm:inter_token_latency_seconds_bucket" in res.new
    assert "vllm:time_per_output_token_seconds_bucket" in res.mixed
    assert res.changed and res.safe


def test_range_conversion_uses_subquery():
    rules = _rules()
    res = rewrite_expression(
        "increase(DCGM_FI_DEV_TOTAL_ENERGY_CONSUMPTION[5m]) > 2500", rules
    )
    assert "(DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL" in res.new
    assert "[5m:]" in res.new
    assert "* 1000" in res.new
    assert res.mixed is not None
    assert "[5m:]" in res.mixed


def test_offset_modifier_rewrite():
    rules = _rules()
    res = rewrite_expression('DCGM_FI_DEV_GPU_UTIL{instance="gpu-1"} offset 5m > 90', rules)
    assert "offset 5m" in res.new
    assert "DCGM_FI_DEV_GPU_UTIL_RATIO" in res.new
    assert "* 100" in res.new
    assert "offset 5m" in res.mixed


def test_sglang_prefix_alias_and_unaffected_controls():
    rules = _rules()
    res = rewrite_expression('sglang_num_queue_reqs{model_name="m"} > 5', rules)
    assert res.new == 'sglang:num_queue_reqs{model_name="m"} > 5'
    assert res.mixed == '(sglang_num_queue_reqs{model_name="m"} or sglang:num_queue_reqs{model_name="m"}) > 5'
    control = rewrite_expression(
        'vllm:kv_cache_usage_perc{note="vllm:gpu_cache_usage_perc"} > 0.8', rules
    )
    assert control.changed is False
    assert control.new == control.original == control.mixed
    assert control.changes == []


def test_wrong_prefix_and_partial_names_not_rewritten():
    rules = _rules()
    for expr in [
        "DCGM_FI_DEV_GPU_UTIL_RATIO > 0.9",
        "DCGM_FI_DEV_FB_USED_BYTES > 1000",
        'DCGM_FI_DEV_GPU_TEMP_CELSIUS{note="DCGM_FI_DEV_GPU_TEMP"} > 80',
        "sglang:num_queue_reqs > 1",
    ]:
        res = rewrite_expression(expr, rules)
        assert res.changed is False, expr
        assert res.new == expr and res.mixed == expr
