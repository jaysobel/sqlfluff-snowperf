# Evidence

Measured in December 2026 on Snowflake 10.44 (AWS), with an X-Small warehouse and stored results turned off. The data was Snowflake's own TPC-H sample at scale factor 10, plus two tables built from it: 15 million events sorted by time, and 1.5 million users.

Times are the median of three runs, after one discarded warm-up. Raw numbers are in [timings.json](../benchmarks/timings.json), and query plans in [plans.txt](../benchmarks/plans.txt). Queries that passed 20 seconds were cancelled and ran once. The pairs from the array of unique values onwards were timed in a second session, where the warehouse ran up to three times slower. Compare speedups, not times, between the two.

## Behind the rules

| Comparison | Rule | Slow form | Recommended | Speedup |
| --- | --- | --- | --- | --- |
| Count distinct above zero | AG01 | 1.3 s | 442 ms | 3.0x |
| Count distinct above one | AG02 | 1.3 s | 485 ms | 2.6x |
| Array built to be counted | AG03 | 2.2 s | 924 ms | 2.4x |
| Array built for its first item | AG04 | 2.3 s | 1.7 s | 1.4x |
| `DISTINCT` over a window sum | AG05 | 1.5 s | 495 ms | 3.0x |
| Exact and approximate distinct | AG06 | 593 ms | 182 ms | 3.3x |
| `COUNT(*)` subquery and `EXISTS` | SQ01 | 363 ms | 234 ms | 1.6x |
| `UNION` and `UNION ALL` | SQ02 | 972 ms | 96 ms | 10x |
| `ORDER BY` in a CTE | OB01 | 662 ms | 79 ms | 8.4x |
| Unpartitioned `ROW_NUMBER` | OB02 | 1.3 s | 362 ms | 3.5x |
| `DATEDIFF` filter | PR01 | 306 ms | 15 ms | 20x |
| `TO_CHAR` filter | PR02 | 405 ms | 19 ms | 21x |
| Regular expression and `CONTAINS` | PR04 | 304 ms | 169 ms | 1.8x |
| Left join on `OR` | JN01 | Over 20 s | 49 ms | Over 400x |
| Inequality join, with and without a key | JN02 | Over 20 s | 128 ms | Over 150x |
| Join on `IN` and on `OR` | JN03 | Over 20 s | 86 ms | Over 230x |
| Join key cast to text | JN04 | 476 ms | 133 ms | 3.6x |
| Default and `ROWS` window frame | WN01 | 2.8 s | 1.2 s | 2.4x |
| Recursive series, 3,000 rows | EX02 | 52 ms | 8 ms | 6.5x |
| `SPLIT` and `SPLIT_PART` | EX04 | 866 ms | 218 ms | 4.0x |
| Date through text | EX05 | 842 ms | 89 ms | 9.5x |
| `ts::VARCHAR::DATE` and `ts::DATE` | EX05 | 1.3 s | 114 ms | 11x |
| Array of unique values built to be counted | AG03 | 5.2 s | 1.7 s | 3.1x |
| `MAX` of a converted column | AG07 | 298 ms | 2 ms | 149x |
| Window sum, then one row per group | AG08 | 5.0 s | 1.1 s | 4.3x |
| Distinct joined strings and distinct pairs | AG09 | 3.4 s | 965 ms | 3.5x |
| Distinct arrays and distinct hashes | AG09 | 2.4 s | 344 ms | 6.9x |
| Array built to test membership | AG10 | 14.9 s | 1.1 s | 13x |
| First row per key and `SELECT DISTINCT` | AG11 | 844 ms | 268 ms | 3.1x |
| Earliest row per key and `MIN` | AG11 | 850 ms | 430 ms | 2.0x |
| First row per key, sorted by that key, and `ANY_VALUE` | AG12 | 735 ms | 332 ms | 2.2x |
| `EXISTS` on an `OR` of two keys | SQ03 | 6.2 s | 156 ms | 40x |
| `EXISTS` on a key `OR` an outer test | SQ03 | 9.8 s | 68 ms | 144x |
| Three correlated subqueries and one join | SQ04 | 3.6 s | 1.7 s | 2.1x |
| `MAX(ts) OVER ()` and a subquery | OB03 | 2.6 s | 48 ms | 54x |
| Top ten by `ts::DATE` | OB04 | 1.2 s | 937 ms | 1.3x |
| Top ten by `COALESCE(ts, ...)` | OB04 | 2.4 s | 990 ms | 2.4x |
| `COUNT(*) OVER ()` with `LIMIT` | OB05 | 4.3 s | 1.2 s | 3.7x |
| `ORDER BY` in a view that is then summed | OB06 | 596 ms | 55 ms | 11x |
| Date minus a column | PR01 | 25 ms | 13 ms | 1.9x |
| Month rebuilt from parts, in a filter | PR05 | 312 ms | 30 ms | 10x |
| Month rebuilt from parts, in `GROUP BY` | PR05 | 326 ms | 275 ms | 1.2x |
| Month rebuilt from text, in `GROUP BY` | PR05 | 916 ms | 255 ms | 3.6x |
| `ARRAY_CONTAINS` filter and `IN` | PR06 | 596 ms | 25 ms | 24x |
| Join on a key `OR` a null key | JN02 | 2.3 s | 57 ms | 41x |
| Join on concatenated keys | JN05 | 11.8 s | 2.0 s | 5.9x |
| Running total by self join | JN06 | 6.0 s | 303 ms | 20x |
| Range join and `ASOF JOIN` | JN07 | 1.8 s | 312 ms | 5.9x |
| `GROUP BY` text and `DATE_TRUNC` | EX06 | 439 ms | 269 ms | 1.6x |
| `REGEXP_REPLACE` and `REPLACE` | EX07 | 781 ms | 316 ms | 2.5x |
| `REGEXP_SUBSTR` and `SPLIT_PART` | EX07 | 839 ms | 200 ms | 4.2x |
| `REGEXP_COUNT` and `LENGTH` | EX07 | 520 ms | 337 ms | 1.5x |
| `LOWER(x) LIKE` and `ILIKE`, on emails | EX08 | 428 ms | 305 ms | 1.4x |
| `LOWER(x) LIKE` and `ILIKE`, on longer comments | EX08 | 1.2 s | 841 ms | 1.4x |
| `LOWER(x) LIKE ANY` and `ILIKE ANY` | EX08 | 1.2 s | 848 ms | 1.4x |

