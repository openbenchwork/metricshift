# metricshift — pre-registered gate

Pre-registered before implementation. Criteria are copied from
`proposals/batch-09-selected.md` (batch 09, metricshift) without weakening.
No criterion depends on external humans, maintainers, stars, downloads or
third-party adoption.

## Success criteria

- **S1**: catalogs cover >=8 vLLM, >=4 SGLang, >=3 dcgm-exporter releases;
  dcgm names match shipped counter CSVs exactly.
  - Check: `uv run python experiments/check_gate.py --check s1`
  - Evidence: `reports/catalog.json`, `reports/s1_catalog_check.json`
- **S2**: reproduce >=5 of 6 failures at pinned pre-fix commits:
  SkyPilot #11627, AIBrix #3730, odh #1024, llm-d #2779,
  llm-d-benchmark #2185, rocm-cli #77.
  - Check: `uv run python experiments/check_gate.py --check s2`
  - Evidence: `reports/repro.json`
- **S3**: >=150 rewrite cases, >=40 with unit changes; >=98% fire identically
  via `promtool test rules` on old/new/mixed series.
  - Check: `uv run python experiments/check_gate.py --check s3`
  - Evidence: `reports/rewrites.json`, `reports/promtool_results.json`,
    `reports/promtool/`
- **S4**: <=2% false positives on >=50 unaffected queries.
  - Check: `uv run python experiments/check_gate.py --check s4`
  - Evidence: `reports/controls.json`

## Kill criteria

- **K1**: fewer than 4 failures reproduce.
  - Check: `uv run python experiments/check_gate.py --check k1`
  - Evidence: `reports/repro.json`
- **K2**: any holdout rewrite marked "safe" changes when an alert fires.
  - Check: `uv run python experiments/check_gate.py --check k2`
  - Evidence: `reports/promtool_results.json` (`holdout_safe_changes`)

## Full gate command

`uv run python experiments/check_gate.py` writes `reports/gate.json` with
`criteria`, `kill_criteria`, `all_success_passed`, `kill_triggered`,
`gate_passed`. All values are computed from real runs and checked-in
evidence; nothing is hardcoded.

## Post-release (not part of gate)

Distribution: GitHub Action, pre-commit hook, Helm chart CI. External
adoption is not a gate input.
