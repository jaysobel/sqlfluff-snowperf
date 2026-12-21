"""Aggregation rules (AG)."""

from __future__ import annotations

from sqlfluff.core.parser import BaseSegment
from sqlfluff.core.rules import BaseRule, LintFix, LintResult, RuleContext
from sqlfluff.core.rules.crawlers import SegmentSeekerCrawler

from sqlfluff_snowperf.guard import guard_fixes, stable_source
from sqlfluff_snowperf.helpers import (
    ZERO_TESTS,
    cased,
    code,
    columns,
    compared_with_literal,
    concat_parts,
    cte_names,
    delete_with_space_after,
    delete_with_space_before,
    enclosing_select,
    func_args,
    func_brackets,
    func_name,
    is_bare_column,
    is_literal,
    keeps_first_row,
    lex,
    replace,
    select_elements,
    source_count,
    sources,
    templated,
    text,
    unwrap,
    visible,
    window,
)
from sqlfluff_snowperf.rules.expressions import date_cast
from sqlfluff_snowperf.rules.pruning import string_cast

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

    @guard_fixes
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
        fixes = None
        # `> {% if strict %}5{% else %}0{% endif %}` is not always a test for zero.
        siblings = context.parent_stack[-1].segments
        ends = [
            n for n, s in enumerate(siblings) if s is function or s is found.literal
        ]
        compared = siblings[ends[0] : ends[-1] + 1]
        if (
            not templated(distinct)
            and not any(s.is_type("placeholder") for s in compared)
            and stable_source(context, [function, found.literal])
        ):
            fixes = delete_with_space_after(bracketed, distinct)
        return LintResult(
            anchor=visible(function),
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

    @guard_fixes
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
            anchor=visible(function),
            fixes=fixes,
            description="COUNT(DISTINCT x) used to test for more than one value. "
            f"MIN(x) {op} MAX(x) avoids deduplicating.",
        )


class Rule_SnowPerf_AG03(BaseRule):
    """``ARRAY_SIZE(ARRAY_AGG(x))`` used to count.

    This builds every array in full only to measure its length. ``ARRAY_AGG``
    skips nulls, just as ``COUNT`` does. ``ARRAY_UNIQUE_AGG(x)`` is treated as
    ``ARRAY_AGG(DISTINCT x)``.

    The two differ for a ``VARIANT`` holding a JSON ``null``, which only
    ``ARRAY_AGG`` counts. The rewrite is therefore only applied when
    ``snowperf_unsafe_fixes`` is on.

    **Anti-pattern**

    .. code-block:: sql

        SELECT ARRAY_SIZE(ARRAY_AGG(DISTINCT sku)) FROM order_items

    **Best practice**

    .. code-block:: sql

        SELECT COUNT(DISTINCT sku) FROM order_items
    """

    name = "snowperf.array_size_of_array_agg"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        if context.dialect.name != "snowflake" or func_name(function) != "ARRAY_SIZE":
            return None
        args = func_args(function).args
        inner = unwrap(args[0]) if len(args) == 1 else []
        builders = {"ARRAY_AGG", "ARRAY_UNIQUE_AGG"}
        if len(inner) != 1 or func_name(inner[0]) not in builders:
            return None
        if inner[0].get_child("over_clause"):
            return None
        bracketed = func_brackets(inner[0])
        assert bracketed
        counted = bracketed.raw
        if func_name(inner[0]) == "ARRAY_UNIQUE_AGG":
            counted = f"({cased(function, 'DISTINCT')} {counted[1:].lstrip()}"
        fixes = None
        if self.snowperf_unsafe_fixes:
            fixes = replace(context, function, cased(function, "COUNT") + counted)
        return LintResult(
            anchor=visible(function),
            fixes=fixes,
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
            anchor=visible(function),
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
            anchor=visible(modifier),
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
            anchor=visible(function),
            description="Exact COUNT(DISTINCT ...). If an estimate is good enough, "
            "use APPROX_COUNT_DISTINCT(...).",
        )


