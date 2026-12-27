# Methodology

This document records exactly what was run, how evidence was generated, and
what the evidence does and does not show. All thresholds are fixed in
`GATE.md` before implementation; all report values are produced by code from
pinned files and real `promtool` executions.

## 1. Pinning and bounded runtime

`sources.lock.json` pins every network input by URL, commit SHA and SHA-256:

- vLLM release commits for 10 tags, `vllm/v1/metrics/loggers.py`.
- SGLang release commits for 6 tags, `python/sglang/srt/observability/metrics_collector.py`.
- dcgm-exporter tags `4.8.4`, `4.9.0`, `4.10.0`, `etc/default-counters.csv`.
- 13 files at the pinned pre-fix base commits of the six cited failures.
- Prometheus `v3.17.0` linux-amd64 tarball (SHA-256 from the release
  `sha256sums.txt`); only `promtool` is extracted.

`experiments/fetch_sources.py` downloads into the gitignored `.runtime/` and
re-verifies SHA-256 on every run (existing files with matching hashes are not
re-downloaded). No model weights, GPU, paid API, service, port or secret is
used. Total pinned raw text is ~1.7 MB; the promtool tarball is 112 MB.

## 2. Catalog construction (S1)

`experiments/build_catalog.py`:

- **dcgm-exporter**: parses every row of `etc/default-counters.csv` with a
  regex for `[#] NAME, type, help`, including commented optional rows and the
  label row. Catalog stores `type`, `help`, `enabled`, `kind`. S1 then re-parses
  each pinned CSV from `.runtime/sources` and compares name sets, active sets
  and per-field values for exact equality. Counts: 86/136/136 names at
  4.8.4/4.9.0/4.10.0.
- **vLLM**: extracts `name="vllm:..."` literals from `loggers.py`. A metric is
  marked hidden only when a real (non-comment) `if ... show_hidden_metrics ...:`
  guard belongs to its block (no `name=` between the guard and the literal).
  This matters because v0.9.2 has a comment mentioning the flag without a guard.
  Visible counts by release: 27, 27, 27, 26, 34, 38, 38, 38, 43, 43.
- **SGLang**: extracts `"sglang:..."` literals from `metrics_collector.py`.
  Visible counts: 113, 129, 149, 164, 172, 188.

Transitions are built in code and validated against the parsed release sets
(every old name must exist in the from-release, new name in the to-release and
old must be absent from the to-release):

- dcgm-exporter 4.8.4→4.9.0: 22 active default/profiling metric renames from
  the release notes/CSV difference, 11 unit changes. Factors are `new_to_old`
  multipliers applied to the new metric so old thresholds stay meaningful:
  percent→ratio ×100, MHz→Hz ÷1,000,000, mJ→J ×1000, MiB→bytes ÷1,048,576,
  MB/s→bytes/s ÷1,000,000. Label rename
  `DCGM_FI_DRIVER_VERSION → DCGM_FI_SYSTEM_DRIVER_VERSION`.
- dcgm-exporter 4.9.0→4.10.0: exactly the 4 CSV diff names adding `_PER_SECOND`,
  same units.
- vLLM v0.10.0→v0.26.0: 4 deprecations documented in loggers.py
  (`gpu_cache_usage_perc→kv_cache_usage_perc`,
  `gpu_prefix_cache_{queries,hits}→prefix_cache_{queries,hits}`,
  `time_per_output_token_seconds→inter_token_latency_seconds`).
- SGLang `sglang_* → sglang:*`: 188 base names from v1.0.1, derived from the
  engine catalog (the engine never renamed these; consumer dashboards misnamed
  the prefix).

`reports/s1_catalog_check.json` stores the independent CSV re-check (source
SHA-256 equals lock hash, names/active/fields exact, passed booleans).

## 3. Failure reproductions (S2)

`experiments/run_repro.py` reads only the pinned pre-fix files and the
generated catalogs. It does not execute SkyPilot, AIBrix, odh, llm-d, llm-d
benchmark or rocm-cli; this is a static reproduction of the failure condition
in the pinned files:

- **SkyPilot #11627** (`c08065d`): parse 4 Grafana dashboards with the project's
  Grafana parser; count queries containing metric names from the 4.8.4→4.9.0
  rename map that are absent from the 4.9.0 catalog. 66/158 queries across all
  4 dashboards; 12 distinct old names.
- **AIBrix #3730** (`5831249`): parse `GPUCacheUsagePerc` registry entry and
  `FetchTypedMetric`; mapped vLLM name is `vllm:gpu_cache_usage_perc`, absent
  from vLLM v0.12.0 visible catalog; `vllm:kv_cache_usage_perc` present;
  fallback field absent and fetcher uses only `EngineMetricsNameMapping`.
- **odh #1024** (`a67a53c`): extract `"query"` strings from
  `runtime-metrics.go`; 2 mention the old name, 1 is standalone (the other has
  a new-or-old fallback). `params.env` pins vLLM-Omni v0.26.0; catalog v0.26.0
  has the new gauge and lacks the old one.
- **llm-d #2779** (`8128c75`): parse Grafana dashboard; 16/16 queries use
  `sglang_*` names; 12 distinct names are absent from the SGLang catalog and
  all map to existing `sglang:*` names (including `_bucket/_sum/_count`
  suffixes).
