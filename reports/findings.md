# Findings — metricshift v0.1.0

Snapshot generated from pinned public sources and real `promtool 3.17.0` runs
by `experiments/run_all.py`. Machine-readable evidence: `reports/catalog.json`,
`reports/s1_catalog_check.json`, `reports/repro.json`, `reports/rewrites.json`,
`reports/promtool_results.json`, `reports/controls.json`,
`reports/holdout_results.json`, `reports/gate.json`.

## Gate result

All four pre-registered success criteria pass and neither kill criterion
triggers (`gate_passed: true`):

- **S1** — catalogs: 10 vLLM, 6 SGLang, 3 dcgm-exporter releases. dcgm-exporter
  names/types/help/active flags match the pinned `etc/default-counters.csv`
  exactly at 4.8.4 (86 names), 4.9.0 (136 names) and 4.10.0 (136 names).
- **S2** — 6 of 6 cited failures reproduced statically at pinned pre-fix
  commits (threshold >=5).
- **S3** — 195 rewrite cases (threshold >=150), 55 with unit changes
  (>=40), all 195 fire identically on old/new/mixed series through real
  `promtool test rules` (100% >=98%).
- **S4** — 60 unaffected queries (>=50), 0 false positives (0.0% <=2%).
- **K1** — 6 failures reproduced (kill if <4): not triggered.
- **K2** — 20 holdout alerts, 19 marked safe with 0 firing/label changes;
  1 mixed grouping-label rewrite marked unsafe: not triggered.

## What the pinned evidence shows

1. **dcgm-exporter 4.8.4 → 4.9.0 is a large unit-and-name break.** The default
   counter CSV changes 22 active metric names, 11 with unit changes (clocks
   MHz→Hz, energy mJ→J, utilization percent→ratio, memory MiB→bytes, NVLink
   MB/s→bytes/s), and renames the driver-version label. A pure rename without
   scaling silently changes alert truth values: an alert on
   `DCGM_FI_DEV_GPU_UTIL > 90` only fires after rewriting to
   `DCGM_FI_DEV_GPU_UTIL_RATIO * 100 > 90`.
2. **dcgm-exporter 4.9.0 → 4.10.0 renames four profiling fields** adding
   `_PER_SECOND` with unchanged units; these are covered by 20 rewrite cases
   and holdout `h09`.
3. **Upstream consumers were caught by these breaks.** At the pinned pre-fix
   commits: SkyPilot has 66/158 dashboard queries using 12 removed dcgm names;
   AIBrix maps vLLM cache usage only to the removed
   `vllm:gpu_cache_usage_perc` with no fallback; one odh vLLM-Omni v0.26.0
   panel queries only the old gauge; all 16 llm-d SGLang overview queries use
   `sglang_` instead of SGLang's `sglang:` prefix; llm-d-benchmark's 3
   diagnostics target a gauge absent from pinned vLLM v0.32.0; rocm-cli's 3
   scraper constants read names removed in vLLM v0.26/v0.27/v0.29.
4. **Mixed-fleet mode works for value semantics, with one explicit limitation.**
   The mixed rewrite `(old or new-converted)` passed every generated case and
   19 holdout cases. Renaming a label inside `by (...)`/`on (...)` cannot be
   expressed as a simple `or` of two label sets, so the rewriter reports
   `safe=false` and `mixed=None` for that shape (holdout `h20`), rather than
   pretending the rewrite is safe.
5. **False-positive controls are clean.** 60 already-migrated or unrelated
   queries (including string literals containing old names, offsets, histogram
   queries and grouping with the new label) pass through new and mixed modes
   byte-for-byte unchanged.

## Prior art and attribution

The failures are **known upstream reports**, not new discoveries:

- SkyPilot #11627, AIBrix #3730, odh #1024, llm-d #2779,
  llm-d-benchmark #2185, rocm-cli #77 (fixed by PR #87).
- Closest tools: Cloudflare **pint** (live-Prometheus series checks, no
  rewriting), **k8s-ai-observability** (simulates vLLM metrics and checks its
  own names), dcgm-exporter 4.10.0 `catalog` lookups (own signal catalog only),
  and the adjacent **bucket-shift** project (histogram format, not
  renames/units/labels/autoscalers).

Reproductions here are static at the pinned pre-fix files, consistent with
the cited PR descriptions; they are not runtime reproductions of those
applications and are not maintainer-confirmed beyond the existing upstream
reports. Some cited PRs were open/unmerged at their cited pre-fix commits.

## Limitations and what was not run

- No live Prometheus server, GPU, model weights, or running vLLM/SGLang/dcgm
  exporter; alert proofs use `promtool test rules` with synthetic constant and
  ramp series at a 1m evaluation interval.
- vLLM and SGLang catalogs come from their primary metric-definition source
  files at tags; auxiliary metric modules and runtime-only exposition are not
  exhaustively scraped. Hidden vLLM metrics (behind
  `--show-hidden-metrics-for-version`) are recorded separately and excluded
  from visible sets.
- Range conversions use subqueries (`[5m:]`), which are evaluation-interval
  dependent for non-linear operations.
- `prometheus-adapter` regex/template string handling, Grafana transforms and
  legend formatting are out of scope; only query/expr fields are rewritten.
- The MB/s→bytes/s factor makes the decimal-MB assumption (1e6).
- `promtool` is pinned to 3.17.0; behavior in other Prometheus versions was not
  tested.
