"""Catalog loading and rewrite-rule construction."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from importlib import resources
from typing import Any

HIST_SUFFIXES = ("_bucket", "_sum", "_count")


def load_catalog(path: str | None = None) -> dict[str, Any]:
    """Load the generated catalog from a path or the packaged data file."""
    if path is not None:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    data = resources.files("metricshift").joinpath("data/catalog.json").read_text(encoding="utf-8")
    return json.loads(data)


def product_releases(catalog: dict[str, Any], product: str) -> list[str]:
    return sorted(catalog["products"][product]["releases"].keys())


def release_metrics(catalog: dict[str, Any], product: str, release: str) -> dict[str, Any]:
    return catalog["products"][product]["releases"][release]["metrics"]


@dataclass(frozen=True)
class MetricChange:
    old: str
    new: str
    unit_from: str | None = None
    unit_to: str | None = None
    factor_num: int = 1
    factor_den: int = 1
    kind: str = "rename"

    @property
    def unit_changed(self) -> bool:
        return (self.factor_num, self.factor_den) != (1, 1)

    @property
    def factor(self) -> float:
        return self.factor_num / self.factor_den


@dataclass
class RewriteRules:
    """A set of metric renames, unit conversions and label renames."""

    metric_changes: dict[str, MetricChange] = field(default_factory=dict)
    label_renames: dict[str, str] = field(default_factory=dict)
    transitions: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_catalog(
        cls,
        catalog: dict[str, Any],
        product: str | None = None,
        from_release: str | None = None,
        to_release: str | None = None,
    ) -> RewriteRules:
        rules = cls()
        for tr in catalog.get("transitions", []):
            if product is not None and tr.get("product") != product:
                continue
            if from_release is not None and tr.get("from") != from_release:
                continue
            if to_release is not None and tr.get("to") != to_release:
                continue
            rules.transitions.append(tr)
            kind = tr.get("kind", "rename")
            if kind == "prefix_alias":
                old_prefix = tr["prefix_old"]
                new_prefix = tr["prefix_new"]
                for base in tr.get("metrics", []):
                    new_name = f"{new_prefix}{base}"
                    old_name = f"{old_prefix}{base}"
                    rules.metric_changes[old_name] = MetricChange(old=old_name, new=new_name)
            else:
                for ch in tr.get("changes", []):
                    change = MetricChange(
                        old=ch["old"],
                        new=ch["new"],
                        unit_from=ch.get("unit_from"),
                        unit_to=ch.get("unit_to"),
                        factor_num=int(ch.get("factor_num", 1)),
                        factor_den=int(ch.get("factor_den", 1)),
                        kind=ch.get("kind", "rename"),
                    )
                    rules.metric_changes[change.old] = change
                for lab in tr.get("label_renames", []):
                    rules.label_renames[lab["old"]] = lab["new"]
        return rules

    def matched_change(self, token: str) -> tuple[MetricChange, str]:
        """Match an exact old metric name or its histogram suffix variant."""
        if token in self.metric_changes:
            return self.metric_changes[token], ""
        for suffix in HIST_SUFFIXES:
            if token.endswith(suffix):
                base = token[: -len(suffix)]
                if base in self.metric_changes:
                    return self.metric_changes[base], suffix
        raise KeyError(token)

    def has_token(self, token: str) -> bool:
        try:
            self.matched_change(token)
            return True
        except KeyError:
            return False
