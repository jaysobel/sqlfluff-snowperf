"""Subquery, set operation and sorting rules (SQ, OB)."""

from __future__ import annotations

import re
from collections.abc import Iterator

from sqlfluff.core.parser import BaseSegment
from sqlfluff.core.rules import BaseRule, LintFix, LintResult, RuleContext
from sqlfluff.core.rules.crawlers import SegmentSeekerCrawler

from sqlfluff_snowperf.guard import guard_fixes, skipped_source
from sqlfluff_snowperf.helpers import (
    ZERO_TESTS,
    Window,
    cased,
    code,
    column_name,
    columns,
    compared_with_literal,
    comparison,
    delete_with_space_before,
    enclosing_select,
    filter_expression,
    func_args,
    func_name,
    has_limit,
    is_bare_column,
    lex,
    order_keys,
    predicates,
    qualifier,
    select_elements,
    source_count,
    sources,
    split_boolean,
    string_value,
    templated,
    text,
    unwrap,
    visible,
    window,
)
from sqlfluff_snowperf.rules.expressions import date_cast


class Rule_SnowPerf_SQ01(BaseRule):
    """Scalar ``COUNT(*)`` subquery used to test for existence.

    ``(SELECT COUNT(*) ...) > 0`` counts every matching row before comparing.
    ``EXISTS`` becomes a semi join, or stops at the first match when the
    subquery is not correlated.

    **Anti-pattern**

    .. code-block:: sql

        SELECT u.user_id
        FROM users AS u
        WHERE (SELECT COUNT(*) FROM orders AS o WHERE o.user_id = u.user_id) > 0

    **Best practice**

    .. code-block:: sql

        SELECT u.user_id
        FROM users AS u
        WHERE EXISTS (SELECT 1 FROM orders AS o WHERE o.user_id = u.user_id)
    """

    name = "snowperf.count_subquery_exists"
    groups = ("all", "snowperf", "snowperf.subqueries")
    crawl_behaviour = SegmentSeekerCrawler({"bracketed"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        bracketed = context.segment
        if context.dialect.name != "snowflake":
            return None
        inner = unwrap([s for s in code(bracketed)[1:-1]])
        if len(inner) != 1 or not inner[0].is_type("select_statement"):
            return None
        select = inner[0]
        # Any of these would change what the count means.
        allowed = {"select_clause", "from_clause", "where_clause"}
        if not {s.get_type() for s in code(select)} <= allowed:
            return None
        if not select.get_child("from_clause"):
            return None
        clause = select.get_child("select_clause")
        assert clause
        elements = clause.get_children("select_clause_element")
        if len(elements) != 1 or clause.get_child("select_clause_modifier"):
            return None
        target = code(elements[0])
        if not target or func_name(target[0]) != "COUNT":
            return None
        count = target[0]
        # COUNT(col) skips nulls, so only a row count maps to EXISTS.
        if (
            func_args(count).distinct
            or text(func_args(count).args[0]) not in "* 1".split()
        ):
            return None
        if count.get_child("over_clause"):
            return None
        parent = context.parent_stack[-1]
        found = compared_with_literal(parent, bracketed)
        exists = ZERO_TESTS.get((found.op, found.literal.raw)) if found else None
        if found is None or exists is None:
            return None
        return LintResult(
            anchor=visible(bracketed),
            fixes=self._fixes(context, parent, bracketed, elements[0], found, exists),
            description="COUNT(*) subquery compared with zero counts every match. "
            f"Use {'EXISTS' if exists else 'NOT EXISTS'} (SELECT 1 ...).",
        )

    @staticmethod
    def _fixes(context, parent, bracketed, element, found, exists) -> list[LintFix]:
        siblings = code(parent)
        i = next(n for n, s in enumerate(siblings) if s is bracketed)
        # `0 < (...)` and `NOT (...) > 0` are reported but left to the author.
        if i + 1 >= len(siblings) or siblings[i + 1] is not found.op_segment:
            return []
        if i > 0 and siblings[i - 1].raw_upper == "NOT":
            return []
        if any(templated(s) for s in (element, found.op_segment, found.literal)):
            return []
        word = "EXISTS " if exists else "NOT EXISTS "
        tail = [LintFix.delete(found.op_segment), LintFix.delete(found.literal)]
        raw = list(parent.segments)
        start = next(n for n, s in enumerate(raw) if s is bracketed)
        end = next(n for n, s in enumerate(raw) if s is found.literal)
        between = raw[start + 1 : end]
        if any(s.is_comment for s in between):
            return []
        tail += [
            LintFix.delete(s) for s in between if s.is_type("whitespace", "newline")
        ]
        # `WHERE(SELECT ...) > 0` has no space to separate the new word.
        everything = context.parent_stack[0].raw_segments
        at = next(n for n, r in enumerate(everything) if r is bracketed.raw_segments[0])
        before = "".join(r.raw for r in everything[max(at - 4, 0) : at])
        gap = " " if before and before[-1] not in " \n\t(" else ""
        word = gap + cased(bracketed, word)
        return [
            LintFix.create_before(bracketed, lex(context, word)),
            LintFix.replace(element, lex(context, "1")),
            *tail,
        ]


class Rule_SnowPerf_SQ02(BaseRule):
    """Bare ``UNION`` where ``UNION ALL`` may be enough.

    ``UNION`` compares every column of every row to remove duplicates. If the
    branches cannot overlap, or duplicates are harmless, ``UNION ALL`` skips all
    of that work. Usually only the author knows which applies, so there is no fix.
    Write ``UNION DISTINCT`` to record that deduplication is intended.

    Directly inside ``IN (...)`` or ``EXISTS (...)`` duplicates can never matter,
    so there the fix is applied.

    **Anti-pattern**

    .. code-block:: sql

        SELECT 'web' AS source, id FROM web_orders
        UNION
        SELECT 'app' AS source, id FROM app_orders

    **Best practice**

    .. code-block:: sql

        SELECT 'web' AS source, id FROM web_orders
        UNION ALL
        SELECT 'app' AS source, id FROM app_orders
    """

    name = "snowperf.union_all"
    groups = ("all", "snowperf", "snowperf.subqueries")
    crawl_behaviour = SegmentSeekerCrawler({"set_operator"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        if context.segment.raw_upper.split() != ["UNION"]:
            return None
        if self._only_membership(context.parent_stack):
            word = cased(context.segment, " ALL")
            return LintResult(
                anchor=visible(context.segment),
                fixes=[
                    LintFix.create_after(code(context.segment)[-1], lex(context, word))
                ],
                description="UNION inside IN or EXISTS deduplicates for no benefit. "
                "Use UNION ALL.",
            )
        return LintResult(
            anchor=visible(context.segment),
            description="UNION deduplicates every row. Use UNION ALL if duplicates "
            "cannot occur or do not matter, or UNION DISTINCT if they do.",
        )

    @staticmethod
    def _only_membership(stack: tuple[BaseSegment, ...]) -> bool:
        """Is this set expression the direct operand of IN or EXISTS?"""
        if not stack[-1].is_type("set_expression") or has_limit(stack[-1]):
            return False
        i = len(stack) - 2
        while i > 0 and not stack[i].is_type("bracketed"):
            if not stack[i].is_type("expression"):
                return False
            i -= 1
        if i <= 0:
            return False
        siblings = code(stack[i - 1])
        at = next((n for n, s in enumerate(siblings) if s is stack[i]), 0)
        return at > 0 and siblings[at - 1].raw_upper in ("IN", "EXISTS")


def _statement(context: RuleContext) -> BaseSegment:
    """The whole statement around the current segment."""
    for parent in context.parent_stack:
        if parent.is_type("statement"):
            return parent
    return context.parent_stack[0] if context.parent_stack else context.segment


def _final_select(statement: BaseSegment) -> BaseSegment | None:
    """The outermost SELECT of a statement, skipping CTEs and subqueries."""
    return next(
        statement.recursive_crawl(
            "select_statement",
            no_recursive_seg_type=["common_table_expression", "set_expression"],
        ),
        None,
    )


_ORDER_MATTERS = r"^(.*_AGG|LISTAGG|.*_BY|MODE|ANY_VALUE|SEQ[1248])$"
_ORDER_MATTERS_SOURCE = (
    r"\b(limit|top|fetch|over|\w+_agg|listagg|\w+_by|mode|any_value|seq[1248])\b"
)


class Rule_SnowPerf_OB01(BaseRule):
    """``ORDER BY`` in a CTE or derived table, without ``LIMIT``.

    The order of an inner query is not guaranteed to survive, yet Snowflake still
    performs the sort. It is only skipped when the outer query sorts again, or
    when the subquery feeds ``IN`` or ``EXISTS``.

    The fix removes the clause when the outer query has its own ``GROUP BY`` or
    ``ORDER BY``. Otherwise the final rows may currently arrive in order by
    accident, so the rule reports the problem and leaves the choice to you.

    **Anti-pattern**

    .. code-block:: sql

        WITH recent AS (
            SELECT user_id, amount FROM orders ORDER BY created_at
        )

        SELECT user_id, SUM(amount) FROM recent GROUP BY user_id

    **Best practice**

    .. code-block:: sql

        WITH recent AS (
            SELECT user_id, amount FROM orders
        )

        SELECT user_id, SUM(amount) FROM recent GROUP BY user_id
    """

    name = "snowperf.inner_order_by"
    groups = ("all", "snowperf", "snowperf.sorting")
    crawl_behaviour = SegmentSeekerCrawler({"orderby_clause"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        owner = context.parent_stack[-1]
        if not owner.is_type("select_statement", "set_expression") or has_limit(owner):
            return None
        for parent in reversed(context.parent_stack[:-1]):
            if parent.is_type("common_table_expression", "table_expression"):
                break
            if not parent.is_type(
                "bracketed", "with_compound_statement", "set_expression", "expression"
            ):
                return None
        else:
            return None
        statement = _statement(context)
        fixes = None
        if self._order_is_unused(context, statement, owner):
            fixes = delete_with_space_before(owner, context.segment)
        return LintResult(
            anchor=visible(context.segment),
            fixes=fixes,
            description="ORDER BY in a CTE or subquery without LIMIT. Snowflake "
            "performs the sort, but the order is not guaranteed in the outer query.",
        )

    @staticmethod
    def _order_is_unused(
        context: RuleContext, statement: BaseSegment, owner: BaseSegment
    ) -> bool:
        """Is it certain that nothing depends on the inner order?"""
        final = _final_select(statement)
        if final is None or final is owner:
            return False
        if not (final.get_child("groupby_clause") or final.get_child("orderby_clause")):
            return False
        # Where rows tie, these return whichever comes first.
        if any(has_limit(s) for s in statement.recursive_crawl("select_statement")):
            return False
        for function in statement.recursive_crawl("function"):
            name = func_name(function)
            if function.get_child("over_clause") or re.search(_ORDER_MATTERS, name):
                return False
        # The same goes for code that this environment does not render.
        return not re.search(_ORDER_MATTERS_SOURCE, skipped_source(context), re.I)


class Rule_SnowPerf_OB02(BaseRule):
    """Unpartitioned ``ROW_NUMBER`` used to keep the first few rows.

    Without ``PARTITION BY``, the window sorts the whole table and numbers every
    row. ``ORDER BY ... LIMIT`` keeps only the best rows while it scans.

    **Anti-pattern**

    .. code-block:: sql

        SELECT *
        FROM events
        QUALIFY ROW_NUMBER() OVER (ORDER BY created_at DESC) = 1

    **Best practice**

    .. code-block:: sql

        SELECT *
        FROM events
        ORDER BY created_at DESC
        LIMIT 1
    """

    name = "snowperf.global_row_number"
    groups = ("all", "snowperf", "snowperf.sorting")
    crawl_behaviour = SegmentSeekerCrawler({"qualify_clause"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        for function in self._row_numbers(context.segment):
            over = window(function)
            if over is None or over.partition or not over.order:
                continue
            parent = context.segment.path_to(function)[-1].segment
            found = compared_with_literal(parent, function)
            if found and (
                found.op in ("<", "<=") or (found.op, found.literal.raw) == ("=", "1")
            ):
                return LintResult(
                    anchor=visible(function),
                    description="ROW_NUMBER() without PARTITION BY sorts the whole "
                    "table to keep a few rows. Use ORDER BY ... LIMIT.",
                )
        return None

    @staticmethod
    def _row_numbers(clause: BaseSegment) -> Iterator[BaseSegment]:
        for function in clause.recursive_crawl(
            "function", no_recursive_seg_type="select_statement"
        ):
            if func_name(function) == "ROW_NUMBER" and function.get_child(
                "over_clause"
            ):
                yield function


class Rule_SnowPerf_OB03(BaseRule):
    """Whole-table window used to keep the rows with the highest value.

    ``QUALIFY ts = MAX(ts) OVER ()`` and an unpartitioned ``RANK() ... = 1`` read
    and compare every row. Snowflake can often look up ``SELECT MAX(ts)`` without
    reading the table, and then reads only the partitions that hold that value.

    Repeat any ``WHERE`` clause inside the subquery. With ``RANK`` and ``DESC``,
    nulls come first, so the original returns the null rows if there are any.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM snapshots
        QUALIFY RANK() OVER (ORDER BY snapshot_date DESC) = 1

    **Best practice**

    .. code-block:: sql

        SELECT * FROM snapshots
        WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM snapshots)
    """

    name = "snowperf.global_window_max"
    groups = ("all", "snowperf", "snowperf.sorting")
    crawl_behaviour = SegmentSeekerCrawler({"qualify_clause"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        select = enclosing_select(context.parent_stack)
        # Grouped rows do not exist until the query has run.
        if select is None or select.get_child("groupby_clause"):
            return None
        for test in predicates(filter_expression(select, "qualify_clause")):
            found = comparison(test)
            if not found or found.op != "=":
                continue
            for one, other in (
                (found.left, found.right),
                (found.right, found.left),
            ):
                side = unwrap(one)
                over = window(side[0]) if len(side) == 1 else None
                if over is None or over.partition:
                    continue
                if self._keeps_top(side[0], over, other):
                    return LintResult(
                        anchor=visible(side[0]),
                        description="Window over the whole table to keep the rows with "
                        "the top value. Compare with (SELECT MAX(...)) instead.",
                    )
        return None

    @staticmethod
    def _keeps_top(
        function: BaseSegment, over: Window, other: list[BaseSegment]
    ) -> bool:
        name = func_name(function)
        if name in {"RANK", "DENSE_RANK"}:
            keys = over.order
            return (
                text(other) == "1" and len(keys) == 1 and bool(columns(keys[0].value))
            )
        if name in {"MAX", "MIN"} and not over.order:
            args = func_args(function).args
            return is_bare_column(other) and [text(a) for a in args] == [text(other)]
        return False


class Rule_SnowPerf_OB04(BaseRule):
    """``ORDER BY`` a converted column with ``LIMIT``.

    For ``ORDER BY ts DESC LIMIT 10``, Snowflake skips partitions that cannot
    hold any of the top rows. It cannot do that for ``ORDER BY ts::DATE``.

    Sorting by the column itself gives a valid answer to the same question, but
    may pick different rows among ties, so there is no automatic fix.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM events ORDER BY created_at::DATE DESC LIMIT 100

    **Best practice**

    .. code-block:: sql

        SELECT * FROM events ORDER BY created_at DESC LIMIT 100
    """

    name = "snowperf.limit_by_expression"
    groups = ("all", "snowperf", "snowperf.sorting")
    crawl_behaviour = SegmentSeekerCrawler({"orderby_clause"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        select = context.parent_stack[-1] if context.parent_stack else None
        if context.dialect.name != "snowflake" or select is None:
            return None
        if not select.is_type("select_statement") or not has_limit(select):
            return None
        # Rows that are grouped or filtered afterwards do not map to partitions.
        if select.get_child("groupby_clause", "qualify_clause"):
            return None
        clause = select.get_child("select_clause")
        if source_count(select) != 1 or (
            clause and clause.get_child("select_clause_modifier")
        ):
            return None
        keys = order_keys(context.segment)
        if not keys or not self._converted(keys[0].value):
            return None
        return LintResult(
            anchor=visible(keys[0].value[0]),
            description="ORDER BY a converted column with LIMIT reads the whole table. "
            "Order by the column itself.",
        )

    @staticmethod
    def _converted(value: list[BaseSegment]) -> bool:
        """Is this a conversion that sorts in the same order as its column?"""
        if len(value) != 1:
            return False
        inner = date_cast(value[0])
        args = func_args(value[0]).args if func_name(value[0]) else []
        name = func_name(value[0])
        if name == "DATE_TRUNC" and len(args) == 2:
            inner = args[1]
        elif name in {"COALESCE", "NVL", "IFNULL"} and len(args) == 2:
            inner = args[0] if not columns(args[1]) else None
        elif name in {"TO_CHAR", "TO_VARCHAR"} and len(args) == 2:
            style = (string_value(args[1]) or "").upper()
            inner = args[0] if style.startswith(("YYYY-MM", "YYYYMM")) else None
        return bool(inner) and is_bare_column(inner or [])


class Rule_SnowPerf_OB05(BaseRule):
    """``COUNT(*) OVER ()`` next to ``LIMIT``.

    This is a common way to show a page of results with a total. The window has
    to hold every row, with every selected column, before ``LIMIT`` can drop any.
    Counting in a separate subquery reads very little, and lets the main query
    stop early. Repeat any ``WHERE`` clause in the subquery.

    **Anti-pattern**

    .. code-block:: sql

        SELECT order_id, amount, COUNT(*) OVER () AS total_rows
        FROM orders
        ORDER BY created_at DESC
        LIMIT 50

    **Best practice**

    .. code-block:: sql

        SELECT order_id, amount, (SELECT COUNT(*) FROM orders) AS total_rows
        FROM orders
        ORDER BY created_at DESC
        LIMIT 50
    """

    name = "snowperf.count_over_limit"
    groups = ("all", "snowperf", "snowperf.sorting")
    crawl_behaviour = SegmentSeekerCrawler({"select_statement"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        select = context.segment
        if context.dialect.name != "snowflake" or not has_limit(select):
            return None
        if select.get_child("groupby_clause", "qualify_clause"):
            return None
        for element in select_elements(select):
            for function in element.recursive_crawl(
                "function", no_recursive_seg_type="select_statement"
            ):
                over = window(function) if func_name(function) == "COUNT" else None
                if over is None or over.partition or over.order:
                    continue
                if func_args(function).distinct or columns([function]):
                    continue
                return LintResult(
                    anchor=visible(function),
                    description="COUNT(*) OVER () holds every row until LIMIT applies. "
                    "Count in a separate subquery.",
                )
        return None


_VIEW = r"config\s*\((?:(?!\}\}).)*?\bmaterialized\s*=\s*['\"](view|ephemeral)['\"]"


class Rule_SnowPerf_OB06(BaseRule):
    """``ORDER BY`` at the end of a view or an ephemeral dbt model.

    The sort runs every time something reads the view, even when the query only
    counts or groups the rows. Sort in the query that shows the results.

    Only ``CREATE VIEW`` statements and models that set ``materialized='view'`` or
    ``'ephemeral'`` in their own ``config()`` are reported. The rule cannot see
    settings in ``dbt_project.yml``. Tables are not reported, because sorting one as
    it is built can help later queries prune.

    People who select from the view without their own ``ORDER BY`` may be used to
    the order. The fix is therefore only applied when ``snowperf_unsafe_fixes`` is
    on.

    **Anti-pattern**

    .. code-block:: sql

        CREATE VIEW recent_orders AS
        SELECT order_id, created_at FROM orders ORDER BY created_at

    **Best practice**

    .. code-block:: sql

        CREATE VIEW recent_orders AS
        SELECT order_id, created_at FROM orders
    """

    name = "snowperf.view_order_by"
    groups = ("all", "snowperf", "snowperf.sorting")
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"orderby_clause"})
    is_fix_compatible = True
    _wrappers = (
        "file",
        "statement",
        "batch",
        "bracketed",
        "with_compound_statement",
        "set_expression",
        "create_view_statement",
    )

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        *parents, owner = context.parent_stack
        if not owner.is_type("select_statement", "set_expression") or has_limit(owner):
            return None
        if not all(p.is_type(*self._wrappers) for p in parents):
            return None
        created = any(p.is_type("create_view_statement") for p in parents)
        if not created and not self._is_view_model(context):
            return None
        fixes = None
        if self.snowperf_unsafe_fixes:
            fixes = delete_with_space_before(owner, context.segment)
        return LintResult(
            anchor=visible(context.segment),
            fixes=fixes,
            description="ORDER BY at the end of a view sorts every time it is read. "
            "Sort in the query that shows the results.",
        )

    @staticmethod
    def _is_view_model(context: RuleContext) -> bool:
        file = context.templated_file
        return bool(file and re.search(_VIEW, file.source_str, re.I | re.S))


def _outer_columns(segments: list[BaseSegment], inner: set[str]) -> set[bool]:
    """Whether the columns used are from outside the subquery, inside it, or both."""
    return {qualifier(c) not in inner for c in columns(segments)}


def _correlation(test: list[BaseSegment], inner: set[str]) -> str | None:
    """A normalised ``inner.x = outer.y`` test, without the inner table's name."""
    found = comparison(test)
    if not found or found.op != "=":
        return None
    sides = [found.left, found.right]
    if any(not qualifier(c) for s in sides for c in columns(s)):
        return None
    where = [_outer_columns(s, inner) for s in sides]
    if sorted(map(tuple, where)) != [(False,), (True,)]:
        return None
    mine, theirs = sides if where[0] == {False} else sides[::-1]
    names = " ".join(column_name(c) for c in columns(mine))
    return f"{names} = {text(theirs)}"


class Rule_SnowPerf_SQ03(BaseRule):
    """``EXISTS`` whose link to the outer query is inside an ``OR``.

    Snowflake runs ``EXISTS`` as a hash join when there is an equality that must
    hold. With ``a.id = b.id OR a.email = b.email`` there is none, so it compares
    every pair of rows. Write one ``EXISTS`` per key and join them with ``OR``.
    For ``NOT EXISTS``, join them with ``AND``. The result is the same.

    A test on the outer table alone has the same effect. Move it outside, and
    check what should happen when the subquery's table is empty.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM users AS u
        WHERE EXISTS (
            SELECT 1 FROM orders AS o
            WHERE o.user_id = u.user_id OR o.email = u.email
        )

    **Best practice**

    .. code-block:: sql

        SELECT * FROM users AS u
        WHERE
            EXISTS (SELECT 1 FROM orders AS o WHERE o.user_id = u.user_id)
            OR EXISTS (SELECT 1 FROM orders AS o WHERE o.email = u.email)
    """

    name = "snowperf.exists_or"
    groups = ("all", "snowperf", "snowperf.subqueries")
    crawl_behaviour = SegmentSeekerCrawler({"where_clause"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake" or not self._in_exists(context):
            return None
        select = context.parent_stack[-1]
        tables = sources(select)
        if len(tables) != source_count(select):
            return None
        inner = {t.alias for t in tables} | {t.name for t in tables}
        expression = filter_expression(select, "where_clause")
        loose = None
        for conjunct in split_boolean(expression, "AND"):
            if _correlation(conjunct, inner):
                return None
            branches = split_boolean(conjunct, "OR")
            if len(branches) < 2:
                continue
            keys = [
                {_correlation(t, inner) for t in split_boolean(b, "AND")} - {None}
                for b in branches
            ]
            if set.intersection(*keys):
                return None
            others = [b for b, k in zip(branches, keys, strict=True) if not k]
            if any(keys) and all(_outer_columns(b, inner) == {True} for b in others):
                loose = conjunct
        if loose is None:
            return None
        return LintResult(
            anchor=visible(loose[0]),
            description="EXISTS linked to the outer query only through an OR compares "
            "every pair of rows. Use one EXISTS per condition.",
        )

    @staticmethod
    def _in_exists(context: RuleContext) -> bool:
        stack = context.parent_stack
        if not stack or not stack[-1].is_type("select_statement"):
            return False
        i = len(stack) - 2
        while i > 0 and stack[i].is_type("expression"):
            i -= 1
        if i <= 0 or not stack[i].is_type("bracketed"):
            return False
        siblings = code(stack[i - 1])
        at = next((n for n, s in enumerate(siblings) if s is stack[i]), 0)
        return at > 0 and siblings[at - 1].raw_upper == "EXISTS"


class Rule_SnowPerf_SQ04(BaseRule):
    """Several correlated subqueries over the same table.

    Each one becomes its own scan and join, even when they read the same table
    and match on the same key. Group the table by that key once, and join to it.

    ``COUNT`` gives 0 for a missing key and a left join gives null, so wrap counts
    in ``COALESCE(..., 0)``. Conditions that differ between the subqueries can move
    into ``COUNT_IF`` or ``IFF``.

    **Anti-pattern**

    .. code-block:: sql

        SELECT
            u.user_id,
            (SELECT SUM(o.amount) FROM orders AS o WHERE o.user_id = u.user_id) AS paid,
            (SELECT MAX(o.day) FROM orders AS o WHERE o.user_id = u.user_id) AS last_day
        FROM users AS u

    **Best practice**

    .. code-block:: sql

        SELECT
            u.user_id,
            o.paid,
            o.last_day
        FROM users AS u
        LEFT JOIN (
            SELECT user_id, SUM(amount) AS paid, MAX(day) AS last_day
            FROM orders
            GROUP BY user_id
        ) AS o ON u.user_id = o.user_id
    """

    name = "snowperf.repeated_subquery"
    groups = ("all", "snowperf", "snowperf.subqueries")
    crawl_behaviour = SegmentSeekerCrawler({"select_clause"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        seen: dict[tuple[str, frozenset[str]], int] = {}
        for element in context.segment.get_children("select_clause_element"):
            for select in element.recursive_crawl(
                "select_statement", recurse_into=False
            ):
                key = self._key(select)
                if key is None:
                    continue
                seen[key] = seen.get(key, 0) + 1
                if seen[key] == 2:
                    return LintResult(
                        anchor=visible(select),
                        description="Another subquery reads this table with the "
                        "same key. Group it once and join to the result.",
                    )
        return None

    @staticmethod
    def _key(select: BaseSegment) -> tuple[str, frozenset[str]] | None:
        kinds = {s.get_type() for s in code(select)}
        if not kinds <= {"select_clause", "from_clause", "where_clause"}:
            return None
        tables = sources(select)
        if len(tables) != 1 or source_count(select) != 1:
            return None
        inner = {tables[0].alias, tables[0].name}
        where = filter_expression(select, "where_clause")
        keys = {_correlation(t, inner) for t in split_boolean(where, "AND")} - {None}
        return (tables[0].name, frozenset(k for k in keys if k)) if keys else None
