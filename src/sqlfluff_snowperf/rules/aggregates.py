"""Aggregation rules (AG)."""

from __future__ import annotations

from sqlfluff.core.rules import BaseRule, LintFix, LintResult, RuleContext
from sqlfluff.core.rules.crawlers import SegmentSeekerCrawler

from sqlfluff_snowperf.helpers import (
    ZERO_TESTS,
    cased,
    code,
    compared_with_literal,
    delete_with_space_after,
    func_args,
    func_brackets,
    func_name,
    replace,
    templated,
    text,
    unwrap,
)

GROUPS = ("all", "snowperf", "snowperf.aggregates")


class Rule_SnowPerf_AG01(BaseRule):
    """``COUNT(DISTINCT x)`` used only to test whether any value exists.

    Counting distinct values has to track every value it has seen. Whether the
    result is above zero does not depend on that: ``COUNT(x)`` is above zero in
    exactly the same groups, and is far cheaper.

    **Anti-pattern**

    .. code-block:: sql

        SELECT customer_id, COUNT(DISTINCT order_id) > 0 AS has_order
        FROM orders
        GROUP BY customer_id

    **Best practice**

    .. code-block:: sql

        SELECT customer_id, COUNT(order_id) > 0 AS has_order
        FROM orders
        GROUP BY customer_id
    """

    name = "snowperf.count_distinct_exists"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    is_fix_compatible = True

    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        if context.dialect.name != "snowflake" or func_name(function) != "COUNT":
            return None
        distinct, args = func_args(function)
        if not distinct or not args or "*" in function.raw:
            return None
        found = compared_with_literal(context.parent_stack[-1], function)
        if not found or (found.op, found.literal.raw) not in ZERO_TESTS:
            return None
        bracketed = func_brackets(function)
        assert bracketed
        fixes = (
            [] if templated(distinct) else delete_with_space_after(bracketed, distinct)
        )
        return LintResult(
            anchor=function,
            fixes=fixes,
            description="COUNT(DISTINCT ...) compared with zero. "
            "COUNT(...) gives the same answer without deduplicating.",
        )


class Rule_SnowPerf_AG02(BaseRule):
    """``COUNT(DISTINCT x)`` used only to test for more than one value.

    ``MIN(x) <> MAX(x)`` answers the same question in constant memory. The two
    differ only when a group has no non-null values: the count comparison gives
    ``FALSE`` and the ``MIN``/``MAX`` one gives ``NULL``. In ``HAVING`` both drop
    the group. Because of that difference, the rewrite is only applied when
    ``snowperf_unsafe_fixes`` is on.

    **Anti-pattern**

    .. code-block:: sql

        SELECT email
        FROM users
        GROUP BY email
        HAVING COUNT(DISTINCT user_id) > 1

    **Best practice**

    .. code-block:: sql

        SELECT email
        FROM users
        GROUP BY email
        HAVING MIN(user_id) <> MAX(user_id)
    """

    name = "snowperf.count_distinct_multiple"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    is_fix_compatible = True
    _operators = {(">", "1"): "<>", (">=", "2"): "<>", ("=", "1"): "="}

    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        if context.dialect.name != "snowflake" or func_name(function) != "COUNT":
            return None
        distinct, args = func_args(function)
        if not distinct or len(args) != 1 or "*" in function.raw:
            return None
        if function.get_child("over_clause"):
            return None
        found = compared_with_literal(context.parent_stack[-1], function)
        if not found:
            return None
        op = self._operators.get((found.op, found.literal.raw))
        if not op:
            return None
        fixes: list[LintFix] = []
        parts = (function, found.op_segment, found.literal)
        if self.snowperf_unsafe_fixes and not any(templated(p) for p in parts):
            arg = "".join(s.raw for s in args[0])
            first = replace(context, function, cased(function, "MIN") + f"({arg})")
            second = replace(
                context, found.literal, cased(function, "MAX") + f"({arg})"
            )
            operator = replace(context, found.op_segment, op)
            # `1 < COUNT(...)` reads the same either way round.
            if first and second and operator:
                fixes = first + second
                if found.op_segment.raw != op:
                    fixes += operator
        return LintResult(
            anchor=function,
            fixes=fixes,
            description="COUNT(DISTINCT x) used to test for more than one value. "
            f"MIN(x) {op} MAX(x) avoids deduplicating.",
        )


class Rule_SnowPerf_AG03(BaseRule):
    """``ARRAY_SIZE(ARRAY_AGG(x))`` used to count.

    This builds every array in full only to measure its length. ``ARRAY_AGG``
    skips nulls, just as ``COUNT`` does, so the results are identical.

    **Anti-pattern**

    .. code-block:: sql

        SELECT ARRAY_SIZE(ARRAY_AGG(DISTINCT sku)) FROM order_items

    **Best practice**

    .. code-block:: sql

        SELECT COUNT(DISTINCT sku) FROM order_items
    """

    name = "snowperf.array_size_of_array_agg"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    is_fix_compatible = True

    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        if context.dialect.name != "snowflake" or func_name(function) != "ARRAY_SIZE":
            return None
        args = func_args(function).args
        inner = unwrap(args[0]) if len(args) == 1 else []
        if len(inner) != 1 or func_name(inner[0]) != "ARRAY_AGG":
            return None
        if inner[0].get_child("over_clause"):
            return None
        bracketed = func_brackets(inner[0])
        assert bracketed
        return LintResult(
            anchor=function,
            fixes=replace(context, function, cased(function, "COUNT") + bracketed.raw),
            description="ARRAY_SIZE(ARRAY_AGG(...)) builds arrays just to count them. "
            "Use COUNT(...).",
        )


