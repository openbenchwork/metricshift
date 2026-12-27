#!/usr/bin/env python3
"""Shared helpers to build source documents and promtool test fixtures."""

from __future__ import annotations

import json
from typing import Any

import yaml

from metricshift.catalog import RewriteRules
from metricshift.parsers import extract_queries, rewrite_document


def driver_matcher(has_driver: bool, label: str) -> str:
    return f', {label}="550.54"' if has_driver else ""


def make_value_expr(template: str, metric: str, has_driver: bool, old_label: str) -> str:
    # Build selectors explicitly to keep the expressions readable.
    labels = f'instance=~"gpu-.*"{driver_matcher(has_driver, old_label)}'
    if template == "selector":
        return f"{metric}{{{labels}}}"
    if template == "avg":
        return f"avg({metric}{{{labels}}})"
    if template == "max_by":
        return f"max({metric}{{{labels}}}) by (instance)"
    if template == "range_gauge":
        return f"avg_over_time({metric}{{{labels}}}[5m])"
    if template == "range_counter":
        return f"increase({metric}{{{labels}}}[5m])"
    if template == "min_over_time":
        return f"min_over_time({metric}{{{labels}}}[5m])"
    raise ValueError(template)


def build_document(fmt: str, value_expr: str, alert_expr: str, case_id: str) -> str:
    if fmt == "prometheus_rules":
        doc = {
            "groups": [
                {
                    "name": f"ms_{case_id}",
                    "rules": [
                        {
                            "alert": f"MS_{case_id}",
                            "expr": alert_expr,
                            "labels": {"severity": "warning"},
                            "annotations": {"summary": f"metricshift case {case_id}"},
                        }
                    ],
                }
            ]
        }
        return yaml.safe_dump(doc, sort_keys=False)
    if fmt == "grafana":
        doc = {
            "title": f"metricshift {case_id}",
            "panels": [
                {
                    "type": "timeseries",
                    "targets": [{"refId": "A", "expr": value_expr}],
                }
            ],
        }
        return json.dumps(doc, indent=2) + "\n"
    if fmt == "keda":
        doc = {
            "apiVersion": "keda.sh/v1alpha1",
            "kind": "ScaledObject",
            "metadata": {"name": f"ms-{case_id}"},
            "spec": {
                "scaleTargetRef": {"name": "vllm"},
                "triggers": [
                    {
                        "type": "prometheus",
                        "metadata": {
                            "serverAddress": "http://prometheus:9090",
                            "query": value_expr,
                            "threshold": "100",
                        },
                    }
                ],
            },
        }
        return yaml.safe_dump(doc, sort_keys=False)
    if fmt == "prometheus_adapter":
        adapter = {
            "rules": [
                {
                    "seriesQuery": '{__name__=~".*"}',
                    "resources": {"overrides": {"namespace": {"resource": "namespace"}}},
                    "name": {"matches": "^(.*)$", "as": "${1}"},
                    "metricsQuery": value_expr,
                }
            ]
        }
        doc = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": f"ms-adapter-{case_id}"},
            "data": {"config.yaml": yaml.safe_dump(adapter, sort_keys=False)},
        }
        return yaml.safe_dump(doc, sort_keys=False)
    raise ValueError(f"unsupported format {fmt}")


def verify_document_rewrite(case: dict[str, Any], rules: RewriteRules) -> dict[str, bool]:
    fmt = case["source_format"]
    value_old = case["value_expr_old"]
    value_new = case["value_expr_new"]
    value_mixed = case["value_expr_mixed"]
    alert_old = case["alert_expr_old"]
    alert_new = case["alert_expr_new"]
    alert_mixed = case["alert_expr_mixed"]
    doc_old = build_document(fmt, value_old, alert_old, case["id"])
    out: dict[str, bool] = {}
    for mode, value_expected, alert_expected in [
        ("new", value_new, alert_new),
        ("mixed", value_mixed, alert_mixed),
    ]:
        try:
            doc_new, results = rewrite_document(doc_old, fmt, rules, mode=mode)
            queries = extract_queries(doc_new, fmt)
            if fmt == "prometheus_rules":
                expected = [alert_expected]
            elif fmt == "prometheus_adapter":
                expected = [value_expected, '{__name__=~".*"}']
            else:
                expected = [value_expected]
            # YAML dumps can normalize quote style; compare parsed values.
            ok = queries == expected and all(r.safe for r in results if r.changed)
            out[f"{mode}_ok"] = bool(ok)
            if not ok:
                out[f"{mode}_got"] = queries
                out[f"{mode}_expected"] = expected
        except Exception as exc:  # noqa: BLE001
            out[f"{mode}_ok"] = False
            out[f"{mode}_error"] = str(exc)
    return out


def fmt_number(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.12g}"


def make_series_values(value: float, kind: str, n: int = 11) -> str:
    if kind == "ramp":
        step = value / 5.0
        vals = [fmt_number(step * i) for i in range(n)]
        return " ".join(vals)
    return " ".join([fmt_number(value)] * n)


