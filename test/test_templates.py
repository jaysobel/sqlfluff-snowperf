"""In any template, a fix is applied exactly as intended or not at all."""
# ruff: noqa: E501

import itertools

import pytest
from sqlfluff.core import FluffConfig, Linter

FILTERS = {
    "PR01": (
        "datediff('day', ts, current_date()) <= 7",
        "to_date(ts) >= dateadd('day', -7, current_date())",
    ),
    "PR01-minus": ("current_date - ts <= 7", "ts >= current_date - 7"),
    "PR02": ("to_char(ts, 'YYYY') = '2024'", "year(ts) = 2024"),
    "PR05": (
        "date_from_parts(year(ts), month(ts), 1) = x",
        "date_trunc('month', to_date(ts)) = x",
    ),
    "SQ01": ("(select count(*) from u) > 0", "exists (select 1 from u)"),
    "SQ02": (
        "a in (select a from u union select a from v)",
        "a in (select a from u union all select a from v)",
    ),
    "EX01": ("d >= current_timestamp()::date", "d >= current_date()"),
    "EX04": ("x = split(a, '-')[0]::varchar", "x = split_part(a, '-', 1)"),
    "EX05": ("d = to_date(to_char(ts, 'YYYY-MM-DD'))", "d = to_date(ts)"),
    "EX07": ("x = regexp_replace(a, '-', '')", "x = replace(a, '-', '')"),
}
# Fixes that are only applied with snowperf_unsafe_fixes.
UNSAFE = {"EX08": ("lower(a) like '%x%'", "a ilike '%x%'")}
FILTER_TEMPLATES = [
    "select a from t where @ {% if on %} and b = 1 {% endif %}",
    "select a from t where @\n{% if on %}\n  and b = 1\n{% endif %}\norder by a",
    "select a from t where @ {% if not on %} and b {% else %} and c {% endif %}",
    "select a from t where c and @ {%- if on %} and b {% endif %}",
    "select a from t where @ and c {% if on %} and b {% endif %}",
    "select a from t where {% if on %} b and {% endif %} @",
    "select a from t where b {% if on %} and @ {% endif %}",
    "select a from t where b {% if on %} and @ {% endif %} and c",
    "select a from t {% if on %} where @ {% endif %}",
    "select a from t {% if on %} where @ {% else %} where b {% endif %}",
    "select a from t {% if on %} where b {% else %} where @ {% endif %}",
    "select a from t {% if on %} where @ {% elif off %} where b {% endif %}",
    "with c as (select a from t where @ {% if on %} and b {% endif %}) select a from c",
    "with c as (select a from t where @) {% if on %} select a from c {% else %} select b from c {% endif %}",
    "select a from t where @ {% if on %} and @ {% endif %}",
    "select a from {{ t }} where @ {% if on %} and b > (select max(b) from {{ t }}) {% endif %}",
    "{% set n = 1 %}select a from t where @ {# note #} and b = {{ n }}",
    "select a from t where @ {# note #}",
    "select a from t where @ {{ extra }}",
    "select a from t where {{ extra }} @",
    "select a from t where {% for i in [1, 2] %} @ and {% endfor %} b",
    "select a from t where {% for i in [1, 2] %} b = {{ i }} and @ and {% endfor %} b",
    "select a from t where b {% for i in [1, 2] %} and @ {% endfor %}",
    "{% for i in [1, 2] %} select a from t where @ {% if not loop.last %} union all {% endif %}{% endfor %}",
    "{% for i in [1, 2] %} select {{ i }} from t where @ and b {% if not loop.last %} union all {% endif %}{% endfor %}",
]  # fmt: skip

