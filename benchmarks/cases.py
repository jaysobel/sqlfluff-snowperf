"""(name, slower candidate, faster candidate) pairs."""

T = "snowflake_sample_data.tpch_sf10"
CASES = [
    # aggregation
    (
        "cd_gt_0",
        f"select l_suppkey, count(distinct l_orderkey) > 0 from {T}.lineitem group by 1",
        f"select l_suppkey, count(l_orderkey) > 0 from {T}.lineitem group by 1",
    ),
    (
        "cd_gt_1",
        f"select l_suppkey from {T}.lineitem group by 1 having count(distinct l_orderkey) > 1",
        f"select l_suppkey from {T}.lineitem group by 1 having min(l_orderkey) <> max(l_orderkey)",
    ),
    (
        "approx",
        f"select l_suppkey, count(distinct l_orderkey) from {T}.lineitem group by 1",
        f"select l_suppkey, approx_count_distinct(l_orderkey) from {T}.lineitem group by 1",
    ),
    (
        "max_distinct",
        f"select l_suppkey, max(distinct l_orderkey) from {T}.lineitem group by 1",
        f"select l_suppkey, max(l_orderkey) from {T}.lineitem group by 1",
    ),
    (
        "in_distinct",
        f"select count(*) from {T}.orders where o_custkey in (select distinct c_custkey from {T}.customer)",
        f"select count(*) from {T}.orders where o_custkey in (select c_custkey from {T}.customer)",
    ),
    (
        "in_union",
        f"select count(*) from {T}.customer where c_custkey in (select o_custkey from {T}.orders union select user_id from events)",
        f"select count(*) from {T}.customer where c_custkey in (select o_custkey from {T}.orders union all select user_id from events)",
    ),
    (
        "union_branch_distinct",
        f"select distinct l_orderkey from {T}.lineitem union select distinct o_orderkey from {T}.orders",
        f"select l_orderkey from {T}.lineitem union select o_orderkey from {T}.orders",
    ),
    (
        "union_vs_all",
        f"select l_orderkey, l_linenumber, 1 from {T}.lineitem union select o_orderkey, 0, 2 from {T}.orders",
        f"select l_orderkey, l_linenumber, 1 from {T}.lineitem union all select o_orderkey, 0, 2 from {T}.orders",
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
        "select user_id, array_agg(event_id) within group (order by ts)[0] from events group by 1",
        "select user_id, min_by(event_id, ts) from events group by 1",
    ),
    (
        "distinct_window",
        f"select distinct l_suppkey, sum(l_quantity) over (partition by l_suppkey) from {T}.lineitem",
        f"select l_suppkey, sum(l_quantity) from {T}.lineitem group by 1",
    ),
    (
        "having_key",
        f"select l_shipdate, count(*) from {T}.lineitem group by 1 having l_shipdate = '1995-01-01'",
        f"select l_shipdate, count(*) from {T}.lineitem where l_shipdate = '1995-01-01' group by 1",
    ),
    # ordering
    (
        "cte_order_by",
        f"with a as (select l_orderkey, l_quantity from {T}.lineitem order by l_quantity) select l_orderkey, sum(l_quantity) from a group by 1",
        f"with a as (select l_orderkey, l_quantity from {T}.lineitem) select l_orderkey, sum(l_quantity) from a group by 1",
    ),
    (
        "cte_order_by_passthru",
        f"with a as (select l_orderkey, l_quantity from {T}.lineitem order by l_quantity) select l_orderkey, l_quantity * 2 from a",
        f"with a as (select l_orderkey, l_quantity from {T}.lineitem) select l_orderkey, l_quantity * 2 from a",
    ),
    (
        "global_rn1",
        "select * from events qualify row_number() over (order by amount) = 1",
        "select * from events order by amount limit 1",
    ),
    (
        "order_random",
        "select event_id from events order by random() limit 1000",
        "select event_id from events sample (1000 rows)",
    ),
    (
        "rn_subquery",
        "select * from (select *, row_number() over (partition by user_id order by ts) rn from events) where rn = 1",
        "select *, row_number() over (partition by user_id order by ts) rn from events qualify rn = 1",
    ),
    # pruning
    (
        "p_to_date",
        "select sum(amount) from events where to_date(ts) = '1995-01-01'",
        "select sum(amount) from events where ts >= '1995-01-01' and ts < '1995-01-02'",
    ),
    (
        "p_cast_date",
        "select sum(amount) from events where ts::date = '1995-01-01'",
        "select sum(amount) from events where ts >= '1995-01-01' and ts < '1995-01-02'",
    ),
    (
        "p_trunc_month",
        "select sum(amount) from events where date_trunc('month', ts) = '1995-01-01'",
        "select sum(amount) from events where ts >= '1995-01-01' and ts < '1995-02-01'",
    ),
    (
        "p_year",
        "select sum(amount) from events where year(ts) = 1995",
        "select sum(amount) from events where ts >= '1995-01-01' and ts < '1996-01-01'",
    ),
    (
        "p_year_date",
        f"select sum(l_quantity) from {T}.lineitem where year(l_shipdate) = 1995",
        f"select sum(l_quantity) from {T}.lineitem where l_shipdate >= '1995-01-01' and l_shipdate < '1996-01-01'",
    ),
    (
        "p_extract_year",
        "select sum(amount) from events where extract(year from ts) = 1995",
        "select sum(amount) from events where ts >= '1995-01-01' and ts < '1996-01-01'",
    ),
    (
        "p_date_part",
        "select sum(amount) from events where date_part('year', ts) = 1995",
        "select sum(amount) from events where ts >= '1995-01-01' and ts < '1996-01-01'",
    ),
    (
        "p_to_char",
        "select sum(amount) from events where to_char(ts, 'YYYY-MM-DD') = '1995-01-01'",
        "select sum(amount) from events where ts >= '1995-01-01' and ts < '1995-01-02'",
    ),
    (
        "p_to_char_month",
        "select sum(amount) from events where to_char(ts, 'YYYY-MM') = '1995-01'",
        "select sum(amount) from events where ts >= '1995-01-01' and ts < '1995-02-01'",
    ),
    (
        "p_cast_varchar",
        f"select sum(o_totalprice) from {T}.orders where o_orderkey::varchar = '12345'",
        f"select sum(o_totalprice) from {T}.orders where o_orderkey = 12345",
    ),
    (
        "p_datediff",
        "select sum(amount) from events where datediff('day', ts, '1998-08-01'::date) <= 7",
        "select sum(amount) from events where ts >= dateadd('day', -7, '1998-08-01'::date)",
    ),
    (
        "p_dateadd",
        "select sum(amount) from events where dateadd('day', 7, ts) >= '1998-08-01'",
        "select sum(amount) from events where ts >= dateadd('day', -7, '1998-08-01'::timestamp_ntz)",
    ),
    (
        "p_arith",
        f"select sum(o_totalprice) from {T}.orders where o_orderkey + 1 = 12345",
        f"select sum(o_totalprice) from {T}.orders where o_orderkey = 12345 - 1",
    ),
    (
        "p_mult",
        f"select sum(o_totalprice) from {T}.orders where o_orderkey * 2 < 24690",
        f"select sum(o_totalprice) from {T}.orders where o_orderkey < 24690 / 2",
    ),
    (
        "p_coalesce_date",
        "select sum(amount) from events where coalesce(event_day, '1900-01-01') = '1995-01-01'",
        "select sum(amount) from events where event_day = '1995-01-01'",
    ),
    (
        "p_coalesce_str",
        "select sum(amount) from events where coalesce(day_str, '') = '1995-01-01'",
        "select sum(amount) from events where day_str = '1995-01-01'",
    ),
    (
        "p_nvl_num",
        f"select sum(o_totalprice) from {T}.orders where nvl(o_orderkey, 0) = 12345",
        f"select sum(o_totalprice) from {T}.orders where o_orderkey = 12345",
    ),
    (
        "p_left",
        "select sum(amount) from events where left(sku, 8) = '19950101'",
        "select sum(amount) from events where startswith(sku, '19950101')",
    ),
    (
        "p_substr",
        "select sum(amount) from events where substr(sku, 1, 8) = '19950101'",
        "select sum(amount) from events where startswith(sku, '19950101')",
    ),
    (
        "p_like_prefix",
        "select sum(amount) from events where sku like '19950101%'",
        "select sum(amount) from events where startswith(sku, '19950101')",
    ),
    (
        "p_ilike_prefix",
        "select sum(amount) from events where sku ilike '19950101%'",
        "select sum(amount) from events where startswith(sku, '19950101')",
    ),
    (
        "p_upper",
        "select sum(amount) from events where upper(sku) = '19950101-1'",
        "select sum(amount) from events where sku = '19950101-1'",
    ),
    (
        "p_trim",
        "select sum(amount) from events where trim(sku) = '19950101-1'",
        "select sum(amount) from events where sku = '19950101-1'",
    ),
    (
        "p_rlike",
        "select sum(amount) from events where sku rlike '^19950101.*'",
        "select sum(amount) from events where startswith(sku, '19950101')",
    ),
    (
        "p_like_leading",
        "select sum(amount) from events where sku like '%19950101%'",
        "select sum(amount) from events where startswith(sku, '19950101')",
    ),
    (
        "p_str_to_date",
        "select sum(amount) from events where to_date(day_str) = '1995-01-01'",
        "select sum(amount) from events where day_str = '1995-01-01'",
    ),
    (
        "p_case",
        "select sum(amount) from events where case when event_day = '1995-01-01' then true else false end",
        "select sum(amount) from events where event_day = '1995-01-01'",
    ),
    (
        "p_iff",
        "select sum(amount) from events where iff(event_day = '1995-01-01', 1, 0) = 1",
        "select sum(amount) from events where event_day = '1995-01-01'",
    ),
    (
        "p_concat",
        "select sum(amount) from events where day_str || 'x' = '1995-01-01x'",
        "select sum(amount) from events where day_str = '1995-01-01'",
    ),
    (
        "p_subq_const",
        "select sum(amount) from events where event_day = (select max('1995-01-01'::date))",
        "select sum(amount) from events where event_day = '1995-01-01'",
    ),
    # joins
    (
        "j_or",
        f"select count(*) from {T}.supplier s join users u on s.s_suppkey = u.user_id or s.s_nationkey = u.nullable_id",
        f"select count(*) from {T}.supplier s join users u on s.s_suppkey = u.user_id",
    ),
    (
        "j_or_common",
        f"select count(*) from {T}.supplier s join users u on (s.s_suppkey = u.user_id and u.segment = 'A') or (s.s_suppkey = u.user_id and u.segment = 'B')",
        f"select count(*) from {T}.supplier s join users u on s.s_suppkey = u.user_id and (u.segment = 'A' or u.segment = 'B')",
    ),
    (
        "j_range",
        f"select count(*) from {T}.supplier s join users u on u.user_id between s.s_suppkey and s.s_suppkey + 5",
        f"select count(*) from {T}.supplier s join users u on s.s_suppkey = u.user_id",
    ),
    (
        "j_not_in",
        "select count(*) from events where user_id not in (select nullable_id from users where nullable_id is not null)",
        "select count(*) from events e where not exists (select 1 from users u where u.nullable_id = e.user_id)",
    ),
    (
        "j_not_in_nullable",
        "select count(*) from events where amount not in (select nullable_id from users)",
        "select count(*) from events e where not exists (select 1 from users u where u.nullable_id = e.amount)",
    ),
    (
        "j_left_null",
        "select count(*) from events e left join users u on u.user_id = e.user_id where u.user_id is null",
        "select count(*) from events e where not exists (select 1 from users u where u.user_id = e.user_id)",
    ),
    (
        "j_left_filter",
        "select count(*) from events e left join users u on u.user_id = e.user_id where u.segment = 'BUILDING'",
        "select count(*) from events e join users u on u.user_id = e.user_id where u.segment = 'BUILDING'",
    ),
    (
        "j_equal_null",
        "select count(*) from events e join users u on equal_null(u.nullable_id, e.user_id)",
        "select count(*) from events e join users u on u.nullable_id = e.user_id",
    ),
    (
        "j_not_distinct",
        "select count(*) from events e join users u on u.nullable_id is not distinct from e.user_id",
        "select count(*) from events e join users u on u.nullable_id = e.user_id",
    ),
    (
        "j_coalesce",
        "select count(*) from events e join users u on coalesce(u.nullable_id, -1) = coalesce(e.user_id, -1)",
        "select count(*) from events e join users u on u.nullable_id = e.user_id",
    ),
    (
        "j_cast",
        "select count(*) from events e join users u on u.user_id_str = e.user_id::varchar",
        "select count(*) from events e join users u on u.user_id = e.user_id",
    ),
    (
        "j_in_vs_exists",
        "select count(*) from events where user_id in (select user_id from users)",
        "select count(*) from events e where exists (select 1 from users u where u.user_id = e.user_id)",
    ),
    # scans and expressions
    (
        "s_cte_star",
        f"with a as (select * from {T}.lineitem) select sum(l_quantity) from a",
        f"with a as (select l_quantity from {T}.lineitem) select sum(l_quantity) from a",
    ),
    (
        "s_cte_twice",
        "with a as (select * from events) select (select sum(amount) from a where event_day = '1995-01-01') x, (select sum(amount) from a where event_day = '1996-01-01') y",
        "select (select sum(amount) from events where event_day = '1995-01-01') x, (select sum(amount) from events where event_day = '1996-01-01') y",
    ),
    (
        "s_parse_json_repeat",
        "select parse_json(payload):a::int, parse_json(payload):b::varchar, parse_json(payload):c::varchar from events",
        "with p as (select parse_json(payload) j from events) select j:a::int, j:b::varchar, j:c::varchar from p",
    ),
    (
        "s_like_contains",
        "select count(*) from events where email like '%123%'",
        "select count(*) from events where contains(email, '123')",
    ),
    (
        "s_like_noglob",
        "select count(*) from events where day_str like '1995-01-01'",
        "select count(*) from events where day_str = '1995-01-01'",
    ),
    ("s_count_star_1", "select count(1) from events", "select count(*) from events"),
    (
        "s_recursive",
        "with recursive n as (select 1 as i union all select i + 1 from n where i < 1000) select count(*) from n",
        "select count(*) from (select row_number() over (order by null) i from table(generator(rowcount => 1000)))",
    ),
]
