# Changelog

## v0.1.0 — 2026-12-27

Initial release under the pre-registered gate in `GATE.md`.

- Added versioned metric catalogs from pinned sources:
  - 10 vLLM releases (`v0.9.2` through `v0.36.0`) parsed from
    `vllm/v1/metrics/loggers.py`, with hidden metrics tracked separately.
  - 6 SGLang releases (`v0.5.13` through `v1.0.1`) parsed from
    `metrics_collector.py`.
  - 3 dcgm-exporter releases (`4.8.4`, `4.9.0`, `4.10.0`) parsed exactly from
    `etc/default-counters.csv`, with 22 renames/11 unit changes (4.8.4→4.9.0),
    driver label rename and 4 profiling renames (4.9.0→4.10.0).
- Added parsers for Grafana JSON, Prometheus rules, KEDA ScaledObject triggers
  and prometheus-adapter configmaps.
- Added unit-aware rewriter with `new` and `mixed` (old-or-new) modes, label
  matcher/grouping renames, histogram-suffix handling, range-selector
  subqueries and offset modifiers.
- Added CLI (`metricshift catalog`, `metricshift rewrite`, `metricshift queries`).
- Added deterministic evidence pipeline (`experiments/run_all.py`) and pinned
  `promtool` 3.17.0 verification of 195 rewrite cases (55 unit-changing) across
  old/new/mixed series: 195/195 identical. 60 unaffected controls: 0 false
  positives. 20 holdout cases: 0 safe changes (1 mixed grouping-label case
  marked unsafe). 6/6 pinned upstream failures reproduced statically.
- Pre-registered gate passed (`reports/gate.json`); packaging, offline/live CI
  and release automation added.
