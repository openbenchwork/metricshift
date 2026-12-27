"""Command line interface for metricshift."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .catalog import RewriteRules, load_catalog, product_releases, release_metrics
from .parsers import SUPPORTED_FORMATS, extract_queries, rewrite_document


def _build_rules(args: argparse.Namespace, catalog: dict) -> RewriteRules:
    rules = RewriteRules.from_catalog(
        catalog,
        product=getattr(args, "product", None),
        from_release=getattr(args, "from_release", None),
        to_release=getattr(args, "to_release", None),
    )
    if not rules.metric_changes and not rules.label_renames:
        raise SystemExit("no transitions matched; check --product/--from-release/--to-release")
    return rules


def cmd_catalog(args: argparse.Namespace) -> int:
    catalog = load_catalog(args.catalog)
    product = args.product
    if args.catalog_action == "list":
        for prod, data in catalog["products"].items():
            print(f"{prod}: {len(data['releases'])} releases")
            for rel in sorted(data["releases"]):
                print(f"  {rel}")
        return 0
    if args.catalog_action == "releases":
        for rel in product_releases(catalog, product):
            metrics = release_metrics(catalog, product, rel)
            print(f"{rel}\t{len(metrics)} visible metrics")
        return 0
    if args.catalog_action == "show":
        metrics = release_metrics(catalog, product, args.release)
        print(json.dumps(metrics, indent=2, sort_keys=True))
        return 0
    return 1


def cmd_rewrite(args: argparse.Namespace) -> int:
    catalog = load_catalog(args.catalog)
    rules = _build_rules(args, catalog)
    text = Path(args.file).read_text(encoding="utf-8")
    try:
        new_text, results = rewrite_document(text, args.format, rules, mode=args.mode)
    except ValueError as exc:
        print(f"metricshift: {exc}", file=sys.stderr)
        return 2
    changed = sum(1 for r in results if r.changed)
    if args.report:
        report = {
            "format": args.format,
            "mode": args.mode,
            "queries": len(results),
            "changed": changed,
            "safe": all(r.safe for r in results if r.changed) if changed else True,
            "results": [
                {
                    "original": r.original,
                    "rewritten": r.new if args.mode == "new" else r.mixed,
                    "changed": r.changed,
                    "safe": r.safe,
                    "reason": r.reason,
                    "changes": r.changes,
                }
                for r in results
            ],
        }
        if args.report == "-":
            print(json.dumps(report, indent=2))
        else:
            Path(args.report).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.output:
        Path(args.output).write_text(new_text, encoding="utf-8")
    else:
        sys.stdout.write(new_text)
    return 0


def cmd_queries(args: argparse.Namespace) -> int:
    text = Path(args.file).read_text(encoding="utf-8")
    queries = extract_queries(text, args.format)
    print(json.dumps(queries, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="metricshift", description=__doc__)
    parser.add_argument("--version", action="version", version=f"metricshift {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    cat = sub.add_parser("catalog", help="inspect the versioned metric catalog")
    cat.add_argument("catalog_action", choices=["list", "releases", "show"])
    cat.add_argument("--product")
    cat.add_argument("--release")
    cat.add_argument("--catalog")
    cat.set_defaults(func=cmd_catalog)

    rewrite = sub.add_parser("rewrite", help="rewrite queries in a Grafana/rules/KEDA/adapter file")
    rewrite.add_argument("file")
    rewrite.add_argument("--format", required=True, choices=SUPPORTED_FORMATS)
    rewrite.add_argument("--mode", choices=["new", "mixed"], default="new")
    rewrite.add_argument("--product")
    rewrite.add_argument("--from-release", dest="from_release")
    rewrite.add_argument("--to-release", dest="to_release")
    rewrite.add_argument("--catalog")
    rewrite.add_argument("-o", "--output")
    rewrite.add_argument("--report", help="write JSON report to path or '-' for stdout")
    rewrite.set_defaults(func=cmd_rewrite)

    queries = sub.add_parser("queries", help="extract PromQL queries from a supported document")
    queries.add_argument("file")
    queries.add_argument("--format", required=True, choices=SUPPORTED_FORMATS)
    queries.set_defaults(func=cmd_queries)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