SELECTS = {
    "AG01": ("count(distinct a) > 0", "count(a) > 0"),
    "EX01": ("current_timestamp()::date", "current_date()"),
    "EX04": ("split(a, '-')[0]::varchar", "split_part(a, '-', 1)"),
    "EX05": ("to_date(to_char(ts, 'YYYY-MM-DD'))", "to_date(ts)"),
    "EX07": ("regexp_replace(a, '-', '')", "replace(a, '-', '')"),
    "PR05": (
        "date_from_parts(year(ts), month(ts), 1)",
        "date_trunc('month', to_date(ts))",
    ),
}
SELECT_TEMPLATES = [
    "select @ {% if on %} , b {% endif %} from t",
    "select @ as x {% if on %} , b {% endif %} from t",
    "select {% if on %} b, {% endif %} @ as x from t",
    "select {% if on %} @ {% else %} b {% endif %} as x from t",
    "select {% if on %} @ as x {% else %} b as x {% endif %} from t",
    "select b {% if on %}, @ as x {% endif %} from t",
    "select {% for i in [1, 2] %} @ as x{{ i }}, {% endfor %} b from t",
    "select b {% for i in [1, 2] %}, @ as x{{ i }} {% endfor %} from t",
    "select {% for i in [1, 2] %} @ as x{{ i }} {% if not loop.last %},{% endif %} {% endfor %} from t",
    "select {% for i in [1, 2] %} {{ i }} + @ as x{{ i }} {{ ',' if not loop.last }} {% endfor %} from t",
    "{{ config(tags=['a']) }}\nselect @ as x from t {% if on %} where b {% endif %}",
]  # fmt: skip
ORDERS = [
    "with c as (select a, b from t @) select a, sum(b) as s from c group by a {% if on %} order by a {% endif %}",
    "with c as (select a, b from t {% if on %} where b {% endif %} @) select a, sum(b) as s from c group by a",
    "with c as (select a, b from t @ {% if on %} limit 1 {% endif %}) select a, sum(b) as s from c group by a",
    "with c as (select a, b from t {% if on %} @ {% endif %}) select a, sum(b) as s from c group by a",
]  # fmt: skip
FIRST_ROWS = {
    "keys": ("select k from t", "select distinct k from t"),
    "min": ("select k, d from t", "select k, min(d) as d from t"),
}
FIRST_ROW_TEMPLATES = [
    "# {% if on %} where b {% endif %} @",
    "# @ {% if on %} order by k {% endif %}",
    "with c as (# @) select k from c {% if on %} where b {% endif %}",
    "{% if on %} # @ {% else %} # @ {% endif %}",
]
QUALIFY = "qualify row_number() over (partition by k order by d) = 1"


def cases():
    for template, (name, (old, new)) in itertools.chain(
        itertools.product(FILTER_TEMPLATES, (FILTERS | UNSAFE).items()),
        itertools.product(SELECT_TEMPLATES, (SELECTS | UNSAFE).items()),
    ):
        yield pytest.param(template, [("@", old, new)], id=f"{name}: {template}")
    for template in ORDERS:
        yield pytest.param(template, [(" @", " order by b", "")], id=template)
    for template, (name, (old, new)) in itertools.product(
        FIRST_ROW_TEMPLATES, FIRST_ROWS.items()
    ):
        end = " group by k" if name == "min" else ""
        parts = [("#", old, new), (" @", f" {QUALIFY}", end)]
        yield pytest.param(template, parts, id=f"{name}: {template}")


def variants(template, parts):
    """Every mix of fixed and unfixed copies, where a copy is fixed as a whole."""
    texts = [""]
    copies = max(template.count(marker.strip()) for marker, _, _ in parts)
    for choice in itertools.product([1, 2], repeat=copies):
        sql = template
        for part in parts:
            pieces = sql.split(part[0])
            sql = pieces[0] + "".join(
                part[c] + piece for c, piece in zip(choice, pieces[1:], strict=False)
            )
        texts.append(sql)
    return texts[1:]


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize(("template", "parts"), list(cases()))
def test_fix_is_whole_or_absent(template, parts, on):
    allowed = variants(template, parts)
    context = {"on": on, "off": False, "t": "db.t", "extra": ""}
    unsafe = any(old == u for _, old, _ in parts for u, _ in UNSAFE.values())
    config = {
        "core": {"dialect": "snowflake", "rules": "snowperf"},
        "templater": {"jinja": {"context": context}},
        "rules": {"snowperf_unsafe_fixes": unsafe},
    }
    linter = Linter(config=FluffConfig(config))
    fixed = linter.lint_string(allowed[0] + "\n", fix=True).fix_string()[0]
    assert " ".join(fixed.split()) in [" ".join(a.split()) for a in allowed]
