"""Join rules (JN)."""

from __future__ import annotations

import re

from sqlfluff.core.parser import BaseSegment
from sqlfluff.core.rules import BaseRule, LintResult, RuleContext
from sqlfluff.core.rules.crawlers import SegmentSeekerCrawler

from sqlfluff_snowperf.guard import guard_fixes
from sqlfluff_snowperf.helpers import (
    FLIP,
    OrderKey,
    code,
    column_name,
    columns,
    comparison,
    concat_parts,
    enclosing_select,
    filter_expression,
    func_args,
    func_name,
    is_bare_column,
    keeps_first_row,
    qualifier,
    replace_run,
    select_elements,
    single_row_ctes,
    sources,
    split_boolean,
    text,
    unwrap,
    visible,
    window,
)
from sqlfluff_snowperf.rules.pruning import is_json, string_cast

GROUPS = ("all", "snowperf", "snowperf.joins")

_PERIOD = r"(DATE|DAY|WEEK|MONTH|QUARTER|YEAR|PERIOD|HOUR)S?"
_CALENDAR = re.compile(
    rf".*(CALENDAR|SPINE).*|.*_(DATES|DAYS|WEEKS|MONTHS|QUARTERS|YEARS)|((ALL|DIM|FISCAL|REPORTING|D)_)*{_PERIOD}"
    r"(_(DIM|RANGE|SERIES|SEQUENCE|LIST))?"
)


def _links_tables(left: list[BaseSegment], right: list[BaseSegment]) -> bool:
    """Do two operands draw on different tables, as far as we can tell?"""
    a, b = columns(left), columns(right)
    if not a or not b:
        return False
    names_a, names_b = {qualifier(c) for c in a}, {qualifier(c) for c in b}
    return "" in names_a | names_b or not names_a & names_b


def equality_key(test: list[BaseSegment]) -> str | None:
    """Identify a test that Snowflake can use as a hash join key."""
    segs = unwrap(test)
    compared = comparison(segs)
    if compared:
        if compared.op == "=" and _links_tables(compared.left, compared.right):
            return "=".join(sorted([text(compared.left), text(compared.right)]))
        return None
    if len(segs) == 1 and func_name(segs[0]) == "EQUAL_NULL":
        args = func_args(segs[0]).args
        if len(args) == 2 and _links_tables(*args):
            return "=".join(sorted(text(a) for a in args))
    words = [s.raw_upper for s in segs]
    if words[1:-1] == ["IS", "NOT", "DISTINCT", "FROM"] and _links_tables(
        [segs[0]], [segs[-1]]
    ):
        return "=".join(sorted([text([segs[0]]), text([segs[-1]])]))
    return None


def _keys(segments: list[BaseSegment]) -> set[str]:
    """Join keys that must hold for a condition to be true."""
    found: set[str] = set()
    for conjunct in split_boolean(segments, "AND"):
        key = equality_key(conjunct)
        if key:
            found.add(key)
            continue
        branches = split_boolean(conjunct, "OR")
        if len(branches) > 1:
            if _null_safe(branches):
                found.add(text(conjunct))
            else:
                found |= set.intersection(*(_keys(b) for b in branches))
    return found


def _null_safe(branches: list[list[BaseSegment]]) -> bool:
    """Recognise ``a = b OR (a IS NULL AND b IS NULL)``."""
    if len(branches) != 2:
        return False
    for equal, nulls in (branches, branches[::-1]):
        key = equality_key(equal)
        if (
            key
            and "=".join(
                sorted(
                    text(n)[: -len(" IS NULL")]
                    for n in split_boolean(nulls, "AND")
                    if text(n).endswith(" IS NULL")
                )
            )
            == key
        ):
            return True
    return False


def _either_or(segments: list[BaseSegment]) -> bool:
    """Is some required part an OR in which every branch has a join key?"""
    for conjunct in split_boolean(segments, "AND"):
        branches = split_boolean(conjunct, "OR")
        if len(branches) > 1 and all(_keys(b) for b in branches):
            return True
    return False


