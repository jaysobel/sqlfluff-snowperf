"""Small helpers for reading and rewriting SQLFluff parse trees."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import NamedTuple

from sqlfluff.core.parser import BaseSegment, Lexer
from sqlfluff.core.rules import LintFix, RuleContext

FLIP = {">": "<", "<": ">", ">=": "<=", "<=": ">=", "=": "=", "!=": "!=", "<>": "<>"}
_BOOLEAN = {"AND", "OR"}


def code(segment: BaseSegment) -> list[BaseSegment]:
    """Direct children, without whitespace, comments or indents."""
    return [s for s in segment.segments if s.is_code]


def text(segments: Iterable[BaseSegment]) -> str:
    """Normalised text of some segments, for comparing expressions."""
    return " ".join(
        r.raw_upper if not r.raw.startswith(("'", '"')) else r.raw
        for s in segments
        for r in s.raw_segments
        if r.is_code
    )


def func_name(segment: BaseSegment | None) -> str:
    """Upper case function name, or an empty string if this is not a function."""
    if segment is None or not segment.is_type("function"):
        return ""
    name = segment.get_child("function_name")
    return name.raw_upper.strip() if name else ""


def bare_func_name(segment: BaseSegment) -> str:
    """Like `func_name`, but also covers calls without brackets."""
    return func_name(segment) or (segment.raw_upper if segment.is_raw() else "")


def func_brackets(function: BaseSegment) -> BaseSegment | None:
    """The bracketed argument list of a function."""
    contents = function.get_child("function_contents")
    return contents.get_child("bracketed") if contents else None


class Args(NamedTuple):
    """Arguments of a function call."""

    distinct: BaseSegment | None
    args: list[list[BaseSegment]]


def func_args(function: BaseSegment) -> Args:
    """Split a function's arguments on commas."""
    distinct = None
    args: list[list[BaseSegment]] = [[]]
    bracketed = func_brackets(function)
    for seg in code(bracketed)[1:-1] if bracketed else []:
        if seg.is_type("comma"):
            args.append([])
        elif seg.is_type("keyword") and seg.raw_upper == "DISTINCT":
            distinct = seg
        else:
            args[-1].append(seg)
    return Args(distinct, args if args != [[]] else [])


def unwrap(segments: Sequence[BaseSegment]) -> list[BaseSegment]:
    """Strip single-child expressions and redundant brackets."""
    segs = list(segments)
    while len(segs) == 1:
        inner = code(segs[0])
        if segs[0].is_type("expression"):
            segs = inner
        elif segs[0].is_type("bracketed") and len(inner) == 3:
            if not inner[1].is_type("expression"):
                break
            segs = [inner[1]]
        else:
            break
    return segs


def split_boolean(
    segments: Sequence[BaseSegment], word: str
) -> list[list[BaseSegment]]:
    """Split a flat list of operands on AND or OR.

    Splitting on AND leaves a list containing a top level OR whole, because
    OR binds less tightly. The AND of a BETWEEN is not a split point.
    """
    segs = unwrap(segments)
    has_or = any(_is_word(s, "OR") for s in segs)
    if word == "AND" and has_or:
        return [segs]
    parts: list[list[BaseSegment]] = [[]]
    in_between = False
    for seg in segs:
        if _is_word(seg, "BETWEEN"):
            in_between = True
        elif _is_word(seg, "AND") and in_between:
            in_between = False
        elif _is_word(seg, word):
            parts.append([])
            continue
        parts[-1].append(seg)
    return [p for p in parts if p]


def _is_word(seg: BaseSegment, word: str) -> bool:
    return seg.is_type("keyword", "binary_operator") and seg.raw_upper == word


def columns(segments: Iterable[BaseSegment]) -> list[BaseSegment]:
    """Column references in some segments, ignoring any inside subqueries."""
    found: list[BaseSegment] = []
    for seg in segments:
        found += seg.recursive_crawl(
            "column_reference", no_recursive_seg_type="select_statement"
        )
    return found


def is_bare_column(segments: Sequence[BaseSegment]) -> bool:
    """Is this exactly one column reference?"""
    segs = unwrap(segments)
    return len(segs) == 1 and segs[0].is_type("column_reference")


def is_literal(segments: Sequence[BaseSegment]) -> bool:
    """Is this exactly one literal?"""
    segs = unwrap(segments)
    return len(segs) == 1 and segs[0].is_type("literal")


