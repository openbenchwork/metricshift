#!/usr/bin/env python3
"""Reproduce six real AI-serving metric-rename failures from pinned pre-fix files."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fetch_sources import SOURCES, fetch  # noqa: E402

from metricshift.catalog import load_catalog, release_metrics  # noqa: E402
from metricshift.parsers import extract_queries  # noqa: E402
from metricshift.promql import extract_identifiers, tokenize  # noqa: E402

REPORTS = ROOT / "reports"
LOCK = ROOT / "sources.lock.json"


def _meta(lock: dict, fid: str) -> dict:
    f = next(x for x in lock["files"] if x["id"] == fid)
    return {
        "repo": f["repo"],
        "commit": f["commit"],
        "ref": f["ref"],
        "path": f["path"],
        "url": f["url"],
        "sha256": f["sha256"],
    }


def _old_map(catalog: dict, product: str, frm: str, to: str) -> dict[str, str]:
    for tr in catalog["transitions"]:
        if tr["product"] == product and tr["from"] == frm and tr["to"] == to and tr.get("kind") == "rename":
            return {c["old"]: c["new"] for c in tr["changes"]}
    raise KeyError((product, frm, to))


def repro_skypilot(catalog: dict, lock: dict) -> dict:
    old_to_new = _old_map(catalog, "dcgm-exporter", "4.8.4", "4.9.0")
    old_names = set(old_to_new)
    new_metrics = set(release_metrics(catalog, "dcgm-exporter", "4.9.0"))
    dashboards = []
    total_queries = 0
    total_affected = 0
    all_old = set()
    files = []
    for name in [
        "compute-overview-dashboard.json",
        "dcgm-cluster-dashboard.json",
        "dcgm-cluster-filter-dashboard.json",
        "vllm-serving-dashboard.json",
    ]:
        fid = f"failure-skypilot-{name}"
        path = SOURCES / fid
        files.append(_meta(lock, fid))
        queries = extract_queries(path.read_text(encoding="utf-8"), "grafana")
        total_queries += len(queries)
        affected = 0
        dash_old = set()
        for q in queries:
            names = set(extract_identifiers(q))
            hit = names & old_names
            if hit:
                affected += 1
                dash_old |= hit
        missing = sorted(m for m in dash_old if m not in new_metrics)
        dashboards.append(
            {
                "file": name,
                "queries": len(queries),
                "affected_queries": affected,
                "old_metric_names": sorted(dash_old),
                "old_names_missing_in_4_9_0": missing,
            }
        )
        total_affected += affected
        all_old |= dash_old
    reproduced = total_affected > 0 and bool(all_old & set(old_to_new))
    return {
        "id": "skypilot-11627",
        "title": "SkyPilot GPU dashboards use dcgm-exporter pre-4.9.0 metric names",
        "repo": "skypilot-org/skypilot",
        "pr": "https://github.com/skypilot-org/skypilot/pull/11627",
        "commit": _meta(lock, "failure-skypilot-compute-overview-dashboard.json")["commit"],
        "pinned_files": files,
        "target": {"product": "dcgm-exporter", "release": "4.9.0"},
        "reproduced": reproduced,
        "evidence": {
            "dashboards": dashboards,
            "total_queries": total_queries,
            "affected_queries": total_affected,
            "old_metric_names": sorted(all_old),
            "old_names_missing_in_4_9_0": sorted(m for m in all_old if m not in new_metrics),
            "official_rename_count": len(old_to_new),
        },
        "notes": "Static reproduction at the pinned PR base commit: dashboard queries reference names removed by dcgm-exporter 4.9.0 (unit changes make an alert-only rename insufficient too).",
    }


def repro_aibrix(catalog: dict, lock: dict) -> dict:
    metrics_text = (SOURCES / "failure-aibrix-metrics.go").read_text(encoding="utf-8")
    fetcher_text = (SOURCES / "failure-aibrix-engine_fetcher.go").read_text(encoding="utf-8")
    types_text = (SOURCES / "failure-aibrix-types.go").read_text(encoding="utf-8")
    block_re = re.compile(
        r"GPUCacheUsagePerc\s*:\s*\{(?P<body>.*?)\n\t\t\}", re.DOTALL
    )
    m = block_re.search(metrics_text)
    assert m is not None, "GPUCacheUsagePerc registry entry not found"
    body = m.group("body")
    mapping = re.search(r'(?:EngineNameVLLM|"vllm")\s*:\s*"([^"]+)"', body)
    assert mapping is not None, "vllm mapping for GPUCacheUsagePerc not found"
    mapped_name = mapping.group(1)
    target = release_metrics(catalog, "vllm", "v0.12.0")
    replacement = "vllm:kv_cache_usage_perc"
    has_fallback_field = "EngineMetricsFallbackNames" in (metrics_text + fetcher_text + types_text)
    fetch_uses_single_mapping = "metricDef.EngineMetricsNameMapping[engineType]" in fetcher_text
    reproduced = (
        mapped_name not in target
        and replacement in target
        and fetch_uses_single_mapping
        and not has_fallback_field
    )
    files = [
        _meta(lock, "failure-aibrix-metrics.go"),
        _meta(lock, "failure-aibrix-engine_fetcher.go"),
        _meta(lock, "failure-aibrix-types.go"),
    ]
    return {
        "id": "aibrix-3730",
        "title": "AIBrix autoscaler maps gpu_cache_usage_perc only to the removed vllm:gpu_cache_usage_perc name",
        "repo": "vllm-project/aibrix",
        "pr": "https://github.com/vllm-project/aibrix/pull/3730",
        "commit": _meta(lock, "failure-aibrix-metrics.go")["commit"],
        "pinned_files": files,
        "target": {"product": "vllm", "release": "v0.12.0"},
        "reproduced": reproduced,
        "evidence": {
            "registry_key": "GPUCacheUsagePerc",
            "vllm_mapping": mapped_name,
            "mapped_name_in_v0_12_0": mapped_name in target,
            "replacement_name": replacement,
            "replacement_in_v0_12_0": replacement in target,
            "fetch_uses_single_mapping": fetch_uses_single_mapping,
            "engine_metrics_fallback_names_present": has_fallback_field,
        },
        "notes": "FetchTypedMetric looks up only EngineMetricsNameMapping; with vLLM >=0.12 the mapped series is absent and no fallback exists at this commit.",
    }


def repro_odh(catalog: dict, lock: dict) -> dict:
    go_text = (SOURCES / "failure-odh-runtime-metrics.go").read_text(encoding="utf-8")
    params = (SOURCES / "failure-odh-params.env").read_text(encoding="utf-8")
    queries = []
    for raw in re.findall(r'"query"\s*:\s*"((?:[^"\\]|\\.)*)"', go_text):
        try:
            queries.append(json.loads(f'"{raw}"'))
        except json.JSONDecodeError:
            queries.append(raw)
    old = "vllm:gpu_cache_usage_perc"
    new = "vllm:kv_cache_usage_perc"
    old_queries = [q for q in queries if old in q]
    standalone_old_queries = [q for q in queries if old in q and new not in q]
    params_match = re.search(r"^vllm-omni-cuda-image-upstream-version=(.+)$", params, re.M)
    image_version = params_match.group(1).strip() if params_match else None
    target_rel = image_version if image_version in catalog["products"]["vllm"]["releases"] else "v0.26.0"
    target = release_metrics(catalog, "vllm", target_rel)
    reproduced = bool(standalone_old_queries) and old not in target and new in target
    files = [
        _meta(lock, "failure-odh-runtime-metrics.go"),
        _meta(lock, "failure-odh-params.env"),
    ]
    return {
        "id": "odh-1024",
        "title": "ODH vLLM-Omni dashboard panel queries only vllm:gpu_cache_usage_perc",
        "repo": "opendatahub-io/odh-model-controller",
        "pr": "https://github.com/opendatahub-io/odh-model-controller/pull/1024",
        "commit": _meta(lock, "failure-odh-runtime-metrics.go")["commit"],
        "pinned_files": files,
        "target": {"product": "vllm", "release": target_rel},
        "reproduced": reproduced,
        "evidence": {
            "queries_with_old_name": len(old_queries),
            "standalone_old_queries": len(standalone_old_queries),
            "standalone_old_query_samples": [q[:160] for q in standalone_old_queries],
            "pinned_vllm_omni_version": image_version,
            "old_name_in_target": old in target,
            "new_name_in_target": new in target,
        },
        "notes": "One dashboard panel query uses only the removed gauge; a later query already includes a new-or-old fallback, but the standalone panel remains empty.",
    }


def repro_llmd(catalog: dict, lock: dict) -> dict:
    path = SOURCES / "failure-llmd-sglang-overview.json"
    queries = extract_queries(path.read_text(encoding="utf-8"), "grafana")
    target_rel = "v0.5.20"
    target = release_metrics(catalog, "sglang", target_rel)
    base_names = set(target)
    affected_queries = 0
    missing_metrics = set()
    mapped_ok = set()
    unresolved = set()
    for q in queries:
        tokens = [t.value for t in tokenize(q) if t.kind == "IDENT"]
        bad = [t for t in tokens if t.startswith("sglang_")]
        if bad:
            affected_queries += 1
        for name in bad:
            colon = "sglang:" + name[len("sglang_") :]
            missing_metrics.add(name)
            candidates = {colon}
            for suffix in ("_bucket", "_sum", "_count"):
                if colon.endswith(suffix):
                    candidates.add(colon[: -len(suffix)])
            if any(c in base_names for c in candidates):
                mapped_ok.add(name)
            else:
                unresolved.add(name)
    colon_examples = {n: "sglang:" + n[len("sglang_") :] for n in sorted(mapped_ok)}
    underscore_in_catalog = sorted(n for n in missing_metrics if n in base_names)
    reproduced = (
        len(queries) > 0
        and affected_queries == len(queries)
        and not underscore_in_catalog
        and len(mapped_ok) >= 6
        and not unresolved
    )
    return {
        "id": "llmd-2779",
        "title": "llm-d SGLang dashboard uses sglang_ names instead of the engine's sglang: names",
        "repo": "llm-d/llm-d",
        "pr": "https://github.com/llm-d/llm-d/pull/2779",
        "commit": _meta(lock, "failure-llmd-sglang-overview.json")["commit"],
        "pinned_files": [_meta(lock, "failure-llmd-sglang-overview.json")],
        "target": {"product": "sglang", "release": target_rel},
        "reproduced": reproduced,
        "evidence": {
            "queries_total": len(queries),
            "affected_queries": affected_queries,
            "underscore_metric_names": sorted(missing_metrics),
            "underscore_names_in_sglang_catalog": underscore_in_catalog,
            "colon_counterparts_in_catalog": colon_examples,
            "unresolved": sorted(unresolved),
        },
        "notes": "Every panel query uses sglang_* names; SGLang's collector declares every metric with the sglang:* prefix.",
    }


def repro_llmd_benchmark(catalog: dict, lock: dict) -> dict:
    step = (SOURCES / "failure-llmd-benchmark-step09a.py").read_text(encoding="utf-8")
    defaults = yaml.safe_load(
        (SOURCES / "failure-llmd-benchmark-defaults.yaml").read_text(encoding="utf-8")
    )
    old = "vllm:gpu_cache_usage_perc"
    new = "vllm:kv_cache_usage_perc"
    occurrences = len(re.findall(r"""['"]vllm:gpu_cache_usage_perc['"]""", step))
    # The step also uses the name inside query strings with label selectors.
    occurrences = max(occurrences, len(re.findall(r"vllm:gpu_cache_usage_perc", step)))
    version = None
    for item in (defaults.get("config", defaults) or {}).get("images", {}).values():
        if isinstance(item, dict) and item.get("repository") == "docker.io/vllm/vllm-openai":
            version = item.get("tag")
            break
    if version is None:
        version = str(defaults).split("vllm-openai_version")[1].split("v0.")[1][:6] if "vllm-openai_version" in str(defaults) else None
    # Prefer the explicit defaults.yaml profile anchor.
    m = re.search(r"vllm-openai_version:\s*&?vllm-openai_version\s+(v[0-9][^\s]*)", (SOURCES / "failure-llmd-benchmark-defaults.yaml").read_text(encoding="utf-8"))
    if m:
        version = m.group(1)
    rel = version if version in catalog["products"]["vllm"]["releases"] else "v0.32.0"
    target = release_metrics(catalog, "vllm", rel)
    reproduced = occurrences >= 3 and old not in target and new in target
    return {
        "id": "llmd-benchmark-2185",
        "title": "llm-d-benchmark cluster-state diagnostics query the removed vllm:gpu_cache_usage_perc gauge",
        "repo": "llm-d/llm-d-benchmark",
        "pr": "https://github.com/llm-d/llm-d-benchmark/pull/2185",
        "commit": _meta(lock, "failure-llmd-benchmark-step09a.py")["commit"],
        "pinned_files": [
            _meta(lock, "failure-llmd-benchmark-step09a.py"),
            _meta(lock, "failure-llmd-benchmark-defaults.yaml"),
        ],
        "target": {"product": "vllm", "release": rel},
        "reproduced": reproduced,
        "evidence": {
            "old_name_occurrences": occurrences,
            "pinned_vllm_openai_version": version,
            "old_name_in_target": old in target,
            "new_name_in_target": new in target,
        },
        "notes": "Three diagnostic queries target a gauge absent from the pinned default vLLM image; an empty Prometheus result reads as 'no series'.",
    }