The EX08 pairs are the median of seven runs. Other patterns ranged from 1.1x, for a word that no comment contains, to 1.7x for a prefix. Every Unicode character was also compared with every printable ASCII character as a pattern, apart from the wildcards and the backslash. `LOWER(x) LIKE` and `ILIKE` differed on two characters, `İ` and `ſ`. `UPPER(x) LIKE` differed on more, such as `ß`.

Single-row inserts (EX03) were timed once: ten separate inserts took 5.38 s, and one insert of ten rows took 0.41 s.

For EX01, a repeated query was answered from stored results with `CURRENT_DATE()`, and was run again with `CURRENT_TIMESTAMP()::DATE`, `GETDATE()::DATE` and `DATE_TRUNC('day', CURRENT_TIMESTAMP())`.

`MERGE` with `WHEN NOT MATCHED` and an `OR` of two keys (JN01) was also cancelled after 20 seconds.

## Which filters prune

Each filter below was planned against a table of 32 partitions sorted by the filtered column.

| Reads only matching partitions | Reads all 32 |
| --- | --- |
| `TO_DATE(ts)`, `ts::DATE`, `DATE_TRUNC`, `YEAR`, `EXTRACT`, `LAST_DAY`, `TIME_SLICE` | `DATEDIFF`, `TIMESTAMPDIFF`, one date minus another, `DATE_FROM_PARTS`, `ARRAY_CONTAINS` |
| `DATEADD` on the column, `+`, `*`, `ABS`, `FLOOR` | `ROUND`, `HASH`, `MD5` |
| `COALESCE(col, constant)`, `NULLIF`, `CASE`, `IFF`, `DECODE` | `TO_CHAR`, `::VARCHAR` |
| `LEFT`, `SUBSTR(col, 1, n)`, `LIKE 'x%'` | `RIGHT`, `ILIKE 'x%'`, `LIKE '%x'`, `RLIKE` |
| `EQUAL_NULL`, `IS NOT DISTINCT FROM` | `UPPER`, `LOWER`, `TRIM`, `REPLACE`, `SPLIT_PART`, `LPAD` |
| Casting a number to another numeric type | `TO_DATE`, `TRY_TO_DATE` or `TRY_CAST` on a text column |