class Rule_SnowPerf_AG07(BaseRule):
    """``MAX`` or ``MIN`` of a converted column.

    Snowflake keeps the minimum and maximum of every column, so it can answer
    ``MAX(ts)`` without reading any data. ``MAX(ts::DATE)`` reads the whole
    column. Convert the result instead. This matters most in incremental models,
    where the filter that uses the result then prunes as well.

    Only queries on one table with no filter or grouping are reported, because
    others have to read the data anyway. The rewrite is only applied when
    ``snowperf_unsafe_fixes`` is on. Results can differ if the column is text, or
    a ``TIMESTAMP_TZ`` with mixed offsets.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM events
        WHERE created_at >= (SELECT MAX(loaded_at::DATE) FROM daily_events)

    **Best practice**

    .. code-block:: sql

        SELECT * FROM events
        WHERE created_at >= (SELECT MAX(loaded_at)::DATE FROM daily_events)
    """

    name = "snowperf.max_of_expression"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    is_fix_compatible = True
    # Shifting by months can reorder values, because month ends are clamped.
    _steady = {"DAY", "WEEK", "HOUR", "MINUTE", "SECOND"}

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        name = func_name(function)
        if context.dialect.name != "snowflake" or name not in {"MAX", "MIN"}:
            return None
        distinct, args = func_args(function)
        if distinct or len(args) != 1 or function.get_child("over_clause"):
            return None
        column = self._converted(args[0])
        select = enclosing_select(context.parent_stack)
        if column is None or select is None or not self._from_metadata(select):
            return None
        if sources(select)[0].name in cte_names(context.parent_stack[0]):
            return None
        fixes = None
        if self.snowperf_unsafe_fixes:
            call = f"{function.raw.partition('(')[0]}({column.raw})"
            # Wrap the column, and keep the conversion around it as written.
            first, *rest = column.raw_segments
            raws = [r for s in args[0] for r in s.raw_segments]
            sql = "".join(call if r is first else r.raw for r in raws if r not in rest)
            fixes = replace(context, function, sql)
        return LintResult(
            anchor=visible(function),
            fixes=fixes,
            description=f"{name} of a converted column reads the whole column. "
            f"Convert the result of {name}(column), which needs no scan.",
        )

    def _converted(self, segments: list[BaseSegment]) -> BaseSegment | None:
        """The column inside a conversion that keeps values in order."""
        segs = unwrap(segments)
        if len(segs) != 1:
            return None
        value = date_cast(segs[0])
        if value is None:
            args = func_args(segs[0]).args if func_name(segs[0]) else []
            if func_name(segs[0]) == "DATE_TRUNC" and len(args) == 2:
                value = args[1]
            elif func_name(segs[0]) == "DATEADD" and len(args) == 3:
                unit = text(args[0]).strip("'").upper()
                if unit in self._steady and not columns(args[1]):
                    value = args[2]
        if not value or not is_bare_column(value):
            return None
        return unwrap(value)[0]

    @staticmethod
    def _from_metadata(select: BaseSegment) -> bool:
        """Could the plain column version be answered without a scan?"""
        kinds = {s.get_type() for s in code(select)}
        if not kinds <= {"select_clause", "from_clause"}:
            return False
        if source_count(select) != 1 or len(sources(select)) != 1:
            return False
        elements = select_elements(select)
        inside = [
            c
            for e in elements
            for f in e.recursive_crawl("function")
            if func_name(f) in {"MAX", "MIN"}
            for c in columns([f])
        ]
        return len(inside) == len(columns(elements)) and "*" not in {
            e.raw for e in elements
        }


