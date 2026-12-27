#!/usr/bin/env python3
"""Build the checked-in metric catalogs from pinned public sources."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fetch_sources import SOURCES, fetch  # noqa: E402

CATALOG_PATH = ROOT / "src" / "metricshift" / "data" / "catalog.json"
REPORTS = ROOT / "reports"

# Active default+profiling counters renamed in dcgm-exporter 4.8.4 -> 4.9.0.
# Unit factors are new_to_old (rewritten = new * factor_num / factor_den).
DCGM_484_490 = [
    ("DCGM_FI_DEV_SM_CLOCK", "DCGM_FI_DEV_SM_CLOCK_HERTZ", "MHz", "Hz", 1, 1_000_000),
    ("DCGM_FI_DEV_MEM_CLOCK", "DCGM_FI_DEV_MEMORY_CLOCK_HERTZ", "MHz", "Hz", 1, 1_000_000),
    ("DCGM_FI_DEV_MEMORY_TEMP", "DCGM_FI_DEV_MEMORY_TEMP_CELSIUS", "C", "C", 1, 1),
    ("DCGM_FI_DEV_GPU_TEMP", "DCGM_FI_DEV_GPU_TEMP_CELSIUS", "C", "C", 1, 1),
    ("DCGM_FI_DEV_POWER_USAGE", "DCGM_FI_DEV_BOARD_POWER_WATTS", "W", "W", 1, 1),
    (
        "DCGM_FI_DEV_TOTAL_ENERGY_CONSUMPTION",
        "DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL",
        "mJ",
        "J",
        1000,
        1,
    ),
    ("DCGM_FI_DEV_PCIE_REPLAY_COUNTER", "DCGM_FI_DEV_PCIE_REPLAY_TOTAL", "1", "1", 1, 1),
    ("DCGM_FI_DEV_GPU_UTIL", "DCGM_FI_DEV_GPU_UTIL_RATIO", "percent", "ratio", 100, 1),
    ("DCGM_FI_DEV_MEM_COPY_UTIL", "DCGM_FI_DEV_MEMORY_UTIL_RATIO", "percent", "ratio", 100, 1),
    ("DCGM_FI_DEV_ENC_UTIL", "DCGM_FI_DEV_ENC_UTIL_RATIO", "percent", "ratio", 100, 1),
    ("DCGM_FI_DEV_DEC_UTIL", "DCGM_FI_DEV_DEC_UTIL_RATIO", "percent", "ratio", 100, 1),
    ("DCGM_FI_DEV_XID_ERRORS", "DCGM_FI_DEV_XID_ERROR", "1", "1", 1, 1),
    ("DCGM_FI_DEV_FB_FREE", "DCGM_FI_DEV_FB_FREE_BYTES", "MiB", "bytes", 1, 1_048_576),
    ("DCGM_FI_DEV_FB_USED", "DCGM_FI_DEV_FB_USED_BYTES", "MiB", "bytes", 1, 1_048_576),
    ("DCGM_FI_DEV_FB_RESERVED", "DCGM_FI_DEV_FB_RESERVED_BYTES", "MiB", "bytes", 1, 1_048_576),
    (
        "DCGM_FI_DEV_NVLINK_BANDWIDTH_TOTAL",
        "DCGM_FI_DEV_NVLINK_THROUGHPUT_BYTES_PER_SECOND",
        "MB/s",
        "bytes/s",
        1,
        1_000_000,
    ),
    (
        "DCGM_FI_DEV_UNCORRECTABLE_REMAPPED_ROWS",
        "DCGM_FI_DEV_ROW_REMAP_UNCORRECTABLE_TOTAL",
        "rows",
        "rows",
        1,
        1,
    ),
    (
        "DCGM_FI_DEV_CORRECTABLE_REMAPPED_ROWS",
        "DCGM_FI_DEV_ROW_REMAP_CORRECTABLE_TOTAL",
        "rows",
        "rows",
        1,
        1,
    ),
    ("DCGM_FI_DEV_ROW_REMAP_FAILURE", "DCGM_FI_DEV_ROW_REMAP_FAILED", "1", "1", 1, 1),
    ("DCGM_FI_PROF_GR_ENGINE_ACTIVE", "DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO", "ratio", "ratio", 1, 1),
    ("DCGM_FI_PROF_PIPE_TENSOR_ACTIVE", "DCGM_FI_PROF_TENSOR_UTIL_RATIO", "ratio", "ratio", 1, 1),
    ("DCGM_FI_PROF_DRAM_ACTIVE", "DCGM_FI_PROF_DRAM_UTIL_RATIO", "ratio", "ratio", 1, 1),
]

VLLM_OLD_TO_NEW = [
    ("vllm:gpu_cache_usage_perc", "vllm:kv_cache_usage_perc", "ratio", "ratio"),
    ("vllm:gpu_prefix_cache_queries", "vllm:prefix_cache_queries", "count", "count"),
    ("vllm:gpu_prefix_cache_hits", "vllm:prefix_cache_hits", "count", "count"),
    ("vllm:time_per_output_token_seconds", "vllm:inter_token_latency_seconds", "seconds", "seconds"),
]


def infer_unit(name: str) -> str:
    if name.endswith("_seconds") or "_seconds_" in name:
        return "seconds"
    if name.endswith("_perc") or "_ratio" in name:
        return "ratio"
    if name.endswith("_bytes") or "_bytes_" in name or name.endswith("_bytes_total"):
        return "bytes"
    return "1"


def parse_dcgm_csv(path: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*(#)?\s*(DCGM_[A-Z0-9_]+)\s*,\s*([^,]+?)\s*,\s*(.*?)\s*$", line)
        if not m:
            continue
        commented, name, typ, help_text = m.groups()
        typ = typ.strip()
        out[name] = {
            "type": typ,
            "help": help_text.strip(),
            "enabled": not bool(commented),
            "kind": "label" if typ == "label" else "metric",
        }
    return out


def parse_vllm_loggers(path: Path) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()
    name_re = re.compile(r'name\s*=\s*["\'](vllm:[A-Za-z0-9_:]+)["\']')
    visible: dict[str, dict] = {}
    hidden: set[str] = set()
    for idx, line in enumerate(lines):
        for m in name_re.finditer(line):
            name = m.group(1)
            # Find an actual (non-comment) show_hidden_metrics guard belonging to this metric block.
            is_hidden = False
            guard_idx = -1
            for k in range(idx - 1, max(-1, idx - 22), -1):
                if name_re.search(lines[k]):
                    break
                if re.match(r"^\s*if\s+.*show_hidden_metrics.*:\s*$", lines[k]):
                    guard_idx = k
                    break
            if guard_idx >= 0:
                is_hidden = True
            ctx_lines = lines[max(0, idx - 6) : idx + 1]
            ctx = "\n".join(ctx_lines)
            if "_histogram_cls" in ctx:
                typ = "histogram"
            elif "_counter_cls" in ctx:
                typ = "counter"
            elif "_gauge_cls" in ctx:
                typ = "gauge"
            elif "_info_cls" in ctx:
                typ = "info"
            else:
                typ = "gauge"
            if is_hidden:
                hidden.add(name)
            else:
                visible[name] = {"type": typ, "unit": infer_unit(name)}
    hidden -= set(visible)
    return {"metrics": dict(sorted(visible.items())), "hidden_metrics": sorted(hidden)}


def parse_sglang_collector(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    names = sorted(set(re.findall(r'["\'](sglang:[A-Za-z0-9_:]+)["\']', text)))
    metrics: dict[str, dict] = {}
    for name in names:
        if name.endswith("_total"):
            typ = "counter"
        elif name.endswith("_histogram") or name.endswith("_seconds"):
            typ = "histogram"
        else:
            typ = "gauge"
        metrics[name] = {"type": typ, "unit": infer_unit(name)}
    return {"metrics": metrics, "hidden_metrics": []}


def main() -> int:
    lock = fetch(verbose=False)
    REPORTS.mkdir(exist_ok=True)
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    files_by_id = {f["id"]: f for f in lock["files"]}

    def source_meta(fid: str) -> dict:
        f = files_by_id[fid]
        return {
            "repo": f["repo"],
            "commit": f["commit"],
            "ref": f["ref"],
            "path": f["path"],
            "url": f["url"],
            "sha256": f["sha256"],
        }

    products: dict[str, dict] = {"vllm": {"releases": {}, "sources": {}}, "sglang": {"releases": {}, "sources": {}}, "dcgm-exporter": {"releases": {}, "sources": {}}}

    # vLLM
    vllm_releases = sorted(
        {f["release"] for f in lock["files"] if f["role"] == "catalog_vllm"},
        key=lambda r: tuple(int(x) for x in r.lstrip("v").split(".")),
    )
    for rel in vllm_releases:
        fid = f"vllm-{rel}-loggers.py"
        parsed = parse_vllm_loggers(SOURCES / fid)
        products["vllm"]["releases"][rel] = parsed
        products["vllm"]["sources"][rel] = source_meta(fid)

    # SGLang
    def sglang_sort_key(rel: str):
        parts = rel.lstrip("v").split(".")
        nums = []
        for p in parts:
            m = re.match(r"(\d+)", p)
            nums.append(int(m.group(1)) if m else 0)
        return tuple(nums)

    sglang_releases = sorted(
        {f["release"] for f in lock["files"] if f["role"] == "catalog_sglang"},
        key=sglang_sort_key,
    )
    for rel in sglang_releases:
        fid = f"sglang-{rel}-metrics_collector.py"
        parsed = parse_sglang_collector(SOURCES / fid)
        products["sglang"]["releases"][rel] = parsed
        products["sglang"]["sources"][rel] = source_meta(fid)

    # dcgm-exporter
    dcgm_releases = ["4.8.4", "4.9.0", "4.10.0"]
    parsed_dcgm: dict[str, dict[str, dict]] = {}
    for rel in dcgm_releases:
        fid = f"dcgm-exporter-{rel}-default-counters.csv"
        parsed = parse_dcgm_csv(SOURCES / fid)
        parsed_dcgm[rel] = parsed
        products["dcgm-exporter"]["releases"][rel] = {
            "metrics": parsed,
            "counts": {
                "all_names": len(parsed),
                "metrics": sum(1 for v in parsed.values() if v["kind"] == "metric"),
                "labels": sum(1 for v in parsed.values() if v["kind"] == "label"),
                "enabled": sum(1 for v in parsed.values() if v["enabled"]),
            },
        }
        products["dcgm-exporter"]["sources"][rel] = source_meta(fid)

    # Transitions
    transitions: list[dict] = []

    dcgm_changes = []
    for old, new, unit_from, unit_to, num, den in DCGM_484_490:
        assert old in parsed_dcgm["4.8.4"], old
        assert new in parsed_dcgm["4.9.0"], new
        assert old not in parsed_dcgm["4.9.0"], old
        dcgm_changes.append(
            {
                "old": old,
                "new": new,
                "kind": "metric_rename",
                "unit_from": unit_from,
                "unit_to": unit_to,
                "unit_changed": (num, den) != (1, 1),
                "factor_num": num,
                "factor_den": den,
            }
        )
    assert sum(1 for c in dcgm_changes if c["unit_changed"]) == 11
    assert "DCGM_FI_DRIVER_VERSION" in parsed_dcgm["4.8.4"]
    assert "DCGM_FI_SYSTEM_DRIVER_VERSION" in parsed_dcgm["4.9.0"]
    transitions.append(
        {
            "product": "dcgm-exporter",
            "from": "4.8.4",
            "to": "4.9.0",
            "kind": "rename",
            "changes": dcgm_changes,
            "label_renames": [
                {
                    "old": "DCGM_FI_DRIVER_VERSION",
                    "new": "DCGM_FI_SYSTEM_DRIVER_VERSION",
                    "label_from": "4.8.4",
                    "label_to": "4.9.0",
                }
            ],
        }
    )

    # 4.9.0 -> 4.10.0: exactly four profiling field renames, same units.
    old_only = sorted(set(parsed_dcgm["4.9.0"]) - set(parsed_dcgm["4.10.0"]))
    new_only = sorted(set(parsed_dcgm["4.10.0"]) - set(parsed_dcgm["4.9.0"]))
    assert len(old_only) == 4 and len(new_only) == 4, (old_only, new_only)
    changes_4910 = []
    for old in old_only:
        candidates = [n for n in new_only if n == old + "_PER_SECOND"]
        assert len(candidates) == 1, (old, candidates)
        changes_4910.append(
            {
                "old": old,
                "new": candidates[0],
                "kind": "metric_rename",
                "unit_from": "bytes/s",
                "unit_to": "bytes/s",
                "unit_changed": False,
                "factor_num": 1,
                "factor_den": 1,
            }
        )
    transitions.append(
        {
            "product": "dcgm-exporter",
            "from": "4.9.0",
            "to": "4.10.0",
            "kind": "rename",
            "changes": changes_4910,
            "label_renames": [],
        }
    )

    # vLLM transition: old names visible in v0.10.0, new names visible in v0.26.0.
    from_rel, to_rel = "v0.10.0", "v0.26.0"
    from_metrics = products["vllm"]["releases"][from_rel]["metrics"]
    to_metrics = products["vllm"]["releases"][to_rel]["metrics"]
    vllm_changes = []
    for old, new, unit_from, unit_to in VLLM_OLD_TO_NEW:
        assert old in from_metrics, old
        assert new in to_metrics, new
        assert old not in to_metrics, old
        vllm_changes.append(
            {
                "old": old,
                "new": new,
                "kind": "metric_rename",
                "unit_from": unit_from,
                "unit_to": unit_to,
                "unit_changed": False,
                "factor_num": 1,
                "factor_den": 1,
            }
        )
    transitions.append(
        {
            "product": "vllm",
            "from": from_rel,
            "to": to_rel,
            "kind": "rename",
            "changes": vllm_changes,
            "label_renames": [],
        }
    )

    # SGLang misnamed-dashboard alias: sglang_* -> sglang:* (engine names never changed).
    latest_sglang = sglang_releases[-1]
    bases = sorted(n[len("sglang:") :] for n in products["sglang"]["releases"][latest_sglang]["metrics"] if n.startswith("sglang:"))
    transitions.append(
        {
            "product": "sglang",
            "from": "misnamed-underscore",
            "to": latest_sglang,
            "kind": "prefix_alias",
            "prefix_old": "sglang_",
            "prefix_new": "sglang:",
            "metrics": bases,
            "unit_changed": False,
        }
    )

    catalog = {
        "schema_version": 1,
        "products": products,
        "transitions": transitions,
        "promtool": {
            "version": lock["promtool"]["version"],
            "url": lock["promtool"]["url"],
            "sha256": lock["promtool"]["sha256"],
        },
    }
    catalog_text = json.dumps(catalog, indent=2, sort_keys=True) + "\n"
    CATALOG_PATH.write_text(catalog_text, encoding="utf-8")
    (REPORTS / "catalog.json").write_text(catalog_text, encoding="utf-8")

    # S1 exact-match check against pinned DCGM counter CSVs.
    checks = []
    for rel in dcgm_releases:
        fid = f"dcgm-exporter-{rel}-default-counters.csv"
        path = SOURCES / fid
        csv_parsed = parse_dcgm_csv(path)
        cat_metrics = products["dcgm-exporter"]["releases"][rel]["metrics"]
        names_exact = set(cat_metrics) == set(csv_parsed)
        active_exact = {k for k, v in cat_metrics.items() if v["enabled"]} == {
            k for k, v in csv_parsed.items() if v["enabled"]
        }
        fields_exact = all(
            cat_metrics[k] == csv_parsed[k] for k in set(cat_metrics) & set(csv_parsed)
        )
        checks.append(
            {
                "release": rel,
                "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "locked_sha256": files_by_id[fid]["sha256"],
                "catalog_names": len(cat_metrics),
                "csv_names": len(csv_parsed),
                "names_exact": names_exact,
                "active_sets_exact": active_exact,
                "fields_exact": fields_exact,
                "passed": names_exact and active_exact and fields_exact,
            }
        )
    s1 = {
        "vllm": {
            "release_count": len(products["vllm"]["releases"]),
            "releases": list(products["vllm"]["releases"]),
            "threshold": 8,
        },
        "sglang": {
            "release_count": len(products["sglang"]["releases"]),
            "releases": list(products["sglang"]["releases"]),
            "threshold": 4,
        },
        "dcgm-exporter": {
            "release_count": len(products["dcgm-exporter"]["releases"]),
            "releases": list(products["dcgm-exporter"]["releases"]),
            "threshold": 3,
            "csv_checks": checks,
            "csv_exact_match": all(c["passed"] for c in checks),
        },
    }
    s1["passed"] = (
        s1["vllm"]["release_count"] >= 8
        and s1["sglang"]["release_count"] >= 4
        and s1["dcgm-exporter"]["release_count"] >= 3
        and s1["dcgm-exporter"]["csv_exact_match"]
    )
    (REPORTS / "s1_catalog_check.json").write_text(
        json.dumps(s1, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        "catalog built: "
        f"vllm={len(products['vllm']['releases'])} "
        f"sglang={len(products['sglang']['releases'])} "
        f"dcgm={len(products['dcgm-exporter']['releases'])} "
        f"transitions={len(transitions)} csv_exact={s1['dcgm-exporter']['csv_exact_match']}"
    )
    print(
        "vllm per-release visible counts:",
        {r: len(products["vllm"]["releases"][r]["metrics"]) for r in products["vllm"]["releases"]},
    )
    print(
        "sglang per-release counts:",
        {r: len(products["sglang"]["releases"][r]["metrics"]) for r in products["sglang"]["releases"]},
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
