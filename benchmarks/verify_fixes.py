"""Run queries before and after the automatic fix, and compare the results.

Uses temporary tables of awkward rows: nulls, month ends, midnights, time zones.

    python benchmarks/verify_fixes.py CONNECTION SCHEMA
"""

import sys

import snowflake.connector
from sqlfluff.core import FluffConfig, Linter

SETUP = """
create or replace temporary table v as
select column1 as id, column2 as grp, column3 as txt,
    column4::timestamp_ntz as ntz,
    column4::timestamp_ntz::timestamp_ltz as ltz,
    convert_timezone('UTC', column4::timestamp_ntz::timestamp_ltz) as tz,
    column4::timestamp_ntz::date as d
from values
    (1, 'a', 'x-y', '2024-01-01 00:00:00'), (2, 'a', 'x-y', '2023-12-31 23:59:59'),
    (3, 'b', '', '2024-01-31 12:00:00'), (4, 'b', '-y', '2024-02-29 23:59:59.999'),
    (5, 'c', null, null), (null, 'c', 'z', '2024-01-08 00:00:00'),
    (null, 'd', null, '2023-12-25 08:00:00'), (null, null, 'x-', '2024-12-31 23:30:00'),
    (8, 'e', 'x', '2025-01-01 07:59:00'), (8, 'e', 'x', '2024-01-07 23:59:59');
create or replace temporary table w as
select column1 as id, column2 as alt from values (1, 2), (1, 1), (3, null), (null, 4), (9, 8);
"""
TIMES = ("ntz", "ltz", "tz", "d")
OPS = ("=", "<", "<=", ">", ">=")


def queries():
    for part in range(4):
        for text in ("txt", "''", "coalesce(txt, ' - ')", "d::varchar"):
            split = f"split({text}, '-')[{part}]"
            yield f"select nullif(trim({split}), '') as a from v"
            yield f"select nullif(trim(replace({split}, 'x', '')), '') as a from v"
            yield f"select nullif(upper({split}::varchar), '') as a from v"
    for key in ("grp", "txt", "id"):
        for order in (
            "ntz",
            "tz",
            "txt",
            "id",
            "d desc nulls last",
            "txt desc nulls last",
        ):
            window = (
                f"qualify row_number() over (partition by {key} order by {order}) = 1"
            )
            yield f"select {key} from v {window}"
            if key != order.split()[0]:
                yield f"select {key}, {order.split()[0]} from v {window}"
    for ts in TIMES:
        for op in OPS:
            for n in (-3, 0, 7):
                for args in (
                    f"{ts}, '2024-01-08'::date",
                    f"'2024-01-01'::date, {ts}",
                    f"{ts}, '2024-01-08 13:00'::timestamp_ntz",
                ):
                    yield f"select id, grp, d from v where datediff('day', {args}) {op} {n}"
            for style, value in (
                ("YYYY-MM-DD", "2024-01-31"),
                ("YYYYMMDD", "20240101"),
                ("YYYY-MM", "2024-01"),
                ("YYYYMM", "202402"),
                ("YYYY", "2024"),
            ):
                yield (
                    "select id, grp, d from v "
                    f"where to_char({ts}, '{style}') {op} '{value}'"
                )
        yield f"select to_date(to_char({ts}, 'YYYY-MM-DD')) as x from v"
        yield f"select to_date(to_char({ts}, 'YYYYMMDD'), 'YYYYMMDD') as x from v"
        yield f"select date_from_parts(year({ts}), month({ts}), 1) as x from v"
        yield f"select date_from_parts(year({ts}), 1, 1) as x from v"
        yield f"select to_date(to_char({ts}, 'YYYY-MM') || '-01') as x from v"
    for op in OPS:
        for n in (-7, 0, 1):
            yield f"select id, grp from v where '2024-01-01'::date - d {op} {n}"
            yield f"select id, grp from v where d - '2024-01-01'::date {op} {n}"
            yield f"select id, grp from v where {n} {op} '2024-01-01'::date - d"
    for test in ("> 0", ">= 1", "= 0", "< 1", "<> 0"):
        yield f"select grp, count(distinct id) {test} as x from v group by grp"
        yield f"select grp, count(distinct id, txt) {test} as x from v group by grp"
        yield (
            "select v.id, v.grp from v "
            f"where (select count(*) from w where w.id = v.id) {test}"
        )
    for args in ("'-', '_'", "'-', ''", "'-'", "'x-', 'x'"):
        yield f"select regexp_replace(txt, {args}) as x from v"
    for style, number in (("YYYYMMDD", 20240131), ("YYYYMM", 202401), ("YYYY", 2024)):
        for op in OPS:
            for ts in TIMES:
                yield (
                    "select id, grp from v "
                    f"where to_char({ts}, '{style}')::int {op} {number}"
                )
    yield "select id from v where id in (select id from w union select alt from w)"
    yield "select id from v where id not in (select id from w union select 5 as id)"
    yield "select grp, sum(id) as x from (select * from v order by d) as q group by grp"
    yield "select split(txt, '-')[0]::varchar as x from v"
    yield "select split(txt, '-')[array_size(split(txt, '-')) - 1]::varchar as x from v"
    yield "select current_timestamp()::date as x, to_date(getdate()) as y"


def main() -> None:
    connection, schema = sys.argv[1:3]
    config = FluffConfig({"core": {"dialect": "snowflake", "rules": "snowperf"}})
    linter = Linter(config=config)
    con = snowflake.connector.connect(connection_name=connection)
    con.cursor().execute(f"use schema {schema}")
    con.cursor().execute("alter session set timezone = 'America/Los_Angeles'")
    for statement in SETUP.split(";")[:-1]:
        con.cursor().execute(statement)

    pending = []
    for sql in queries():
        fixed, changed = linter.lint_string(sql + "\n", fix=True).fix_string()
        assert changed and fixed.strip() != sql, f"Not fixed: {sql}"
        pending.append((sql, fixed.strip()))

    def side(n: int) -> str:
        return " union all ".join(
            f"select {i} as i, hash_agg(*) as h, count(*) as c from ({pair[n]})"
            for i, pair in batch
        )

    wrong = 0
    numbered = list(enumerate(pending))
    for start in range(0, len(numbered), 25):
        batch = numbered[start : start + 25]
        before = dict((r[0], r[1:]) for r in con.cursor().execute(side(0)))
        after = dict((r[0], r[1:]) for r in con.cursor().execute(side(1)))
        for i, (sql, fixed) in batch:
            if before[i] != after[i]:
                wrong += 1
                print(f"DIFFERENT\n  {sql}\n  {fixed}")
    print(f"{len(pending) - wrong} of {len(pending)} fixes returned identical results")
    sys.exit(bool(wrong))


if __name__ == "__main__":
    main()
