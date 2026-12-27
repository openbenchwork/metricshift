from __future__ import annotations

import json

from metricshift.cli import main


def test_cli_catalog_list_and_show(capsys):
    rc = main(["catalog", "list"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "vllm:" in out and "4.9.0" in out
    rc = main(["catalog", "show", "--product", "dcgm-exporter", "--release", "4.9.0"])
    shown = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert shown["DCGM_FI_DEV_GPU_UTIL_RATIO"]["enabled"] is True


def test_cli_rewrite_new_and_report(tmp_path, capsys):
    src = tmp_path / "dashboard.json"
    src.write_text(
        json.dumps(
            {
                "title": "GPU",
                "panels": [
                    {"targets": [{"expr": "DCGM_FI_DEV_GPU_UTIL > 90"}]},
                    {"targets": [{"expr": "DCGM_FI_DEV_FB_USED > 20000"}]},
                ],
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out.json"
    report = tmp_path / "report.json"
    rc = main(
        [
            "rewrite",
            str(src),
            "--format",
            "grafana",
            "--mode",
            "new",
            "--product",
            "dcgm-exporter",
            "--from-release",
            "4.8.4",
            "--to-release",
            "4.9.0",
            "-o",
            str(out),
            "--report",
            str(report),
        ]
    )
    assert rc == 0
    parsed = json.loads(out.read_text(encoding="utf-8"))
    exprs = [p["targets"][0]["expr"] for p in parsed["panels"]]
    assert "DCGM_FI_DEV_GPU_UTIL_RATIO * 100" in exprs[0]
    assert "/ 1048576" in exprs[1]
    rep = json.loads(report.read_text(encoding="utf-8"))
    assert rep["queries"] == 2
    assert rep["changed"] == 2
    assert rep["safe"] is True


def test_cli_rewrite_mixed_mode(tmp_path, capsys):
    src = tmp_path / "rules.yaml"
    src.write_text(
        "groups:\n- name: g\n  rules:\n  - alert: A\n    expr: sglang_num_queue_reqs > 5\n",
        encoding="utf-8",
    )
    rc = main(
        [
            "rewrite",
            str(src),
            "--format",
            "prometheus_rules",
            "--mode",
            "mixed",
            "--product",
            "sglang",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "sglang_num_queue_reqs" in out
    assert "sglang:num_queue_reqs" in out
    assert " or " in out


def test_cli_queries_and_unsupported_mixed(tmp_path, capsys):
    src = tmp_path / "rules.yaml"
    src.write_text(
        "groups:\n- name: g\n  rules:\n  - alert: A\n"
        "    expr: avg by (DCGM_FI_DRIVER_VERSION) (DCGM_FI_DEV_GPU_TEMP_CELSIUS) > 50\n",
        encoding="utf-8",
    )
    rc = main(["queries", str(src), "--format", "prometheus_rules"])
    assert rc == 0
    assert "DCGM_FI_DRIVER_VERSION" in json.loads(capsys.readouterr().out)[0]
    rc = main(
        [
            "rewrite",
            str(src),
            "--format",
            "prometheus_rules",
            "--mode",
            "mixed",
            "--product",
            "dcgm-exporter",
            "--from-release",
            "4.8.4",
            "--to-release",
            "4.9.0",
        ]
    )
    assert rc == 2
    assert "not supported" in capsys.readouterr().err
