"""Expression, window and statement rules (EX, WN)."""

from __future__ import annotations

import re

from sqlfluff.core.parser import BaseSegment
from sqlfluff.core.rules import BaseRule, LintFix, LintResult, RuleContext
from sqlfluff.core.rules.crawlers import RootOnlyCrawler, SegmentSeekerCrawler

from sqlfluff_snowperf.guard import guard_fixes
from sqlfluff_snowperf.helpers import (
    bare_func_name,
    cased,
    code,
    columns,
    enclosing_select,
    func_args,
    func_brackets,
    func_name,
    is_bare_column,
    lex,
    replace,
    replace_run,
    select_elements,
    split_commas,
    string_value,
    templated,
    text,
    unwrap,
    visible,
)
from sqlfluff_snowperf.rules.pruning import (
    STRING_TYPES,
    is_json,
    number_cast,
    string_cast,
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

    @guard_fixes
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
            anchor=visible(seg),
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
                    anchor=visible(code(cte)[0]),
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
                anchor=visible(run[0]),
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


# String functions that turn an empty string into an empty string.
_KEEPS_EMPTY = {"TRIM", "LTRIM", "RTRIM", "REPLACE", "UPPER", "LOWER"}


class Rule_SnowPerf_EX04(BaseRule):
    """``SPLIT(...)[n]`` used to take one part of a string.

    ``SPLIT`` builds an array of every part. ``SPLIT_PART`` returns just the one
    needed. It counts from 1, not 0, and ``-1`` is the last part.

    When a part does not exist, the array gives ``NULL`` and ``SPLIT_PART`` gives an
    empty string. So the fix covers only code where that cannot matter: the first
    or last part cast to a string, and any part inside ``NULLIF(TRIM(...), '')``.
    Other positions are reported without a fix.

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

    @guard_fixes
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
        if index:
            part = int(index[1]) + 1
        elif self._is_last(after[0], function):
            part = -1
        else:
            return None
        fixes = None
        args = func_args(function).args
        if (
            parent.is_type("cast_expression")
            and part in (1, -1)
            and len(args) == 2
            and [s.raw_upper for s in after[1:-1]] == ["::"]
            and after[-1].raw_upper in _STRING
        ):
            name = cased(function, "SPLIT_PART")
            inner = ", ".join("".join(s.raw for s in a) for a in args)
            fixes = replace(context, parent, f"{name}({inner}, {part})")
        elif len(args) == 2 and self._empty_is_null(context, [function, after[0]]):
            name = cased(function, "SPLIT_PART")
            inner = ", ".join("".join(s.raw for s in a) for a in args)
            sql = f"{name}({inner}, {part})"
            fixes = replace_run(context, parent, function, after[0], sql)
        return LintResult(
            anchor=visible(function),
            fixes=fixes,
            description="SPLIT(...)[n] builds an array to return one part. "
            f"Use SPLIT_PART(..., {part}).",
        )

    @staticmethod
    def _empty_is_null(context: RuleContext, inner: list[BaseSegment]) -> bool:
        """Does ``NULLIF(TRIM(x), '')`` or similar treat missing and empty alike?"""
        is_string = False
        for around in reversed(context.parent_stack):
            if around.is_type("cast_expression"):
                value = string_cast([around])
                if value is None or [id(s) for s in value] != [id(s) for s in inner]:
                    return False
            elif func_name(around):
                args = func_args(around).args
                if not args or [id(s) for s in unwrap(args[0])] != [
                    id(s) for s in inner
                ]:
                    return False
                if func_name(around) == "NULLIF":
                    return is_string and len(args) == 2 and text(args[1]) == "''"
                if func_name(around) not in _KEEPS_EMPTY:
                    return False
            else:
                continue
            inner, is_string = [around], True
        return False

    @staticmethod
    def _is_last(accessor: BaseSegment, split: BaseSegment) -> bool:
        """Is this ``[ARRAY_SIZE(split) - 1]``, for the same split?"""
        index = unwrap(code(accessor)[1:-1])
        if len(index) != 3 or func_name(index[0]) != "ARRAY_SIZE":
            return False
        args = func_args(index[0]).args
        return (
            [s.raw for s in index[1:]] == ["-", "1"]
            and len(args) == 1
            and text(args[0]) == text([split])
        )


class Rule_SnowPerf_EX05(BaseRule):
    """Timestamp formatted as text and parsed back into a date.

    ``TO_DATE(ts)`` drops the time directly, and can prune partitions, which the
    round trip through text cannot.

    ``ts::VARCHAR::DATE`` is reported as well. It is not fixed, because the column
    may hold a number, which cannot become a date directly.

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

    @guard_fixes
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
        if self._through_text(seg, value):
            return LintResult(
                anchor=visible(seg),
                description="Column cast to text and then to a date. If it holds a "
                "date or timestamp, cast it to a date directly.",
            )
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
            anchor=visible(seg),
            fixes=replace(context, seg, f"{cased(value[0], 'TO_DATE')}({source})"),
            description="Timestamp formatted as text and parsed back into a date. "
            "Use TO_DATE(...) directly.",
        )

    @staticmethod
    def _through_text(seg: BaseSegment, value: list[BaseSegment] | None) -> bool:
        """Is this ``ts::VARCHAR::DATE``, or the same with functions?"""
        if value is None and seg.is_type("cast_expression"):
            parts = code(seg)
            if len(parts) != 5 or parts[4].raw_upper != "DATE":
                return False
            kind = parts[2].raw_upper.split("(")[0].strip()
            source = parts[:1] if kind in STRING_TYPES else None
        elif value and len(func_args(value[0]).args) < 2:
            source = string_cast(value)
        else:
            return False
        return bool(source and is_bare_column(source) and not is_json(source))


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

    @guard_fixes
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
        if self.snowperf_unsafe_fixes and not templated(context.parent_stack[-1]):
            frame = " ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"
            fixes = [LintFix.create_after(order, lex(context, cased(order, frame)))]
        return LintResult(
            anchor=visible(order),
            fixes=fixes,
            description="Window aggregate uses the default RANGE frame. If the order "
            "is unique, ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW is faster.",
        )


