"""Fixes that would be wrong are not offered."""
# ruff: noqa: E501

import inspect

import pytest
from sqlfluff.core import FluffConfig, Linter

from sqlfluff_snowperf import get_rules

OFF = {"wide": False, "dev": False, "strict": False}


def fix(sql, inc=False):
    config = {
        "core": {"dialect": "snowflake", "rules": "snowperf"},
        "templater": {"jinja": {"context": {**OFF, "inc": inc}}},
    }
    linted = Linter(config=FluffConfig(config)).lint_string(sql, fix=True)
    return linted.get_violations(), linted.fix_string()[0]


DATEDIFF = "datediff('day', ts, current_date()) <= 7"
FIXED = "to_date(ts) >= dateadd('day', -7, current_date())"
MONTH = "date_from_parts(year(ts), month(ts), 1)"
DAY = "to_date(to_char(ts, 'YYYY-MM-DD'))"
LOOP = "{% for c in ['x', 'y'] %}"
END = "{% endfor %}"

UNCHANGED = {
    "loop_count": f"select 1 from t where {LOOP} (select count(*) from u) = 0 and {END} 1 = 1",
    "loop_datediff": f"select 1 from t where {LOOP} {DATEDIFF} and {END} 1 = 1",
    "loop_text": f"select 1 from t where {LOOP} to_char(ts, 'YYYY') = '2024' and {END} 1 = 1",
    "loop_split": f"select 1 from t where {LOOP} split(a, '-')[0]::varchar = '{{{{ c }}}}' and {END} 1 = 1",
    "loop_regexp": f"select 1 from t where {LOOP} regexp_replace(a, '-', '') = '{{{{ c }}}}' and {END} 1 = 1",
    "loop_now": f"select 1 from t where {LOOP} current_timestamp()::date > a and {END} 1 = 1",
    "loop_last": f"select 1 from t where {LOOP}{DATEDIFF}{{% if not loop.last %}} and {{% endif %}}{END}",
    "next_to_block": f"select 1 from t where {DATEDIFF} {{% if inc %}} and b {{% endif %}}",
    "continued": f"select 1 from t where {DATEDIFF} {{% if wide %}} * 2 {{% endif %}}",
    "continued_else": f"select 1 from t where {DATEDIFF} {{% if wide %}} and b {{% elif dev %}} * 3 {{% endif %}}",
    "begun": f"select 1 from t where {{% if wide %}} 1 + {{% endif %}} {DATEDIFF}",
    "count_continued": "select 1 from t where (select count(*) from u) > 0 {% if wide %} + 3 {% endif %}",
    "other_threshold": "select count(distinct a) > {% if not strict %}0{% else %}5{% endif %} as x from t",
    "limit_elsewhere": "with c as (select a, b from t order by b {% if dev %} limit 10 {% endif %}) select a, sum(b) as s from c group by a",
    "agg_elsewhere": "with c as (select a, b from t order by b) select a, sum(b) as s {% if dev %}, array_agg(b) as l {% endif %} from c group by a",
    "group_parts": f"select {MONTH} as m, count(*) as n from t group by year(ts), month(ts)",
    "group_part_names": f"select year(ts) as y, month(ts) as n, {MONTH} as m from t group by y, n",
    "group_part_numbers": f"select year(ts) as y, month(ts) as n, {MONTH} as m from t group by 1, 2",
    "group_rollup": f"select {MONTH} as m, count(*) as n from t group by rollup(year(ts), month(ts))",
    "group_inner": f"select {DAY} as d, count(*) as n from t group by to_char(ts, 'YYYY-MM-DD')",
    "group_split": "select split(x, '-')[0]::varchar as a, count(*) as n from t group by split(x, '-')",
    "group_comment": f"select {DAY} as d, count(*) as n from t group by to_date(to_char(ts, /* c */ 'YYYY-MM-DD'))",
    "group_window": f"select year(ts) as y, sum(count(*)) over (partition by {DAY}) as s from t group by year(ts), to_char(ts, 'YYYY-MM-DD')",
}  # fmt: skip


@pytest.mark.parametrize("name", UNCHANGED)
def test_reported_but_not_fixed(name):
    sql = UNCHANGED[name] + "\n"
    found, fixed = fix(sql)
    assert found
    assert fixed == sql


CHANGED = {
    "near_filter": (
        f"select 1 from t where {DATEDIFF} and c {{% if inc %}} and b = 1 {{% endif %}}",
        f"select 1 from t where {FIXED} and c {{% if inc %}} and b = 1 {{% endif %}}",
    ),
    "inside_if": (
        f"select 1 from t {{% if not inc %}} where {DATEDIFF} {{% endif %}} order by a",
        f"select 1 from t {{% if not inc %}} where {FIXED} {{% endif %}} order by a",
    ),
    "outside_loop": (
        f"select {LOOP} max({{{{ c }}}}) as {{{{ c }}}}, {END} 1 as b from t where {DATEDIFF}",
        f"select {LOOP} max({{{{ c }}}}) as {{{{ c }}}}, {END} 1 as b from t where {FIXED}",
    ),
    "group_same": (
        f"select {DAY} as d, count(*) as n from t group by {DAY}",
        "select to_date(ts) as d, count(*) as n from t group by to_date(ts)",
    ),
    "group_alias": (
        f"select {DAY} as d, count(*) as n from t group by d",
        "select to_date(ts) as d, count(*) as n from t group by d",
    ),
    "group_number": (
        f"select {DAY} as d, count(*) as n from t group by 1",
        "select to_date(ts) as d, count(*) as n from t group by 1",
    ),
    "group_all": (
        f"select {DAY} as d, count(*) as n from t group by all",
        "select to_date(ts) as d, count(*) as n from t group by all",
    ),
    "group_column": (
        f"select {DAY} as d, count(*) as n from t group by ts",
        "select to_date(ts) as d, count(*) as n from t group by ts",
    ),
    "group_in_aggregate": (
        f"select a, max({DAY}) as d from t group by a",
        "select a, max(to_date(ts)) as d from t group by a",
    ),
    "group_in_filter": (
        f"select a, count(*) as n from t where {DATEDIFF} group by a",
        f"select a, count(*) as n from t where {FIXED} group by a",
    ),
}


@pytest.mark.parametrize("inc", [True, False])
@pytest.mark.parametrize("name", CHANGED)
def test_still_fixed(name, inc):
    before, after = CHANGED[name]
    fixed = fix(before + "\n", inc)[1]
    if name == "inside_if" and inc:
        # Older versions of SQLFluff do not look inside a block that is skipped.
        assert fixed in (before + "\n", after + "\n")
    else:
        assert fixed == after + "\n"


def test_every_fix_is_guarded():
    for rule in get_rules():
        if rule.is_fix_compatible:
            assert hasattr(inspect.getattr_static(rule, "_eval"), "__wrapped__"), rule