class Rule_SnowPerf_AG04(BaseRule):
    """Sorted ``ARRAY_AGG`` used to pick one value.

    ``ARRAY_AGG(x) WITHIN GROUP (ORDER BY y)[0]`` sorts and stores every value to
    keep one of them. ``MIN_BY(x, y)`` or ``MAX_BY(x, y)`` keeps only the best row
    so far. There is no automatic fix: ``ARRAY_AGG`` skips null values of ``x``
    and ``MIN_BY`` does not.

    **Anti-pattern**

    .. code-block:: sql

        SELECT user_id, ARRAY_AGG(plan) WITHIN GROUP (ORDER BY started_at)[0]
        FROM subscriptions
        GROUP BY user_id

    **Best practice**

    .. code-block:: sql

        SELECT user_id, MIN_BY(plan, started_at)
        FROM subscriptions
        GROUP BY user_id
    """

    name = "snowperf.array_agg_first"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"function"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        if context.dialect.name != "snowflake":
            return None
        target = None
        if func_name(function) == "ARRAY_AGG":
            siblings = code(context.parent_stack[-1])
            i = next((n for n, s in enumerate(siblings) if s is function), -1)
            after = siblings[i + 1 : i + 2]
            if after and after[0].is_type("array_accessor"):
                if "".join(after[0].raw.split()) == "[0]":
                    target = function
        elif func_name(function) == "GET":
            args = func_args(function).args
            if len(args) == 2 and text(args[1]) == "0":
                inner = unwrap(args[0])
                if len(inner) == 1 and func_name(inner[0]) == "ARRAY_AGG":
                    target = inner[0]
        if target is None or "ORDER BY" not in " ".join(target.raw_upper.split()):
            return None
        return LintResult(
            anchor=function,
            description="Sorted ARRAY_AGG(...)[0] keeps every value to return one. "
            "Use MIN_BY(value, sort_key) or MAX_BY(value, sort_key).",
        )


class Rule_SnowPerf_AG05(BaseRule):
    """``SELECT DISTINCT`` used to collapse window function output.

    A partitioned window function returns a value for every input row, and
    ``DISTINCT`` then removes the repeats. ``GROUP BY`` computes one row per
    group from the start. For ``FIRST_VALUE`` and ``LAST_VALUE``, use ``MIN_BY``
    and ``MAX_BY``.

    **Anti-pattern**

    .. code-block:: sql

        SELECT DISTINCT
            customer_id,
            SUM(amount) OVER (PARTITION BY customer_id) AS total
        FROM orders

    **Best practice**

    .. code-block:: sql

        SELECT
            customer_id,
            SUM(amount) AS total
        FROM orders
        GROUP BY customer_id
    """

    name = "snowperf.distinct_window"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"select_clause"})
    _aggregates = {
        "SUM", "COUNT", "MIN", "MAX", "AVG", "MEDIAN", "ANY_VALUE", "LISTAGG",
        "ARRAY_AGG", "FIRST_VALUE", "LAST_VALUE", "COUNT_IF", "STDDEV", "BOOLOR_AGG",
    }  # fmt: skip

    def _eval(self, context: RuleContext) -> LintResult | None:
        clause = context.segment
        modifier = clause.get_child("select_clause_modifier")
        if context.dialect.name != "snowflake" or not modifier:
            return None
        if modifier.raw_upper != "DISTINCT":
            return None
        windows = []
        for element in clause.get_children("select_clause_element"):
            for function in element.recursive_crawl(
                "function", no_recursive_seg_type="select_statement"
            ):
                over = function.get_child("over_clause")
                if not over:
                    continue
                # Ranking and offset functions mean something else is going on.
                if func_name(function) not in self._aggregates:
                    return None
                if next(over.recursive_crawl("partitionby_clause"), None):
                    windows.append(function)
        if not windows:
            return None
        return LintResult(
            anchor=modifier,
            description=f"DISTINCT over {func_name(windows[0])}(...) OVER "
            "(PARTITION BY ...) computes every row, then removes repeats. "
            "Use GROUP BY.",
        )


class Rule_SnowPerf_AG06(BaseRule):
    """Exact ``COUNT(DISTINCT x)`` where an estimate might do.

    ``APPROX_COUNT_DISTINCT`` has an average error of about 1.6% and uses a small
    fixed amount of memory. Whether an estimate is acceptable is a business
    decision, so this rule is off until you set ``snowperf_flag_exact_distinct``.

    **Anti-pattern**

    .. code-block:: sql

        SELECT COUNT(DISTINCT session_id) FROM page_views

    **Best practice**

    .. code-block:: sql

        SELECT APPROX_COUNT_DISTINCT(session_id) FROM page_views
    """

    name = "snowperf.approx_count_distinct"
    groups = GROUPS
    config_keywords = ["snowperf_flag_exact_distinct"]
    snowperf_flag_exact_distinct: bool
    crawl_behaviour = SegmentSeekerCrawler({"function"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        if context.dialect.name != "snowflake" or not self.snowperf_flag_exact_distinct:
            return None
        if func_name(function) != "COUNT" or not func_args(function).distinct:
            return None
        if compared_with_literal(context.parent_stack[-1], function):
            return None
        return LintResult(
            anchor=function,
            description="Exact COUNT(DISTINCT ...). If an estimate is good enough, "
            "use APPROX_COUNT_DISTINCT(...).",
        )
