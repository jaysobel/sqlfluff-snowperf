# Rules

Generated from the rule docstrings by `scripts/build_docs.py`.

## Partition pruning

### SnowPerf_PR01

Name: `snowperf.datediff_filter`. Automatic fix: some cases.

`DATEDIFF` on a column in a filter prevents partition pruning.

Snowflake cannot work out from `DATEDIFF(...) <= 7` which micro-partitions
might match, so it reads all of them. Compare the column with a date
calculated from the constant side instead.

`CURRENT_DATE - created_on <= 7` has the same problem, and is reported when
one side is clearly a date.

The fix covers the `day` unit on a single column. It returned the same rows
for `DATE` and all three `TIMESTAMP` types. Other units are reported only.

**Anti-pattern**

```sql
SELECT *
FROM events
WHERE DATEDIFF('day', created_at, CURRENT_DATE()) <= 7
```

**Best practice**

```sql
SELECT *
FROM events
WHERE TO_DATE(created_at) >= DATEADD('day', -7, CURRENT_DATE())
```

### SnowPerf_PR02

Name: `snowperf.string_cast_filter`. Automatic fix: some cases.

Converting a column to a string in a filter prevents partition pruning.

`TO_CHAR(ts, 'YYYY-MM-DD') = '2024-01-01'` reads every partition, while
`TO_DATE(ts) = '2024-01-01'` prunes. The same applies to casting a number
to `VARCHAR`: convert the constant, not the column.

The fix covers the formats `YYYY-MM-DD`, `YYYYMMDD`, `YYYY-MM`,
`YYYYMM` and `YYYY` compared with a matching string, or with a number when
the text is then cast to one, as in `TO_CHAR(ts, 'YYYYMMDD')::INT`.

**Anti-pattern**

```sql
SELECT * FROM events WHERE TO_CHAR(created_at, 'YYYY-MM-DD') = '2024-01-01'
```

**Best practice**

```sql
SELECT * FROM events WHERE TO_DATE(created_at) = '2024-01-01'
```

### SnowPerf_PR03

Name: `snowperf.function_filter`. Automatic fix: no.

Filtering on a function that Snowflake cannot prune through.

Functions such as `UPPER`, `TRIM`, `REPLACE`, `SPLIT_PART` and
`TRY_TO_DATE` hide the column's minimum and maximum values, so every
partition is read. Clean the column when loading it, or compare it directly.

This matters on large tables that are ordered or clustered by the column.
Functions known to prune, such as `TO_DATE` and `COALESCE`, are not
reported. Neither are tests that could not prune anyway, such as `<>`,
`NOT IN` and `LIKE '%...'`.

**Anti-pattern**

```sql
SELECT * FROM events WHERE REPLACE(day_text, '-', '') = '20240101'
```

**Best practice**

```sql
SELECT * FROM events WHERE day_text = '2024-01-01'
```

### SnowPerf_PR04

Name: `snowperf.plain_regex`. Automatic fix: opt-in.

Regular expression used for a plain text match.

`RLIKE '.*error.*'` runs the regular expression engine on every row.
`CONTAINS` is about twice as fast, and `STARTSWITH` can prune partitions,
which a regular expression never does.

In a Snowflake pattern `.` does not match a newline, so results can differ
for multi-line text. The rewrite is therefore only applied when
`snowperf_unsafe_fixes` is on.

**Anti-pattern**

```sql
SELECT * FROM logs WHERE REGEXP_LIKE(message, '.*timeout.*')
```

**Best practice**

```sql
SELECT * FROM logs WHERE CONTAINS(message, 'timeout')
```

### SnowPerf_PR05

Name: `snowperf.rebuilt_date`. Automatic fix: some cases.

Start of a month or year rebuilt from its parts.

`DATE_FROM_PARTS(YEAR(ts), MONTH(ts), 1)` and `TO_DATE(TO_CHAR(ts, 'YYYY-MM')
|| '-01')` take a date apart and put it back together. In a filter they also
prevent partition pruning. `DATE_TRUNC` does neither.

The older `DATEADD(month, DATEDIFF(month, '1970-01-01', ts), '1970-01-01')`
is reported without a fix.

**Anti-pattern**

```sql
SELECT DATE_FROM_PARTS(YEAR(created_at), MONTH(created_at), 1) AS month
FROM orders
```

**Best practice**

```sql
SELECT DATE_TRUNC('month', TO_DATE(created_at)) AS month
FROM orders
```

### SnowPerf_PR06

Name: `snowperf.array_filter`. Automatic fix: opt-in.

Filter on a list kept in a string or array.

`ARRAY_CONTAINS(col::VARIANT, SPLIT('a,b', ','))` is a common way to pass a
list as one parameter, but it reads every partition. `col IN ('a', 'b')`
prunes.