def repro_rocm(catalog: dict, lock: dict) -> dict:
    rust = (SOURCES / "failure-rocm-cli-vllm_prom.rs").read_text(encoding="utf-8")
    consts = dict(re.findall(r"const\s+(KEY_[A-Z0-9_]+)\s*:\s*&str\s*=\s*\"([^\"]+)\"", rust))
    bases = set()
    for value in consts.values():
        base = value
        for suffix in ("_sum", "_count", "_bucket"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
        bases.add(base)
    removed_bases = {"vllm:gpu_cache_usage_perc", "vllm:time_per_output_token_seconds"}
    replacements = {
        "vllm:gpu_cache_usage_perc": "vllm:kv_cache_usage_perc",
        "vllm:time_per_output_token_seconds": "vllm:inter_token_latency_seconds",
    }
    target_rels = ["v0.26.0", "v0.27.0", "v0.29.0"]
    target_checks = []
    for rel in target_rels:
        metrics = release_metrics(catalog, "vllm", rel)
        target_checks.append(
            {
                "release": rel,
                "old_names_absent": all(old not in metrics for old in removed_bases),
                "replacements_present": all(new in metrics for new in replacements.values()),
            }
        )
    matched_consts = sorted(k for k, v in consts.items() if any(v.startswith(o) for o in removed_bases))
    reproduced = (
        set(consts.values()) & {v for o in removed_bases for v in [o, o + "_sum", o + "_count"]} != set()
        and len(matched_consts) >= 3
        and all(c["old_names_absent"] and c["replacements_present"] for c in target_checks)
    )
    return {
        "id": "rocm-cli-77",
        "title": "rocm-cli scraper constants read vLLM names removed in the versions it installs",
        "repo": "mikeroySoft/rocm-cli",
        "issue": "https://github.com/mikeroySoft/rocm-cli/issues/77",
        "pr": "https://github.com/mikeroySoft/rocm-cli/pull/87",
        "commit": _meta(lock, "failure-rocm-cli-vllm_prom.rs")["commit"],
        "pinned_files": [_meta(lock, "failure-rocm-cli-vllm_prom.rs")],
        "target": {"product": "vllm", "releases": target_rels},
        "reproduced": reproduced,
        "evidence": {
            "constants": consts,
            "affected_constants": matched_consts,
            "removed_base_names": sorted(removed_bases),
            "replacements": replacements,
            "target_checks": target_checks,
        },
        "notes": "Constants for KV-cache usage and TPOT sum/count reference removed vLLM gauges/histograms in all three installed versions.",
    }


def main() -> int:
    lock = fetch(verbose=False)
    catalog = load_catalog()
    REPORTS.mkdir(exist_ok=True)
    failures = [
        repro_skypilot(catalog, lock),
        repro_aibrix(catalog, lock),
        repro_odh(catalog, lock),
        repro_llmd(catalog, lock),
        repro_llmd_benchmark(catalog, lock),
        repro_rocm(catalog, lock),
    ]
    count = sum(1 for f in failures if f["reproduced"])
    report = {
        "schema_version": 1,
        "failures": failures,
        "reproduced_count": count,
        "total": len(failures),
        "threshold": 5,
        "kill_threshold": 4,
        "passed": count >= 5,
    }
    (REPORTS / "repro.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("reproduced", count, "of", len(failures))
    for f in failures:
        print(" ", f["id"], f["reproduced"], list(f["evidence"].keys())[:4])
    return 0


if __name__ == "__main__":
    sys.exit(main())