class Rule_SnowPerf_AG08(BaseRule):
    """Window aggregates, then ``ROW_NUMBER() = 1`` to keep one row per group.

    Every row gets the group's total, and then all but one row is thrown away.
    ``GROUP BY`` computes one row per group from the start. This is the
    ``QUALIFY`` version of what SnowPerf_AG05 reports for ``DISTINCT``.

    It is reported only when every selected column is either a partition key or
    an aggregate over the same partition.

    **Anti-pattern**

    .. code-block:: sql

        SELECT
            customer_id,
            SUM(amount) OVER (PARTITION BY customer_id) AS total
        FROM orders
        QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY created_at) = 1

    **Best practice**

    .. code-block:: sql

        SELECT
            customer_id,
            SUM(amount) AS total
        FROM orders
        GROUP BY customer_id
    """

    name = "snowperf.window_then_dedupe"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"select_statement"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        function = keeps_first_row(context.segment)
        kept = window(function) if function else None
        if not kept or not kept.partition:
            return None
        first = None
        for element in select_elements(context.segment):
            value = unwrap(code(element)[:1])
            if len(value) != 1:
                return None
            if text(value) in kept.partition:
                continue
            over = window(value[0]) if func_name(value[0]) else None
            if not over or func_name(value[0]) not in _WINDOW_AGGREGATES:
                return None
            if over.order or set(over.partition) != set(kept.partition):
                return None
            first = first or value[0]
        if first is None:
            return None
        return LintResult(
            anchor=visible(first),
            description="Window aggregates computed for every row, then reduced to one "
            "row per group. Use GROUP BY.",
        )


_WINDOW_AGGREGATES = {
    "SUM", "COUNT", "MIN", "MAX", "AVG", "MEDIAN", "ANY_VALUE", "COUNT_IF",
    "STDDEV", "BOOLOR_AGG", "BOOLAND_AGG",
}  # fmt: skip


class Rule_SnowPerf_AG09(BaseRule):
    """``COUNT(DISTINCT a || '-' || b)`` to count combinations.

    This builds a string for every row. ``COUNT(DISTINCT a, b)`` compares the
    columns directly, and is also more accurate: joined strings can collide, as
    ``'a-' || 'b'`` and ``'a' || '-b'`` do. Both skip rows where any part is null.

    ``COUNT(DISTINCT ARRAY_CONSTRUCT(a, b))`` is slow for the same reason. It does
    count rows with a null part, so it is rewritten to ``COUNT(DISTINCT HASH(a, b))``,
    which counts them too. Two combinations can in theory share a 64-bit hash.

    Because collisions are now counted correctly, the result can change. The
    rewrite is only applied when ``snowperf_unsafe_fixes`` is on.

    **Anti-pattern**

    .. code-block:: sql

        SELECT COUNT(DISTINCT user_id || '-' || order_date) FROM orders

    **Best practice**

    .. code-block:: sql

        SELECT COUNT(DISTINCT user_id, order_date) FROM orders
    """

    name = "snowperf.count_distinct_concat"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        if context.dialect.name != "snowflake" or func_name(function) != "COUNT":
            return None
        distinct, args = func_args(function)
        if distinct and len(args) == 1:
            built = self._array(args[0])
            if built is not None:
                return self._report_array(context, built)
        parts = concat_parts(args[0]) if distinct and len(args) == 1 else None
        if not parts:
            return None
        found = []
        for part in parts:
            value = string_cast(part) or part
            if is_bare_column(value):
                found.append(unwrap(value)[0].raw)
            elif not is_literal(part):
                return None
        if len(found) < 2:
            return None
        fixes = None
        # A window COUNT(DISTINCT) accepts only one column.
        if function.get_child("over_clause"):
            return None
        if self.snowperf_unsafe_fixes:
            sql = f"COUNT(DISTINCT {', '.join(found)})"
            if function.raw.startswith("count"):
                sql = f"count(distinct {', '.join(found)})"
            fixes = replace(context, function, sql)
        return LintResult(
            anchor=visible(function),
            fixes=fixes,
            description="COUNT(DISTINCT ...) of joined strings. "
            "Count the columns directly: COUNT(DISTINCT a, b).",
        )

    @staticmethod
    def _array(segments: list[BaseSegment]) -> BaseSegment | None:
        """The ARRAY_CONSTRUCT being counted, on its own or as a result of IFF."""
        value = unwrap(segments)
        if len(value) == 1 and func_name(value[0]) == "IFF":
            args = func_args(value[0]).args
            value = unwrap(args[1]) if len(args) == 3 else []
        if len(value) != 1 or func_name(value[0]) != "ARRAY_CONSTRUCT":
            return None
        return value[0] if len(func_args(value[0]).args) > 1 else None

    def _report_array(self, context: RuleContext, built: BaseSegment) -> LintResult:
        fixes = None
        if self.snowperf_unsafe_fixes:
            inside = built.raw.partition("(")[2]
            fixes = replace(context, built, cased(built, "HASH") + "(" + inside)
        return LintResult(
            anchor=visible(built),
            fixes=fixes,
            description="COUNT(DISTINCT ...) of an array built for every row. Count "
            "HASH(a, b), or the columns directly if none of them can be null.",
        )


