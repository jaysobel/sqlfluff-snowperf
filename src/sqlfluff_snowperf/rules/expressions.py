"""Expression, window and statement rules (EX, WN)."""

from __future__ import annotations

import re

from sqlfluff.core.parser import BaseSegment
from sqlfluff.core.rules import BaseRule, LintFix, LintResult, RuleContext
from sqlfluff.core.rules.crawlers import RootOnlyCrawler, SegmentSeekerCrawler

from sqlfluff_snowperf.helpers import (
    bare_func_name,
    cased,
    code,
    columns,
    func_args,
    func_name,
    lex,
    replace,
    string_value,
    templated,
    text,
    unwrap,
)

GROUPS = ("all", "snowperf", "snowperf.expressions")
# SYSDATE() is left out. It is in UTC, so CURRENT_DATE() can be a different day.
_NOW = {"CURRENT_TIMESTAMP", "GETDATE", "LOCALTIMESTAMP", "SYSTIMESTAMP"}


def date_cast(segment: BaseSegment) -> list[BaseSegment] | None:
    """The value being turned into a date by a cast, ``TO_DATE`` or ``DATE``."""
    if segment.is_type("cast_expression"):
        segs = code(segment)
        if len(segs) == 3 and segs[2].raw_upper == "DATE":
            return [segs[0]]
        return None
    name = func_name(segment)
    if name in {"TO_DATE", "DATE"}:
        args = func_args(segment).args
        return unwrap(args[0]) if len(args) == 1 else None
    if name == "CAST":
        args = func_args(segment).args
        if len(args) == 1 and len(args[0]) == 3 and args[0][2].raw_upper == "DATE":
            return unwrap([args[0][0]])
    return None


class Rule_SnowPerf_EX01(BaseRule):
    """Current timestamp cut down to a date.

    Snowflake can return a stored result when the same query runs again and the
    data has not changed. ``CURRENT_TIMESTAMP`` turns that off, even when only the
    date is used. ``CURRENT_DATE`` keeps it, and gives the same date.

    This helps repeated ``SELECT`` queries, such as those behind dashboards. It
    makes no difference to a query that creates a table.

    ``DATE_TRUNC('day', CURRENT_TIMESTAMP())`` is reported without a fix, because
    it returns a timestamp rather than a date.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM orders WHERE order_date = CURRENT_TIMESTAMP()::DATE

    **Best practice**

    .. code-block:: sql

        SELECT * FROM orders WHERE order_date = CURRENT_DATE()
    """

    name = "snowperf.current_date"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"function", "cast_expression"})
    is_fix_compatible = True
    _coarse = {"DAY", "WEEK", "MONTH", "QUARTER", "YEAR"}

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        seg = context.segment
        fixes = None
        value = date_cast(seg)
        if value and len(value) == 1 and bare_func_name(value[0]) in _NOW:
            fixes = replace(context, seg, cased(value[0], "CURRENT_DATE()"))
        elif func_name(seg) == "DATE_TRUNC":
            args = func_args(seg).args
            if len(args) != 2 or text(args[0]).strip("'").upper() not in self._coarse:
                return None
            now = unwrap(args[1])
            if len(now) != 1 or bare_func_name(now[0]) not in _NOW:
                return None
        else:
            return None
        return LintResult(
            anchor=seg,
            fixes=fixes,
            description="CURRENT_TIMESTAMP reduced to a date stops Snowflake from "
            "reusing stored results. Use CURRENT_DATE().",
        )