The rewrite covers a literal list, and is only applied when
`snowperf_unsafe_fixes` is on. If the column is a number, the original never
matches anything and `IN` does.

**Anti-pattern**

```sql
SELECT * FROM orders
WHERE ARRAY_CONTAINS(region::VARIANT, SPLIT('east,west', ','))
```

**Best practice**

```sql
SELECT * FROM orders
WHERE region IN ('east', 'west')
```

## Joins

### SnowPerf_JN01

Name: `snowperf.outer_join_or`. Automatic fix: no.

Outer join on an `OR` of different keys.

Snowflake can split an `OR` of equalities into separate hash joins for an
inner join, but not for an outer join. There it compares every pair of rows.
Join once per key and combine the results, for example with `COALESCE`.
`MERGE` with `WHEN NOT MATCHED` behaves the same way.

The two forms can return different rows when both keys match but point to
different customers, so check which one you want.

An `OR` whose branches all share a key is fine, and so is
`a = b OR (a IS NULL AND b IS NULL)`. Neither is reported.

**Anti-pattern**

```sql
SELECT o.order_id, c.name
FROM orders AS o
LEFT JOIN customers AS c
    ON o.customer_id = c.customer_id OR o.email = c.email
```

**Best practice**

```sql
SELECT o.order_id, COALESCE(c1.name, c2.name) AS name
FROM orders AS o
LEFT JOIN customers AS c1 ON o.customer_id = c1.customer_id
LEFT JOIN customers AS c2 ON o.email = c2.email
```

### SnowPerf_JN02

Name: `snowperf.join_without_equality`. Automatic fix: no.

Join with no equality between the two tables.

Without an equality, Snowflake has no key to hash on and compares every pair
of rows. Add an equality, even a coarse one such as a date bucket. For
"latest row before this time", use `ASOF JOIN`.

Conditions that only mention one table are not reported, since they are
usually a deliberate way to attach a single row. Nor is a lone `<>`, which
asks for every pair by definition. These are left alone too, as there is
usually nothing better to write:

* joins to a calendar, recognised by a name such as `dim_date`, `months`
  or `calendar_spine`
* joins to a CTE that returns a single row
* tests on places, such as `ST_CONTAINS`, which Snowflake speeds up itself

**Anti-pattern**

```sql
SELECT e.event_id, s.session_id
FROM events AS e
INNER JOIN sessions AS s
    ON e.created_at BETWEEN s.started_at AND s.ended_at
```

**Best practice**

```sql
SELECT e.event_id, s.session_id
FROM events AS e
INNER JOIN sessions AS s
    ON
        e.user_id = s.user_id
        AND e.created_at BETWEEN s.started_at AND s.ended_at
```

### SnowPerf_JN03

Name: `snowperf.join_in_columns`. Automatic fix: opt-in.

Join on `IN` with a list of columns.

`a.id IN (b.id, b.old_id)` means the same as
`a.id = b.id OR a.id = b.old_id`, but Snowflake plans them differently. In
an inner join the `OR` form becomes hash joins, while the `IN` form
compares every pair of rows.

`IN` first converts the whole list to one type, so the results can differ if
the columns in it have different types. The rewrite is therefore only applied
when `snowperf_unsafe_fixes` is on. Outer joins are never rewritten, because
there both forms are slow.

**Anti-pattern**

```sql
SELECT o.order_id, c.name
FROM orders AS o
INNER JOIN customers AS c
    ON o.customer_id IN (c.customer_id, c.legacy_id)
```

**Best practice**

```sql
SELECT o.order_id, c.name
FROM orders AS o
INNER JOIN customers AS c
    ON (o.customer_id = c.customer_id OR o.customer_id = c.legacy_id)
```

### SnowPerf_JN04

Name: `snowperf.join_key_cast`. Automatic fix: no.

Join keys converted to strings.

Casting a key to `VARCHAR` makes the hash join compare strings, and hides
the key from join filtering. If both sides already share a type, remove the
casts. If they do not, fix the type once in the staging layer.

**Anti-pattern**

```sql
SELECT o.order_id
FROM orders AS o
INNER JOIN customers AS c
    ON o.customer_id::VARCHAR = c.customer_id::VARCHAR
```

**Best practice**

```sql
SELECT o.order_id
FROM orders AS o
INNER JOIN customers AS c ON o.customer_id = c.customer_id
```

### SnowPerf_JN05

Name: `snowperf.join_concat`. Automatic fix: opt-in.

Join on columns glued together with `||` or `CONCAT`.

Snowflake has to build and compare a string for every row. Separate
equalities compare the original columns, and can prune partitions.