def column_list(test: list[BaseSegment]) -> tuple[list[BaseSegment], list] | None:
    """Read ``a.x IN (b.y, b.z)``, where the list holds columns."""
    segs = unwrap(test)
    if len(segs) < 3 or segs[-2].raw_upper != "IN" or segs[-3].raw_upper == "NOT":
        return None
    if not segs[-1].is_type("bracketed"):
        return None
    items: list[list[BaseSegment]] = [[]]
    for seg in code(segs[-1])[1:-1]:
        if seg.is_type("select_statement", "set_expression", "with_compound_statement"):
            return None
        if seg.is_type("comma"):
            items.append([])
        else:
            items[-1].append(seg)
    if len(items) == 1 and len(unwrap(items[0])) == 1:
        if next(items[0][0].recursive_crawl("select_statement"), None):
            return None
    if len(items) < 2 or not all(columns(i) for i in items):
        return None
    if not all(_links_tables(segs[:-2], i) for i in items):
        return None
    return segs[:-2], items


def _condition(join: BaseSegment) -> BaseSegment | None:
    on = join.get_child("join_on_condition")
    return on.get_child("expression", "bracketed") if on else None


def _words(join: BaseSegment) -> set[str]:
    return {s.raw_upper for s in join.get_children("keyword")}


def _is_outer(join: BaseSegment) -> bool:
    """Must unmatched rows be kept? True of a MERGE that inserts them."""
    if join.is_type("merge_statement"):
        return "NOT MATCHED" in " ".join(join.raw_upper.split())
    return bool(_words(join) & {"LEFT", "RIGHT", "FULL"})


class Rule_SnowPerf_JN01(BaseRule):
    """Outer join on an ``OR`` of different keys.

    Snowflake can split an ``OR`` of equalities into separate hash joins for an
    inner join, but not for an outer join. There it compares every pair of rows.
    Join once per key and combine the results, for example with ``COALESCE``.
    ``MERGE`` with ``WHEN NOT MATCHED`` behaves the same way.

    The two forms can return different rows when both keys match but point to
    different customers, so check which one you want.

    An ``OR`` whose branches all share a key is fine, and so is
    ``a = b OR (a IS NULL AND b IS NULL)``. Neither is reported.

    **Anti-pattern**

    .. code-block:: sql

        SELECT o.order_id, c.name
        FROM orders AS o
        LEFT JOIN customers AS c
            ON o.customer_id = c.customer_id OR o.email = c.email

    **Best practice**

    .. code-block:: sql

        SELECT o.order_id, COALESCE(c1.name, c2.name) AS name
        FROM orders AS o
        LEFT JOIN customers AS c1 ON o.customer_id = c1.customer_id
        LEFT JOIN customers AS c2 ON o.email = c2.email
    """

    name = "snowperf.outer_join_or"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"join_clause", "merge_statement"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        condition = _condition(context.segment)
        if context.dialect.name != "snowflake" or condition is None:
            return None
        if not _is_outer(context.segment):
            return None
        if _keys([condition]) or not _either_or([condition]):
            return None
        return LintResult(
            anchor=visible(condition),
            description="Outer join on an OR of different keys compares every pair of "
            "rows. Join once per key and combine the results.",
        )