So the common advice never to wrap a filtered column in a function is too broad. `TO_DATE(ts) = '2024-01-01'` is fine.

## Tested and left out

These are often recommended, but gave the same plan or no useful speedup here.

| Tip | Result |
| --- | --- |
| Avoid `SELECT *` in a CTE | Same plan |
| Replace `IN` with `EXISTS` | Same plan |
| Remove `DISTINCT` inside `IN (...)` | Same plan |
| Move a filter on a group key from `HAVING` to `WHERE` | Same plan |
| Use `QUALIFY` instead of a `ROW_NUMBER` subquery | Same plan |
| Use `COUNT(*)` instead of `COUNT(1)` | Same plan |
| Remove `DISTINCT` from `MAX(DISTINCT x)` | 1.0x (491 ms to 471 ms) |
| Remove `DISTINCT` from the branches of a `UNION` | 0.8x (958 ms to 1.1 s) |
| Use `SAMPLE` instead of `ORDER BY RANDOM()` | 0.9x (499 ms to 529 ms) |
| Parse JSON once in a CTE | 1.0x (3.0 s to 2.9 s) |
| Use `CONTAINS` instead of `LIKE '%x%'` | 1.0x (157 ms to 156 ms) |
| Use `LOWER` instead of `ILIKE` | 0.7x (324 ms to 440 ms) |
| Use `MAX_BY` instead of `QUALIFY` for the latest row | 0.5x (861 ms to 1.7 s) |
| Use `NOT EXISTS` instead of `NOT IN` | 1.0x (132 ms to 131 ms) |
| Replace `LEFT JOIN ... IS NULL` with `NOT EXISTS` | Both run as an anti join |
| Use `LIKE ANY` instead of several `LIKE`s | Same plan |
| Use `RANK` instead of a correlated `MAX` for the latest row | 0.5x (580 ms to 1.1 s) |
| Use a window sum instead of a self join for share of total | 0.9x (651 ms to 714 ms) |
| Merge `UNION ALL` branches over one table into a `CASE` | 0.9x (156 ms to 168 ms) |
| Test the join key, not another column, in an anti join | 1.1x (1.7 s to 1.6 s) |
| Add `NULLS LAST` to `ORDER BY ts DESC LIMIT 10` | 0.9x (193 ms to 225 ms) |

Some tips did help, but are too narrow for a rule: `TRANSLATE` instead of nested single-character `REPLACE` calls (3.0x), and `TRY_PARSE_JSON` alone instead of checking with it and then calling `PARSE_JSON` (1.9x).

Two more help a little and make the query harder to read, so they are not reported:

- Several `COUNT(DISTINCT CASE WHEN ... THEN x END)` over one table can become a `SELECT DISTINCT` and `COUNT_IF`. That was 1.3x with four counts and 2.2x with eight.
- `ARRAY_SIZE(SPLIT(x, ','))` can become a sum of `LENGTH`s: 1.4x (478 ms to 342 ms).

An inner join on an `OR` of two keys is also not reported. Snowflake splits it into separate hash joins. It took 9.7 times as long as a join on one key, but only 2.3 times as long as writing out the two joins with `UNION`.

## Reproduce it

You need the `bench` extra, a schema you can write to, and a connection named in Snowflake's `connections.toml`. Timing uses about ten minutes of an X-Small warehouse.

```shell
snow sql -c my_connection --schema scratch -f benchmarks/setup.sql
python benchmarks/plans.py my_connection my_db.scratch
python benchmarks/timings.py my_connection my_db.scratch
python benchmarks/verify_fixes.py my_connection my_db.scratch
```
