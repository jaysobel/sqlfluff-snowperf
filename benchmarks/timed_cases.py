"""Pairs worth paying to run. Outputs are kept small so that result writing does not dominate."""

T = "snowflake_sample_data.tpch_sf10"
# Small enough that a pairwise join is slow rather than endless.
E = "(select * from events limit 200000) e"
U = "(select * from users limit 50000) u"


def n(sql):
    return f"select count(*) from ({sql})"


CASES = [
    (
        "count_distinct_gt_0",
        f"select l_suppkey, count(distinct l_orderkey) > 0 from {T}.lineitem group by 1",
        f"select l_suppkey, count(l_orderkey) > 0 from {T}.lineitem group by 1",
    ),
    (
        "count_distinct_gt_1",
        f"select l_suppkey from {T}.lineitem group by 1 having count(distinct l_orderkey) > 1",
        f"select l_suppkey from {T}.lineitem group by 1 having min(l_orderkey) <> max(l_orderkey)",
    ),
    (
        "approx_count_distinct",
        f"select count(distinct l_orderkey) from {T}.lineitem",
        f"select approx_count_distinct(l_orderkey) from {T}.lineitem",
    ),
    (
        "max_distinct",
        f"select l_suppkey, max(distinct l_orderkey) from {T}.lineitem group by 1",
        f"select l_suppkey, max(l_orderkey) from {T}.lineitem group by 1",
    ),
    (
        "in_union",
        f"select count(*) from {T}.customer where c_custkey in (select o_custkey from {T}.orders union select user_id from events)",
        f"select count(*) from {T}.customer where c_custkey in (select o_custkey from {T}.orders union all select user_id from events)",
    ),
    (
        "union_branch_distinct",
        n(
            f"select distinct l_orderkey from {T}.lineitem union select distinct o_orderkey from {T}.orders"
        ),
        n(
            f"select l_orderkey from {T}.lineitem union select o_orderkey from {T}.orders"
        ),
    ),
    (
        "union_vs_union_all",
        n(
            f"select l_orderkey, l_linenumber from {T}.lineitem union select o_orderkey, 0 from {T}.orders"
        ),
        n(
            f"select l_orderkey, l_linenumber from {T}.lineitem union all select o_orderkey, 0 from {T}.orders"
        ),
    ),
    (
        "scalar_count_exists",
        "select count(*) from users u where (select count(*) from events e where e.user_id = u.user_id) > 0",
        "select count(*) from users u where exists (select 1 from events e where e.user_id = u.user_id)",
    ),
    (
        "array_size_agg",
        f"select l_suppkey, array_size(array_agg(distinct l_partkey)) from {T}.lineitem group by 1",
        f"select l_suppkey, count(distinct l_partkey) from {T}.lineitem group by 1",
    ),
    (
        "array_agg_first",
        n(
            "select user_id, array_agg(event_id) within group (order by ts)[0] x from events group by 1 having x > 0"
        ),
        n("select user_id, min_by(event_id, ts) x from events group by 1 having x > 0"),
    ),
    (
        "distinct_window",
        f"select distinct l_suppkey, sum(l_quantity) over (partition by l_suppkey) from {T}.lineitem",
        f"select l_suppkey, sum(l_quantity) from {T}.lineitem group by 1",
    ),
    (
        "cte_order_by",
        "with a as (select user_id, amount from events order by amount) select mod(user_id, 10), sum(amount) from a group by 1",
        "with a as (select user_id, amount from events) select mod(user_id, 10), sum(amount) from a group by 1",
    ),
    (
        "global_row_number",
        "select * from events qualify row_number() over (order by amount) = 1",
        "select * from events order by amount limit 1",
    ),
    (
        "order_by_random",
        "select * from events order by random() limit 1000",
        "select * from events sample (1000 rows)",
    ),
    (
        "filter_datediff",
        "select sum(amount) from events where datediff('day', ts, '1998-08-01'::date) <= 7",
        "select sum(amount) from events where ts >= dateadd('day', -7, '1998-08-01'::date)",
    ),
    (
        "filter_to_char",
        "select sum(amount) from events where to_char(ts, 'YYYY-MM-DD') = '1995-01-01'",
        "select sum(amount) from events where ts::date = '1995-01-01'",
    ),
    (
        "join_cast",
        "select count(*) from events e join users u on u.user_id_str = e.user_id::varchar",
        "select count(*) from events e join users u on u.user_id = e.user_id",
    ),
    (
        "parse_json_repeat",
        "select sum(parse_json(payload):a::int), max(parse_json(payload):b::varchar), max(parse_json(payload):c::varchar) from events",
        "with p as (select parse_json(payload) j from events) select sum(j:a::int), max(j:b::varchar), max(j:c::varchar) from p",
    ),
    (
        "regex_contains",
        "select count(*) from events where regexp_like(email, '.*123.*')",
        "select count(*) from events where contains(email, '123')",
    ),
    (
        "like_contains",
        "select count(*) from events where email like '%123%'",
        "select count(*) from events where contains(email, '123')",
    ),
    (
        "ilike_vs_lower",
        "select count(*) from events where email ilike '%user123%'",
        "select count(*) from events where contains(lower(email), 'user123')",
    ),
    (
        "split_index",
        "select count(distinct split(sku, '-')[0]::varchar) from events",
        "select count(distinct split_part(sku, '-', 1)) from events",
    ),
    (
        "date_via_char",
        "select max(to_date(to_char(ts, 'YYYY-MM-DD'))) from events",
        "select max(ts::date) from events",
    ),
    (
        "window_range_vs_rows",
        n(
            "select sum(amount) over (partition by user_id order by ts) x from events qualify x > 0"
        ),
        n(
            "select sum(amount) over (partition by user_id order by ts rows between unbounded preceding and current row) x from events qualify x > 0"
        ),
    ),
    (
        "latest_row",
        n(
            "select user_id, event_id from events qualify row_number() over (partition by user_id order by ts desc) = 1"
        ),
        n("select user_id, max_by(event_id, ts) x from events group by 1 having x > 0"),
    ),
    (
        "multi_count_distinct",
        f"select count(distinct l_partkey), count(distinct l_suppkey), count(distinct l_orderkey) from {T}.lineitem",
        f"select approx_count_distinct(l_partkey), approx_count_distinct(l_suppkey), approx_count_distinct(l_orderkey) from {T}.lineitem",
    ),
    (
        "recursive_series",
        "with recursive n as (select 1 as i union all select i + 1 from n where i < 3000) select count(*) from n",
        "select count(*) from (select row_number() over (order by null) i from table(generator(rowcount => 3000)))",
    ),
    (
        "join_or_vs_one_key",
        "select count(*) from events e join users u on e.user_id = u.user_id or e.event_id = u.nullable_id",
        "select count(*) from events e join users u on e.user_id = u.user_id",
    ),
    (
        "join_or_vs_union",
        "select count(*) from (select e.event_id, u.user_id from events e join users u on e.user_id = u.user_id or e.event_id = u.nullable_id)",
        "select count(*) from (select e.event_id, u.user_id from events e join users u on e.user_id = u.user_id union select e.event_id, u.user_id from events e join users u on e.event_id = u.nullable_id)",
    ),
    (
        "left_join_or",
        f"select count(coalesce(u.user_id, 0)) from {E} left join {U} on e.user_id = u.user_id or e.event_id = u.nullable_id",
        f"select count(coalesce(u.user_id, v.user_id, 0)) from {E} left join {U} on e.user_id = u.user_id left join {U[:-1]}v on e.event_id = v.nullable_id",
    ),
    (
        "join_in_columns",
        f"select count(*) from {E} join {U} on e.user_id in (u.user_id, u.nullable_id)",
        f"select count(*) from {E} join {U} on e.user_id = u.user_id or e.user_id = u.nullable_id",
    ),
    (
        "join_inequality",
        f"select count(*) from {E} join {U} on e.user_id > u.user_id",
        f"select count(*) from {E} join {U} on e.user_id > u.user_id and e.user_id % 1000 = u.user_id % 1000",
    ),
    (
        "join_lower",
        "select count(*) from events e join users u on lower(e.email) = lower(u.email)",
        "select count(*) from events e join users u on e.email = u.email",
    ),
    (
        "not_in",
        "select count(*) from events where user_id not in (select user_id from users where segment = 'BUILDING')",
        "select count(*) from events e where not exists (select 1 from users u where u.user_id = e.user_id and u.segment = 'BUILDING')",
    ),
    (
        "in_union_large",
        f"select count(*) from {T}.orders where o_orderkey in (select l_orderkey from {T}.lineitem union select event_id from events)",
        f"select count(*) from {T}.orders where o_orderkey in (select l_orderkey from {T}.lineitem union all select event_id from events)",
    ),
    (
        "max_distinct_wide",
        f"select max(distinct l_orderkey), max(distinct l_partkey) from {T}.lineitem",
        f"select max(l_orderkey + 0), max(l_partkey + 0) from {T}.lineitem",
    ),
]
