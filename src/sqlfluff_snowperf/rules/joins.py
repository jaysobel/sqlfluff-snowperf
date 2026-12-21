"""Join rules (JN)."""

from __future__ import annotations

from sqlfluff.core.parser import BaseSegment
from sqlfluff.core.rules import BaseRule, LintResult, RuleContext
from sqlfluff.core.rules.crawlers import SegmentSeekerCrawler

from sqlfluff_snowperf.helpers import (
    code,
    columns,
    comparison,
    func_args,
    func_name,
    is_bare_column,
    qualifier,
    replace_run,
    split_boolean,
    text,
    unwrap,
)
from sqlfluff_snowperf.rules.pruning import is_json, string_cast

GROUPS = ("all", "snowperf", "snowperf.joins")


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
            anchor=condition,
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
    asks for every pair by definition.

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
        return LintResult(
            anchor=condition,
            description="Join has no equality between the tables, so every pair of "
            "rows is compared. Add an equality condition, or consider ASOF JOIN.",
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

    ``a.id IN (b.id, b.old_id)`` means exactly the same as
    ``a.id = b.id OR a.id = b.old_id``, but Snowflake plans them differently. In
    an inner join the ``OR`` form becomes hash joins, while the ``IN`` form
    compares every pair of rows.

    Outer joins are reported without a fix, because there both forms are slow.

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
    crawl_behaviour = SegmentSeekerCrawler({"join_clause", "merge_statement"})
    is_fix_compatible = True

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
            if not _is_outer(context.segment):
                fixes = self._fixes(context, test, *found)
            return LintResult(
                anchor=unwrap(test)[-1],
                fixes=fixes,
                description="Join on IN (column, column) compares every pair of rows. "
                "Write it as an OR of equalities.",
            )
        return None

    @staticmethod
    def _fixes(context, test, value, items):
        if len(value) != 1:
            return None
        segs = unwrap(test)
        joiner = " or " if segs[-2].raw.islower() else " OR "
        sql = joiner.join(
            f"{value[0].raw} = {' '.join(s.raw for s in item)}" for item in items
        )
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
                            anchor=side[0],
                            description="Join key converted to a string. Join on the "
                            "original type, or align the types upstream.",
                        )
                    )
                    break
        return results