class Rule_SnowPerf_JN02(BaseRule):
    """Join with no equality between the two tables.

    Without an equality, Snowflake has no key to hash on and compares every pair
    of rows. Add an equality, even a coarse one such as a date bucket. For
    "latest row before this time", use ``ASOF JOIN``.

    Conditions that only mention one table are not reported, since they are
    usually a deliberate way to attach a single row. Nor is a lone ``<>``, which
    asks for every pair by definition. These are left alone too, as there is
    usually nothing better to write:

    * joins to a calendar, recognised by a name such as ``dim_date``, ``months``
      or ``calendar_spine``
    * joins to a CTE that returns a single row
    * tests on places, such as ``ST_CONTAINS``, which Snowflake speeds up itself

    **Anti-pattern**

    .. code-block:: sql

        SELECT e.event_id, s.session_id
        FROM events AS e
        INNER JOIN sessions AS s
            ON e.created_at BETWEEN s.started_at AND s.ended_at

    **Best practice**

    .. code-block:: sql

        SELECT e.event_id, s.session_id
        FROM events AS e
        INNER JOIN sessions AS s
            ON
                e.user_id = s.user_id
                AND e.created_at BETWEEN s.started_at AND s.ended_at
    """

    name = "snowperf.join_without_equality"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"join_clause", "merge_statement"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        join = context.segment
        condition = _condition(join)
        if context.dialect.name != "snowflake" or condition is None:
            return None
        if "ASOF" in _words(join) or "LATERAL" in join.raw_upper.split():
            return None
        if _keys([condition]) or _either_or([condition]):
            return None
        tests = split_boolean([condition], "AND")
        # JN03 reports these, with a fix.
        if any(column_list(t) for t in tests):
            return None
        if any(self._escapes(t) for t in tests):
            return LintResult(
                anchor=visible(condition),
                description="The join key can be bypassed by an OR, so every pair of "
                "rows is compared. Join on the key, and add the other rows "
                "with UNION ALL.",
            )
        # `a.id <> b.id` on its own asks for every pair, so there is no key to add.
        if all(self._is_unequal(t) for t in tests):
            return None
        # An equality in a form not understood here, such as one with COLLATE.
        if any(s.raw == "=" and len(columns(t)) > 1 for t in tests for s in unwrap(t)):
            return None
        tables = {qualifier(c) for c in columns([condition])} - {""}
        if len(tables) < 2:
            return None
        if not _is_outer(join) and self._keyed_in_where(context):
            return None
        if self._has_no_better_form(context, condition, tables):
            return None
        return LintResult(
            anchor=visible(condition),
            description="Join has no equality between the tables, so every pair of "
            "rows is compared. Add an equality condition, or consider ASOF JOIN.",
        )

    @staticmethod
    def _has_no_better_form(
        context: RuleContext, condition: BaseSegment, tables: set[str]
    ) -> bool:
        """Is this a calendar, a single row, or a test on places?"""
        functions = condition.recursive_crawl("function")
        if any(func_name(f).startswith("ST_") for f in functions):
            return True
        select = enclosing_select(context.parent_stack)
        joined = [s for s in sources(select) if s.alias in tables] if select else []
        single = single_row_ctes(context.parent_stack[0])
        return any(
            s.name in single
            or _CALENDAR.fullmatch(s.name.rpartition(".")[2].strip('"'))
            for s in joined
        )

    @staticmethod
    def _escapes(test: list[BaseSegment]) -> bool:
        """Is this a join key OR something that does not compare the tables?"""
        branches = split_boolean(test, "OR")
        others = [b for b in branches if not _keys(b)]
        return 0 < len(others) < len(branches) and all(
            len({qualifier(c) for c in columns(b)} - {""}) == 1 for b in others
        )

    @staticmethod
    def _is_unequal(test: list[BaseSegment]) -> bool:
        segs = unwrap(test)
        if [s.raw_upper for s in segs[1:-1]] == ["IS", "DISTINCT", "FROM"]:
            return True
        return any(s.raw in {"!=", "<>"} for s in segs)

    @staticmethod
    def _keyed_in_where(context: RuleContext) -> bool:
        """An inner join may keep its equality in WHERE instead."""
        for parent in reversed(context.parent_stack):
            if parent.is_type("select_statement"):
                where = parent.get_child("where_clause")
                expression = where.get_child("expression") if where else None
                return bool(expression and _keys([expression]))
        return False