class Rule_SnowPerf_EX06(BaseRule):
    """Grouping by a date formatted as text.

    ``GROUP BY TO_CHAR(ts, 'YYYY-MM')`` formats every row, then compares strings.
    Group by ``DATE_TRUNC`` and format the result, which formats each group once.

    There is no automatic fix, because both the select list and the ``GROUP BY``
    have to change together.

    **Anti-pattern**

    .. code-block:: sql

        SELECT TO_CHAR(created_at, 'YYYY-MM') AS month, SUM(amount) AS total
        FROM orders
        GROUP BY TO_CHAR(created_at, 'YYYY-MM')

    **Best practice**

    .. code-block:: sql

        SELECT
            TO_CHAR(DATE_TRUNC('month', created_at), 'YYYY-MM') AS month,
            SUM(amount) AS total
        FROM orders
        GROUP BY DATE_TRUNC('month', created_at)
    """

    name = "snowperf.group_by_formatted_date"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"groupby_clause"})
    # Formats that name exactly one period. 'MM' alone would mix years.
    _styles = {
        "YYYY-MM-DD": "day",
        "YYYYMMDD": "day",
        "YYYY-MM": "month",
        "YYYYMM": "month",
        "YYYY": "year",
    }

    def _eval(self, context: RuleContext) -> LintResult | None:
        select = context.parent_stack[-1] if context.parent_stack else None
        if context.dialect.name != "snowflake" or select is None:
            return None
        elements = [code(e) for e in select_elements(select)]
        keys = split_commas(code(context.segment)[2:])
        if [text(k) for k in keys] == ["ALL"]:
            keys = [e[:1] for e in elements]
        for key in keys:
            value = unwrap(key)
            name = text(value)
            if name.isdigit() and 0 < int(name) <= len(elements):
                value = unwrap(elements[int(name) - 1][:1])
            elif is_bare_column(value):
                named = [
                    e
                    for e in elements
                    if e[-1].is_type("alias_expression")
                    and code(e[-1])[-1].raw_upper == name
                ]
                value = unwrap(named[0][:1]) if named else value
            unit = self._unit(value)
            if unit:
                return LintResult(
                    anchor=visible(key[0]),
                    description="Grouping by a formatted date formats every row. "
                    f"Group by DATE_TRUNC('{unit}', ...) and format the result.",
                )
        return None

    def _unit(self, value: list[BaseSegment]) -> str | None:
        value = number_cast(value) or value
        if len(value) != 1 or func_name(value[0]) not in {"TO_CHAR", "TO_VARCHAR"}:
            return None
        args = func_args(value[0]).args
        if len(args) != 2 or not is_bare_column(args[0]):
            return None
        return self._styles.get((string_value(args[1]) or "").upper())


