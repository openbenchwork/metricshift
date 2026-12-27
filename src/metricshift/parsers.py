"""Parsers for Grafana JSON, Prometheus rules, KEDA and prometheus-adapter."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import yaml

from .catalog import RewriteRules
from .promql import RewriteResult, rewrite_expression

SUPPORTED_FORMATS = ("prometheus_rules", "grafana", "keda", "prometheus_adapter")


def _walk_dicts(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk_dicts(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk_dicts(item)


def _transform_prometheus_rules(doc: Any, fn: Callable[[str], str]) -> Any:
    for item in _walk_dicts(doc):
        if isinstance(item, dict) and isinstance(item.get("expr"), str):
            item["expr"] = fn(item["expr"])
    return doc


def _transform_grafana(doc: Any, fn: Callable[[str], str]) -> Any:
    for item in _walk_dicts(doc):
        if isinstance(item, dict) and isinstance(item.get("expr"), str):
            item["expr"] = fn(item["expr"])
    return doc


def _transform_keda(doc: Any, fn: Callable[[str], str]) -> Any:
    for item in _walk_dicts(doc):
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata")
        if not isinstance(metadata, dict):
            continue
        is_prom = item.get("type") == "prometheus" or (
            "query" in metadata and "serverAddress" in metadata
        )
        if is_prom and isinstance(metadata.get("query"), str):
            metadata["query"] = fn(metadata["query"])
    return doc


def _transform_adapter_rules(doc: Any, fn: Callable[[str], str]) -> Any:
    for item in _walk_dicts(doc):
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("metricsQuery"), str):
            item["metricsQuery"] = fn(item["metricsQuery"])
        if isinstance(item.get("seriesQuery"), str):
            item["seriesQuery"] = fn(item["seriesQuery"])
    return doc


def _transform_prometheus_adapter(doc: Any, fn: Callable[[str], str]) -> Any:
    # Handle a ConfigMap whose data contains a YAML/JSON adapter config string.
    if isinstance(doc, dict) and isinstance(doc.get("data"), dict):
        for key, value in list(doc["data"].items()):
            if isinstance(value, str) and ("rules" in value or "metricsQuery" in value):
                try:
                    nested = yaml.safe_load(value)
                except yaml.YAMLError:
                    continue
                if isinstance(nested, (dict, list)):
                    nested = _transform_adapter_rules(nested, fn)
                    doc["data"][key] = yaml.safe_dump(nested, sort_keys=False)
    return _transform_adapter_rules(doc, fn)


def _parse(text: str, fmt: str) -> Any:
    if fmt == "grafana":
        return json.loads(text)
    if fmt in ("prometheus_rules", "keda", "prometheus_adapter"):
        return yaml.safe_load(text)
    raise ValueError(f"unsupported format: {fmt}")


def _dump(doc: Any, fmt: str) -> str:
    if fmt == "grafana":
        return json.dumps(doc, indent=2) + "\n"
    return yaml.safe_dump(doc, sort_keys=False)


def _transform(text: str, fmt: str, fn: Callable[[str], str]) -> str:
    doc = _parse(text, fmt)
    if fmt == "prometheus_rules":
        doc = _transform_prometheus_rules(doc, fn)
    elif fmt == "grafana":
        doc = _transform_grafana(doc, fn)
    elif fmt == "keda":
        doc = _transform_keda(doc, fn)
    elif fmt == "prometheus_adapter":
        doc = _transform_prometheus_adapter(doc, fn)
    else:
        raise ValueError(f"unsupported format: {fmt}")
    return _dump(doc, fmt)


def extract_queries(text: str, fmt: str) -> list[str]:
    found: list[str] = []

    def collect(q: str) -> str:
        found.append(q)
        return q

    _transform(text, fmt, collect)
    return found


def rewrite_document(
    text: str,
    fmt: str,
    rules: RewriteRules,
    mode: str = "new",
) -> tuple[str, list[RewriteResult]]:
    if mode not in ("new", "mixed"):
        raise ValueError("mode must be 'new' or 'mixed'")
    results: list[RewriteResult] = []

    def apply(q: str) -> str:
        result = rewrite_expression(q, rules)
        results.append(result)
        chosen = result.new if mode == "new" else result.mixed
        if chosen is None:
            raise ValueError(result.reason or "rewrite not supported in mixed mode")
        return chosen

    new_text = _transform(text, fmt, apply)
    return new_text, results
