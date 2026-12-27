#!/usr/bin/env python3
"""Generate deterministic rewrite cases and unaffected-query controls."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from case_lib import build_document, fmt_number, make_value_expr, verify_document_rewrite  # noqa: E402
from fetch_sources import fetch  # noqa: E402

from metricshift.catalog import RewriteRules, load_catalog, release_metrics  # noqa: E402
from metricshift.parsers import extract_queries, rewrite_document  # noqa: E402
from metricshift.promql import rewrite_expression  # noqa: E402

REPORTS = ROOT / "reports"
FORMATS = ["prometheus_rules", "grafana", "keda", "prometheus_adapter"]
TEMPLATE_RESULT_LABELS = {
    "selector": "all",
    "avg": "none",
    "max_by": "instance",
    "range_gauge": "all",
    "range_counter": "all",
    "min_over_time": "all",
}


def _value_spec(unit_from: str | None, unit_to: str | None, firing: bool) -> tuple[float, float]:
    pair = (unit_from or "", unit_to or "")
    if pair == ("percent", "ratio"):
        return (95.0, 90.0) if firing else (50.0, 90.0)
    if pair == ("MHz", "Hz"):
        return (1500.0, 1000.0) if firing else (500.0, 1000.0)
    if pair == ("mJ", "J"):
        return (3000.0, 2500.0) if firing else (1000.0, 2500.0)
    if pair == ("MiB", "bytes"):
        return (24000.0, 20000.0) if firing else (8000.0, 20000.0)
    if pair == ("MB/s", "bytes/s"):
        return (1500.0, 1000.0) if firing else (500.0, 1000.0)
    if "ratio" in pair:
        return (0.95, 0.9) if firing else (0.5, 0.9)
    return (75.0, 50.0) if firing else (25.0, 50.0)


def _clean_float(x: float) -> float:
    r = round(x)
    return float(r) if abs(x - r) < 1e-9 else float(f"{x:.12g}")


def add_case(
    cases: list[dict],
    counter: list[int],
    catalog: dict,
    rules: RewriteRules,
    *,
    product: str,
    from_rel: str,
    to_rel: str,
    old_base: str,
    new_base: str,
    unit_from: str | None,
    unit_to: str | None,
    factor_num: int,
    factor_den: int,
    old_token: str,
    new_token: str,
    metric_type: str,
    template: str,
    firing: bool,
    source_format: str,
    has_driver_label: bool = False,
    driver_old: str | None = None,
    driver_new: str | None = None,
) -> None:
    cid = f"c{len(cases) + 1:03d}"
    old_value, threshold = _value_spec(unit_from, unit_to, firing)
    factor = factor_num / factor_den
    new_value = _clean_float(old_value / factor)
    drv_old = driver_old or "DCGM_FI_DRIVER_VERSION"
    drv_new = driver_new or "DCGM_FI_SYSTEM_DRIVER_VERSION"
    value_old = make_value_expr(template, old_token, has_driver_label, drv_old)
    res_value = rewrite_expression(value_old, rules)
    if not res_value.changed or not res_value.safe or res_value.mixed is None:
        raise SystemExit(f"rewrite failed for {cid}: {value_old} -> {res_value}")
    alert_old = f"{value_old} > {fmt_number(threshold)}"
    res_alert = rewrite_expression(alert_old, rules)
    if not res_alert.changed or not res_alert.safe or res_alert.mixed is None:
        raise SystemExit(f"alert rewrite failed for {cid}: {alert_old}")
    series_kind = "ramp" if template == "range_counter" else "constant"
    case = {
        "id": cid,
        "product": product,
        "transition": {"from": from_rel, "to": to_rel},
        "source_format": source_format,
        "template": template,
        "rule": {
            "old": old_base,
            "new": new_base,
            "unit_from": unit_from,
            "unit_to": unit_to,
            "unit_changed": (factor_num, factor_den) != (1, 1),
            "factor_num": factor_num,
            "factor_den": factor_den,
        },
        "old_metric_token": old_token,
        "new_metric_token": new_token,
        "metric_type": metric_type,
        "has_driver_label": has_driver_label,
        "driver_old": drv_old,
        "driver_new": drv_new,
        "series_kind": series_kind,
        "result_labels": TEMPLATE_RESULT_LABELS[template],
        "old_value": old_value,
        "new_value": new_value,
        "threshold": threshold,
        "operator": ">",
        "firing": firing,
        "value_expr_old": value_old,
        "value_expr_new": res_value.new,
        "value_expr_mixed": res_value.mixed,
        "alert_expr_old": alert_old,
        "alert_expr_new": res_alert.new,
        "alert_expr_mixed": res_alert.mixed,
    }
    case["document_rewrite"] = verify_document_rewrite(case, rules)
    if not (case["document_rewrite"].get("new_ok") and case["document_rewrite"].get("mixed_ok")):
        raise SystemExit(f"document rewrite verification failed for {cid}: {case['document_rewrite']}")
    cases.append(case)
    counter[0] += 1


def metric_type_of(catalog: dict, product: str, release: str, name: str) -> str:
    metrics = release_metrics(catalog, product, release)
    if name in metrics:
        return metrics[name].get("type", "gauge")
    for suffix in ("_bucket", "_sum", "_count"):
        if name.endswith(suffix) and name[: -len(suffix)] in metrics:
            return metrics[name[: -len(suffix)]].get("type", "gauge")
    return "gauge"


def generate_rewrite_cases(catalog: dict, rules: RewriteRules) -> list[dict]:
    cases: list[dict] = []
    counter = [0]
    templates5 = ["selector", "avg", "max_by", "range_gauge", "min_over_time"]
    templates4 = ["selector", "avg", "max_by", "min_over_time"]

    # DCGM 4.8.4 -> 4.9.0: all 22 active metric renames, 5 shapes each (11 unit changes).
    tr = next(t for t in catalog["transitions"] if t["product"] == "dcgm-exporter" and t["from"] == "4.8.4")
    for ci, ch in enumerate(tr["changes"]):
        for pi, tmpl in enumerate(templates5):
            tmpl_use = tmpl
            if tmpl == "range_gauge" and metric_type_of(catalog, "dcgm-exporter", "4.8.4", ch["old"]) == "counter":
                tmpl_use = "range_counter"
            add_case(
                cases,
                counter,
                catalog,
                rules,
                product="dcgm-exporter",
                from_rel="4.8.4",
                to_rel="4.9.0",
                old_base=ch["old"],
                new_base=ch["new"],
                unit_from=ch["unit_from"],
                unit_to=ch["unit_to"],
                factor_num=ch["factor_num"],
                factor_den=ch["factor_den"],
                old_token=ch["old"],
                new_token=ch["new"],
                metric_type=metric_type_of(catalog, "dcgm-exporter", "4.8.4", ch["old"]),
                template=tmpl_use,
                firing=(pi % 2 == 0),
                source_format=FORMATS[(ci * len(templates5) + pi) % len(FORMATS)],
            )

    # DCGM 4.9.0 -> 4.10.0: four profiling renames, same units.
    tr2 = next(t for t in catalog["transitions"] if t["product"] == "dcgm-exporter" and t["from"] == "4.9.0")
    for ci, ch in enumerate(tr2["changes"]):
        for pi, tmpl in enumerate(templates5):
            add_case(
                cases,
                counter,
                catalog,
                rules,
                product="dcgm-exporter",
                from_rel="4.9.0",
                to_rel="4.10.0",
                old_base=ch["old"],
                new_base=ch["new"],
                unit_from=ch["unit_from"],
                unit_to=ch["unit_to"],
                factor_num=ch["factor_num"],
                factor_den=ch["factor_den"],
                old_token=ch["old"],
                new_token=ch["new"],
                metric_type=metric_type_of(catalog, "dcgm-exporter", "4.9.0", ch["old"]),
                template=tmpl,
                firing=(pi % 2 == 0),
                source_format=FORMATS[(ci * len(templates5) + pi + 2) % len(FORMATS)],
            )

    # vLLM v0.10.0 -> v0.26.0 gauge/counter renames.
    vtr = next(t for t in catalog["transitions"] if t["product"] == "vllm")
    vchanges = {c["old"]: c for c in vtr["changes"]}
    for ci, old in enumerate(["vllm:gpu_cache_usage_perc", "vllm:gpu_prefix_cache_queries", "vllm:gpu_prefix_cache_hits"]):
        ch = vchanges[old]
        for pi, tmpl in enumerate(templates5):
            tmpl_use = tmpl
            if tmpl == "range_gauge" and metric_type_of(catalog, "vllm", "v0.10.0", old) == "counter":
                tmpl_use = "range_counter"
            add_case(
                cases,
                counter,
                catalog,
                rules,
                product="vllm",
                from_rel="v0.10.0",
                to_rel="v0.26.0",
                old_base=ch["old"],
                new_base=ch["new"],
                unit_from=ch["unit_from"],
                unit_to=ch["unit_to"],
                factor_num=ch["factor_num"],
                factor_den=ch["factor_den"],
                old_token=ch["old"],
                new_token=ch["new"],
                metric_type=metric_type_of(catalog, "vllm", "v0.10.0", old),
                template=tmpl_use,
                firing=(pi % 2 == 0),
                source_format=FORMATS[(ci * len(templates5) + pi + 1) % len(FORMATS)],
            )
    # vLLM histogram-suffix rename cases (time_per_output_token_seconds -> inter_token_latency_seconds).
    hch = vchanges["vllm:time_per_output_token_seconds"]
    hist_specs = [
        ("_sum", "selector", True, "prometheus_rules"),
        ("_sum", "avg", False, "grafana"),
        ("_count", "max_by", True, "keda"),
        ("_count", "min_over_time", False, "prometheus_adapter"),
    ]
    for suffix, tmpl, firing, fmt in hist_specs:
        add_case(
            cases,
            counter,
            catalog,
            rules,
            product="vllm",
            from_rel="v0.10.0",
            to_rel="v0.26.0",
            old_base=hch["old"],
            new_base=hch["new"],
            unit_from=hch["unit_from"],
            unit_to=hch["unit_to"],
            factor_num=hch["factor_num"],
            factor_den=hch["factor_den"],
            old_token=hch["old"] + suffix,
            new_token=hch["new"] + suffix,
            metric_type="histogram",
            template=tmpl,
            firing=firing,
            source_format=fmt,
        )

    # SGLang misnamed-underscore aliases: sglang_* -> sglang:*
    sglang_bases = [
        "num_running_reqs",
        "num_queue_reqs",
        "token_usage",
        "cache_hit_rate",
        "gen_throughput",
        "context_len",
        "full_token_usage",
        "fwd_occupancy",
        "prompt_tokens_total",
        "generation_tokens_total",
    ]
    latest_sglang = catalog["transitions"][-1]["to"]
    for ci, base in enumerate(sglang_bases):
        old = f"sglang_{base}"
        new = f"sglang:{base}"
        if new not in release_metrics(catalog, "sglang", latest_sglang):
            raise SystemExit(f"SGLang base missing from catalog: {new}")
        for pi, tmpl in enumerate(templates4):
            add_case(
                cases,
                counter,
                catalog,
                rules,
                product="sglang",
                from_rel="misnamed-underscore",
                to_rel=latest_sglang,
                old_base=old,
                new_base=new,
                unit_from="1",
                unit_to="1",
                factor_num=1,
                factor_den=1,
                old_token=old,
                new_token=new,
                metric_type=metric_type_of(catalog, "sglang", latest_sglang, new),
                template=tmpl,
                firing=(pi % 2 == 0),
                source_format=FORMATS[(ci * len(templates4) + pi + 3) % len(FORMATS)],
            )

    # DCGM label rename cases: driver-version label rename (metric unchanged) and metric+label rename.
    for pi, tmpl in enumerate(templates4):
        add_case(
            cases,
            counter,
            catalog,
            rules,
            product="dcgm-exporter",
            from_rel="4.8.4",
            to_rel="4.9.0",
            old_base="DCGM_FI_DEV_VGPU_LICENSE_STATUS",
            new_base="DCGM_FI_DEV_VGPU_LICENSE_STATUS",
            unit_from="1",
            unit_to="1",
            factor_num=1,
            factor_den=1,
            old_token="DCGM_FI_DEV_VGPU_LICENSE_STATUS",
            new_token="DCGM_FI_DEV_VGPU_LICENSE_STATUS",
            metric_type="gauge",
            template=tmpl,
            firing=(pi % 2 == 0),
            source_format=FORMATS[(pi + 2) % len(FORMATS)],
            has_driver_label=True,
        )
    for pi, tmpl in enumerate(["selector", "max_by"]):
        add_case(
            cases,
            counter,
            catalog,
            rules,
            product="dcgm-exporter",
            from_rel="4.8.4",
            to_rel="4.9.0",
            old_base="DCGM_FI_DEV_GPU_TEMP",
            new_base="DCGM_FI_DEV_GPU_TEMP_CELSIUS",
            unit_from="C",
            unit_to="C",
            factor_num=1,
            factor_den=1,
            old_token="DCGM_FI_DEV_GPU_TEMP",
            new_token="DCGM_FI_DEV_GPU_TEMP_CELSIUS",
            metric_type="gauge",
            template=tmpl,
            firing=(pi % 2 == 0),
            source_format=FORMATS[pi],
            has_driver_label=True,
        )
    return cases


def generate_controls(catalog: dict, rules: RewriteRules) -> list[dict]:
    queries: list[str] = []
    # Already-migrated / unaffected metrics in all four formats and query shapes.
    dcgm_new = [
        'DCGM_FI_DEV_GPU_TEMP_CELSIUS{instance="gpu-1"}',
        'avg(DCGM_FI_DEV_BOARD_POWER_WATTS{instance="gpu-1"})',
        'max(DCGM_FI_DEV_GPU_UTIL_RATIO{instance="gpu-1"}) by (instance)',
        'avg_over_time(DCGM_FI_DEV_FB_USED_BYTES{instance="gpu-1"}[5m])',
        'DCGM_FI_DEV_SM_CLOCK_HERTZ{instance="gpu-1"} > 1000000000',
        'DCGM_FI_DEV_XID_ERROR{instance="gpu-1"} > 0',
        'sum(DCGM_FI_DEV_FB_FREE_BYTES) by (instance) < 1000000',
        'min_over_time(DCGM_FI_DEV_NVLINK_THROUGHPUT_BYTES_PER_SECOND{instance="gpu-1"}[5m])',
        'avg(DCGM_FI_DEV_GPU_TEMP_CELSIUS{instance="gpu-1", DCGM_FI_SYSTEM_DRIVER_VERSION="550.54"})',
        'avg by (DCGM_FI_SYSTEM_DRIVER_VERSION) (DCGM_FI_DEV_GPU_TEMP_CELSIUS)',
    ]
    vllm_now = [
        'vllm:kv_cache_usage_perc{model_name="m"} > 0.9',
        'avg(vllm:kv_cache_usage_perc{model_name="m"})',
        'vllm:num_requests_running{model_name="m"}',
        'sum(vllm:num_requests_waiting) by (model_name)',
        'rate(vllm:generation_tokens_total{model_name="m"}[5m])',
        'histogram_quantile(0.95, sum by (le) (rate(vllm:inter_token_latency_seconds_bucket[5m])))',
        'vllm:prefix_cache_queries{model_name="m"} > 10',
        'max(vllm:prefix_cache_hits) by (model_name)',
        'vllm:e2e_request_latency_seconds_count{model_name="m"}',
        'avg(vllm:kv_cache_usage_perc{model_name="vllm:gpu_cache_usage_perc"})',
    ]
    sglang_now = [
        'sglang:num_running_reqs{model_name="m"} > 0',
        'sglang:num_queue_reqs{model_name="m"} > 5',
        'avg(sglang:token_usage{model_name="m"})',
        'sglang:cache_hit_rate{model_name="m"} < 0.5',
        'rate(sglang:prompt_tokens_total{model_name="m"}[5m])',
        'sum(sglang:generation_tokens_total) by (model_name)',
        'sglang:gen_throughput{model_name="m"}',
        'histogram_quantile(0.95, sum by (le) (rate(sglang:time_to_first_token_seconds_bucket{model_name="m"}[5m])))',
        'max(sglang:fwd_occupancy{model_name="m"}) by (model_name)',
        'min_over_time(sglang:full_token_usage{model_name="m"}[5m])',
    ]
    string_controls = [
        'DCGM_FI_DEV_GPU_UTIL_RATIO{note="DCGM_FI_DEV_GPU_UTIL"} > 0.9',
        'avg(DCGM_FI_DEV_GPU_TEMP_CELSIUS{note="DCGM_FI_DEV_GPU_TEMP"})',
        'vllm:kv_cache_usage_perc{note="vllm:gpu_cache_usage_perc"} > 0.5',
        'sglang:num_queue_reqs{note="sglang_num_queue_reqs"} > 1',
        'DCGM_FI_DEV_FB_USED_BYTES{note="DCGM_FI_DEV_FB_USED"} > 1000',
        'DCGM_FI_DEV_GPU_UTIL_RATIO{DCGM_FI_SYSTEM_DRIVER_VERSION="550.54"} > 0.9',
        'sum(DCGM_FI_DEV_GPU_UTIL_RATIO) by (gpu)',
        'avg(vllm:num_requests_running{model_name="m"}) by (model_name)',
        'sglang:token_usage{model_name="m"} + 1',
        'clamp_min(DCGM_FI_DEV_GPU_TEMP_CELSIUS{instance="gpu-1"}, 0)',
        'topk(1, DCGM_FI_DEV_GPU_UTIL_RATIO)',
        'DCGM_FI_DEV_BOARD_POWER_WATTS offset 5m > 300',
        'absent(DCGM_FI_DEV_GPU_TEMP_CELSIUS{instance="gpu-1"})',
        'count(DCGM_FI_DEV_GPU_TEMP_CELSIUS) by (gpu)',
        'sum(rate(vllm:generation_tokens_total[5m]))',
        'avg_over_time(sglang:token_usage{model_name="m"}[10m])',
        'DCGM_FI_DEV_GPU_UTIL_RATIO * 100 > 90',
        'vllm:kv_cache_usage_perc unless vllm:num_requests_waiting > 0',
        'sglang:num_running_reqs or sglang:num_queue_reqs',
        'DCGM_FI_DEV_FB_FREE_BYTES / 1048576 > 1000',
    ]
    stable_extra = [
        'avg(DCGM_FI_DEV_GPU_TEMP_CELSIUS{instance="gpu-1"}) by (gpu)',
        "sum by (instance) (DCGM_FI_DEV_FB_USED_BYTES)",
        'DCGM_FI_DEV_BOARD_POWER_WATTS{instance="gpu-1"} < 700',
        "DCGM_FI_DEV_GPU_UTIL_RATIO offset 5m > 0.5",
        'vllm:kv_cache_usage_perc{model_name="m"} offset 5m > 0.5',
        'rate(vllm:generation_tokens_total{model_name="m"}[10m]) > 1',
        'sglang:token_usage{model_name="m"} > 0.5',
        "avg_over_time(sglang:cache_hit_rate[5m])",
        "histogram_quantile(0.5, sum by (le) (rate(vllm:inter_token_latency_seconds_bucket[5m])))",
        "DCGM_FI_DEV_NVLINK_THROUGHPUT_BYTES_PER_SECOND > 1000",
    ]
    queries = dcgm_new + vllm_now + sglang_now + string_controls + stable_extra
    controls = []
    for idx, query in enumerate(queries):
        fmt = FORMATS[idx % len(FORMATS)]
        doc = build_document(fmt, query, query, f"ctrl{idx + 1:03d}")
        control = {
            "id": f"ctrl{idx + 1:03d}",
            "source_format": fmt,
            "query": query,
            "new_changed": False,
            "mixed_changed": False,
            "new_ok": True,
            "mixed_ok": True,
        }
        for mode in ("new", "mixed"):
            doc_new, results = rewrite_document(doc, fmt, rules, mode=mode)
            # Compare extracted queries with original document queries to catch serialization drift.
            before = extract_queries(doc, fmt)
            after = extract_queries(doc_new, fmt)
            changed = any(r.changed for r in results)
            ok = after == before
            if mode == "new":
                control["new_changed"] = changed
                control["new_ok"] = ok and not changed
            else:
                control["mixed_changed"] = changed
                control["mixed_ok"] = ok and not changed
        control["false_positive"] = not (control["new_ok"] and control["mixed_ok"])
        controls.append(control)
    return controls


def main() -> int:
    fetch(verbose=False)
    catalog = load_catalog()
    rules = RewriteRules.from_catalog(catalog)
    REPORTS.mkdir(exist_ok=True)
    cases = generate_rewrite_cases(catalog, rules)
    controls = generate_controls(catalog, rules)

    unit_cases = sum(1 for c in cases if c["rule"]["unit_changed"])
    format_counts: dict[str, int] = {}
    for c in cases:
        format_counts[c["source_format"]] = format_counts.get(c["source_format"], 0) + 1
    rewrites = {
        "schema_version": 1,
        "case_count": len(cases),
        "unit_change_cases": unit_cases,
        "format_counts": dict(sorted(format_counts.items())),
        "cases": cases,
    }
    (REPORTS / "rewrites.json").write_text(
        json.dumps(rewrites, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    fp = sum(1 for c in controls if c["false_positive"])
    controls_report = {
        "schema_version": 1,
        "total": len(controls),
        "false_positives": fp,
        "false_positive_rate": fp / len(controls) if controls else 0.0,
        "max_false_positive_rate": 0.02,
        "minimum_controls": 50,
        "passed": len(controls) >= 50 and fp / len(controls) <= 0.02,
        "controls": controls,
    }
    (REPORTS / "controls.json").write_text(
        json.dumps(controls_report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        f"cases={len(cases)} unit_cases={unit_cases} formats={format_counts} "
        f"controls={len(controls)} false_positives={fp}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