class Rule_SnowPerf_EX07(BaseRule):
    """Regular expression used for a plain replace, split or count.

    ``REGEXP_REPLACE(x, '-', '_')`` runs the regular expression engine to do what
    ``REPLACE`` does directly. The fix covers patterns with no special characters.

    Two others are reported without a fix. ``REGEXP_SUBSTR(x, '[^,]+', 1, 2)``
    does the job of ``SPLIT_PART(x, ',', 2)``, but they treat missing and empty
    parts differently. ``REGEXP_COUNT(x, ',')`` can be written as
    ``LENGTH(x) - LENGTH(REPLACE(x, ','))``.

    **Anti-pattern**

    .. code-block:: sql

        SELECT REGEXP_REPLACE(phone, '-', '') AS phone FROM users

    **Best practice**

    .. code-block:: sql

        SELECT REPLACE(phone, '-', '') AS phone FROM users
    """

    name = "snowperf.plain_regex_function"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        name = func_name(function)
        if context.dialect.name != "snowflake" or not name.startswith("REGEXP_"):
            return None
        args = func_args(function).args
        pattern = string_value(args[1]) if len(args) > 1 else None
        if not pattern:
            return None
        plain = re.fullmatch(r"[\w \-,:;/@#%&=<>!~\"]+", pattern)
        fixes = None
        if name == "REGEXP_REPLACE" and plain and len(args) in (2, 3):
            if len(args) == 3 and string_value(args[2]) is None:
                return None
            use = "REPLACE"
            bracketed = func_brackets(function)
            assert bracketed
            fixes = replace(context, function, cased(function, use) + bracketed.raw)
        elif name == "REGEXP_COUNT" and plain and len(args) == 2 and len(pattern) == 1:
            use = "LENGTH and REPLACE"
        elif name == "REGEXP_SUBSTR" and re.fullmatch(r"\[\^[^\]]\][+*]", pattern):
            use = "SPLIT_PART"
        else:
            return None
        return LintResult(
            anchor=visible(function),
            fixes=fixes,
            description=f"{name} with a plain pattern runs the regular expression "
            f"engine. Use {use}.",
        )