class Rule_SnowPerf_AG10(BaseRule):
    """List built only to test whether it contains a value.

    ``ARRAY_CONTAINS(value, ARRAY_AGG(x))`` stores every value of ``x`` to answer
    a yes or no question. ``COUNT_IF(x = value) > 0`` keeps only a count. The same
    goes for searching the output of ``LISTAGG``.

    **Anti-pattern**

    .. code-block:: sql

        SELECT user_id, ARRAY_CONTAINS('pro'::VARIANT, ARRAY_AGG(plan)) AS was_pro
        FROM subscriptions
        GROUP BY user_id

    **Best practice**

    .. code-block:: sql

        SELECT user_id, COUNT_IF(plan = 'pro') > 0 AS was_pro
        FROM subscriptions
        GROUP BY user_id
    """

    name = "snowperf.aggregate_membership"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    _lists = {
        "ARRAY_CONTAINS": (1, {"ARRAY_AGG", "ARRAY_UNIQUE_AGG"}),
        "CONTAINS": (0, {"LISTAGG"}),
    }

    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        name = func_name(function)
        if context.dialect.name != "snowflake" or name not in self._lists:
            return None
        position, builders = self._lists[name]
        args = func_args(function).args
        if len(args) != 2:
            return None
        built = unwrap(args[position])
        if len(built) != 1 or func_name(built[0]) not in builders:
            return None
        # A value that varies within the group cannot move inside COUNT_IF.
        if columns(args[1 - position]) or built[0].get_child("over_clause"):
            return None
        return LintResult(
            anchor=visible(function),
            description=f"{func_name(built[0])}(...) builds a whole list to look for "
            "one value. Use COUNT_IF(column = value) > 0.",
        )


