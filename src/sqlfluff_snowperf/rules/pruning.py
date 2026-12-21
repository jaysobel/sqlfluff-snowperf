"""Partition pruning rules (PR).

Snowflake prunes through many functions, including TO_DATE, DATE_TRUNC, YEAR,
COALESCE, LEFT, FLOOR and simple arithmetic. These rules cover only expressions
that were seen to scan every partition. See docs/evidence.md.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterator
from typing import NamedTuple

from sqlfluff.core.parser import BaseSegment
from sqlfluff.core.rules import BaseRule, LintResult, RuleContext
from sqlfluff.core.rules.crawlers import SegmentSeekerCrawler

from sqlfluff_snowperf.helpers import (
    FLIP,
    cased,
    code,
    columns,
    comparison,
    func_args,
    func_name,
    is_bare_column,
    is_literal,
    predicates,
    replace,
    replace_run,
    string_value,
    unwrap,
)

GROUPS = ("all", "snowperf", "snowperf.pruning")
_LIST_WORDS = {"IN", "LIKE", "ILIKE", "BETWEEN"}


class Filter(NamedTuple):
    """An expression over columns, tested against something constant."""

    subject: list[BaseSegment]
    op: str
    value: list[BaseSegment]
    whole: list[BaseSegment]


def _filters(where: BaseSegment) -> Iterator[Filter]:
    expression = where.get_child("expression")
    for test in predicates([expression]) if expression else []:
        compared = comparison(test)
        if compared:
            left, op, _, right = compared
            if columns(right) and not columns(left):
                left, op, right = right, FLIP.get(op, op), left
        else:
            words = [s.raw_upper if s.is_type("keyword") else "" for s in test]
            i = next((n for n, w in enumerate(words) if w in _LIST_WORDS), None)
            if i is None:
                continue
            left, op, right = test[:i], words[i], test[i + 1 :]
        if not left or not columns(left) or columns(right):
            continue
        # Tests that match most rows would not prune on a bare column either.
        if op in {"!=", "<>"} or left[-1].raw_upper == "NOT":
            continue
        if op in {"LIKE", "ILIKE"} and right[0].raw.startswith(("'%", "'_")):
            continue
        if any(next(s.recursive_crawl("select_statement"), None) for s in right):
            continue
        yield Filter(unwrap(left), op, right, test)


def _raw(segments: list[BaseSegment]) -> str:
    """Source text of an operand, which has no surrounding whitespace to keep."""
    return " ".join(s.raw for s in segments)


def _rewrite(context: RuleContext, found: Filter, sql: str | None):
    """Replace a whole test, or do nothing if there is no safe replacement."""
    if not sql:
        return None
    return replace_run(context, context.segment, found.whole[0], found.whole[-1], sql)


class Rule_SnowPerf_PR01(BaseRule):
    """``DATEDIFF`` on a column in a filter prevents partition pruning.

    Snowflake cannot work out from ``DATEDIFF(...) <= 7`` which micro-partitions
    might match, so it reads all of them. Compare the column with a date
    calculated from the constant side instead.

    The fix covers the ``day`` unit on a single column. It returned the same rows
    for ``DATE`` and all three ``TIMESTAMP`` types. Other units are reported only.

    **Anti-pattern**

    .. code-block:: sql

        SELECT *
        FROM events
        WHERE DATEDIFF('day', created_at, CURRENT_DATE()) <= 7

    **Best practice**

    .. code-block:: sql

        SELECT *
        FROM events
        WHERE TO_DATE(created_at) >= DATEADD('day', -7, CURRENT_DATE())
    """

    name = "snowperf.datediff_filter"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"where_clause"})
    is_fix_compatible = True
    _names = {"DATEDIFF", "TIMEDIFF", "TIMESTAMPDIFF"}
    _days = {"DAY", "'DAY'", "D", "'D'", "DD", "'DD'", "DAYS", "'DAYS'"}

    def _eval(self, context: RuleContext) -> list[LintResult] | None:
        if context.dialect.name != "snowflake":
            return None
        results = []
        for found in _filters(context.segment):
            if (
                len(found.subject) != 1
                or func_name(found.subject[0]) not in self._names
            ):
                continue
            args = func_args(found.subject[0]).args
            # Two columns have no constant side to move the arithmetic to.
            if len(args) != 3 or bool(columns(args[1])) == bool(columns(args[2])):
                continue
            sql = self._sql(found, args)
            results.append(
                LintResult(
                    anchor=found.subject[0],
                    fixes=_rewrite(context, found, sql),
                    description=f"{func_name(found.subject[0])} on a column in a "
                    "filter scans every partition. Compare the column with a "
                    "DATEADD(...) of the constant instead.",
                )
            )
        return results

    def _sql(self, found: Filter, args: list[list[BaseSegment]]) -> str | None:
        if args[0][0].raw_upper.strip() not in self._days or found.op not in FLIP:
            return None
        value = _raw(found.value)
        if not re.fullmatch(r"-?\s*\d+", value):
            return None
        days = int(value.replace(" ", ""))
        column_first = bool(columns(args[1]))
        column, date = (args[1], args[2]) if column_first else (args[2], args[1])
        if not is_bare_column(column):
            return None
        # DATEDIFF(day, col, d) op n  is  col (flipped op) d - n
        # DATEDIFF(day, d, col) op n  is  col op d + n
        op = FLIP[found.op] if column_first else found.op
        shift = -days if column_first else days
        like = found.subject[0]
        base = _raw(date)
        if not self._is_date(date):
            base = f"{cased(like, 'TO_DATE')}({base})"
        if shift:
            base = f"{cased(like, 'DATEADD')}('day', {shift}, {base})"
        return f"{cased(like, 'TO_DATE')}({_raw(column)}) {op} {base}"

    @staticmethod
    def _is_date(segments: list[BaseSegment]) -> bool:
        raw = "".join(_raw(segments).upper().split())
        return raw in {"CURRENT_DATE", "CURRENT_DATE()"} or raw.endswith("::DATE")


_FORMATS = {
    "YYYY-MM-DD": ("%Y-%m-%d", "TO_DATE({c}) {op} '{d:%Y-%m-%d}'"),
    "YYYYMMDD": ("%Y%m%d", "TO_DATE({c}) {op} '{d:%Y-%m-%d}'"),
    "YYYY-MM": ("%Y-%m", "DATE_TRUNC('month', TO_DATE({c})) {op} '{d:%Y-%m-%d}'"),
    "YYYYMM": ("%Y%m", "DATE_TRUNC('month', TO_DATE({c})) {op} '{d:%Y-%m-%d}'"),
    "YYYY": ("%Y", "YEAR({c}) {op} {d.year}"),
}
_STRING_TYPES = {"VARCHAR", "STRING", "TEXT", "CHAR"}


def string_cast(segments: list[BaseSegment]) -> list[BaseSegment] | None:
    """The value being turned into a string, if that is what this does."""
    segs = unwrap(segments)
    if len(segs) != 1:
        return None
    seg = segs[0]
    if func_name(seg) in {"TO_CHAR", "TO_VARCHAR"}:
        args = func_args(seg).args
        return args[0] if args else None
    target = None
    if seg.is_type("cast_expression"):
        target = seg
    elif func_name(seg) == "CAST":
        target = next(seg.recursive_crawl("bracketed"), None)
    if target is None:
        return None
    types = target.get_children("data_type")
    if not types or types[-1].raw_upper.split("(")[0].strip() not in _STRING_TYPES:
        return None
    value = []
    for child in code(target):
        if child.is_type("casting_operator") or child.raw_upper == "AS":
            break
        if child.raw != "(":
            value.append(child)
    return value


def is_json(segments: list[BaseSegment]) -> bool:
    """Casting a JSON field, or the output of FLATTEN, is normal and necessary."""
    if any(c.raw_upper.split(".")[-1] == "VALUE" for c in columns(segments)):
        return True
    return any(
        next(s.recursive_crawl("semi_structured_expression", "array_accessor"), None)
        for s in segments
    )


class Rule_SnowPerf_PR02(BaseRule):
    """Converting a column to a string in a filter prevents partition pruning.

    ``TO_CHAR(ts, 'YYYY-MM-DD') = '2024-01-01'`` reads every partition, while
    ``TO_DATE(ts) = '2024-01-01'`` prunes. The same applies to casting a number
    to ``VARCHAR``: convert the constant, not the column.

    The fix covers the formats ``YYYY-MM-DD``, ``YYYYMMDD``, ``YYYY-MM``,
    ``YYYYMM`` and ``YYYY`` compared with a matching string.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM events WHERE TO_CHAR(created_at, 'YYYY-MM-DD') = '2024-01-01'

    **Best practice**

    .. code-block:: sql

        SELECT * FROM events WHERE TO_DATE(created_at) = '2024-01-01'
    """

    name = "snowperf.string_cast_filter"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"where_clause"})
    is_fix_compatible = True

    def _eval(self, context: RuleContext) -> list[LintResult] | None:
        if context.dialect.name != "snowflake":
            return None
        results = []
        for found in _filters(context.segment):
            subject = found.subject
            # TO_NUMBER(TO_CHAR(ts, 'YYYYMMDD')) is the same problem one level down.
            if len(subject) == 1 and func_name(subject[0]) in {
                "TO_NUMBER",
                "TO_NUMERIC",
            }:
                args = func_args(subject[0]).args
                subject = unwrap(args[0]) if args else subject
            value = string_cast(subject)
            if not value or not columns(value) or is_json(value):
                continue
            sql = self._sql(found) if subject is found.subject else None
            results.append(
                LintResult(
                    anchor=subject[0],
                    fixes=_rewrite(context, found, sql),
                    description="Column converted to a string in a filter, which scans "
                    "every partition. Compare it in its own type instead.",
                )
            )
        return results

    @staticmethod
    def _sql(found: Filter) -> str | None:
        if func_name(found.subject[0]) not in {"TO_CHAR", "TO_VARCHAR"}:
            return None
        args = func_args(found.subject[0]).args
        if len(args) != 2 or not is_bare_column(args[0]) or found.op not in FLIP:
            return None
        style = _FORMATS.get((string_value(args[1]) or "").upper())
        literal = string_value(found.value)
        if not style or literal is None:
            return None
        try:
            date = datetime.datetime.strptime(literal, style[0])
        except ValueError:
            return None
        # strptime accepts unpadded parts, which would not match as strings.
        if date.strftime(style[0]) != literal:
            return None
        sql = style[1]
        if found.subject[0].raw.startswith("to_"):
            for word in ("TO_DATE", "DATE_TRUNC", "YEAR"):
                sql = sql.replace(word, word.lower())
        return sql.format(c=_raw(args[0]), op=found.op, d=date)


class Rule_SnowPerf_PR03(BaseRule):
    """Filtering on a function that Snowflake cannot prune through.

    Functions such as ``UPPER``, ``TRIM``, ``REPLACE``, ``SPLIT_PART`` and
    ``TRY_TO_DATE`` hide the column's minimum and maximum values, so every
    partition is read. Clean the column when loading it, or compare it directly.

    This matters on large tables that are ordered or clustered by the column.
    Functions known to prune, such as ``TO_DATE`` and ``COALESCE``, are not
    reported. Neither are tests that could not prune anyway, such as ``<>``,
    ``NOT IN`` and ``LIKE '%...'``.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM events WHERE REPLACE(day_text, '-', '') = '20240101'

    **Best practice**

    .. code-block:: sql

        SELECT * FROM events WHERE day_text = '2024-01-01'
    """

    name = "snowperf.function_filter"
    groups = GROUPS
    config_keywords = ["snowperf_nonpruning_functions"]
    snowperf_nonpruning_functions: str
    crawl_behaviour = SegmentSeekerCrawler({"where_clause"})

    def _eval(self, context: RuleContext) -> list[LintResult] | None:
        if context.dialect.name != "snowflake":
            return None
        names = {
            n.strip().upper() for n in self.snowperf_nonpruning_functions.split(",")
        }
        results = []
        for found in _filters(context.segment):
            if len(found.subject) != 1:
                continue
            name = func_name(found.subject[0])
            # TRIM(x) = '' is a data quality check, not a way to find rows.
            if name in names and string_value(found.value) != "":
                results.append(
                    LintResult(
                        anchor=found.subject[0],
                        description=f"{name}(...) on a filtered column scans every "
                        "partition. Compare the column itself, or store the cleaned "
                        "value.",
                    )
                )
        return results


class Rule_SnowPerf_PR04(BaseRule):
    r"""Regular expression used for a plain text match.

    ``RLIKE '.*error.*'`` runs the regular expression engine on every row.
    ``CONTAINS`` is about twice as fast, and ``STARTSWITH`` can prune partitions,
    which a regular expression never does.

    In a Snowflake pattern ``.`` does not match a newline, so results can differ
    for multi-line text. The rewrite is therefore only applied when
    ``snowperf_unsafe_fixes`` is on.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM logs WHERE REGEXP_LIKE(message, '.*timeout.*')

    **Best practice**

    .. code-block:: sql

        SELECT * FROM logs WHERE CONTAINS(message, 'timeout')
    """

    name = "snowperf.plain_regex"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"function", "keyword"})
    is_fix_compatible = True
    _pattern = re.compile(r"\^?(\.\*)?([\w @/:,;=%#&<>~`!-]+)(\.\*)?\$?")

    def _eval(self, context: RuleContext) -> LintResult | None:
        if context.dialect.name != "snowflake":
            return None
        seg = context.segment
        parts: list[BaseSegment] = []
        if func_name(seg) in {"REGEXP_LIKE", "RLIKE"}:
            args = func_args(seg).args
            if len(args) != 2:
                return None
            value, pattern = args
        elif seg.is_type("keyword") and seg.raw_upper in {"RLIKE", "REGEXP"}:
            parent = context.parent_stack[-1]
            siblings = [s for s in parent.segments if not s.is_meta]
            i = next((n for n, s in enumerate(siblings) if s is seg), -1)
            solid = [n for n, s in enumerate(siblings) if s.is_code]
            at = solid.index(i) if i in solid else -1
            if at < 1 or at + 1 >= len(solid):
                return None
            value, pattern = [siblings[solid[at - 1]]], [siblings[solid[at + 1]]]
            # Skip NOT RLIKE, and operands that are only part of an expression.
            before = siblings[solid[at - 2]] if at > 1 else None
            if not value[0].is_type("column_reference", "function", "cast_expression"):
                return None
            if before is not None and before.raw_upper not in {"AND", "OR", "NOT"}:
                return None
            parts = siblings[solid[at - 1] : solid[at + 1] + 1]
        else:
            return None
        if not is_literal(pattern):
            return None
        match = self._pattern.fullmatch(string_value(pattern) or "")
        if not match:
            return None
        leading, word, trailing = match.groups()
        name = (
            "CONTAINS" if leading and trailing
            else "STARTSWITH" if trailing
            else "ENDSWITH" if leading
            else ""
        )  # fmt: skip
        call = cased(value[0] if parts else seg, name)
        sql = (
            f"{call}({_raw(value)}, '{word}')" if name else f"{_raw(value)} = '{word}'"
        )
        fixes = None
        if self.snowperf_unsafe_fixes:
            if not parts:
                fixes = replace(context, seg, sql)
            else:
                fixes = replace_run(
                    context, context.parent_stack[-1], parts[0], parts[-1], sql
                )
        return LintResult(
            anchor=seg,
            fixes=fixes,
            description="Regular expression used for a plain text match. "
            f"Use {name + '(...)' if name else '='} instead.",
        )