class Rule_SnowPerf_EX08(BaseRule):
    """Column changed to one case so that ``LIKE`` ignores case.

    ``ILIKE`` compares without changing the text first, and is about 1.4 times as
    fast. Neither form prunes partitions. ``LIKE ALL`` is not reported, because
    Snowflake has no ``ILIKE ALL``.

    ``LOWER(x) LIKE '%Error%'`` is reported as a mistake. Text in lower case never
    contains the ``E``, so the pattern cannot match. It is not fixed, because that
    would change the results.

    The two forms can differ on a few characters outside ASCII. ``ILIKE '%s%'``
    matches the old long s (U+017F), which ``LOWER`` leaves alone. ``LOWER`` turns
    a Turkish dotted capital I into two characters, and ``UPPER`` turns the German
    sharp s into ``SS``. The rewrite is therefore only applied when
    ``snowperf_unsafe_fixes`` is on. Patterns with an ``ESCAPE``, a backslash or
    characters outside ASCII are reported only.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM logs WHERE LOWER(message) LIKE '%timeout%'

    **Best practice**

    .. code-block:: sql

        SELECT * FROM logs WHERE message ILIKE '%timeout%'
    """

    name = "snowperf.case_insensitive_like"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"keyword"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        like = context.segment
        if context.dialect.name != "snowflake" or like.raw_upper != "LIKE":
            return None
        parent = context.parent_stack[-1]
        segs = code(parent)
        at = next((n for n, s in enumerate(segs) if s is like), 0)
        negated = at > 0 and segs[at - 1].raw_upper == "NOT"
        first = at - 1 - negated
        function = segs[first] if first >= 0 else None
        name = func_name(function)
        if function is None or name not in {"LOWER", "UPPER"}:
            return None
        # Skip operands that are only part of an expression.
        if first and segs[first - 1].raw_upper not in {"AND", "OR", "NOT"}:
            return None
        args = func_args(function).args
        if len(args) != 1 or "COLLATE" in function.raw_upper:
            return None

        any_of = at + 1 < len(segs) and segs[at + 1].raw_upper == "ANY"
        last = at + 1 + any_of
        if last >= len(segs) or (any_of and negated):
            return None
        after = segs[last + 1].raw_upper if last + 1 < len(segs) else "AND"
        if after not in {"AND", "OR", "ESCAPE"}:
            return None
        patterns = [[segs[last]]]
        if any_of:
            patterns = split_commas(code(segs[last])[1:-1])
        patterns = [unwrap(p) for p in patterns]
        if not patterns or not all(
            len(p) == 1 and p[0].is_type("quoted_literal") for p in patterns
        ):
            return None

        values = [string_value(p) for p in patterns]
        wrong = "[A-Z]" if name == "LOWER" else "[a-z]"
        for pattern, value in zip(patterns, values, strict=True):
            if not re.search(wrong, pattern[0].raw):
                continue
            # An escape such as \n is not a letter, and a template can vary.
            if value is None or after == "ESCAPE" or templated(pattern[0]):
                return None
            return LintResult(
                anchor=visible(function),
                description=f"{name}(...) never matches the pattern {pattern[0].raw}, "
                f"which is not all {name.lower()} case. Use ILIKE to ignore case.",
            )

        fixes = None
        if (
            self.snowperf_unsafe_fixes
            and after != "ESCAPE"
            and all(v is not None and v.isascii() for v in values)
            and not self._is_reused(context, function)
        ):
            parts = args[0]
            if len(parts) == 1 and parts[0].is_type("expression"):
                parts = code(parts[0])
            operand = "".join(s.raw for s in args[0])
            if any(
                s.is_type("binary_operator", "comparison_operator", "keyword")
                for s in parts
            ):
                operand = f"({operand})"
            siblings = list(parent.segments)
            start = next(n for n, s in enumerate(siblings) if s is function)
            stop = next(n for n, s in enumerate(siblings) if s is segs[last])
            rest = "".join(
                cased(like, "ILIKE") if s is like else s.raw
                for s in siblings[start + 1 : stop + 1]
            )
            fixes = replace_run(context, parent, function, segs[last], operand + rest)
        return LintResult(
            anchor=visible(function),
            fixes=fixes,
            description=f"{name}(...) with LIKE changes the case of every row first. "
            "Use ILIKE on the value itself.",
        )

    @staticmethod
    def _is_reused(context: RuleContext, function: BaseSegment) -> bool:
        """Does the query need this exact call, because it groups or sorts by it?"""
        select = enclosing_select(context.parent_stack)
        if select is None:
            return False
        inside = context.parent_stack[context.parent_stack.index(select) + 1 :]
        if any(p.is_type("where_clause", "from_clause") for p in inside):
            return False
        if any(p.is_type("orderby_clause") for p in inside):
            return True
        group = select.get_child("groupby_clause")
        keys = split_commas(code(group)[2:]) if group else []
        return text([function]) in {text(unwrap(k)) for k in keys}