class Rule_SnowPerf_EX02(BaseRule):
    """Recursive CTE used to generate a series.

    A recursive CTE produces a number or date series one step at a time.
    ``GENERATOR`` produces all the rows at once. ``ROW_NUMBER`` is needed because
    ``SEQ4()`` may leave gaps.

    **Anti-pattern**

    .. code-block:: sql

        WITH RECURSIVE days AS (
            SELECT '2024-01-01'::DATE AS day
            UNION ALL
            SELECT DATEADD('day', 1, day) FROM days WHERE day < '2024-12-31'
        )

        SELECT day FROM days

    **Best practice**

    .. code-block:: sql

        SELECT
            DATEADD(
                'day', ROW_NUMBER() OVER (ORDER BY SEQ4()) - 1, '2024-01-01'::DATE
            ) AS day
        FROM TABLE(GENERATOR(ROWCOUNT => 366))
    """

    name = "snowperf.recursive_series"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"common_table_expression"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        cte = context.segment
        name = code(cte)[0].raw_upper
        union = next(cte.recursive_crawl("set_expression"), None)
        for select in union.get_children("select_statement") if union else []:
            source = select.get_child("from_clause")
            if not source or next(source.recursive_crawl("join_clause"), None):
                continue
            tables = list(source.recursive_crawl("table_reference"))
            if [t.raw_upper for t in tables] != [name]:
                continue
            clause = select.get_child("select_clause")
            if clause and self._steps(clause):
                return LintResult(
                    anchor=code(cte)[0],
                    description="Recursive CTE generates a series one row at a time. "
                    "Use TABLE(GENERATOR(ROWCOUNT => n)).",
                )
        return None

    @staticmethod
    def _steps(clause: BaseSegment) -> bool:
        """Does every column just add a constant to, or repeat, the last row?"""
        stepped = False
        for element in clause.get_children("select_clause_element"):
            value = unwrap(code(element)[:1])
            if len(value) == 1 and func_name(value[0]) in {"DATEADD", "TIMESTAMPADD"}:
                stepped = True
            elif len(value) == 3 and value[1].raw in "+-" and columns(value):
                if not (value[0].is_type("literal") or value[2].is_type("literal")):
                    return False
                stepped = True
            elif len(value) != 1 or not value[0].is_type("column_reference", "literal"):
                return False
        return stepped


class Rule_SnowPerf_EX03(BaseRule):
    """Several single-row ``INSERT`` statements in a row.

    Every ``INSERT`` is a separate transaction that writes at least one new
    micro-partition. One statement with many rows does the work once and leaves
    fewer small files. Set the shortest run to report with
    ``snowperf_insert_run_length``.

    **Anti-pattern**

    .. code-block:: sql

        INSERT INTO colors (id, name) VALUES (1, 'red');
        INSERT INTO colors (id, name) VALUES (2, 'green');
        INSERT INTO colors (id, name) VALUES (3, 'blue');

    **Best practice**

    .. code-block:: sql

        INSERT INTO colors (id, name) VALUES
        (1, 'red'),
        (2, 'green'),
        (3, 'blue');
    """

    name = "snowperf.single_row_inserts"
    groups = GROUPS
    config_keywords = ["snowperf_insert_run_length"]
    snowperf_insert_run_length: int
    crawl_behaviour = RootOnlyCrawler()

    def _eval(self, context: RuleContext) -> list[LintResult] | None:
        if context.dialect.name != "snowflake":
            return None
        runs: list[tuple[str, list[BaseSegment]]] = [("", [])]
        for statement in context.segment.recursive_crawl(
            "statement", recurse_into=False
        ):
            insert = statement.get_child("insert_statement")
            target = self._target(insert) if insert else ""
            if target and insert and target == runs[-1][0]:
                runs[-1][1].append(insert)
            else:
                runs.append((target, [insert] if target and insert else []))
        return [
            LintResult(
                anchor=run[0],
                description=f"{len(run)} single-row INSERTs in a row. "
                "Combine them into one INSERT with several rows.",
            )
            for _, run in runs
            if len(run) >= int(self.snowperf_insert_run_length)
        ]

    @staticmethod
    def _target(insert: BaseSegment) -> str:
        """Table and columns of a one-row INSERT, or an empty string."""
        values = insert.get_child("values_clause")
        if not values or len(values.get_children("bracketed")) != 1:
            return ""
        return text(s for s in code(insert) if s is not values)


_STRING = {"VARCHAR", "STRING", "TEXT"}