- **llm-d-benchmark #2185** (`a180aad`): 3 occurrences of
  `vllm:gpu_cache_usage_perc` in the step-09a diagnostic tuple; `defaults.yaml`
  pins `vllm-openai` v0.32.0; old gauge absent, new present.
- **rocm-cli #77** (`73ac0ba`, PR #87 base): parse `KEY_*` constants in
  `vllm_prom.rs`; `KEY_KV_CACHE`, `KEY_TPOT_SUM`, `KEY_TPOT_COUNT` reference
  removed bases; all three target versions v0.26/v0.27/v0.29 lack the old
  bases and contain the replacements.

`repro.json` records per-failure evidence and reproduced booleans; S2 requires
>=5/6 and K1 triggers below 4. Observed: **6/6**.

## 4. Rewrite cases, promtool proof (S3) and controls (S4)

`experiments/generate_cases.py` deterministically builds:

- 22 DCGM 4.8.4→4.9.0 changes × 5 query templates = 110 cases (11 unit changes
  ×5 = 55 unit cases).
- 4 DCGM 4.9.0→4.10.0 renames × 5 = 20 cases.
- 3 vLLM renames × 5 = 15 cases plus 4 histogram-suffix cases
  (`_sum`/`_count`) = 19.
- 10 SGLang alias names × 4 templates = 40 cases.
- 4 driver-label-only rename cases and 2 metric+label cases = 6.
- Total **195 cases**, **55 unit-changing**, across the four source formats
  (49 Prometheus rules, 50 Grafana, 48 KEDA, 48 adapter). Each case is
  serialized into its format, parsed back, rewritten in `new` and `mixed` modes,
  and the extracted query is asserted equal to the direct rewrite
  (`document_rewrite` booleans).

Templates: selector, `avg`, `max by (instance)`, range (`avg_over_time` for
gauges, `increase` for counters) and `min_over_time`. Series values are
chosen so a missed/wrong conversion changes firing or the checked sum; firing
and non-firing cases alternate.

`experiments/run_promtool.py` writes a real Prometheus rule + promtool test per
case/scenario and runs `promtool test rules` (3.17.0):

- **old**: original alert/query against old metric names and old units.
- **new**: rewritten alert/query against new names and new units.
- **mixed**: mixed-mode rewrite against both an old-only series and a
  new-only series (distinct instance labels); expected alerts include both.

Each test checks `alert_rule_test` (firing labels/annotations, or empty) and
`promql_expr_test` on `sum(LHS)`, verifying the numeric value against the old
semantics. All 195 cases pass all three scenarios: **195/195 = 100%**.
Sample generated YAML files are in `reports/promtool/`.

`reports/controls.json` contains 60 unaffected queries (already-new metrics,
canonical `sglang:*` names, string literals containing old names, offsets,
aggregations, histogram queries) checked in new and mixed modes on all
formats; a false positive is any changed expression or extraction drift. 0/60
false positives (0.0%).

## 5. Holdout safety check (K2)

`experiments/holdout.json` is a separate pre-registered set of 20 alert cases
with explicit series and expected alert labels for old/new/mixed scenarios;
its SHA-256 is recorded in `reports/holdout_manifest.json` and checked by
`check_gate.py`. It covers arithmetic, non-firing thresholds, nested division,
range functions (`increase`, `rate`, `avg_over_time`), label + metric renames,
label-only rename, 4.10 profiling rename, SGLang alias rate/sum, vLLM
histogram suffix, `absent()`, `offset`, `sum without`, two conversions in one
expression, scalar-on-left, `<` comparison and a grouping-label rename case
that mixed mode explicitly marks unsafe.

A "safe change" is a holdout case where the rewriter reports `safe=true` and
`promtool` shows new or mixed alerts differing from the pre-registered expected
alert set. Observed: 19 safe cases with 0 changes; 1 case (`h20`, grouping
label rename) reported `safe=false` because mixed mode cannot rename grouping
labels; `baseline_ok=true`. K2 not triggered.

## 6. Gate check and determinism

`experiments/check_gate.py` recomputes S1–S4 and K1–K2 from checked-in reports
(never hardcoding outcomes), verifies the holdout file hash, and writes
`reports/gate.json`. It also supports `--check s1` etc. as documented in
`GATE.md`.

`experiments/run_all.py` runs the full pipeline. Reports contain no timestamps
or absolute host paths, and all collections are sorted/deterministic. Two
consecutive full runs were compared by SHA-256 over `reports/` and the packaged
catalog: byte-identical. CI regenerates reports in the live job and fails if
`git diff --exit-code` finds drift.

## 7. Threats to validity

- Static catalogs from primary source files may miss metrics defined in other
  modules; hidden vLLM metrics are excluded from visible sets.
- Static failure reproduction shows the pinned files contain the described
  mismatch, not runtime failure traces; the upstream PRs/issues are the
  runtime evidence.
- promtool tests use synthetic series at 1m interval; mixed-mode `or` and range
  subqueries can behave differently for NaN/staleness/multi-series collisions,
  and mixed mode does not support grouping-label renames (flagged unsafe).
- Unit factors reflect release notes and CSV help/units; MB/s is treated as
  decimal MB.
- The rewriter handles common PromQL constructs but is not a complete PromQL
  parser; unsupported shapes should be treated as manual-review candidates.