def string_value(segments: Sequence[BaseSegment]) -> str | None:
    """Contents of a plain single-quoted string literal."""
    segs = unwrap(segments)
    if len(segs) != 1:
        return None
    raw = segs[0].raw
    if len(raw) < 2 or raw[0] != "'" or raw[-1] != "'":
        return None
    inner = raw[1:-1]
    return None if "'" in inner or "\\" in inner else inner


class Comparison(NamedTuple):
    """`left op right`, as found in a flat operand list."""

    left: list[BaseSegment]
    op: str
    op_segment: BaseSegment
    right: list[BaseSegment]


def comparison(segments: Sequence[BaseSegment]) -> Comparison | None:
    """Read a single comparison. None if there is not exactly one."""
    segs = unwrap(segments)
    at = [i for i, s in enumerate(segs) if s.is_type("comparison_operator")]
    if len(at) != 1 or at[0] == 0 or at[0] == len(segs) - 1:
        return None
    i = at[0]
    if any(s.is_type("keyword") for s in segs):
        return None
    op = "".join(segs[i].raw.split())
    return Comparison(segs[:i], op, segs[i], segs[i + 1 :])


class Compared(NamedTuple):
    """An operand compared with a literal, with the operand put on the left."""

    op: str
    op_segment: BaseSegment
    literal: BaseSegment


def compared_with_literal(parent: BaseSegment, operand: BaseSegment) -> Compared | None:
    """Find `operand op literal` or `literal op operand` among siblings.

    Returns None if either side is part of a longer expression.
    """
    segs = code(parent)
    i = next((n for n, s in enumerate(segs) if s is operand), None)
    if i is None:
        return None
    for step in (1, -1):
        if not (0 <= i + 2 * step < len(segs)):
            continue
        op_seg, literal = segs[i + step], segs[i + 2 * step]
        if not op_seg.is_type("comparison_operator") or not literal.is_type("literal"):
            continue
        outer = [i - step, i + 3 * step]
        if any(
            0 <= n < len(segs)
            and segs[n].is_type("binary_operator", "comparison_operator")
            and segs[n].raw_upper not in _BOOLEAN
            for n in outer
        ):
            continue
        op = "".join(op_seg.raw.split())
        if step == -1:
            op = FLIP.get(op, op)
        return Compared(op, op_seg, literal)
    return None


ZERO_TESTS = {
    (">", "0"): True,
    (">=", "1"): True,
    ("!=", "0"): True,
    ("<>", "0"): True,
    ("=", "0"): False,
    ("<", "1"): False,
    ("<=", "0"): False,
}


def has_limit(select: BaseSegment) -> bool:
    """Does a query keep only some of its rows?"""
    if any(
        s.is_type("limit_clause", "fetch_clause", "offset_clause") for s in code(select)
    ):
        return True
    clause = select.get_child("select_clause")
    modifier = clause.get_child("select_clause_modifier") if clause else None
    return bool(modifier and "TOP" in modifier.raw_upper.split())


def templated(segment: BaseSegment) -> bool:
    """Did any of this come out of a template?

    A placeholder marks template code that rendered as nothing this time, such as
    ``{% if ... %}`` or a macro that returns text only for some projects.
    """
    return any(r.is_templated or r.is_type("placeholder") for r in segment.raw_segments)


def lex(context: RuleContext, sql: str) -> list[BaseSegment]:
    """Turn replacement SQL into segments."""
    segments, _ = Lexer(dialect=context.dialect.name).lex(sql)
    return [s for s in segments if not s.is_type("end_of_file") and not s.is_meta]


def cased(like: BaseSegment, sql: str) -> str:
    """Lower case generated SQL if the code it replaces is lower case."""
    first = next((r for r in like.raw_segments if r.raw.isidentifier()), None)
    return sql.lower() if first is not None and first.raw.islower() else sql


def predicates(segments: Sequence[BaseSegment]) -> list[list[BaseSegment]]:
    """Break a filter into the individual tests joined by AND and OR."""
    for word in ("OR", "AND"):
        parts = split_boolean(segments, word)
        if len(parts) > 1:
            return [leaf for part in parts for leaf in predicates(part)]
    return [unwrap(segments)]


def qualifier(column: BaseSegment) -> str:
    """The table part of a column reference, or an empty string."""
    return column.raw_upper.rpartition(".")[0]


