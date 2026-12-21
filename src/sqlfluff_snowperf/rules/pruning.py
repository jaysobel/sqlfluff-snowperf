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

from sqlfluff_snowperf.guard import guard_fixes
from sqlfluff_snowperf.helpers import (
    FLIP,
    cased,
    code,
    columns,
    comparison,
    concat_parts,
    func_args,
    func_name,
    is_bare_column,
    is_literal,
    predicates,
    replace,
    replace_run,
    string_value,
    text,
    unwrap,
    visible,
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


_PLAIN_DATE = r"\d{4}-\d\d-\d\d([ T]\d\d:\d\d(:\d\d(\.\d+)?)?)?"


class Rule_SnowPerf_PR01(BaseRule):
    """``DATEDIFF`` on a column in a filter prevents partition pruning.

    Snowflake cannot work out from ``DATEDIFF(...) <= 7`` which micro-partitions
    might match, so it reads all of them. Compare the column with a date
    calculated from the constant side instead.

    ``CURRENT_DATE - created_on <= 7`` has the same problem, and is reported when
    one side is clearly a date.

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

    @guard_fixes
    def _eval(self, context: RuleContext) -> list[LintResult] | None:
        if context.dialect.name != "snowflake":
            return None
        results = []
        for found in _filters(context.segment):
            if len(found.subject) == 3:
                sql = self._subtraction(found)
                if sql:
                    results.append(
                        LintResult(
                            anchor=visible(found.subject[0]),
                            fixes=_rewrite(context, found, sql),
                            description="Subtracting a filtered column from a date "
                            "scans every partition. Compare the column with a "
                            "calculated date instead.",
                        )
                    )
                continue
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
                    anchor=visible(found.subject[0]),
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
        written = string_value(date)
        # DATEDIFF moves a time with a UTC offset to the session's time zone first.
        if written is not None and not re.fullmatch(_PLAIN_DATE, written):
            return None
        if not self._is_date(date):
            base = f"{cased(like, 'TO_DATE')}({base})"
        if shift:
            base = f"{cased(like, 'DATEADD')}('day', {shift}, {base})"
        return f"{cased(like, 'TO_DATE')}({_raw(column)}) {op} {base}"

    def _subtraction(self, found: Filter) -> str | None:
        """Rewrite ``CURRENT_DATE - col <= 7`` or ``col - CURRENT_DATE >= -7``."""
        left, minus, right = found.subject
        value = _raw(found.value)
        if minus.raw != "-" or found.op not in FLIP:
            return None
        if not re.fullmatch(r"-?\s*\d+", value):
            return None
        days = int(value.replace(" ", ""))
        if self._is_date([left]) and is_bare_column([right]):
            column, date, op, days = right, left, FLIP[found.op], -days
        elif self._is_date([right]) and is_bare_column([left]):
            column, date, op = left, right, found.op
        else:
            return None
        shift = f" {'-' if days < 0 else '+'} {abs(days)}" if days else ""
        return f"{column.raw} {op} {date.raw}{shift}"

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
STRING_TYPES = {"VARCHAR", "STRING", "TEXT", "CHAR"}
_NUMBER_TYPES = {"INT", "INTEGER", "BIGINT", "NUMBER", "NUMERIC", "DECIMAL"}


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
    if not types or types[-1].raw_upper.split("(")[0].strip() not in STRING_TYPES:
        return None
    value = []
    for child in code(target):
        if child.is_type("casting_operator") or child.raw_upper == "AS":
            break
        if child.raw != "(":
            value.append(child)
    return value


def number_cast(segments: list[BaseSegment]) -> list[BaseSegment] | None:
    """The value being turned into a whole number, if that is what this does."""
    segs = unwrap(segments)
    if len(segs) != 1:
        return None
    if func_name(segs[0]) in {"TO_NUMBER", "TO_NUMERIC", "TO_DECIMAL"}:
        args = func_args(segs[0]).args
        return unwrap(args[0]) if len(args) == 1 else None
    parts = []
    if segs[0].is_type("cast_expression"):
        parts = code(segs[0])
    elif func_name(segs[0]) == "CAST":
        args = func_args(segs[0]).args
        parts = args[0] if len(args) == 1 else []
    if len(parts) != 3 or parts[2].raw_upper not in _NUMBER_TYPES:
        return None
    return unwrap([parts[0]])


def is_json(segments: list[BaseSegment]) -> bool:
    """Casting a JSON field, or the output of FLATTEN, is normal and necessary."""
    if any(c.raw_upper.split(".")[-1] == "VALUE" for c in columns(segments)):
        return True
    return any(
        next(s.recursive_crawl("semi_structured_expression", "array_accessor"), None)
        for s in segments
    )


def _is_one(segments: list[BaseSegment]) -> bool:
    return text(segments) == "1"


def _part(segments: list[BaseSegment], name: str) -> list[BaseSegment] | None:
    """The column in ``YEAR(col)`` or ``MONTH(col)``."""
    segs = unwrap(segments)
    if len(segs) != 1 or func_name(segs[0]) != name:
        return None
    args = func_args(segs[0]).args
    return args[0] if len(args) == 1 and is_bare_column(args[0]) else None


class Rule_SnowPerf_PR05(BaseRule):
    """Start of a month or year rebuilt from its parts.

    ``DATE_FROM_PARTS(YEAR(ts), MONTH(ts), 1)`` and ``TO_DATE(TO_CHAR(ts, 'YYYY-MM')
    || '-01')`` take a date apart and put it back together. In a filter they also
    prevent partition pruning. ``DATE_TRUNC`` does neither.

    The older ``DATEADD(month, DATEDIFF(month, '1970-01-01', ts), '1970-01-01')``
    is reported without a fix.

    **Anti-pattern**

    .. code-block:: sql

        SELECT DATE_FROM_PARTS(YEAR(created_at), MONTH(created_at), 1) AS month
        FROM orders

    **Best practice**

    .. code-block:: sql

        SELECT DATE_TRUNC('month', TO_DATE(created_at)) AS month
        FROM orders
    """

    name = "snowperf.rebuilt_date"
    groups = GROUPS
    crawl_behaviour = SegmentSeekerCrawler({"function"})
    is_fix_compatible = True

    @guard_fixes
    def _eval(self, context: RuleContext) -> LintResult | None:
        function = context.segment
        if context.dialect.name != "snowflake":
            return None
        name, args = func_name(function), func_args(function).args
        found = None
        if name in {"DATE_FROM_PARTS", "DATEFROMPARTS"} and len(args) == 3:
            found = self._from_parts(args)
        elif name in {"TO_DATE", "DATE"} and len(args) == 1:
            found = self._from_text(args[0])
        elif name == "DATEADD" and len(args) == 3 and self._from_diff(args):
            found = ("", [])
        if found is None:
            return None
        unit, column = found
        fixes = None
        if column:
            trunc, date = cased(function, "DATE_TRUNC"), cased(function, "TO_DATE")
            sql = f"{trunc}('{unit}', {date}({_raw(column)}))"
            fixes = replace(context, function, sql)
        return LintResult(
            anchor=visible(function),
            fixes=fixes,
            description="Date taken apart and rebuilt to find the start of a period. "
            "Use DATE_TRUNC(...).",
        )

    @staticmethod
    def _from_parts(
        args: list[list[BaseSegment]],
    ) -> tuple[str, list[BaseSegment]] | None:
        year, month = _part(args[0], "YEAR"), _part(args[1], "MONTH")
        if not year or not _is_one(args[2]):
            return None
        if month and text(month) == text(year):
            return "month", year
        return ("year", year) if _is_one(args[1]) else None

    @staticmethod
    def _from_text(
        segments: list[BaseSegment],
    ) -> tuple[str, list[BaseSegment]] | None:
        parts = concat_parts(segments)
        if not parts or len(parts) != 2 or string_value(parts[1]) != "-01":
            return None
        inner = unwrap(parts[0])
        if len(inner) != 1 or func_name(inner[0]) not in {"TO_CHAR", "TO_VARCHAR"}:
            return None
        args = func_args(inner[0]).args
        if len(args) != 2 or not is_bare_column(args[0]):
            return None
        style = (string_value(args[1]) or "").upper()
        return ("month", args[0]) if style == "YYYY-MM" else None

    @staticmethod
    def _from_diff(args: list[list[BaseSegment]]) -> bool:
        inner = unwrap(args[1])
        if len(inner) != 1 or func_name(inner[0]) != "DATEDIFF":
            return False
        diff = func_args(inner[0]).args
        return (
            len(diff) == 3
            and text(diff[0]).strip("'").upper() == text(args[0]).strip("'").upper()
            and text(diff[1]) == text(args[2])
            and not columns(args[2])
            and is_bare_column(diff[2])
        )


class Rule_SnowPerf_PR06(BaseRule):
    """Filter on a list kept in a string or array.

    ``ARRAY_CONTAINS(col::VARIANT, SPLIT('a,b', ','))`` is a common way to pass a
    list as one parameter, but it reads every partition. ``col IN ('a', 'b')``
    prunes.

    The rewrite covers a literal list, and is only applied when
    ``snowperf_unsafe_fixes`` is on. If the column is a number, the original never
    matches anything and ``IN`` does.

    **Anti-pattern**

    .. code-block:: sql

        SELECT * FROM orders
        WHERE ARRAY_CONTAINS(region::VARIANT, SPLIT('east,west', ','))

    **Best practice**

    .. code-block:: sql

        SELECT * FROM orders
        WHERE region IN ('east', 'west')
    """

    name = "snowperf.array_filter"
    groups = GROUPS
    config_keywords = ["snowperf_unsafe_fixes"]
    snowperf_unsafe_fixes: bool
    crawl_behaviour = SegmentSeekerCrawler({"where_clause"})
    is_fix_compatible = True
    _builders = {"SPLIT", "STRTOK_TO_ARRAY", "PARSE_JSON"}

    @guard_fixes
    def _eval(self, context: RuleContext) -> list[LintResult] | None:
        expression = context.segment.get_child("expression")
        if context.dialect.name != "snowflake" or expression is None:
            return None
        results = []
        for test in predicates([expression]):
            if len(test) != 1 or func_name(test[0]) != "ARRAY_CONTAINS":
                continue
            args = func_args(test[0]).args
            if len(args) != 2 or columns(args[1]):
                continue
            built = unwrap(args[1])
            if len(built) != 1 or func_name(built[0]) not in self._builders:
                continue
            column = self._column(args[0])
            if column is None:
                continue
            sql = self._sql(column, built[0]) if self.snowperf_unsafe_fixes else None
            results.append(
                LintResult(
                    anchor=visible(test[0]),
                    fixes=replace(context, test[0], sql) if sql else None,
                    description="ARRAY_CONTAINS on a filtered column scans every "
                    "partition. Use column IN (...).",
                )
            )
        return results

    @staticmethod
    def _column(segments: list[BaseSegment]) -> str | None:
        """The column in ``col::VARIANT`` or ``TO_VARIANT(col)``."""
        segs = unwrap(segments)
        if len(segs) != 1:
            return None
        if func_name(segs[0]) == "TO_VARIANT":
            args = func_args(segs[0]).args
            inner = unwrap(args[0]) if args else []
        elif segs[0].is_type("cast_expression"):
            inner = code(segs[0])[:1]
        else:
            inner = segs
        return inner[0].raw if is_bare_column(inner) else None

    @staticmethod
    def _sql(column: str, split: BaseSegment) -> str | None:
        args = [string_value(a) for a in func_args(split).args]
        if func_name(split) != "SPLIT" or len(args) != 2:
            return None
        if args[0] is None or not args[1]:
            return None
        items = ", ".join(f"'{item}'" for item in args[0].split(args[1]))
        return f"{column} {cased(split, 'IN')} ({items})"


class Rule_SnowPerf_PR02(BaseRule):
    """Converting a column to a string in a filter prevents partition pruning.

    ``TO_CHAR(ts, 'YYYY-MM-DD') = '2024-01-01'`` reads every partition, while
    ``TO_DATE(ts) = '2024-01-01'`` prunes. The same applies to casting a number
    to ``VARCHAR``: convert the constant, not the column.

    The fix covers the formats ``YYYY-MM-DD``, ``YYYYMMDD``, ``YYYY-MM``,
    ``YYYYMM`` and ``YYYY`` compared with a matching string, or with a number when
    the text is then cast to one, as in ``TO_CHAR(ts, 'YYYYMMDD')::INT``.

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

    @guard_fixes
    def _eval(self, context: RuleContext) -> list[LintResult] | None:
        if context.dialect.name != "snowflake":
            return None
        results = []
        for found in _filters(context.segment):
            # TO_CHAR(ts, 'YYYYMMDD')::INT is the same problem one level down.
            number = number_cast(found.subject)
            subject = number or found.subject
            value = string_cast(subject)
            if not value or not columns(value) or is_json(value):
                continue
            literal = string_value(found.value)
            if number:
                literal = text(found.value) if text(found.value).isdigit() else None
            sql = self._sql(found, subject, literal)
            results.append(
                LintResult(
                    anchor=visible(subject[0]),
                    fixes=_rewrite(context, found, sql),
                    description="Column converted to a string in a filter, which scans "
                    "every partition. Compare it in its own type instead.",
                )
            )
        return results

    @staticmethod
    def _sql(
        found: Filter, subject: list[BaseSegment], literal: str | None
    ) -> str | None:
        if func_name(subject[0]) not in {"TO_CHAR", "TO_VARCHAR"}:
            return None
        args = func_args(subject[0]).args
        if len(args) != 2 or not is_bare_column(args[0]) or found.op not in FLIP:
            return None
        style = _FORMATS.get((string_value(args[1]) or "").upper())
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
        if subject[0].raw.startswith("to_"):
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
                        anchor=visible(found.subject[0]),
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

    @guard_fixes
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
            anchor=visible(seg),
            fixes=fixes,
            description="Regular expression used for a plain text match. "
            f"Use {name + '(...)' if name else '='} instead.",
        )