The rewrite is only applied when `snowperf_unsafe_fixes` is on. Joined
strings can collide, so `'a-' || 'b'` matches `'a' || '-b'` and the separate
columns do not. The columns must also have matching types.

**Anti-pattern**

```sql
SELECT o.order_id, s.shipped_at
FROM orders AS o
INNER JOIN shipments AS s
    ON o.region || '-' || o.order_id = s.region || '-' || s.order_id
```

**Best practice**

```sql
SELECT o.order_id, s.shipped_at
FROM orders AS o
INNER JOIN shipments AS s
    ON o.region = s.region AND o.order_id = s.order_id
```

### SnowPerf_JN06

Name: `snowperf.self_join_running_total`. Automatic fix: no.

Running total calculated by joining a table to itself.

Matching every row with all the earlier rows for the same key makes the work
grow with the square of the rows per key. A window function reads the table
once. For a rolling total, use a frame such as `RANGE BETWEEN INTERVAL '30
days' PRECEDING AND CURRENT ROW`.

A `RANGE` frame gives tied rows the same total, as the join does.
A correlated subquery that does the same thing is reported too.

Joining each row to the later ones, to find the next date or to merge
overlapping periods, has the same cost. Use `LEAD`, or a frame such as `ROWS
BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING`.

**Anti-pattern**

```sql
SELECT a.order_id, SUM(b.amount) AS running_total
FROM orders AS a
INNER JOIN orders AS b
    ON a.user_id = b.user_id AND b.created_at <= a.created_at
GROUP BY a.order_id
```

**Best practice**

```sql
SELECT
    order_id,
    SUM(amount) OVER (
        PARTITION BY user_id ORDER BY created_at
        RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS running_total
FROM orders
```

### SnowPerf_JN07

Name: `snowperf.asof_join`. Automatic fix: no.

Latest earlier row found with a range join and `ROW_NUMBER`.

The join produces every earlier row for each key, and the window then sorts
them all to keep one. `ASOF JOIN` finds the closest row directly.

`ASOF JOIN` keeps rows with no match, as a left join does. Results can
differ when several rows are equally close, because either form may pick any
of them. The partition key must be unique in the left table.

**Anti-pattern**

```sql
SELECT t.trade_id, q.price
FROM trades AS t
LEFT JOIN quotes AS q
    ON t.symbol = q.symbol AND q.quoted_at <= t.traded_at
QUALIFY
    ROW_NUMBER() OVER (PARTITION BY t.trade_id ORDER BY q.quoted_at DESC) = 1
```

**Best practice**

```sql
SELECT t.trade_id, q.price
FROM trades AS t
ASOF JOIN quotes AS q
    MATCH_CONDITION (t.traded_at >= q.quoted_at)
    ON t.symbol = q.symbol
```

## Aggregation

### SnowPerf_AG01

Name: `snowperf.count_distinct_exists`. Automatic fix: yes.

`COUNT(DISTINCT x)` used only to test whether any value exists.

Counting distinct values has to track every value it has seen. Whether the
result is above zero does not depend on that: `COUNT(x)` is above zero in
exactly the same groups, and is far cheaper.

**Anti-pattern**

```sql
SELECT customer_id, COUNT(DISTINCT order_id) > 0 AS has_order
FROM orders
GROUP BY customer_id
```

**Best practice**

```sql
SELECT customer_id, COUNT(order_id) > 0 AS has_order
FROM orders
GROUP BY customer_id
```

### SnowPerf_AG02

Name: `snowperf.count_distinct_multiple`. Automatic fix: opt-in.

`COUNT(DISTINCT x)` used only to test for more than one value.

`MIN(x) <> MAX(x)` answers the same question in constant memory. The two
differ only when a group has no non-null values: the count comparison gives
`FALSE` and the `MIN`/`MAX` one gives `NULL`. In `HAVING` both drop
the group. Because of that difference, the rewrite is only applied when
`snowperf_unsafe_fixes` is on.

**Anti-pattern**

```sql
SELECT email
FROM users
GROUP BY email
HAVING COUNT(DISTINCT user_id) > 1
```

**Best practice**

```sql
SELECT email
FROM users
GROUP BY email
HAVING MIN(user_id) <> MAX(user_id)
```

### SnowPerf_AG03

Name: `snowperf.array_size_of_array_agg`. Automatic fix: opt-in.

`ARRAY_SIZE(ARRAY_AGG(x))` used to count.

This builds every array in full only to measure its length. `ARRAY_AGG`
skips nulls, just as `COUNT` does. `ARRAY_UNIQUE_AGG(x)` is treated as
`ARRAY_AGG(DISTINCT x)`.

The two differ for a `VARIANT` holding a JSON `null`, which only
`ARRAY_AGG` counts. The rewrite is therefore only applied when
`snowperf_unsafe_fixes` is on.