def scenario_series(case: dict[str, Any], scenario: str) -> list[dict[str, Any]]:
    kind = case["series_kind"]
    old_token = case["old_metric_token"]
    new_token = case["new_metric_token"]
    has_driver = case["has_driver_label"]
    old_drv = case["driver_old"]
    new_drv = case["driver_new"]

    def labels(instance: str, driver_label: str | None) -> dict[str, str]:
        out = {"instance": instance}
        if has_driver and driver_label is not None:
            out[driver_label] = "550.54"
        return out

    if scenario == "old":
        return [
            {
                "metric": old_token,
                "labels": labels("gpu-1", old_drv if has_driver else None),
                "values": make_series_values(case["old_value"], kind),
            }
        ]
    if scenario == "new":
        return [
            {
                "metric": new_token,
                "labels": labels("gpu-1", new_drv if has_driver else None),
                "values": make_series_values(case["new_value"], kind),
            }
        ]
    if scenario == "mixed":
        return [
            {
                "metric": old_token,
                "labels": labels("gpu-old", old_drv if has_driver else None),
                "values": make_series_values(case["old_value"], kind),
            },
            {
                "metric": new_token,
                "labels": labels("gpu-new", new_drv if has_driver else None),
                "values": make_series_values(case["new_value"], kind),
            },
        ]
    raise ValueError(scenario)


def alert_labels(
    case: dict[str, Any], scenario: str, instance: str | None, driver_label: str | None
) -> dict[str, str]:
    out = {"severity": "warning"}
    mode = case["result_labels"]
    if mode == "none":
        return out
    assert instance is not None
    if mode in ("instance", "all"):
        out["instance"] = instance
    if mode == "all" and case["has_driver_label"] and driver_label is not None:
        out[driver_label] = "550.54"
    return out


def expected_alerts(case: dict[str, Any], scenario: str) -> list[dict[str, Any]]:
    if not case["firing"]:
        return []
    has_driver = case["has_driver_label"]
    old_drv = case["driver_old"]
    new_drv = case["driver_new"]
    annotation = {"summary": f"metricshift case {case['id']}"}
    if scenario == "old":
        specs = [("gpu-1", old_drv if has_driver else None)]
    elif scenario == "new":
        specs = [("gpu-1", new_drv if has_driver else None)]
    else:
        specs = [("gpu-old", old_drv if has_driver else None), ("gpu-new", new_drv if has_driver else None)]
    alerts = []
    for instance, drv in specs:
        labels = alert_labels(case, scenario, instance, drv)
        if case["result_labels"] == "none" and scenario == "mixed":
            # Aggregation without grouping collapses both instances into one alert.
            alerts = [{"exp_labels": labels, "exp_annotations": annotation}]
            break
        alerts.append({"exp_labels": labels, "exp_annotations": annotation})
    return alerts


def expected_value_sum(case: dict[str, Any], scenario: str) -> float:
    base = float(case["old_value"])
    if scenario in ("old", "new"):
        return base
    if case["result_labels"] == "none":
        return base
    return 2.0 * base


def build_promtool_files(case: dict[str, Any], scenario: str) -> tuple[str, str]:
    if scenario == "old":
        alert_expr = case["alert_expr_old"]
        lhs_expr = case["value_expr_old"]
    elif scenario == "new":
        alert_expr = case["alert_expr_new"]
        lhs_expr = case["value_expr_new"]
    elif scenario == "mixed":
        alert_expr = case["alert_expr_mixed"]
        lhs_expr = case["value_expr_mixed"]
    else:
        raise ValueError(scenario)
    cid = case["id"]
    alert_name = f"MS_{cid}"
    record_name = f"ms_{cid}_sum"
    rules = {
        "groups": [
            {
                "name": f"ms_{cid}",
                "rules": [
                    {
                        "alert": alert_name,
                        "expr": alert_expr,
                        "labels": {"severity": "warning"},
                        "annotations": {"summary": f"metricshift case {cid}"},
                    },
                    {"record": record_name, "expr": f"sum({lhs_expr})"},
                ],
            }
        ]
    }
    rules_yaml = yaml.safe_dump(rules, sort_keys=False)
    input_series = []
    for s in scenario_series(case, scenario):
        label_str = ",".join(f'{k}="{v}"' for k, v in sorted(s["labels"].items()))
        input_series.append({"series": f"{s['metric']}{{{label_str}}}", "values": s["values"]})
    test = {
        "rule_files": ["rules.yml"],
        "evaluation_interval": "1m",
        "tests": [
            {
                "name": f"{cid}-{scenario}",
                "interval": "1m",
                "input_series": input_series,
                "alert_rule_test": [
                    {
                        "eval_time": "10m",
                        "alertname": alert_name,
                        "exp_alerts": expected_alerts(case, scenario),
                    }
                ],
                "promql_expr_test": [
                    {
                        "expr": record_name,
                        "eval_time": "10m",
                        "exp_samples": [
                            {"labels": record_name, "value": expected_value_sum(case, scenario)}
                        ],
                    }
                ],
            }
        ],
    }
    return rules_yaml, yaml.safe_dump(test, sort_keys=False)