class Rule_SnowPerf_AG11(BaseRule):
    """``ROW_NUMBER() = 1`` that only keeps what the window is grouped by.

    When the query keeps nothing but the partition keys, it does not matter which
    row comes first. ``SELECT DISTINCT`` gives the same rows without numbering and
    sorting them.

    The same goes for keeping the keys and the column that the window is sorted
    by. That is ``MIN`` or ``MAX`` with ``GROUP BY``.

    ``ORDER BY ts DESC`` puts nulls first, so the original returns null for a
    group with any null ``ts``, while ``MAX(ts)`` skips them. That one rewrite is
    only applied when ``snowperf_unsafe_fixes`` is on. The others are exact.

    **Anti-pattern**

    .. code-block:: sql

        SELECT customer_id
        FROM orders
        QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY created_at) = 1

    **Best practice**

    .. code-block:: sql

        SELECT DISTINCT customer_id
        FROM orders
    """

    name = "snowperf.first_row_of_keys"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"select_statement"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        select = context.segment
        function = keeps_first_row(select)
        qualify = select.get_child("qualify_clause")
        if context.dialect.name != "snowflake" or not function or not qualify:
            return None
        kept = window(function)
        if not kept or not kept.partition:
            return None
        if select.get_child("groupby_clause", "having_clause"):
            return None
        keys, sorted_by = set(), []
        for element in select_elements(select):
            value = unwrap(code(element)[:1])
            if len(value) != 1 or not value[0].is_type("column_reference"):
                return None
            if text(value) in kept.partition:
                keys.add(text(value))
            elif kept.order and text(value) == text(kept.order[0].value):
                sorted_by.append(value[0])
            else:
                return None
        if keys != set(kept.partition):
            return None
        anchor = visible(function)
        if not sorted_by:
            return LintResult(
                anchor=anchor,
                fixes=self._distinct(context, qualify),
                description="ROW_NUMBER() = 1 keeps only the columns it is "
                "partitioned by. Use SELECT DISTINCT.",
            )
        first = kept.order[0]
        name = "MAX" if first.descending else "MIN"
        exact = not first.nulls_first
        fixes = None
        if exact or self.snowperf_unsafe_fixes:
            fixes = self._group(context, qualify, sorted_by, name, kept.partition)
        note = "" if exact else f" {name} skips nulls, which sort first here."
        return LintResult(
            anchor=anchor,
            fixes=fixes,
            description="ROW_NUMBER() = 1 keeps only the partition and sort columns. "
            f"Use {name}(...) with GROUP BY.{note}",
        )

    @staticmethod
    def _editable(select: BaseSegment) -> bool:
        clause = select.get_child("select_clause")
        return bool(
            clause
            and not clause.get_child("select_clause_modifier")
            and not select.get_child("orderby_clause", "limit_clause")
        )

    def _distinct(
        self, context: RuleContext, qualify: BaseSegment
    ) -> list[LintFix] | None:
        select = context.segment
        clause = select.get_child("select_clause")
        if clause is None or not self._editable(select):
            return None
        removed = delete_with_space_before(select, qualify)
        word = code(clause)[0]
        return removed and [
            LintFix.create_after(word, lex(context, cased(word, " DISTINCT"))),
            *removed,
        ]

    def _group(
        self,
        context: RuleContext,
        qualify: BaseSegment,
        sorted_by: list[BaseSegment],
        name: str,
        partition: list[str],
    ) -> list[LintFix] | None:
        select = context.segment
        if not self._editable(select) or len(sorted_by) != 1:
            return None
        keys = {
            text([c]): c.raw
            for c in columns(select_elements(select))
            if c is not sorted_by[0]
        }
        group = cased(qualify, "GROUP BY ") + ", ".join(keys[k] for k in partition)
        fixes = replace(context, qualify, group)
        column = sorted_by[0]
        value = f"{cased(qualify, name)}({column.raw})"
        element = next(
            e
            for e in select_elements(select)
            if any(c is column for c in e.recursive_crawl("column_reference"))
        )
        if not element.get_child("alias_expression"):
            value += cased(qualify, " AS ") + column.raw.rpartition(".")[2]
        changed = replace(context, column, value)
        return fixes and changed and [*changed, *fixes]


class Rule_SnowPerf_AG12(BaseRule):
    """``ROW_NUMBER() = 1`` sorted by the columns it is partitioned by.

    Within a partition those columns are all the same, so the sort decides nothing
    and the query keeps an arbitrary row. ``GROUP BY`` with ``ANY_VALUE`` does that
    without numbering the rows.

    Often the real problem is that the wrong column is in ``ORDER BY``. If you need
    the latest row, sort by a date instead.

    There is no automatic fix, because only you know which row is wanted.
    ``ANY_VALUE`` can also take each column from a different row. Queries that
    select ``*`` are not reported.

    **Anti-pattern**

    .. code-block:: sql

        SELECT customer_id, region
        FROM orders
        QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY customer_id) = 1

    **Best practice**

    .. code-block:: sql

        SELECT customer_id, ANY_VALUE(region) AS region
        FROM orders
        GROUP BY customer_id
    """

    name = "snowperf.unsorted_first_row"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"select_statement"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        function = keeps_first_row(context.segment)
        kept = window(function) if function else None
        if not function or not kept or not kept.partition or not kept.order:
            return None
        if not all(text(key.value) in kept.partition for key in kept.order):
            return None
        values = [unwrap(code(e)[:1]) for e in select_elements(context.segment)]
        if any(v and v[0].is_type("wildcard_expression") for v in values):
            return None
        # AG11 has a better answer when only the keys are kept.
        if all(text(v) in kept.partition for v in values):
            return None
        return LintResult(
            anchor=visible(function),
            description="ROW_NUMBER() is sorted by its own partition keys, so it keeps "
            "an arbitrary row. Sort by another column, or use GROUP BY with ANY_VALUE.",
        )