**Anti-pattern**

```sql
SELECT ARRAY_SIZE(ARRAY_AGG(DISTINCT sku)) FROM order_items
```

**Best practice**

```sql
SELECT COUNT(DISTINCT sku) FROM order_items
```

### SnowPerf_AG04

Name: `snowperf.array_agg_first`. Automatic fix: no.

Sorted `ARRAY_AGG` used to pick one value.

`ARRAY_AGG(x) WITHIN GROUP (ORDER BY y)[0]` sorts and stores every value to
keep one of them. `MIN_BY(x, y)` or `MAX_BY(x, y)` keeps only the best row
so far. There is no automatic fix: `ARRAY_AGG` skips null values of `x`
and `MIN_BY` does not.

**Anti-pattern**

```sql
SELECT user_id, ARRAY_AGG(plan) WITHIN GROUP (ORDER BY started_at)[0]
FROM subscriptions
GROUP BY user_id
```

**Best practice**

```sql
SELECT user_id, MIN_BY(plan, started_at)
FROM subscriptions
GROUP BY user_id
```

### SnowPerf_AG05

Name: `snowperf.distinct_window`. Automatic fix: no.

`SELECT DISTINCT` used to collapse window function output.

A partitioned window function returns a value for every input row, and
`DISTINCT` then removes the repeats. `GROUP BY` computes one row per
group from the start. For `FIRST_VALUE` and `LAST_VALUE`, use `MIN_BY`
and `MAX_BY`.

**Anti-pattern**

```sql
SELECT DISTINCT
    customer_id,
    SUM(amount) OVER (PARTITION BY customer_id) AS total
FROM orders
```

**Best practice**

```sql
SELECT
    customer_id,
    SUM(amount) AS total
FROM orders
GROUP BY customer_id
```

### SnowPerf_AG06

Name: `snowperf.approx_count_distinct`. Automatic fix: no.

Exact `COUNT(DISTINCT x)` where an estimate might do.

`APPROX_COUNT_DISTINCT` has an average error of about 1.6% and uses a small
fixed amount of memory. Whether an estimate is acceptable is a business
decision, so this rule is off until you set `snowperf_flag_exact_distinct`.

**Anti-pattern**

```sql
SELECT COUNT(DISTINCT session_id) FROM page_views
```

**Best practice**

```sql
SELECT APPROX_COUNT_DISTINCT(session_id) FROM page_views
```

### SnowPerf_AG07

Name: `snowperf.max_of_expression`. Automatic fix: opt-in.

`MAX` or `MIN` of a converted column.

Snowflake keeps the minimum and maximum of every column, so it can answer
`MAX(ts)` without reading any data. `MAX(ts::DATE)` reads the whole
column. Convert the result instead. This matters most in incremental models,
where the filter that uses the result then prunes as well.

Only queries on one table with no filter or grouping are reported, because
others have to read the data anyway. The rewrite is only applied when
`snowperf_unsafe_fixes` is on. Results can differ if the column is text, or
a `TIMESTAMP_TZ` with mixed offsets.

**Anti-pattern**

```sql
SELECT * FROM events
WHERE created_at >= (SELECT MAX(loaded_at::DATE) FROM daily_events)
```

**Best practice**

```sql
SELECT * FROM events
WHERE created_at >= (SELECT MAX(loaded_at)::DATE FROM daily_events)
```

### SnowPerf_AG08

Name: `snowperf.window_then_dedupe`. Automatic fix: no.

Window aggregates, then `ROW_NUMBER() = 1` to keep one row per group.

Every row gets the group's total, and then all but one row is thrown away.
`GROUP BY` computes one row per group from the start. This is the
`QUALIFY` version of what SnowPerf_AG05 reports for `DISTINCT`.

It is reported only when every selected column is either a partition key or
an aggregate over the same partition.

**Anti-pattern**

```sql
SELECT
    customer_id,
    SUM(amount) OVER (PARTITION BY customer_id) AS total
FROM orders
QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY created_at) = 1
```

**Best practice**

```sql
SELECT
    customer_id,
    SUM(amount) AS total
FROM orders
GROUP BY customer_id
```

### SnowPerf_AG09

Name: `snowperf.count_distinct_concat`. Automatic fix: opt-in.

`COUNT(DISTINCT a || '-' || b)` to count combinations.

This builds a string for every row. `COUNT(DISTINCT a, b)` compares the
columns directly, and is also more accurate: joined strings can collide, as
`'a-' || 'b'` and `'a' || '-b'` do. Both skip rows where any part is null.

`COUNT(DISTINCT ARRAY_CONSTRUCT(a, b))` is slow for the same reason. It does
count rows with a null part, so it is rewritten to `COUNT(DISTINCT HASH(a, b))`,
which counts them too. Two combinations can in theory share a 64-bit hash.

