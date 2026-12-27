from __future__ import annotations

import json

import yaml

from metricshift.catalog import RewriteRules, load_catalog
from metricshift.parsers import extract_queries, rewrite_document


def _rules() -> RewriteRules:
    return RewriteRules.from_catalog(load_catalog())


def test_extract_and_rewrite_prometheus_rules():
    doc = """
groups:
- name: gpu
  rules:
  - alert: HighGPU
    expr: DCGM_FI_DEV_GPU_UTIL > 90
    labels:
      severity: warning
  - record: job:gpu:avg
    expr: avg(DCGM_FI_DEV_GPU_UTIL) by (instance)
"""
    rules = _rules()
    queries = extract_queries(doc, "prometheus_rules")
    assert queries == [
        "DCGM_FI_DEV_GPU_UTIL > 90",
        "avg(DCGM_FI_DEV_GPU_UTIL) by (instance)",
    ]
    new_doc, results = rewrite_document(doc, "prometheus_rules", rules, mode="new")
    parsed = yaml.safe_load(new_doc)
    assert len(results) == 2
    assert all(r.changed and r.safe for r in results)
    exprs = extract_queries(new_doc, "prometheus_rules")
    assert "DCGM_FI_DEV_GPU_UTIL_RATIO" in exprs[0]
    assert "* 100" in exprs[0]
    assert parsed["groups"][0]["rules"][0]["alert"] == "HighGPU"
    mixed_doc, mixed_results = rewrite_document(doc, "prometheus_rules", rules, mode="mixed")
    mixed_exprs = extract_queries(mixed_doc, "prometheus_rules")
    assert "DCGM_FI_DEV_GPU_UTIL or" in mixed_exprs[0]
    assert "DCGM_FI_DEV_GPU_UTIL_RATIO" in mixed_exprs[0]
    assert all(r.mixed_safe for r in mixed_results)


def test_extract_and_rewrite_grafana_json():
    doc = {
        "title": "GPU",
        "panels": [
            {"type": "timeseries", "targets": [{"expr": "avg(DCGM_FI_DEV_FB_USED)"}]},
            {"type": "stat", "targets": [{"expr": "DCGM_FI_DEV_SM_CLOCK / 1000"}]},
        ],
    }
    text = json.dumps(doc)
    queries = extract_queries(text, "grafana")
    assert queries == ["avg(DCGM_FI_DEV_FB_USED)", "DCGM_FI_DEV_SM_CLOCK / 1000"]
    new_text, results = rewrite_document(text, "grafana", _rules(), mode="new")
    parsed = json.loads(new_text)
    assert len(results) == 2
    exprs = extract_queries(new_text, "grafana")
    assert "/ 1048576" in exprs[0]
    assert "/ 1000000" in exprs[1]
    assert parsed["title"] == "GPU"
    assert parsed["panels"][0]["type"] == "timeseries"


def test_extract_and_rewrite_keda():
    doc = {
        "apiVersion": "keda.sh/v1alpha1",
        "kind": "ScaledObject",
        "metadata": {"name": "vllm-scaler"},
        "spec": {
            "scaleTargetRef": {"name": "vllm"},
            "triggers": [
                {
                    "type": "prometheus",
                    "metadata": {
                        "serverAddress": "http://prometheus:9090",
                        "query": "avg(vllm:gpu_cache_usage_perc{model_name=\"m\"})",
                        "threshold": "0.8",
                    },
                }
            ],
        },
    }
    text = yaml.safe_dump(doc, sort_keys=False)
    assert extract_queries(text, "keda") == ['avg(vllm:gpu_cache_usage_perc{model_name="m"})']
    new_text, results = rewrite_document(text, "keda", _rules(), mode="mixed")
    exprs = extract_queries(new_text, "keda")
    assert len(results) == 1 and results[0].changed
    assert "vllm:gpu_cache_usage_perc{" in exprs[0]
    assert " or " in exprs[0]
    assert "vllm:kv_cache_usage_perc{" in exprs[0]
    parsed = yaml.safe_load(new_text)
    trigger = parsed["spec"]["triggers"][0]
    assert trigger["metadata"]["threshold"] == "0.8"
    assert trigger["metadata"]["serverAddress"] == "http://prometheus:9090"


def test_extract_and_rewrite_prometheus_adapter_configmap():
    inner = {
        "rules": [
            {
                "seriesQuery": '{__name__=~".*"}',
                "resources": {"overrides": {"namespace": {"resource": "namespace"}}},
                "name": {"matches": "^(.*)$", "as": "${1}"},
                "metricsQuery": "sum(sglang_num_queue_reqs{model_name=\"m\"})",
            }
        ]
    }
    doc = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "adapter"},
        "data": {"config.yaml": yaml.safe_dump(inner, sort_keys=False)},
    }
    text = yaml.safe_dump(doc, sort_keys=False)
    queries = extract_queries(text, "prometheus_adapter")
    assert len(queries) == 2
    new_text, results = rewrite_document(text, "prometheus_adapter", _rules(), mode="new")
    assert results[0].changed
    assert results[1].changed is False
    exprs = extract_queries(new_text, "prometheus_adapter")
    assert exprs[0] == 'sum(sglang:num_queue_reqs{model_name="m"})'
    assert exprs[1] == '{__name__=~".*"}'
    parsed = yaml.safe_load(new_text)
    assert "sglang:num_queue_reqs" in parsed["data"]["config.yaml"]
