"""Checks that every automatic fix has to pass before it is offered.

A rule looks at one place in the rendered SQL. These checks look at what surrounds
it: template code that SQLFluff cannot edit correctly, or that renders differently
in another environment, and a GROUP BY that relies on the old expression. If a
check fails, the problem is still reported, without a fix.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import wraps
from typing import Any

from sqlfluff.core.parser import BaseSegment
from sqlfluff.core.rules import LintFix, LintResult, RuleContext

from sqlfluff_snowperf.helpers import (
    code,
    columns,
    func_name,
    select_elements,
    split_commas,
    text,
    unwrap,
)

AGGREGATES = {
    "ANY_VALUE", "APPROX_COUNT_DISTINCT", "ARRAY_AGG", "ARRAY_UNIQUE_AGG", "AVG",
    "BITAND_AGG", "BITOR_AGG", "BOOLAND_AGG", "BOOLOR_AGG", "CORR", "COUNT",
    "COUNT_IF", "HASH_AGG", "HLL", "LISTAGG", "MAX", "MAX_BY", "MEDIAN", "MIN",
    "MIN_BY", "MODE", "OBJECT_AGG", "PERCENTILE_CONT", "PERCENTILE_DISC", "STDDEV",
    "STDDEV_POP", "STDDEV_SAMP", "SUM", "VARIANCE", "VAR_POP", "VAR_SAMP",
}  # fmt: skip

_COMMENT = r"\{#.*?#\}"


def guard_fixes(evaluate: Callable) -> Callable:
    """Wrap a rule's ``_eval`` so that it only offers fixes that pass the checks."""

    @wraps(evaluate)
    def wrapper(self: Any, context: RuleContext) -> Any:
        results = evaluate(self, context)
        for result in results if isinstance(results, list) else [results]:
            if isinstance(result, LintResult) and result.fixes:
                if not _is_safe(context, result.fixes):
                    result.fixes = []
        return results

    return wrapper


def _is_safe(context: RuleContext, fixes: list[LintFix]) -> bool:
    if not stable_source(context, [f.anchor for f in fixes]):
        return False
    return all(
        _keeps_grouping(context, f.anchor) for f in fixes if f.edit_type == "replace"
    )


def stable_source(context: RuleContext, segments: list[BaseSegment]) -> bool:
    """Is this SQL written once, and complete whichever way the template renders?"""
    file = context.templated_file
    if file is None or "{%" not in file.source_str:
        return True
    places = [s.pos_marker.source_slice for s in segments if s.pos_marker]
    start, stop = min(p.start for p in places), max(p.stop for p in places)
    # The body of a loop appears once in the file and many times in the SQL.
    seen = set()
    for part in file.sliced_file:
        source = (part.source_slice.start, part.source_slice.stop)
        if part.slice_type != "literal" or source[0] >= stop or source[1] <= start:
            continue
        if source in seen:
            return False
        seen.add(source)
    # SQLFluff also lints the SQL with a skipped block included, and combines both
    # sets of edits. Right next to the block, it can apply part of one edit twice.
    # Such a block can also carry on the expression: `x <= 7 {% if a %} * 2 {% ...`.
    lead, rest = file.source_str[:start], file.source_str[stop:]
    if re.match(rf"(?:\s|{_COMMENT})*\{{%-?\s*if\b", rest, re.S):
        return False
    return not re.search(rf"\{{%-?\s*endif\s*-?%\}}(?:\s|{_COMMENT})*\Z", lead, re.S)


def skipped_source(context: RuleContext) -> str:
    """Code in the file that the template left out this time."""
    file = context.templated_file
    if file is None:
        return ""
    used = [p.source_slice for p in file.sliced_file if p.slice_type == "literal"]
    return " ".join(
        part.raw
        for part in file.raw_sliced
        if part.slice_type == "literal"
        and not any(
            u.start < part.end_source_idx() and u.stop > part.source_idx for u in used
        )
    )


def _keeps_grouping(context: RuleContext, segment: BaseSegment) -> bool:
    """Would a grouped query still accept this expression once it is rewritten?"""
    root = context.parent_stack[0] if context.parent_stack else context.segment
    path = [step.segment for step in root.path_to(segment)]
    at = max(
        (n for n, s in enumerate(path) if s.is_type("select_statement")), default=None
    )
    group = path[at].get_child("groupby_clause") if at is not None else None
    if at is None or group is None:
        return True
    inside = [*path[at + 1 :], segment]
    if inside[0].is_type("from_clause", "where_clause"):
        return True
    in_window = False
    for parent in reversed(inside):
        if parent.is_type("over_clause"):
            in_window = True
        elif parent.is_type("function"):
            if func_name(parent) in AGGREGATES and not in_window:
                return True
            in_window = False
    if any(func_name(f) in AGGREGATES for f in segment.recursive_crawl("function")):
        return True

    words = [s.raw_upper for s in group.raw_segments if s.is_code]
    if words[2:] == ["ALL"]:
        return True
    keys = [unwrap(k) for k in split_commas(code(group)[2:])]
    names = {text(k) for k in keys}
    if all(text([c]) in names for c in columns([segment])):
        return True
    # Every copy has to be rewritten in the same way.
    wanted = text([segment])
    for copy in path[at].recursive_crawl(segment.get_type()):
        if text([copy]) == wanted and any(
            r.is_comment or r.is_templated or r.is_type("placeholder")
            for r in copy.raw_segments
        ):
            return False
    if group in inside:
        return True
    if any(
        text(unwrap([s])) in names for s in inside if not s.is_type("select_clause")
    ):
        return True
    elements = select_elements(path[at])
    for n, element in enumerate(elements, 1):
        if element in inside:
            alias = element.get_child("alias_expression")
            return str(n) in names or bool(alias and code(alias)[-1].raw_upper in names)
    return False