Because collisions are now counted correctly, the result can change. The
rewrite is only applied when `snowperf_unsafe_fixes` is on.

**Anti-pattern**

```sql
SELECT COUNT(DISTINCT user_id || '-' || order_date) FROM orders
```

**Best practice**

```sql
SELECT COUNT(DISTINCT user_id, order_date) FROM orders
```

### SnowPerf_AG10

Name: `snowperf.aggregate_membership`. Automatic fix: no.

List built only to test whether it contains a value.

`ARRAY_CONTAINS(value, ARRAY_AGG(x))` stores every value of `x` to answer
a yes or no question. `COUNT_IF(x = value) > 0` keeps only a count. The same
goes for searching the output of `LISTAGG`.

**Anti-pattern**

```sql
SELECT user_id, ARRAY_CONTAINS('pro'::VARIANT, ARRAY_AGG(plan)) AS was_pro
FROM subscriptions
GROUP BY user_id
```

**Best practice**

```sql
SELECT user_id, COUNT_IF(plan = 'pro') > 0 AS was_pro
FROM subscriptions
GROUP BY user_id
```

### SnowPerf_AG11

Name: `snowperf.first_row_of_keys`. Automatic fix: some cases.

`ROW_NUMBER() = 1` that only keeps what the window is grouped by.

When the query keeps nothing but the partition keys, it does not matter which
row comes first. `SELECT DISTINCT` gives the same rows without numbering and
sorting them.

The same goes for keeping the keys and the column that the window is sorted
by. That is `MIN` or `MAX` with `GROUP BY`.

`ORDER BY ts DESC` puts nulls first, so the original returns null for a
group with any null `ts`, while `MAX(ts)` skips them. That one rewrite is
only applied when `snowperf_unsafe_fixes` is on. The others are exact.

**Anti-pattern**

```sql
SELECT customer_id
FROM orders
QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY created_at) = 1
```

**Best practice**

```sql
SELECT DISTINCT customer_id
FROM orders
```

### SnowPerf_AG12

Name: `snowperf.unsorted_first_row`. Automatic fix: no.

`ROW_NUMBER() = 1` sorted by the columns it is partitioned by.

Within a partition those columns are all the same, so the sort decides nothing
and the query keeps an arbitrary row. `GROUP BY` with `ANY_VALUE` does that
without numbering the rows.

Often the real problem is that the wrong column is in `ORDER BY`. If you need
the latest row, sort by a date instead.

There is no automatic fix, because only you know which row is wanted.
`ANY_VALUE` can also take each column from a different row. Queries that
select `*` are not reported.

**Anti-pattern**

```sql
SELECT customer_id, region
FROM orders
QUALIFY ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY customer_id) = 1
```

**Best practice**

```sql
SELECT customer_id, ANY_VALUE(region) AS region
FROM orders
GROUP BY customer_id
```

## Subqueries and set operations

### SnowPerf_SQ01

Name: `snowperf.count_subquery_exists`. Automatic fix: some cases.

Scalar `COUNT(*)` subquery used to test for existence.

`(SELECT COUNT(*) ...) > 0` counts every matching row before comparing.
`EXISTS` becomes a semi join, or stops at the first match when the
subquery is not correlated.

**Anti-pattern**

```sql
SELECT u.user_id
FROM users AS u
WHERE (SELECT COUNT(*) FROM orders AS o WHERE o.user_id = u.user_id) > 0
```

**Best practice**

```sql
SELECT u.user_id
FROM users AS u
WHERE EXISTS (SELECT 1 FROM orders AS o WHERE o.user_id = u.user_id)
```

### SnowPerf_SQ02

Name: `snowperf.union_all`. Automatic fix: some cases.

Bare `UNION` where `UNION ALL` may be enough.

`UNION` compares every column of every row to remove duplicates. If the
branches cannot overlap, or duplicates are harmless, `UNION ALL` skips all
of that work. Usually only the author knows which applies, so there is no fix.
Write `UNION DISTINCT` to record that deduplication is intended.

Directly inside `IN (...)` or `EXISTS (...)` duplicates can never matter,
so there the fix is applied.

**Anti-pattern**

```sql
SELECT 'web' AS source, id FROM web_orders
UNION
SELECT 'app' AS source, id FROM app_orders
```

**Best practice**

```sql
SELECT 'web' AS source, id FROM web_orders
UNION ALL
SELECT 'app' AS source, id FROM app_orders
```

### SnowPerf_SQ03

Name: `snowperf.exists_or`. Automatic fix: no.

`EXISTS` whose link to the outer query is inside an `OR`.

