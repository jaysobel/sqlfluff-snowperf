# sqlfluff-snowperf

[SQLFluff](https://sqlfluff.com) rules that catch slow Snowflake SQL, and fix it where that is safe.

```sql
-- before
SELECT customer_id, COUNT(DISTINCT order_id) > 0 AS has_order
FROM orders
WHERE DATEDIFF('day', created_at, CURRENT_DATE()) <= 7
GROUP BY customer_id

-- after `sqlfluff fix`
SELECT customer_id, COUNT(order_id) > 0 AS has_order
FROM orders
WHERE TO_DATE(created_at) >= DATEADD('day', -7, CURRENT_DATE())
GROUP BY customer_id
```

It reads only the SQL text, so it needs no Snowflake connection. It works on dbt projects and on plain folders of queries.

There are 44 rules. Each was checked against real Snowflake query plans, and most were timed. Several popular tips made no difference and were left out. [The evidence page](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/evidence.md) has both lists.

## Install

```shell
pip install git+https://github.com/jaysobel/sqlfluff-snowperf@v0.4.0
```

You need Python 3.10 or later and SQLFluff 3.4 or later. Then lint or fix with only these rules:

```shell
sqlfluff lint models --dialect snowflake --rules snowperf
sqlfluff fix models --dialect snowflake --rules snowperf
```

In a project that already uses SQLFluff, the rules turn on as soon as the package is installed, unless your `.sqlfluff` file has a `rules` list. In that case, add `snowperf` to it. New versions can add rules, so keep the version pinned in CI. The rules do nothing for other dialects.

## Rules

"Speedup" is how much faster the recommended form ran on an X-Small warehouse. Expect different numbers on your data. "Full scan" means the filter read every partition when the recommended form read only a few.

| Rule | What it catches | Speedup | Fix |
| --- | --- | --- | --- |
| [SnowPerf_PR01](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_pr01) | `DATEDIFF` on a filtered column | 20x, full scan | Some cases |
| [SnowPerf_PR02](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_pr02) | `TO_CHAR` or `::VARCHAR` on a filtered column | 21x, full scan | Some cases |
| [SnowPerf_PR03](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_pr03) | `UPPER`, `TRIM`, `SPLIT_PART` and similar on a filtered column | Full scan | No |
| [SnowPerf_PR04](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_pr04) | Regular expression for a plain text match | 1.8x | Opt-in |
| [SnowPerf_PR05](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_pr05) | `DATE_FROM_PARTS(YEAR(ts), MONTH(ts), 1)` | 10x, full scan | Some cases |
| [SnowPerf_PR06](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_pr06) | `ARRAY_CONTAINS(col, SPLIT('a,b', ','))` as a filter | 24x, full scan | Opt-in |
| [SnowPerf_JN01](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_jn01) | Outer join on an `OR` of different keys | Over 400x | No |
| [SnowPerf_JN02](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_jn02) | Join with no equality between the tables | Over 150x | No |
| [SnowPerf_JN03](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_jn03) | Join on `a.id IN (b.id, b.old_id)` | Over 230x | Opt-in |
| [SnowPerf_JN04](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_jn04) | Join keys cast to strings | 3.6x | No |
| [SnowPerf_JN05](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_jn05) | Join on `a.x \|\| a.y = b.x \|\| b.y` | 5.9x | Opt-in |
| [SnowPerf_JN06](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_jn06) | Running total by joining a table to itself | 20x | No |
| [SnowPerf_JN07](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_jn07) | Range join for the latest earlier row, instead of `ASOF JOIN` | 5.9x | No |
| [SnowPerf_AG01](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag01) | `COUNT(DISTINCT x) > 0` | 3.0x | Yes |
| [SnowPerf_AG02](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag02) | `COUNT(DISTINCT x) > 1` | 2.6x | Opt-in |
| [SnowPerf_AG03](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag03) | `ARRAY_SIZE(ARRAY_AGG(x))` | 2.4x | Opt-in |
| [SnowPerf_AG04](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag04) | Sorted `ARRAY_AGG(...)[0]` | 1.4x | No |
| [SnowPerf_AG05](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag05) | `SELECT DISTINCT` over window aggregates | 3.0x | No |
| [SnowPerf_AG06](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag06) | Exact `COUNT(DISTINCT x)` (off by default) | 3.3x | No |
| [SnowPerf_AG07](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag07) | `MAX(ts::DATE)` instead of `MAX(ts)::DATE` | 149x | Opt-in |
| [SnowPerf_AG08](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag08) | Window totals, then `ROW_NUMBER() = 1` | 4.3x | No |
| [SnowPerf_AG09](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag09) | `COUNT(DISTINCT a \|\| b)` | 3.5x | Opt-in |
| [SnowPerf_AG10](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag10) | `ARRAY_CONTAINS(x, ARRAY_AGG(y))` | 13x | No |
| [SnowPerf_AG11](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag11) | `ROW_NUMBER() = 1` keeping only the keys | 3.1x | Some cases |
| [SnowPerf_AG12](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ag12) | `ROW_NUMBER() = 1` sorted by its own partition keys | 2.2x | No |
| [SnowPerf_SQ01](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_sq01) | `(SELECT COUNT(*) ...) > 0` instead of `EXISTS` | 1.6x | Some cases |
| [SnowPerf_SQ02](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_sq02) | `UNION` where `UNION ALL` may do | 10x | Some cases |
| [SnowPerf_SQ03](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_sq03) | `EXISTS` on an `OR` of different keys | 40x | No |
| [SnowPerf_SQ04](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_sq04) | Several correlated subqueries on one table | 2.1x | No |
| [SnowPerf_OB01](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ob01) | `ORDER BY` in a CTE or subquery | 8.4x | Some cases |
| [SnowPerf_OB02](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ob02) | Unpartitioned `ROW_NUMBER() ... = 1` | 3.5x | No |
| [SnowPerf_OB03](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ob03) | `QUALIFY ts = MAX(ts) OVER ()` | 54x | No |
| [SnowPerf_OB04](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ob04) | `ORDER BY ts::DATE LIMIT 10` | 1.3x | No |
| [SnowPerf_OB05](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ob05) | `COUNT(*) OVER ()` with `LIMIT` | 3.7x | No |
| [SnowPerf_OB06](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ob06) | `ORDER BY` at the end of a view | 11x | Opt-in |
| [SnowPerf_WN01](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_wn01) | Running total with the default window frame | 2.4x | Opt-in |
| [SnowPerf_EX01](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ex01) | `CURRENT_TIMESTAMP()::DATE` | Allows stored results | Some cases |
| [SnowPerf_EX02](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ex02) | Recursive CTE that generates a series | 6.5x | No |
| [SnowPerf_EX03](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ex03) | Runs of single-row `INSERT`s | 13x | No |
| [SnowPerf_EX04](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ex04) | `SPLIT(x, ',')[0]` | 4.0x | Some cases |
| [SnowPerf_EX05](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ex05) | `TO_DATE(TO_CHAR(ts, ...))` or `ts::VARCHAR::DATE` | 9.5x | Some cases |
| [SnowPerf_EX06](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ex06) | `GROUP BY TO_CHAR(ts, 'YYYY-MM')` | 1.6x | No |
| [SnowPerf_EX07](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ex07) | `REGEXP_REPLACE` and similar with a plain pattern | 2.5x | Some cases |
| [SnowPerf_EX08](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/rules.md#snowperf_ex08) | `LOWER(x) LIKE '%word%'` | 1.4x | Opt-in |

## Are the fixes safe?

Fixes that are on by default are meant to return the same results. To check this, 511 queries were run on Snowflake before and after fixing, over rows with nulls, month ends, midnights and different time zones. All 511 matched.

"Opt-in" fixes can change results in unusual cases, such as ties in a window's sort order or columns of different types. Each rule's page says when. They are only applied with `snowperf_unsafe_fixes = True`.

Some problems are reported but not fixed, because the edit could be wrong:

- The code is inside a Jinja loop, or right next to an `{% if %}` block.
- The edit would touch Jinja code or lose a comment.
- The expression is in the `SELECT` list of a grouped query, and `GROUP BY` would no longer match it.

The default fixes assume three things:

- `DATE_INPUT_FORMAT` has its default value, `AUTO`.
- Text columns do not use a case-insensitive collation.
- Computed columns that other code reads by name have an alias. Without one, Snowflake names the column after the expression, so a rewrite renames it.

## Settings

```ini
[sqlfluff]
dialect = snowflake

[sqlfluff:rules]
# Apply the opt-in fixes.
snowperf_unsafe_fixes = False
# Turn on SnowPerf_AG06.
snowperf_flag_exact_distinct = False
# How many single-row INSERTs in a row to report.
snowperf_insert_run_length = 3
# Functions reported by SnowPerf_PR03. This replaces the default list.
snowperf_nonpruning_functions = upper,lower,trim
```

Turn a rule off with `exclude_rules = SnowPerf_SQ02`, or for one line with `-- noqa: SnowPerf_SQ02`. You can also select a group: `snowperf.pruning`, `snowperf.joins`, `snowperf.aggregates`, `snowperf.subqueries`, `snowperf.sorting`, `snowperf.windows` or `snowperf.expressions`.

## dbt

Install SQLFluff's [dbt templater](https://docs.sqlfluff.com/en/stable/configuration/templating/dbt.html) next to your adapter:

```shell
pip install sqlfluff-templater-dbt dbt-snowflake git+https://github.com/jaysobel/sqlfluff-snowperf@v0.4.0
```

Then put this in `.sqlfluff`, beside `dbt_project.yml`:

```ini
[sqlfluff]
templater = dbt
dialect = snowflake
rules = snowperf
```

**Use a target where your models are already built.** SQLFluff only sees SQL that dbt renders. Code inside `{% if is_incremental() %}` is skipped until the model's table exists in the target, and that is often where the most important filters are.

**The Jinja templater also works, but sees less.** It needs no Snowflake connection and always includes `is_incremental()` blocks. It does not know macros from packages, so models that use them may be partly skipped. It also [renders `var()` as a placeholder](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/adoption.md#what-may-be-missed), which can hide problems. Set `load_macros_from_path = macros` under `[sqlfluff:templater:jinja]` for your own macros.

**Problems inside a macro are not reported.** SQLFluff hides results on code that a macro wrote. You can [lint the compiled SQL](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/adoption.md#what-may-be-missed) to see them.

**Files over 20,000 bytes are skipped.** SQLFluff prints a warning and still passes. Raise `large_file_skip_byte_limit` to include them.

### Adding it to an existing project

For a large project, start with [the adoption guide](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/adoption.md). It has settings that fail only on the costliest patterns, and a check that ignores problems on lines you did not change.

1. Run `sqlfluff lint models --rules snowperf` and look at the results before fixing anything.
2. Exclude rules that do not suit your project. `SnowPerf_SQ02` (`UNION`) and `SnowPerf_PR03` (functions in filters) usually report the most.
3. Run `sqlfluff fix models --rules snowperf` on a branch, read the diff, and build the changed models.
4. From then on, [check only changed lines](https://github.com/jaysobel/sqlfluff-snowperf/blob/main/docs/adoption.md#check-only-changed-lines) in CI, or lint changed files with pre-commit:

```yaml
- repo: https://github.com/sqlfluff/sqlfluff
  rev: 4.6.1
  hooks:
    - id: sqlfluff-lint
      additional_dependencies:
        - git+https://github.com/jaysobel/sqlfluff-snowperf@v0.4.0
        - sqlfluff-templater-dbt
        - dbt-snowflake
```

## What it cannot see

The rules do not know your table sizes, clustering or data types. A finding on a small table may not be worth changing. The pruning rules matter most on large tables that are loaded or clustered in order of the filtered column.

## Contributing

```shell
uv venv && uv pip install -e ".[dev]"
.venv/bin/pytest -n auto
.venv/bin/python scripts/build_docs.py  # after changing a rule's docstring
```

A new rule needs evidence: a query plan or timing pair in `benchmarks/`, plus passing and failing cases in `test/rules/test_cases/`.

MIT licensed. Not affiliated with Snowflake or SQLFluff.