class Rule_SnowPerf_JN03(BaseRule):
    """Join on ``IN`` with a list of columns.

    ``a.id IN (b.id, b.old_id)`` means the same as
    ``a.id = b.id OR a.id = b.old_id``, but Snowflake plans them differently. In
    an inner join the ``OR`` form becomes hash joins, while the ``IN`` form
    compares every pair of rows.

    ``IN`` first converts the whole list to one type, so the results can differ if
    the columns in it have different types. The rewrite is therefore only applied
    when ``snowperf_unsafe_fixes`` is on. Outer joins are never rewritten, because
    there both forms are slow.

    **Anti-pattern**

    .. code-block:: sql

        SELECT o.order_id, c.name
        FROM orders AS o
        INNER JOIN customers AS c
            ON o.customer_id IN (c.customer_id, c.legacy_id)

    **Best practice**

    .. code-block:: sql

        SELECT o.order_id, c.name
        FROM orders AS o
        INNER JOIN customers AS c
            ON (o.customer_id = c.customer_id OR o.customer_id = c.legacy_id)
    """

    name = "snowperf.join_in_columns"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"join_clause", "merge_statement"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        condition = _condition(context.segment)
        if context.dialect.name != "snowflake" or condition is None:
            return None
        if _keys([condition]):
            return None
        tests = split_boolean([condition], "AND")
        for test in tests:
            found = column_list(test)
            if not found:
                continue
            fixes = None
            if self.snowperf_unsafe_fixes and not _is_outer(context.segment):
                fixes = self._fixes(context, test, *found)
            return LintResult(
                anchor=visible(unwrap(test)[-1]),
                fixes=fixes,
                description="Join on IN (column, column) compares every pair of rows. "
                "Write it as an OR of equalities.",
            )
        return None

    @staticmethod
    def _fixes(context, test, value, items):
        if len(value) != 1 or any(len(item) != 1 for item in items):
            return None
        segs = unwrap(test)
        joiner = " or " if segs[-2].raw.islower() else " OR "
        sql = joiner.join(f"{value[0].raw} = {item[0].raw}" for item in items)
        return replace_run(context, context.segment, value[0], segs[-1], f"({sql})")


class Rule_SnowPerf_JN04(BaseRule):
    """Join keys converted to strings.

    Casting a key to ``VARCHAR`` makes the hash join compare strings, and hides
    the key from join filtering. If both sides already share a type, remove the
    casts. If they do not, fix the type once in the staging layer.

    **Anti-pattern**

    .. code-block:: sql

        SELECT o.order_id
        FROM orders AS o
        INNER JOIN customers AS c
            ON o.customer_id::VARCHAR = c.customer_id::VARCHAR

    **Best practice**

    .. code-block:: sql

        SELECT o.order_id
        FROM orders AS o
        INNER JOIN customers AS c ON o.customer_id = c.customer_id
    """

    name = "snowperf.join_key_cast"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"join_clause", "merge_statement"})

    def _eval(self, context: RuleContext) -> list[LintResult] | None:
        condition = _condition(context.segment)
        if context.dialect.name != "snowflake" or condition is None:
            return None
        results = []
        for test in split_boolean([condition], "AND"):
            compared = comparison(test)
            if not compared or not equality_key(test):
                continue
            for side in (compared.left, compared.right):
                value = string_cast(side)
                if value and is_bare_column(value) and not is_json(value):
                    results.append(
                        LintResult(
                            anchor=visible(side[0]),
                            description="Join key converted to a string. Join on the "
                            "original type, or align the types upstream.",
                        )
                    )
                    break
        return results


class Rule_SnowPerf_JN05(BaseRule):
    """Join on columns glued together with ``||`` or ``CONCAT``.

    Snowflake has to build and compare a string for every row. Separate
    equalities compare the original columns, and can prune partitions.

    The rewrite is only applied when ``snowperf_unsafe_fixes`` is on. Joined
    strings can collide, so ``'a-' || 'b'`` matches ``'a' || '-b'`` and the separate
    columns do not. The columns must also have matching types.

    **Anti-pattern**

    .. code-block:: sql

        SELECT o.order_id, s.shipped_at
        FROM orders AS o
        INNER JOIN shipments AS s
            ON o.region || '-' || o.order_id = s.region || '-' || s.order_id

    **Best practice**

    .. code-block:: sql

        SELECT o.order_id, s.shipped_at
        FROM orders AS o
        INNER JOIN shipments AS s
            ON o.region = s.region AND o.order_id = s.order_id
    """

    name = "snowperf.join_concat"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"join_clause", "merge_statement"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> list[LintResult] | None:
        condition = _condition(context.segment)
        if context.dialect.name != "snowflake" or condition is None:
            return None
        results = []
        for test in split_boolean([condition], "AND"):
            compared = comparison(test)
            if not compared or not equality_key(test):
                continue
            pairs = self._pairs(compared.left, compared.right)
            if not pairs:
                continue
            fixes = None
            if self.snowperf_unsafe_fixes:
                segs = unwrap(test)
                word = " and " if compared.left[0].raw.islower() else " AND "
                sql = word.join(f"{a} = {b}" for a, b in pairs)
                fixes = replace_run(context, context.segment, segs[0], segs[-1], sql)
            results.append(
                LintResult(
                    anchor=visible(compared.left[0]),
                    fixes=fixes,
                    description="Join on concatenated columns. "
                    "Compare each column separately.",
                )
            )
        return results

    @staticmethod
    def _pairs(
        left: list[BaseSegment], right: list[BaseSegment]
    ) -> list[tuple[str, str]] | None:
        """Matching columns, if both sides are built in the same way."""
        ours, theirs = concat_parts(left), concat_parts(right)
        if not ours or not theirs or len(ours) != len(theirs):
            return None
        pairs = []
        for a, b in zip(ours, theirs, strict=True):
            if is_bare_column(string_cast(a) or a) and is_bare_column(
                string_cast(b) or b
            ):
                pairs.append(
                    ("".join(s.raw for s in a), "".join(s.raw for s in b)),
                )
            elif columns(a) or columns(b) or text(a) != text(b):
                return None
        return pairs if len(pairs) > 1 else None