Snowflake runs `EXISTS` as a hash join when there is an equality that must
hold. With `a.id = b.id OR a.email = b.email` there is none, so it compares
every pair of rows. Write one `EXISTS` per key and join them with `OR`.
For `NOT EXISTS`, join them with `AND`. The result is the same.

A test on the outer table alone has the same effect. Move it outside, and
check what should happen when the subquery's table is empty.

**Anti-pattern**

```sql
SELECT * FROM users AS u
WHERE EXISTS (
    SELECT 1 FROM orders AS o
    WHERE o.user_id = u.user_id OR o.email = u.email
)
```

**Best practice**

```sql
SELECT * FROM users AS u
WHERE
    EXISTS (SELECT 1 FROM orders AS o WHERE o.user_id = u.user_id)
    OR EXISTS (SELECT 1 FROM orders AS o WHERE o.email = u.email)
```

### SnowPerf_SQ04

Name: `snowperf.repeated_subquery`. Automatic fix: no.

Several correlated subqueries over the same table.

Each one becomes its own scan and join, even when they read the same table
and match on the same key. Group the table by that key once, and join to it.

`COUNT` gives 0 for a missing key and a left join gives null, so wrap counts
in `COALESCE(..., 0)`. Conditions that differ between the subqueries can move
into `COUNT_IF` or `IFF`.

**Anti-pattern**

```sql
SELECT
    u.user_id,
    (SELECT SUM(o.amount) FROM orders AS o WHERE o.user_id = u.user_id) AS paid,
    (SELECT MAX(o.day) FROM orders AS o WHERE o.user_id = u.user_id) AS last_day
FROM users AS u
```

**Best practice**

```sql
SELECT
    u.user_id,
    o.paid,
    o.last_day
FROM users AS u
LEFT JOIN (
    SELECT user_id, SUM(amount) AS paid, MAX(day) AS last_day
    FROM orders
    GROUP BY user_id
) AS o ON u.user_id = o.user_id
```

## Sorting

### SnowPerf_OB01

Name: `snowperf.inner_order_by`. Automatic fix: some cases.

`ORDER BY` in a CTE or derived table, without `LIMIT`.

The order of an inner query is not guaranteed to survive, yet Snowflake still
performs the sort. It is only skipped when the outer query sorts again, or
when the subquery feeds `IN` or `EXISTS`.

The fix removes the clause when the outer query has its own `GROUP BY` or
`ORDER BY`. Otherwise the final rows may currently arrive in order by
accident, so the rule reports the problem and leaves the choice to you.

**Anti-pattern**

```sql
WITH recent AS (
    SELECT user_id, amount FROM orders ORDER BY created_at
)

SELECT user_id, SUM(amount) FROM recent GROUP BY user_id
```

**Best practice**

```sql
WITH recent AS (
    SELECT user_id, amount FROM orders
)

SELECT user_id, SUM(amount) FROM recent GROUP BY user_id
```

### SnowPerf_OB02

Name: `snowperf.global_row_number`. Automatic fix: no.

Unpartitioned `ROW_NUMBER` used to keep the first few rows.

Without `PARTITION BY`, the window sorts the whole table and numbers every
row. `ORDER BY ... LIMIT` keeps only the best rows while it scans.

**Anti-pattern**

```sql
SELECT *
FROM events
QUALIFY ROW_NUMBER() OVER (ORDER BY created_at DESC) = 1
```

**Best practice**

```sql
SELECT *
FROM events
ORDER BY created_at DESC
LIMIT 1
```

### SnowPerf_OB03

Name: `snowperf.global_window_max`. Automatic fix: no.

Whole-table window used to keep the rows with the highest value.

`QUALIFY ts = MAX(ts) OVER ()` and an unpartitioned `RANK() ... = 1` read
and compare every row. Snowflake can often look up `SELECT MAX(ts)` without
reading the table, and then reads only the partitions that hold that value.

Repeat any `WHERE` clause inside the subquery. With `RANK` and `DESC`,
nulls come first, so the original returns the null rows if there are any.

**Anti-pattern**

```sql
SELECT * FROM snapshots
QUALIFY RANK() OVER (ORDER BY snapshot_date DESC) = 1
```

**Best practice**

```sql
SELECT * FROM snapshots
WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM snapshots)
```

### SnowPerf_OB04

Name: `snowperf.limit_by_expression`. Automatic fix: no.

`ORDER BY` a converted column with `LIMIT`.

For `ORDER BY ts DESC LIMIT 10`, Snowflake skips partitions that cannot
hold any of the top rows. It cannot do that for `ORDER BY ts::DATE`.

Sorting by the column itself gives a valid answer to the same question, but
may pick different rows among ties, so there is no automatic fix.

**Anti-pattern**

```sql
SELECT * FROM events ORDER BY created_at::DATE DESC LIMIT 100
```

