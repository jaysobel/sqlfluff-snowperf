"""Subquery, set operation and sorting rules (SQ, OB)."""

from __future__ import annotations

from collections.abc import Iterator

from sqlfluff.core.parser import BaseSegment
from sqlfluff.core.rules import BaseRule, LintFix, LintResult, RuleContext
from sqlfluff.core.rules.crawlers import SegmentSeekerCrawler

from sqlfluff_snowperf.helpers import (
    ZERO_TESTS,
    cased,
    code,
    compared_with_literal,
    delete_with_space_before,
    func_args,
    func_name,
    has_limit,
    lex,
    templated,
    text,
    unwrap,
)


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
            anchor=bracketed,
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
        return [
            LintFix.create_before(bracketed, lex(context, cased(bracketed, word))),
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

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        if context.segment.raw_upper.split() != ["UNION"]:
            return None
        if self._only_membership(context.parent_stack):
            word = cased(context.segment, " ALL")
            return LintResult(
                anchor=context.segment,
                fixes=[
                    LintFix.create_after(code(context.segment)[-1], lex(context, word))
                ],
                description="UNION inside IN or EXISTS deduplicates for no benefit. "
                "Use UNION ALL.",
            )
        return LintResult(
            anchor=context.segment,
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
        if self._order_is_unused(statement, owner):
            fixes = delete_with_space_before(owner, context.segment)
        return LintResult(
            anchor=context.segment,
            fixes=fixes,
            description="ORDER BY in a CTE or subquery without LIMIT. Snowflake "
            "performs the sort, but the order is not guaranteed in the outer query.",
        )

    @staticmethod
    def _order_is_unused(statement: BaseSegment, owner: BaseSegment) -> bool:
        """Is it certain that nothing depends on the inner order?"""
        final = _final_select(statement)
        if final is None or final is owner:
            return False
        if not (final.get_child("groupby_clause") or final.get_child("orderby_clause")):
            return False
        # LIMIT without ORDER BY elsewhere would now keep different rows.
        for select in statement.recursive_crawl("select_statement"):
            if has_limit(select) and not select.get_child("orderby_clause"):
                return False
        # So would order-sensitive functions that do not state their own order.
        for function in statement.recursive_crawl("function"):
            words = " ".join(function.raw_upper.split())
            name = func_name(function)
            if name in {"ARRAY_AGG", "LISTAGG"} and "WITHIN GROUP" not in words:
                return False
            if name in {"ANY_VALUE", "SEQ1", "SEQ2", "SEQ4", "SEQ8"}:
                return False
            window = function.get_child("over_clause")
            if window:
                over = " ".join(window.raw_upper.split())
                if (
                    "ORDER BY" not in over
                    or "ORDER BY NULL" in over
                    or "ORDER BY 1" in over
                ):
                    if name in {
                        "ROW_NUMBER",
                        "FIRST_VALUE",
                        "LAST_VALUE",
                        "LAG",
                        "LEAD",
                    }:
                        return False
        return True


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
            over = function.get_child("over_clause")
            if over is None or next(over.recursive_crawl("partitionby_clause"), None):
                continue
            if not next(over.recursive_crawl("orderby_clause"), None):
                continue
            parent = context.segment.path_to(function)[-1].segment
            found = compared_with_literal(parent, function)
            if found and (
                found.op in ("<", "<=") or (found.op, found.literal.raw) == ("=", "1")
            ):
                return LintResult(
                    anchor=function,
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