def visible(segment: BaseSegment) -> BaseSegment:
    """Where to report a problem so that SQLFluff shows it.

    SQLFluff hides results on code that contains templating. A subquery that reads
    ``{{ ref('orders') }}`` is reported on its first word that was typed as is.
    Code that comes entirely from a macro stays hidden.
    """
    if not templated(segment):
        return segment
    leaves = (r for r in segment.raw_segments if r.is_code and not templated(r))
    return next(leaves, segment)


def replace(
    context: RuleContext, segment: BaseSegment, sql: str
) -> list[LintFix] | None:
    """Replace a segment with new SQL.

    Returns None, meaning report without a fix, when the segment holds
    templated code or comments that the replacement would lose.
    """
    if templated(segment) or any(r.is_comment for r in segment.raw_segments):
        return None
    return [LintFix.replace(segment, lex(context, sql))]


def replace_run(
    context: RuleContext,
    root: BaseSegment,
    first: BaseSegment,
    last: BaseSegment,
    sql: str,
) -> list[LintFix] | None:
    """Replace everything between two sibling segments, inclusive."""
    path = root.path_to(first)
    siblings = list(path[-1].segment.segments) if path else []
    start = next((n for n, s in enumerate(siblings) if s is first), None)
    end = next((n for n, s in enumerate(siblings) if s is last), None)
    if start is None or end is None or end < start:
        return None
    run = [s for s in siblings[start : end + 1] if not s.is_meta]
    if any(templated(s) or any(r.is_comment for r in s.raw_segments) for s in run):
        return None
    fixes = replace(context, first, sql)
    return fixes and fixes + [LintFix.delete(s) for s in run[1:]]


def delete_with_space_before(
    parent: BaseSegment, segment: BaseSegment
) -> list[LintFix] | None:
    """Delete a segment and the whitespace that leads up to it."""
    if templated(segment) or any(r.is_comment for r in segment.raw_segments):
        return None
    fixes = [LintFix.delete(segment)]
    siblings = list(parent.segments)
    i = next(n for n, s in enumerate(siblings) if s is segment)
    while i > 0:
        i -= 1
        if siblings[i].is_type("whitespace", "newline"):
            fixes.append(LintFix.delete(siblings[i]))
        elif not siblings[i].is_meta:
            break
    # Never pull code up onto the end of an inline comment.
    if siblings[i].is_type("inline_comment"):
        fixes = [f for f in fixes if not f.anchor.is_type("newline")]
    return fixes


def delete_with_space_after(parent: BaseSegment, segment: BaseSegment) -> list[LintFix]:
    """Delete a segment and the whitespace that follows it."""
    fixes = [LintFix.delete(segment)]
    siblings = list(parent.segments)
    i = next(n for n, s in enumerate(siblings) if s is segment)
    for sibling in siblings[i + 1 :]:
        if sibling.is_type("whitespace"):
            fixes.append(LintFix.delete(sibling))
        elif not sibling.is_meta:
            break
    return fixes


class Source(NamedTuple):
    """A table, view or CTE that a query reads directly."""

    name: str
    alias: str


def sources(select: BaseSegment) -> list[Source]:
    """What a query reads, leaving out subqueries and table functions."""
    found = []
    clause = select.get_child("from_clause")
    elements = (
        clause.recursive_crawl(
            "from_expression_element", no_recursive_seg_type="select_statement"
        )
        if clause
        else []
    )
    for element in elements:
        table = element.get_child("table_expression")
        reference = table.get_child("table_reference") if table else None
        if reference is None:
            continue
        name = reference.raw_upper
        alias = element.get_child("alias_expression")
        label = code(alias)[-1].raw_upper if alias else name.rpartition(".")[2]
        found.append(Source(name, label))
    return found


def source_count(select: BaseSegment) -> int:
    """How many things a query reads, of any kind."""
    clause = select.get_child("from_clause")
    if clause is None:
        return 0
    crawl = clause.recursive_crawl(
        "from_expression_element", no_recursive_seg_type="select_statement"
    )
    return len(list(crawl))


def column_name(column: BaseSegment) -> str:
    """A column reference without its table."""
    return column.raw_upper.rpartition(".")[2]


def split_commas(segments: Iterable[BaseSegment]) -> list[list[BaseSegment]]:
    """Split a flat list on commas."""
    parts: list[list[BaseSegment]] = [[]]
    for seg in segments:
        if seg.is_type("comma"):
            parts.append([])
        else:
            parts[-1].append(seg)
    return [p for p in parts if p]


class OrderKey(NamedTuple):
    """One item of an ORDER BY."""

    value: list[BaseSegment]
    descending: bool
    nulls_first: bool