**Best practice**

```sql
SELECT * FROM events ORDER BY created_at DESC LIMIT 100
```

### SnowPerf_OB05

Name: `snowperf.count_over_limit`. Automatic fix: no.

`COUNT(*) OVER ()` next to `LIMIT`.

This is a common way to show a page of results with a total. The window has
to hold every row, with every selected column, before `LIMIT` can drop any.
Counting in a separate subquery reads very little, and lets the main query
stop early. Repeat any `WHERE` clause in the subquery.

**Anti-pattern**

```sql
SELECT order_id, amount, COUNT(*) OVER () AS total_rows
FROM orders
ORDER BY created_at DESC
LIMIT 50
```

**Best practice**

```sql
SELECT order_id, amount, (SELECT COUNT(*) FROM orders) AS total_rows
FROM orders
ORDER BY created_at DESC
LIMIT 50
```

### SnowPerf_OB06

Name: `snowperf.view_order_by`. Automatic fix: opt-in.

`ORDER BY` at the end of a view or an ephemeral dbt model.

The sort runs every time something reads the view, even when the query only
counts or groups the rows. Sort in the query that shows the results.

Only `CREATE VIEW` statements and models that set `materialized='view'` or
`'ephemeral'` in their own `config()` are reported. The rule cannot see
settings in `dbt_project.yml`. Tables are not reported, because sorting one as
it is built can help later queries prune.

People who select from the view without their own `ORDER BY` may be used to
the order. The fix is therefore only applied when `snowperf_unsafe_fixes` is
on.

**Anti-pattern**

```sql
CREATE VIEW recent_orders AS
SELECT order_id, created_at FROM orders ORDER BY created_at
```

**Best practice**

```sql
CREATE VIEW recent_orders AS
SELECT order_id, created_at FROM orders
```

## Window functions

### SnowPerf_WN01

Name: `snowperf.default_window_frame`. Automatic fix: opt-in.

Running total that relies on the default window frame.

With `ORDER BY` and no frame, an aggregate uses `RANGE BETWEEN UNBOUNDED
PRECEDING AND CURRENT ROW`, which has to look for ties. The `ROWS` version
is about twice as fast.

The two give the same result only when the `ORDER BY` values are unique
within each partition. With ties, `RANGE` gives tied rows the same total.
The rewrite is therefore only applied when `snowperf_unsafe_fixes` is on.

**Anti-pattern**

```sql
SELECT SUM(amount) OVER (PARTITION BY user_id ORDER BY created_at) AS total
FROM orders
```

**Best practice**

```sql
SELECT
    SUM(amount) OVER (
        PARTITION BY user_id ORDER BY created_at
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS total
FROM orders
```

## Expressions and statements

### SnowPerf_EX01

Name: `snowperf.current_date`. Automatic fix: some cases.

Current timestamp cut down to a date.

Snowflake can return a stored result when the same query runs again and the
data has not changed. `CURRENT_TIMESTAMP` turns that off, even when only the
date is used. `CURRENT_DATE` keeps it, and gives the same date.

This helps repeated `SELECT` queries, such as those behind dashboards. It
makes no difference to a query that creates a table.

`DATE_TRUNC('day', CURRENT_TIMESTAMP())` is reported without a fix, because
it returns a timestamp rather than a date.

**Anti-pattern**

```sql
SELECT * FROM orders WHERE order_date = CURRENT_TIMESTAMP()::DATE
```

**Best practice**

```sql
SELECT * FROM orders WHERE order_date = CURRENT_DATE()
```

### SnowPerf_EX02

Name: `snowperf.recursive_series`. Automatic fix: no.

Recursive CTE used to generate a series.

A recursive CTE produces a number or date series one step at a time.
`GENERATOR` produces all the rows at once. `ROW_NUMBER` is needed because
`SEQ4()` may leave gaps.

**Anti-pattern**

```sql
WITH RECURSIVE days AS (
    SELECT '2024-01-01'::DATE AS day
    UNION ALL
    SELECT DATEADD('day', 1, day) FROM days WHERE day < '2024-12-31'
)

SELECT day FROM days
```

**Best practice**

```sql
SELECT
    DATEADD(
        'day', ROW_NUMBER() OVER (ORDER BY SEQ4()) - 1, '2024-01-01'::DATE
    ) AS day
FROM TABLE(GENERATOR(ROWCOUNT => 366))
```

### SnowPerf_EX03

Name: `snowperf.single_row_inserts`. Automatic fix: no.

Several single-row `INSERT` statements in a row.

Every `INSERT` is a separate transaction that writes at least one new
micro-partition. One statement with many rows does the work once and leaves
fewer small files. Set the shortest run to report with
`snowperf_insert_run_length`.

