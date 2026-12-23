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
    (
        "max_of_expression",
        "select max(ts::date) from events",
        "select max(ts)::date from events",
    ),
    (
        "window_then_dedupe",
        "select count(*), sum(s) from (select user_id, sum(amount) over (partition by user_id) s from events qualify row_number() over (partition by user_id order by ts)=1)",
        "select count(*), sum(s) from (select user_id, sum(amount) s from events group by user_id)",
    ),
    (
        "count_distinct_concat",
        "select count(distinct user_id||'-'||event_day) from events",
        "select count(distinct user_id, event_day) from events",
    ),
    (
        "array_membership",
        "select count_if(f) from (select user_id, array_contains('1998-01-01'::variant, array_agg(day_str)) f from events group by 1)",
        "select count_if(f) from (select user_id, count_if(day_str='1998-01-01')>0 f from events group by 1)",
    ),
    (
        "array_unique_agg",
        "select sum(n) from (select user_id, array_size(array_unique_agg(event_day)) n from events group by 1)",
        "select sum(n) from (select user_id, count(distinct event_day) n from events group by 1)",
    ),
    (
        "global_window_max",
        "select event_id, sku, email from events qualify ts = max(ts) over ()",
        "select event_id, sku, email from events where ts=(select max(ts) from events)",
    ),
    (
        "limit_by_date",
        "select * from events order by ts::date desc nulls last limit 10",
        "select * from events order by ts desc nulls last limit 10",
    ),
    (
        "limit_by_coalesce",
        "select * from events order by coalesce(ts,'1970-01-01'::timestamp_ntz) desc nulls last limit 10",
        "select * from events order by ts desc nulls last limit 10",
    ),
    (
        "count_over_limit",
        "select *, count(*) over () n from events where amount > 1000 order by ts limit 10",
        "select *, (select count(*) from events where amount > 1000) n from events where amount > 1000 order by ts limit 10",
    ),
    (
        "exists_or",
        "select count(*) from (select * from users where user_id<=20000) u where exists(select 1 from (select * from events where ts<'1992-01-09') e where e.user_id=u.user_id or e.email=u.email)",
        "select count(*) from (select * from users where user_id<=20000) u where exists(select 1 from (select * from events where ts<'1992-01-09') e where e.user_id=u.user_id) or exists(select 1 from (select * from events where ts<'1992-01-09') e where e.email=u.email)",
    ),
    (
        "exists_or_outer",
        "select count(*) from (select * from users where user_id<=20000) u where exists(select 1 from (select * from events where ts<'1992-01-09') e where e.user_id=u.user_id or u.segment='BUILDING')",
        "select count(*) from (select * from users where user_id<=20000) u where u.segment='BUILDING' or exists(select 1 from (select * from events where ts<'1992-01-09') e where e.user_id=u.user_id)",
    ),
    (
        "repeated_subquery",
        "select sum(a),sum(b),sum(c) from (select (select count(*) from events e where e.user_id=u.user_id) a,(select sum(amount) from events e where e.user_id=u.user_id) b,(select max(ts)::date-'1990-01-01'::date from events e where e.user_id=u.user_id) c from users u)",
        "select sum(a),sum(b),sum(c) from (select coalesce(a,0) a,b,c from users u left join (select user_id,count(*) a,sum(amount) b,max(ts)::date-'1990-01-01'::date c from events group by 1) e on e.user_id=u.user_id)",
    ),
    (
        "concat_join",
        "select count(*) from snowflake_sample_data.tpch_sf10.lineitem l join snowflake_sample_data.tpch_sf10.partsupp p on l.l_partkey||'-'||l.l_suppkey=p.ps_partkey||'-'||p.ps_suppkey",
        "select count(*) from snowflake_sample_data.tpch_sf10.lineitem l join snowflake_sample_data.tpch_sf10.partsupp p on l.l_partkey=p.ps_partkey and l.l_suppkey=p.ps_suppkey",
    ),
    (
        "self_join_total",
        "with m as (select event_id,ts,amount,user_id%500 g from events where ts<'1992-03-01') select count(*),sum(t) from (select a.event_id,sum(b.amount) t from m a join m b on b.g=a.g and b.ts<=a.ts group by a.event_id)",
        "with m as (select event_id,ts,amount,user_id%500 g from events where ts<'1992-03-01') select count(*),sum(t) from (select event_id,sum(amount) over(partition by g order by ts) t from m)",
    ),
    (
        "asof",
        "with m as (select event_id,ts,amount,user_id%2000 g from events where ts<'1992-03-01') select count(*),sum(v) from (select a.event_id,b.amount v from m a left join m b on b.g=a.g and b.ts<=a.ts qualify row_number() over(partition by a.event_id order by b.ts desc)=1)",
        "with m as (select event_id,ts,amount,user_id%2000 g from events where ts<'1992-03-01') select count(*),sum(b.amount) from m a asof join m b match_condition(a.ts>=b.ts) on b.g=a.g",
    ),
    (
        "join_or_null",
        "select count(*) from (select * from events where ts<'1992-01-09') e join (select * from users where user_id<=20000) u on u.nullable_id=e.user_id or u.nullable_id is null",
        "select sum(c) from (select count(*) c from (select * from events where ts<'1992-01-09') e join (select * from users where user_id<=20000) u on u.nullable_id=e.user_id union all select count(*) from (select * from events where ts<'1992-01-09') e cross join (select 1 from (select * from users where user_id<=20000) where nullable_id is null))",
    ),
    (
        "group_by_to_char",
        "select to_char(ts,'YYYY-MM') m, sum(amount) from events group by 1 order by 1 limit 10",
        "select to_char(date_trunc('month',ts),'YYYY-MM') m, sum(amount) from events group by date_trunc('month',ts) order by 1 limit 10",
    ),
    (
        "regexp_replace",
        "select max(regexp_replace(sku,'-','_')) from events",
        "select max(replace(sku,'-','_')) from events",
    ),
    (
        "regexp_substr",
        "select max(regexp_substr(sku,'[^-]+',1,2)) from events",
        "select max(split_part(sku,'-',2)) from events",
    ),
    (
        "regexp_count",
        "select sum(regexp_count(email,'@')) from events",
        "select sum(length(email)-length(replace(email,'@'))) from events",
    ),
    (
        "date_subtraction",
        "select count(*), sum(amount) from events where '1998-08-05'::date - event_day <= 7",
        "select count(*), sum(amount) from events where event_day >= '1998-08-05'::date - 7",
    ),
    (
        "rebuilt_date_filter",
        "select count(*), sum(amount) from events where date_from_parts(year(ts),month(ts),1)='1998-07-01'",
        "select count(*), sum(amount) from events where date_trunc('month',ts)='1998-07-01'",
    ),
    (
        "rebuilt_date_group",
        "select date_from_parts(year(ts),month(ts),1) m, count(*) from events group by 1 order by 1 limit 5",
        "select date_trunc('month',ts)::date m, count(*) from events group by 1 order by 1 limit 5",
    ),
    (
        "rebuilt_date_text",
        "select to_date(to_char(ts,'YYYY-MM')||'-01') m, count(*) from events group by 1 order by 1 limit 5",
        "select date_trunc('month',ts)::date m, count(*) from events group by 1 order by 1 limit 5",
    ),
    (
        "array_filter",
        "select count(*), sum(amount) from events where array_contains(day_str::variant, split('1998-07-01,1998-07-02',','))",
        "select count(*), sum(amount) from events where day_str in ('1998-07-01','1998-07-02')",
    ),
    (
        "latest_correlated_max",
        "select count(*),sum(amount) from events e where ts=(select max(ts) from events x where x.user_id=e.user_id)",
        "select count(*),sum(amount) from (select amount from events qualify rank() over(partition by user_id order by ts desc nulls last)=1)",
    ),
    (
        "share_of_total",
        "select sum(r) from (select e.amount/t.s r from events e join (select user_id,sum(amount) s from events group by 1) t on t.user_id=e.user_id)",
        "select sum(r) from (select amount/sum(amount) over(partition by user_id) r from events)",
    ),
    (
        "union_all_same_table",
        "select user_id%10 k,'small' b,count(*) c from events where amount<50000 group by 1 union all select user_id%10,'mid',count(*) from events where amount>=50000 and amount<200000 group by 1 union all select user_id%10,'big',count(*) from events where amount>=200000 group by 1",
        "select user_id%10 k,case when amount<50000 then 'small' when amount<200000 then 'mid' else 'big' end b,count(*) c from events where amount is not null group by 1,2",
    ),
    (
        "anti_join_column",
        "select count(*),max(o.o_comment) from snowflake_sample_data.tpch_sf10.orders o left join snowflake_sample_data.tpch_sf10.lineitem l on l.l_orderkey=o.o_orderkey where l.l_partkey is null",
        "select count(*),max(o.o_comment) from snowflake_sample_data.tpch_sf10.orders o left join snowflake_sample_data.tpch_sf10.lineitem l on l.l_orderkey=o.o_orderkey where l.l_orderkey is null",
    ),
    (
        "nulls_last",
        "select * from events order by ts desc limit 10",
        "select * from events order by ts desc nulls last limit 10",
    ),
    (
        "nested_replace",
        "select max(replace(replace(replace(replace(email,'@',''),'.',''),'u',''),'s','')) from events",
        "select max(translate(email,'@.us','')) from events",
    ),
    (
        "json_try_parse",
        "select count(case when try_parse_json(payload) is not null then parse_json(payload) end) from events",
        "select count(try_parse_json(payload)) from events",
    ),
    (
        "first_row_keys",
        "select count(*) from (select user_id from events qualify row_number() over (partition by user_id order by ts)=1)",
        "select count(*) from (select distinct user_id from events)",
    ),
    (
        "first_row_min",
        "select count(*), max(ts) from (select user_id, ts from events qualify row_number() over (partition by user_id order by ts)=1)",
        "select count(*), max(ts) from (select user_id, min(ts) ts from events group by user_id)",
    ),
    (
        "count_distinct_array",
        "select count(distinct array_construct(user_id, event_day)) from events",
        "select count(distinct hash(user_id, event_day)) from events",
    ),
    (
        "many_distinct_4",
        "select count(distinct case when mod(event_id,4)=0 then user_id end) c0, count(distinct case when mod(event_id,4)=1 then user_id end) c1, count(distinct case when mod(event_id,4)=2 then user_id end) c2, count(distinct case when mod(event_id,4)=3 then user_id end) c3 from events",
        "select count_if(m=0 and user_id is not null) c0, count_if(m=1 and user_id is not null) c1, count_if(m=2 and user_id is not null) c2, count_if(m=3 and user_id is not null) c3 from (select distinct mod(event_id,4) m, user_id from events)",
    ),
    (
        "many_distinct_8",
        "select count(distinct case when mod(event_id,8)=0 then user_id end) c0, count(distinct case when mod(event_id,8)=1 then user_id end) c1, count(distinct case when mod(event_id,8)=2 then user_id end) c2, count(distinct case when mod(event_id,8)=3 then user_id end) c3, count(distinct case when mod(event_id,8)=4 then user_id end) c4, count(distinct case when mod(event_id,8)=5 then user_id end) c5, count(distinct case when mod(event_id,8)=6 then user_id end) c6, count(distinct case when mod(event_id,8)=7 then user_id end) c7 from events",
        "select count_if(m=0 and user_id is not null) c0, count_if(m=1 and user_id is not null) c1, count_if(m=2 and user_id is not null) c2, count_if(m=3 and user_id is not null) c3, count_if(m=4 and user_id is not null) c4, count_if(m=5 and user_id is not null) c5, count_if(m=6 and user_id is not null) c6, count_if(m=7 and user_id is not null) c7 from (select distinct mod(event_id,8) m, user_id from events)",
    ),
    (
        "row_number_own_key",
        "select count(*), sum(amount) from (select user_id, amount from events qualify row_number() over (partition by user_id order by user_id)=1)",
        "select count(*), sum(amount) from (select user_id, any_value(amount) amount from events group by user_id)",
    ),
    (
        "date_through_text",
        "select count(distinct ts::varchar::date) from events",
        "select count(distinct ts::date) from events",
    ),
    (
        "array_size_split_len",
        "select sum(array_size(split(day_str,'-'))) from events",
        "select sum(length(day_str)-length(replace(day_str,'-',''))+1) from events",
    ),
    (
        "view_order_by",
        "select sum(amount) from (select * from events order by user_id)",
        "select sum(amount) from (select * from events)",
    ),
    (
        "many_distinct_4",
        "select count(distinct case when mod(event_id,4)=0 then user_id end) c0, count(distinct case when mod(event_id,4)=1 then user_id end) c1, count(distinct case when mod(event_id,4)=2 then user_id end) c2, count(distinct case when mod(event_id,4)=3 then user_id end) c3 from events",
        "select count_if(m=0 and user_id is not null) c0, count_if(m=1 and user_id is not null) c1, count_if(m=2 and user_id is not null) c2, count_if(m=3 and user_id is not null) c3 from (select distinct mod(event_id,4) m, user_id from events)",
    ),
    (
        "many_distinct_8",
        "select count(distinct case when mod(event_id,8)=0 then user_id end) c0, count(distinct case when mod(event_id,8)=1 then user_id end) c1, count(distinct case when mod(event_id,8)=2 then user_id end) c2, count(distinct case when mod(event_id,8)=3 then user_id end) c3, count(distinct case when mod(event_id,8)=4 then user_id end) c4, count(distinct case when mod(event_id,8)=5 then user_id end) c5, count(distinct case when mod(event_id,8)=6 then user_id end) c6, count(distinct case when mod(event_id,8)=7 then user_id end) c7 from events",
        "select count_if(m=0 and user_id is not null) c0, count_if(m=1 and user_id is not null) c1, count_if(m=2 and user_id is not null) c2, count_if(m=3 and user_id is not null) c3, count_if(m=4 and user_id is not null) c4, count_if(m=5 and user_id is not null) c5, count_if(m=6 and user_id is not null) c6, count_if(m=7 and user_id is not null) c7 from (select distinct mod(event_id,8) m, user_id from events)",
    ),
    (
        "row_number_own_key",
        "select count(*), sum(amount) from (select user_id, amount from events qualify row_number() over (partition by user_id order by user_id)=1)",
        "select count(*), sum(amount) from (select user_id, any_value(amount) amount from events group by user_id)",
    ),
    (
        "date_through_text",
        "select count(distinct ts::varchar::date) from events",
        "select count(distinct ts::date) from events",
    ),
    (
        "array_size_split_len",
        "select sum(array_size(split(day_str,'-'))) from events",
        "select sum(length(day_str)-length(replace(day_str,'-',''))+1) from events",
    ),
    (
        "view_order_by",
        "select sum(amount) from (select * from events order by user_id)",
        "select sum(amount) from (select * from events)",
    ),
    (
        "lower_like_contains",
        "select count(*) from events where lower(email) like '%user123%'",
        "select count(*) from events where email ilike '%user123%'",
    ),
    (
        "lower_like_prefix",
        "select count(*) from events where lower(email) like 'user123%'",
        "select count(*) from events where email ilike 'user123%'",
    ),
    (
        "lower_like_suffix",
        "select count(*) from events where lower(email) like '%99@example.com'",
        "select count(*) from events where email ilike '%99@example.com'",
    ),
    (
        "upper_like_contains",
        "select count(*) from events where upper(email) like '%USER123%'",
        "select count(*) from events where email ilike '%user123%'",
    ),
    (
        "lower_like_text",
        f"select count(*) from {T}.orders where lower(o_comment) like '%special%requests%'",
        f"select count(*) from {T}.orders where o_comment ilike '%special%requests%'",
    ),
    (
        "lower_like_text_miss",
        f"select count(*) from {T}.orders where lower(o_comment) like '%zebra%'",
        f"select count(*) from {T}.orders where o_comment ilike '%zebra%'",
    ),
    (
        "lower_like_any",
        f"select count(*) from {T}.orders where lower(o_comment) like any ('%special%requests%', '%pending%deposits%')",
        f"select count(*) from {T}.orders where o_comment ilike any ('%special%requests%', '%pending%deposits%')",
    ),
]