def _range(test: list[BaseSegment]) -> tuple[str, str] | None:
    """Names of the two columns in a ``<`` or ``>`` test between tables."""
    segs = unwrap(test)
    compared = comparison(segs)
    if compared:
        sides = [compared.left, compared.right]
        if compared.op not in {"<", "<=", ">", ">="}:
            return None
    else:
        at = next((i for i, s in enumerate(segs) if s.raw_upper == "BETWEEN"), None)
        if not at:
            return None
        sides = [segs[:at], segs[at + 1 :]]
    if not _links_tables(*sides):
        return None
    names = [{column_name(c) for c in columns(side)} for side in sides]
    if len(names[0]) != 1 or len(names[1]) != 1:
        return None
    return names[0].pop(), names[1].pop()


def _same_column_tests(tests: list[list[BaseSegment]]) -> bool:
    """Is there an equality and a range, each between a column and itself?"""
    equal = ranged = False
    for test in tests:
        compared = comparison(test)
        if compared and compared.op == "=" and equality_key(test):
            equal |= is_bare_column(compared.left) and is_bare_column(compared.right)
            names = {column_name(c) for c in columns(test)}
            if len(names) != 1:
                return False
        found = _range(test)
        # `a.start <= b.start AND a.end >= b.start` asks which rows overlap.
        if found and found[0] != found[1]:
            return False
        ranged |= bool(found)
    return equal and ranged


_TOTALS = {"SUM", "COUNT", "AVG", "MIN", "MAX", "COUNT_IF"}


