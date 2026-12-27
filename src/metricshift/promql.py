"""A small span-based PromQL rewriter.

This is intentionally not a full PromQL parser. It tokenizes strings, numbers,
operators and identifiers, locates metric selectors (metric name + optional
label matchers + optional range selector), and rewrites only selectors and
grouping labels covered by a catalog transition. Everything else is preserved
byte-for-byte.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .catalog import MetricChange, RewriteRules

IDENT_RE = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
NUMBER_RE = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
KEYWORDS = {
    "and",
    "or",
    "unless",
    "by",
    "without",
    "on",
    "ignoring",
    "group_left",
    "group_right",
    "bool",
    "offset",
    "atan2",
    "inf",
    "nan",
    "start",
    "end",
}
GROUPING_KEYWORDS = {"by", "without", "on", "ignoring", "group_left", "group_right"}
MATCH_OPS = {"=", "=~", "!=", "!~"}
MODIFIER_RE = re.compile(
    r"\s+(?:offset\s+[+-]?(?:\d+(?:ms|s|m|h|d|w|y))+|@\s+\d+(?:\.\d+)?)\b"
)
OPERATORS = ("=~", "!~", "==", "!=", "<=", ">=", "=", "+", "-", "*", "/", "%", "^", "<", ">", "(", ")", "{", "}", "[", "]", ",", "@", ":")


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    start: int
    end: int


def tokenize(expr: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(expr)
    while i < n:
        c = expr[i]
        if c.isspace():
            i += 1
            continue
        if c in ('"', "'", "`"):
            quote = c
            start = i
            i += 1
            while i < n:
                if quote != "`" and expr[i] == "\\":
                    i += 2
                    continue
                if expr[i] == quote:
                    i += 1
                    break
                i += 1
            tokens.append(Token("STRING", expr[start:i], start, i))
            continue
        if c.isdigit() or (c == "." and i + 1 < n and expr[i + 1].isdigit()):
            m = NUMBER_RE.match(expr, i)
            assert m is not None
            tokens.append(Token("NUMBER", m.group(0), i, m.end()))
            i = m.end()
            continue
        matched_op = None
        for op in OPERATORS:
            if expr.startswith(op, i):
                matched_op = op
                break
        if matched_op is not None:
            # A single ':' can be an operator; ':' inside a name is handled by IDENT_RE
            # because IDENT_RE is tried below only when an operator does not consume it.
            if matched_op == ":" and i + 1 < n and (expr[i + 1].isalnum() or expr[i + 1] in "_:"):
                matched_op = None
            else:
                if matched_op in ("{", "}", "[", "]", "(", ")", ",", "@") or matched_op.startswith(("=", "!", "<", ">")) or matched_op in ("+", "-", "*", "/", "%", "^"):
                    tokens.append(Token("OP", matched_op, i, i + len(matched_op)))
                    i += len(matched_op)
                    continue
        if c.isalpha() or c in "_:":
            m = IDENT_RE.match(expr, i)
            if m is not None:
                tokens.append(Token("IDENT", m.group(0), i, m.end()))
                i = m.end()
                continue
        # Unknown character (e.g. '$' in Grafana variables or '|'): preserve as OTHER.
        tokens.append(Token("OTHER", c, i, i + 1))
        i += 1
    return tokens


@dataclass
class RewriteResult:
    original: str
    new: str
    mixed: str | None
    changed: bool
    safe: bool
    mixed_safe: bool
    reason: str | None = None
    changes: list[dict] = field(default_factory=list)


def _find_matching(tokens: list[Token], open_idx: int, open_val: str, close_val: str) -> int:
    depth = 0
    for j in range(open_idx, len(tokens)):
        if tokens[j].kind == "OP" and tokens[j].value == open_val:
            depth += 1
        elif tokens[j].kind == "OP" and tokens[j].value == close_val:
            depth -= 1
            if depth == 0:
                return j
    return -1


def _format_factor(expr: str, num: int, den: int) -> str:
    if (num, den) == (1, 1):
        return expr
    g = math.gcd(num, den)
    num //= g
    den //= g
    if num == 1 and den > 1:
        return f"({expr} / {den})"
    if den == 1:
        return f"({expr} * {num})"
    return f"({expr} * {num} / {den})"


def _apply_replacements(text: str, replacements: list[tuple[int, int, str]]) -> str:
    if not replacements:
        return text
    reps = sorted(replacements, key=lambda r: r[0], reverse=True)
    last_start = len(text) + 1
    for start, end, rep in reps:
        if end > last_start:
            raise ValueError("overlapping rewrite spans")
        text = text[:start] + rep + text[end:]
        last_start = start
    return text


def rewrite_expression(expr: str, rules: RewriteRules) -> RewriteResult:
    tokens = tokenize(expr)
    if not tokens:
        return RewriteResult(expr, expr, expr, False, False, True, "empty expression", [])

    # Depth of curly braces for each token.
    brace_depth: list[int] = []
    depth = 0
    for tok in tokens:
        brace_depth.append(depth)
        if tok.kind == "OP" and tok.value == "{":
            depth += 1
        elif tok.kind == "OP" and tok.value == "}":
            depth = max(0, depth - 1)

    changed = False
    mixed_safe = True
    changes: list[dict] = []
    selector_replacements: list[tuple[int, int, str, str]] = []  # start, end, new, mixed

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.kind != "IDENT" or brace_depth[i] != 0:
            i += 1
            continue
        # Function calls and keywords are not metric selectors.
        next_idx = i + 1
        if next_idx < len(tokens) and tokens[next_idx].kind == "OP" and tokens[next_idx].value == "(":
            i += 1
            continue
        if tok.value in KEYWORDS:
            i += 1
            continue

        metric_match: tuple[MetricChange, str] | None = None
        try:
            metric_match = rules.matched_change(tok.value)
        except KeyError:
            metric_match = None

        # Find optional label selector braces and optional range bracket.
        j = i + 1
        brace_open = brace_close = -1
        if j < len(tokens) and tokens[j].kind == "OP" and tokens[j].value == "{":
            brace_open = j
            brace_close = _find_matching(tokens, j, "{", "}")
            if brace_close < 0:
                i += 1
                continue
            j = brace_close + 1
        range_open = range_close = -1
        if j < len(tokens) and tokens[j].kind == "OP" and tokens[j].value == "[":
            range_open = j
            range_close = _find_matching(tokens, j, "[", "]")
            if range_close < 0:
                i += 1
                continue
            j = range_close + 1

        label_reps: list[tuple[int, int, str]] = []
        has_label_rename = False
        if brace_open >= 0:
            for k in range(brace_open + 1, brace_close):
                t = tokens[k]
                if t.kind != "IDENT":
                    continue
                # Only label names followed by a matcher operator.
                if k + 1 < brace_close and tokens[k + 1].kind == "OP" and tokens[k + 1].value in MATCH_OPS:
                    if t.value in rules.label_renames:
                        label_reps.append((t.start, t.end, rules.label_renames[t.value]))
                        has_label_rename = True

        if metric_match is None and not has_label_rename:
            i += 1
            continue

        pre_range_end = tokens[brace_close].end if brace_open >= 0 else tok.end
        base_end = tokens[range_close].end if range_open >= 0 else pre_range_end
        mod_match = MODIFIER_RE.match(expr, base_end)
        modifier_text = mod_match.group(0) if mod_match else ""
        modifier_end = mod_match.end() if mod_match else base_end

        # Build the new instant selector (metric + labels, no range).
        instant_end = modifier_end if range_open < 0 else pre_range_end
        instant_replacements: list[tuple[int, int, str]] = []
        change_dict: dict[str, object] = {"old_token": tok.value}
        if metric_match is not None:
            change, suffix = metric_match
            new_name = change.new + suffix
            instant_replacements.append((tok.start, tok.end, new_name))
            change_dict.update(
                {
                    "old": change.old,
                    "new": change.new,
                    "unit_from": change.unit_from,
                    "unit_to": change.unit_to,
                    "unit_changed": change.unit_changed,
                    "factor": [change.factor_num, change.factor_den],
                }
            )
            factor_num, factor_den = change.factor_num, change.factor_den
        else:
            new_name = tok.value
            factor_num, factor_den = 1, 1
            change_dict.update({"old": tok.value, "new": tok.value, "unit_changed": False, "factor": [1, 1]})
        instant_replacements.extend(label_reps)
        if has_label_rename:
            change_dict["label_renames"] = {
                tokens[k_start].value: rules.label_renames[tokens[k_start].value]
                for k_start in range(brace_open + 1, brace_close)
                if tokens[k_start].kind == "IDENT"
                and k_start + 1 < brace_close
                and tokens[k_start + 1].kind == "OP"
                and tokens[k_start + 1].value in MATCH_OPS
                and tokens[k_start].value in rules.label_renames
            }
        # Replacements inside the instant substring are relative to the whole expr;
        # _apply_replacements expects absolute offsets, so apply to the full expr slice manually.
        instant_text = expr[tok.start:instant_end]
        rel_reps = [(s - tok.start, e - tok.start, r) for s, e, r in instant_replacements]
        new_instant = _apply_replacements(instant_text, rel_reps)
        new_conv = _format_factor(new_instant, factor_num, factor_den)

        old_instant = expr[tok.start:instant_end]
        mixed_instant = f"({old_instant} or {new_conv})"

        if range_open >= 0:
            range_inner = expr[tokens[range_open].end : tokens[range_close].start]
            colon = ":" if ":" not in range_inner else ""
            new_repl = f"({new_conv})[{range_inner}{colon}]{modifier_text}"
            mixed_repl = f"({mixed_instant})[{range_inner}{colon}]{modifier_text}"
            end = modifier_end
        else:
            new_repl = new_conv
            mixed_repl = mixed_instant
            end = instant_end

        selector_replacements.append((tok.start, end, new_repl, mixed_repl))
        changes.append(change_dict)
        changed = True
        i = j

    # Label renames in grouping/matching label lists: by (...), without (...), on (...), etc.
    grouping_reps: list[tuple[int, int, str]] = []
    for idx, tok in enumerate(tokens):
        if tok.kind == "IDENT" and tok.value in GROUPING_KEYWORDS:
            k = idx + 1
            if k < len(tokens) and tokens[k].kind == "OP" and tokens[k].value == "(":
                close = _find_matching(tokens, k, "(", ")")
                if close > 0:
                    for m in range(k + 1, close):
                        t = tokens[m]
                        if t.kind == "IDENT" and t.value in rules.label_renames:
                            grouping_reps.append((t.start, t.end, rules.label_renames[t.value]))
                            mixed_safe = False
                            changed = True
                            changes.append(
                                {
                                    "old": t.value,
                                    "new": rules.label_renames[t.value],
                                    "kind": "grouping_label_rename",
                                }
                            )

    if not changed:
        return RewriteResult(expr, expr, expr, False, True, True, None, [])

    # Apply selector replacements to get new and mixed.
    # Grouping replacements do not overlap selectors (they are outside {} and metric tokens).
    new_text = expr
    mixed_text = expr

    # Apply replacements using absolute offsets in reverse order.
    all_new_reps: list[tuple[int, int, str]] = [(s, e, new) for s, e, new, _ in selector_replacements]
    all_mixed_reps: list[tuple[int, int, str]] = [(s, e, mixed) for s, e, _, mixed in selector_replacements]
    all_new_reps.extend(grouping_reps)
    all_mixed_reps.extend(grouping_reps)
    new_text = _apply_replacements(new_text, all_new_reps)
    mixed_text = _apply_replacements(mixed_text, all_mixed_reps)

    reason = None
    if not mixed_safe:
        reason = "label rename inside grouping/matching labels is not supported in mixed-fleet mode"
        mixed_text = None

    return RewriteResult(
        original=expr,
        new=new_text,
        mixed=mixed_text,
        changed=True,
        safe=mixed_safe,
        mixed_safe=mixed_safe,
        reason=reason,
        changes=changes,
    )


def extract_identifiers(expr: str) -> list[str]:
    """Return identifier tokens outside string literals (for evidence extraction)."""
    return [t.value for t in tokenize(expr) if t.kind == "IDENT"]