**Anti-pattern**

```sql
INSERT INTO colors (id, name) VALUES (1, 'red');
INSERT INTO colors (id, name) VALUES (2, 'green');
INSERT INTO colors (id, name) VALUES (3, 'blue');
```

**Best practice**

```sql
INSERT INTO colors (id, name) VALUES
(1, 'red'),
(2, 'green'),
(3, 'blue');
```

### SnowPerf_EX04

Name: `snowperf.split_part`. Automatic fix: some cases.

`SPLIT(...)[n]` used to take one part of a string.

`SPLIT` builds an array of every part. `SPLIT_PART` returns just the one
needed. It counts from 1, not 0, and `-1` is the last part.

When a part does not exist, the array gives `NULL` and `SPLIT_PART` gives an
empty string. So the fix covers only code where that cannot matter: the first
or last part cast to a string, and any part inside `NULLIF(TRIM(...), '')`.
Other positions are reported without a fix.

**Anti-pattern**

```sql
SELECT SPLIT(email, '@')[0]::VARCHAR AS local_part FROM users
```

**Best practice**

```sql
SELECT SPLIT_PART(email, '@', 1) AS local_part FROM users
```

### SnowPerf_EX05

Name: `snowperf.date_round_trip`. Automatic fix: some cases.

Timestamp formatted as text and parsed back into a date.

`TO_DATE(ts)` drops the time directly, and can prune partitions, which the
round trip through text cannot.

`ts::VARCHAR::DATE` is reported as well. It is not fixed, because the column
may hold a number, which cannot become a date directly.

**Anti-pattern**

```sql
SELECT TO_DATE(TO_CHAR(created_at, 'YYYY-MM-DD')) AS day FROM events
```

**Best practice**

```sql
SELECT TO_DATE(created_at) AS day FROM events
```

### SnowPerf_EX06

Name: `snowperf.group_by_formatted_date`. Automatic fix: no.

Grouping by a date formatted as text.

`GROUP BY TO_CHAR(ts, 'YYYY-MM')` formats every row, then compares strings.
Group by `DATE_TRUNC` and format the result, which formats each group once.

There is no automatic fix, because both the select list and the `GROUP BY`
have to change together.

**Anti-pattern**

```sql
SELECT TO_CHAR(created_at, 'YYYY-MM') AS month, SUM(amount) AS total
FROM orders
GROUP BY TO_CHAR(created_at, 'YYYY-MM')
```

**Best practice**

```sql
SELECT
    TO_CHAR(DATE_TRUNC('month', created_at), 'YYYY-MM') AS month,
    SUM(amount) AS total
FROM orders
GROUP BY DATE_TRUNC('month', created_at)
```

### SnowPerf_EX07

Name: `snowperf.plain_regex_function`. Automatic fix: some cases.

Regular expression used for a plain replace, split or count.

`REGEXP_REPLACE(x, '-', '_')` runs the regular expression engine to do what
`REPLACE` does directly. The fix covers patterns with no special characters.

Two others are reported without a fix. `REGEXP_SUBSTR(x, '[^,]+', 1, 2)`
does the job of `SPLIT_PART(x, ',', 2)`, but they treat missing and empty
parts differently. `REGEXP_COUNT(x, ',')` can be written as
`LENGTH(x) - LENGTH(REPLACE(x, ','))`.

**Anti-pattern**

```sql
SELECT REGEXP_REPLACE(phone, '-', '') AS phone FROM users
```

**Best practice**

```sql
SELECT REPLACE(phone, '-', '') AS phone FROM users
```

### SnowPerf_EX08

Name: `snowperf.case_insensitive_like`. Automatic fix: opt-in.

Column changed to one case so that `LIKE` ignores case.

`ILIKE` compares without changing the text first, and is about 1.4 times as
fast. Neither form prunes partitions. `LIKE ALL` is not reported, because
Snowflake has no `ILIKE ALL`.

`LOWER(x) LIKE '%Error%'` is reported as a mistake. Text in lower case never
contains the `E`, so the pattern cannot match. It is not fixed, because that
would change the results.

The two forms can differ on a few characters outside ASCII. `ILIKE '%s%'`
matches the old long s (U+017F), which `LOWER` leaves alone. `LOWER` turns
a Turkish dotted capital I into two characters, and `UPPER` turns the German
sharp s into `SS`. The rewrite is therefore only applied when
`snowperf_unsafe_fixes` is on. Patterns with an `ESCAPE`, a backslash or
characters outside ASCII are reported only.

**Anti-pattern**

```sql
SELECT * FROM logs WHERE LOWER(message) LIKE '%timeout%'
```

**Best practice**

```sql
SELECT * FROM logs WHERE message ILIKE '%timeout%'
```