class Rule_SnowPerf_JN06(BaseRule):
    """Running total calculated by joining a table to itself.

    Matching every row with all the earlier rows for the same key makes the work
    grow with the square of the rows per key. A window function reads the table
    once. For a rolling total, use a frame such as ``RANGE BETWEEN INTERVAL '30
    days' PRECEDING AND CURRENT ROW``.

    A ``RANGE`` frame gives tied rows the same total, as the join does.
    A correlated subquery that does the same thing is reported too.

    Joining each row to the later ones, to find the next date or to merge
    overlapping periods, has the same cost. Use ``LEAD``, or a frame such as ``ROWS
    BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING``.

    **Anti-pattern**

    .. code-block:: sql

        SELECT a.order_id, SUM(b.amount) AS running_total
        FROM orders AS a
        INNER JOIN orders AS b
            ON a.user_id = b.user_id AND b.created_at <= a.created_at
        GROUP BY a.order_id

    **Best practice**

    .. code-block:: sql

        SELECT
            order_id,
            SUM(amount) OVER (
                PARTITION BY user_id ORDER BY created_at
                RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
            ) AS running_total
        FROM orders
    """

    name = "snowperf.self_join_running_total"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"select_statement"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        select = context.segment
        if context.dialect.name != "snowflake":
            return None
        tables = sources(select)
        anchor = None
        if len(tables) == 2 and tables[0].name == tables[1].name:
            anchor = self._joined(select)
        elif len(tables) == 1:
            outer = enclosing_select(context.parent_stack)
            names = {t.name for t in sources(outer)} if outer else set()
            where = filter_expression(select, "where_clause")
            if tables[0].name in names and self._totals(select):
                if _same_column_tests(split_boolean(where, "AND")):
                    anchor = where[0]
        if anchor is None:
            return None
        return LintResult(
            anchor=visible(anchor),
            description="Self join that matches each row with all earlier or later "
            "rows. "
            "Use a window function.",
        )

    @staticmethod
    def _totals(select: BaseSegment) -> list[BaseSegment]:
        """The aggregates in a select list."""
        return [
            f
            for e in select_elements(select)
            for f in e.recursive_crawl("function")
            if func_name(f) in _TOTALS and not f.get_child("over_clause")
        ]

    def _joined(self, select: BaseSegment) -> BaseSegment | None:
        group = select.get_child("groupby_clause")
        source = select.get_child("from_clause")
        join = next(source.recursive_crawl("join_clause"), None) if source else None
        condition = _condition(join) if join else None
        totals = self._totals(select)
        if not group or not condition or not totals:
            return None
        if not _same_column_tests(split_boolean([condition], "AND")):
            return None
        # Grouping by both copies means that pairs of rows are the point.
        inside = {id(c) for c in columns(totals)}
        kept = [c for c in columns([*select_elements(select), group])]
        tables = {qualifier(c) for c in kept if id(c) not in inside}
        totalled = {qualifier(c) for c in columns(totals)}
        return condition if len(tables) == 1 and not tables & totalled else None


class Rule_SnowPerf_JN07(BaseRule):
    """Latest earlier row found with a range join and ``ROW_NUMBER``.

    The join produces every earlier row for each key, and the window then sorts
    them all to keep one. ``ASOF JOIN`` finds the closest row directly.

    ``ASOF JOIN`` keeps rows with no match, as a left join does. Results can
    differ when several rows are equally close, because either form may pick any
    of them. The partition key must be unique in the left table.

    **Anti-pattern**

    .. code-block:: sql

        SELECT t.trade_id, q.price
        FROM trades AS t
        LEFT JOIN quotes AS q
            ON t.symbol = q.symbol AND q.quoted_at <= t.traded_at
        QUALIFY
            ROW_NUMBER() OVER (PARTITION BY t.trade_id ORDER BY q.quoted_at DESC) = 1

    **Best practice**

    .. code-block:: sql

        SELECT t.trade_id, q.price
        FROM trades AS t
        ASOF JOIN quotes AS q
            MATCH_CONDITION (t.traded_at >= q.quoted_at)
            ON t.symbol = q.symbol
    """

    name = "snowperf.asof_join"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"select_statement"})

    def _eval(self, context: RuleContext) -> LintResult | None:
        select = context.segment
        if context.dialect.name != "snowflake":
            return None
        function = keeps_first_row(select)
        over = window(function) if function else None
        if not over or not over.partition or not over.order:
            return None
        key = over.order[0]
        source = select.get_child("from_clause")
        for join in source.recursive_crawl("join_clause") if source else []:
            condition = _condition(join)
            tests = split_boolean([condition], "AND") if condition else []
            if not any(equality_key(t) for t in tests):
                continue
            ranges = [t for t in tests if _range(t)]
            if len(ranges) == 1 and self._closest(ranges[0], key):
                return LintResult(
                    anchor=visible(ranges[0][0]),
                    description="Range join, then ROW_NUMBER() to keep the closest "
                    "row. Use ASOF JOIN.",
                )
        return None

    @staticmethod
    def _closest(test: list[BaseSegment], key: OrderKey) -> bool:
        """Does the sort put the row nearest to the limit first?"""
        found = comparison(test)
        if not found or not is_bare_column(key.value):
            return False
        op = found.op
        if text(found.right) == text(key.value):
            op = FLIP[op]
        elif text(found.left) != text(key.value):
            return False
        return op in ({"<", "<="} if key.descending else {">", ">="})