class Rule_SnowPerf_EX04(BaseRule):
    """``SPLIT(...)[n]`` used to take one part of a string.

    ``SPLIT`` builds an array of every part. ``SPLIT_PART`` returns just the one
    needed. It counts from 1, not 0.

    The fix covers ``[0]`` cast to a string. Later positions are reported only:
    when the part does not exist, the array gives ``NULL`` and ``SPLIT_PART``
    gives an empty string.

    **Anti-pattern**

    .. code-block:: sql

        SELECT SPLIT(email, '@')[0]::VARCHAR AS local_part FROM users

    **Best practice**

    .. code-block:: sql

        SELECT SPLIT_PART(email, '@', 1) AS local_part FROM users
    """

    name = "snowperf.split_part"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    is_fix_compatible = True

    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        if context.dialect.name != "snowflake" or func_name(function) != "SPLIT":
            return None
        parent = context.parent_stack[-1]
        siblings = code(parent)
        i = next(n for n, s in enumerate(siblings) if s is function)
        after = siblings[i + 1 :]
        if not after or not after[0].is_type("array_accessor"):
            return None
        index = re.fullmatch(r"\[\s*(\d+)\s*\]", after[0].raw)
        if not index:
            return None
        fixes = None
        args = func_args(function).args
        if (
            parent.is_type("cast_expression")
            and index[1] == "0"
            and len(args) == 2
            and [s.raw_upper for s in after[1:-1]] == ["::"]
            and after[-1].raw_upper in _STRING
        ):
            name = cased(function, "SPLIT_PART")
            inner = ", ".join("".join(s.raw for s in a) for a in args)
            fixes = replace(context, parent, f"{name}({inner}, 1)")
        return LintResult(
            anchor=function,
            fixes=fixes,
            description="SPLIT(...)[n] builds an array to return one part. "
            f"Use SPLIT_PART(..., {int(index[1]) + 1}).",
        )


class Rule_SnowPerf_EX05(BaseRule):
    """Timestamp formatted as text and parsed back into a date.

    ``TO_DATE(ts)`` drops the time directly, and can prune partitions, which the
    round trip through text cannot.

    **Anti-pattern**

    .. code-block:: sql

        SELECT TO_DATE(TO_CHAR(created_at, 'YYYY-MM-DD')) AS day FROM events

    **Best practice**

    .. code-block:: sql

        SELECT TO_DATE(created_at) AS day FROM events
    """

    name = "snowperf.date_round_trip"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"function", "cast_expression"})
    is_fix_compatible = True

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        seg = context.segment
        style = "YYYY-MM-DD"
        value = date_cast(seg)
        if value is None and func_name(seg) == "TO_DATE":
            args = func_args(seg).args
            if len(args) == 2 and string_value(args[1]):
                value, style = unwrap(args[0]), (string_value(args[1]) or "").upper()
        if not value or func_name(value[0]) not in {"TO_CHAR", "TO_VARCHAR"}:
            return None
        inner = func_args(value[0]).args
        if len(value) != 1 or len(inner) != 2:
            return None
        if (string_value(inner[1]) or "").upper() != style:
            return None
        if style not in {"YYYY-MM-DD", "YYYYMMDD"}:
            return None
        source = "".join(s.raw for s in inner[0])
        return LintResult(
            anchor=seg,
            fixes=replace(context, seg, f"{cased(value[0], 'TO_DATE')}({source})"),
            description="Timestamp formatted as text and parsed back into a date. "
            "Use TO_DATE(...) directly.",
        )


class Rule_SnowPerf_WN01(BaseRule):
    """Running total that relies on the default window frame.

    With ``ORDER BY`` and no frame, an aggregate uses ``RANGE BETWEEN UNBOUNDED
    PRECEDING AND CURRENT ROW``, which has to look for ties. The ``ROWS`` version
    is about twice as fast.

    The two give the same result only when the ``ORDER BY`` values are unique
    within each partition. With ties, ``RANGE`` gives tied rows the same total.
    The rewrite is therefore only applied when ``snowperf_unsafe_fixes`` is on.

    **Anti-pattern**

    .. code-block:: sql

        SELECT SUM(amount) OVER (PARTITION BY user_id ORDER BY created_at) AS total
        FROM orders

    **Best practice**

    .. code-block:: sql

        SELECT
            SUM(amount) OVER (
                PARTITION BY user_id ORDER BY created_at
                ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            ) AS total
        FROM orders
    """

    name = "snowperf.default_window_frame"
    groups = ("all", "snowperf", "snowperf.windows")
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"window_specification"})
    is_fix_compatible = True
    _aggregates = {"SUM", "COUNT", "AVG", "MIN", "MAX", "COUNT_IF"}

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        window = context.segment
        function = next(
            (p for p in reversed(context.parent_stack) if p.is_type("function")), None
        )
        order = window.get_child("orderby_clause")
        if func_name(function) not in self._aggregates or not order:
            return None
        if window.get_child("frame_clause"):
            return None
        fixes = None
        if self.snowperf_unsafe_fixes and not templated(window):
            frame = " ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"
            fixes = [LintFix.create_after(order, lex(context, cased(order, frame)))]
        return LintResult(
            anchor=order,
            fixes=fixes,
            description="Window aggregate uses the default RANGE frame. If the order "
            "is unique, ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW is faster.",
        )