def order_keys(clause: BaseSegment) -> list[OrderKey]:
    """Read an ORDER BY clause."""
    keys = []
    for part in split_commas(code(clause)[2:]):
        words = [s.raw_upper for s in part if s.is_type("keyword")]
        value = [s for s in part if not s.is_type("keyword")]
        # Nulls sort as the largest value unless the query says otherwise.
        nulls_first = "FIRST" in words or ("DESC" in words and "LAST" not in words)
        keys.append(OrderKey(unwrap(value), "DESC" in words, nulls_first))
    return keys


_CONSTANT = r"\d+( *= *\d+)?|TRUE|NULL|'[^']*'"


class Window(NamedTuple):
    """The contents of an OVER clause."""

    partition: list[str]
    order: list[OrderKey]
    framed: bool


def window(function: BaseSegment) -> Window | None:
    """Read a function's OVER clause. None if it has none, or uses a named window.

    A constant partition key, as in ``PARTITION BY 1``, is left out.
    """
    over = function.get_child("over_clause")
    if over is None or not over.get_child("bracketed"):
        return None
    partition = next(over.recursive_crawl("partitionby_clause"), None)
    order = next(over.recursive_crawl("orderby_clause"), None)
    keys = split_commas(code(partition)[2:]) if partition else []
    names = [text(unwrap(k)) for k in keys]
    return Window(
        [name for name in names if not re.fullmatch(_CONSTANT, name)],
        order_keys(order) if order else [],
        next(over.recursive_crawl("frame_clause"), None) is not None,
    )


def filter_expression(select: BaseSegment, clause: str) -> list[BaseSegment]:
    """The condition of a WHERE or QUALIFY clause, or an empty list."""
    found = select.get_child(clause)
    expression = found.get_child("expression") if found else None
    return [expression] if expression else []


def keeps_first_row(select: BaseSegment) -> BaseSegment | None:
    """The function of ``QUALIFY ROW_NUMBER() OVER (...) = 1``, if that is all of it."""
    found = comparison(filter_expression(select, "qualify_clause"))
    if not found or found.op != "=" or text(found.right) != "1":
        return None
    left = unwrap(found.left)
    if len(left) != 1 or func_name(left[0]) != "ROW_NUMBER":
        return None
    return left[0]


def concat_parts(segments: Sequence[BaseSegment]) -> list[list[BaseSegment]] | None:
    """The pieces of ``a || '-' || b`` or ``CONCAT(a, '-', b)``."""
    segs = unwrap(segments)
    if len(segs) == 1 and func_name(segs[0]) == "CONCAT":
        parts = func_args(segs[0]).args
    else:
        parts = [[]]
        for seg in segs:
            if seg.is_type("binary_operator") and seg.raw == "||":
                parts.append([])
            elif seg.is_type("binary_operator", "comparison_operator", "keyword"):
                return None
            else:
                parts[-1].append(seg)
    return parts if len(parts) > 1 and all(parts) else None


def cte_names(root: BaseSegment) -> set[str]:
    """Names of every CTE in a statement."""
    return {
        code(cte)[0].raw_upper
        for cte in root.recursive_crawl("common_table_expression")
    }


_AGGREGATES = {"MAX", "MIN", "COUNT", "SUM", "AVG", "ANY_VALUE", "COUNT_IF"}


def single_row_ctes(root: BaseSegment) -> set[str]:
    """Names of CTEs that aggregate a whole table into one row."""
    names = set()
    for cte in root.recursive_crawl("common_table_expression"):
        body = next(cte.recursive_crawl("bracketed"), None)
        select = body.get_child("select_statement") if body else None
        elements = select_elements(select) if select else []
        if not elements or select is None or select.get_child("groupby_clause"):
            continue
        if any(
            func_name(f) in _AGGREGATES and not f.get_child("over_clause")
            for e in elements
            for f in e.recursive_crawl(
                "function", no_recursive_seg_type="select_statement"
            )
        ):
            names.add(code(cte)[0].raw_upper)
    return names


def enclosing_select(stack: Sequence[BaseSegment]) -> BaseSegment | None:
    """The nearest SELECT around a segment."""
    return next((p for p in reversed(stack) if p.is_type("select_statement")), None)


def select_elements(select: BaseSegment) -> list[BaseSegment]:
    """The items of a select list."""
    clause = select.get_child("select_clause")
    return clause.get_children("select_clause_element") if clause else []
