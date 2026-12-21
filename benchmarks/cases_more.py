"""Second screen. Same shape as cases.py."""

T = "snowflake_sample_data.tpch_sf10"
_G = "select sum(amount) from events where event_day = '1995-01-01'"
ORDERS = f"select sum(o_totalprice) from {T}.orders where o_orderkey = 12345"


def f(name, pred, good=_G):
    return (name, f"select sum(amount) from events where {pred}", good)


CASES = [
    f("q_datekey", "to_number(to_char(ts, 'YYYYMMDD')) = 19950101"),
    f("q_datediff_lt_curdate", "datediff('day', ts, current_date()) < 7"),
    f("q_datediff_month_0", "datediff('month', ts, '1995-01-01'::date) = 0"),
    f("q_datediff_date_col", "datediff('day', event_day, '1995-01-01'::date) = 0"),
    f("q_datediff_reversed", "datediff('day', '1995-01-01'::date, ts) = 0"),
    f("q_date_minus", "'1995-01-01'::date - event_day = 0"),
    f("q_timestampdiff", "timestampdiff('hour', ts, '1995-01-01'::timestamp_ntz) = 0"),
    f("q_date_fn", "date(ts) = '1995-01-01'"),
    f("q_date_between", "ts::date between '1995-01-01' and '1995-01-02'"),
    f("q_last_day", "last_day(ts) = '1995-01-31'"),
    f("q_time_slice", "time_slice(ts, 1, 'day') = '1995-01-01'"),
    f(
        "q_convert_tz",
        "convert_timezone('UTC', 'America/New_York', ts)::date = '1995-01-01'",
    ),
    f("q_month_and_year", "year(ts) = 1995 and month(ts) = 1"),
    f("q_monthname", "monthname(ts) = 'Jan' and year(ts) = 1995"),
    f("q_try_to_date", "try_to_date(day_str) = '1995-01-01'"),
    f("q_try_cast", "try_cast(day_str as date) = '1995-01-01'"),
    f("q_str_cast_date", "day_str::date = '1995-01-01'"),
    f("q_split_part", "split_part(sku, '-', 1) = '19950101'"),
    f("q_replace", "replace(day_str, '-', '') = '19950101'"),
    f("q_nullif", "nullif(day_str, '') = '1995-01-01'"),
    f("q_lower", "lower(day_str) = '1995-01-01'"),
    f("q_ltrim", "ltrim(day_str) = '1995-01-01'"),
    f("q_charindex", "charindex('19950101', sku) = 1"),
    f("q_position", "position('19950101' in sku) = 1"),
    f("q_regexp_like", "regexp_like(sku, '19950101.*')"),
    f("q_regexp_substr", "regexp_substr(day_str, '^[0-9]{4}') = '1995'"),
    f("q_right", "right(day_str, 10) = '1995-01-01'"),
    f("q_equal_null", "equal_null(event_day, '1995-01-01')"),
    f("q_not_distinct", "event_day is not distinct from '1995-01-01'"),
    f("q_like_any", "sku like any ('19950101%', '19950102%')"),
    f("q_implicit_str", "event_day::varchar = '1995-01-01'"),
    f("q_floor", "floor(year(ts)) = 1995"),
    f("q_concat_fn", "concat(day_str, '') = '1995-01-01'"),
    f("q_coalesce_cols", "coalesce(ts, event_day) = '1995-01-01'"),
    f("q_or_same_col", "event_day = '1995-01-01' or event_day = '1995-01-02'"),
    f("q_or_isnull", "(event_day = '1995-01-01' or event_day is null)"),
    f("q_in_subquery", "event_day in (select '1995-01-01'::date)"),
    f("q_decode", "decode(event_day, '1995-01-01', 1, 0) = 1"),
    f("q_to_timestamp", "to_timestamp(ts) >= '1998-08-01'"),
    f("q_epoch", "date_part(epoch_second, ts) >= 901929600"),
    f("q_hash", "hash(event_day) = hash('1995-01-01'::date)"),
    (
        "o_implicit_num",
        f"select sum(o_totalprice) from {T}.orders where o_orderkey = '12345'",
        ORDERS,
    ),
    (
        "o_cast_int",
        f"select sum(o_totalprice) from {T}.orders where o_orderkey::int = 12345",
        ORDERS,
    ),
    (
        "o_to_number",
        f"select sum(o_totalprice) from {T}.orders where to_number(o_orderkey) = 12345",
        ORDERS,
    ),
    (
        "o_floor",
        f"select sum(o_totalprice) from {T}.orders where floor(o_orderkey) = 12345",
        ORDERS,
    ),
    (
        "o_round",
        f"select sum(o_totalprice) from {T}.orders where round(o_orderkey) = 12345",
        ORDERS,
    ),
    (
        "o_abs",
        f"select sum(o_totalprice) from {T}.orders where abs(o_orderkey) = 12345",
        ORDERS,
    ),
    (
        "o_to_varchar_in",
        f"select sum(o_totalprice) from {T}.orders where to_varchar(o_orderkey) in ('12345', '12346')",
        ORDERS,
    ),
    (
        "o_implicit_str_num",
        "select sum(amount) from events where replace(day_str, '-') = 19950101",
        _G,
    ),
    (
        "o_convert_tz_ltz",
        "select sum(amount) from events where to_date(convert_timezone('America/New_York', ts::timestamp_ltz)) = '1995-01-01'",
        _G,
    ),
    ("o_sku_vs_number", "select sum(amount) from events where day_str >= 19950101", _G),
    (
        "r_intersect_distinct",
        f"select distinct l_orderkey from {T}.lineitem intersect select distinct o_orderkey from {T}.orders",
        f"select l_orderkey from {T}.lineitem intersect select o_orderkey from {T}.orders",
    ),
    (
        "r_except_distinct",
        f"select distinct l_orderkey from {T}.lineitem except select distinct o_orderkey from {T}.orders",
        f"select l_orderkey from {T}.lineitem except select o_orderkey from {T}.orders",
    ),
    (
        "r_exists_distinct",
        "select count(*) from users u where exists (select distinct 1 from events e where e.user_id = u.user_id)",
        "select count(*) from users u where exists (select 1 from events e where e.user_id = u.user_id)",
    ),
    (
        "r_in_group_by",
        "select count(*) from users where user_id in (select user_id from events group by 1)",
        "select count(*) from users where user_id in (select user_id from events)",
    ),
    (
        "r_in_order_by",
        "select count(*) from users where user_id in (select user_id from events order by ts)",
        "select count(*) from users where user_id in (select user_id from events)",
    ),
    (
        "r_exists_order_by",
        "select count(*) from users u where exists (select 1 from events e where e.user_id = u.user_id order by ts)",
        "select count(*) from users u where exists (select 1 from events e where e.user_id = u.user_id)",
    ),
    (
        "r_derived_order_by",
        "select user_id, count(*) from (select * from events order by ts) group by 1",
        "select user_id, count(*) from events group by 1",
    ),
    (
        "r_join_order_by",
        "with a as (select * from events order by amount) select count(*), sum(a.amount) from a join users u on u.user_id = a.user_id",
        "with a as (select * from events) select count(*), sum(a.amount) from a join users u on u.user_id = a.user_id",
    ),
    (
        "r_order_by_resorted",
        "with a as (select * from events order by amount) select * from a order by ts",
        "select * from events order by ts",
    ),
    (
        "r_exists_count_gt0",
        "select (select count(*) from events where amount > 100) > 0",
        "select exists (select 1 from events where amount > 100)",
    ),
    (
        "r_or_null_join",
        "select count(*) from events e join users u on e.user_id = u.nullable_id or (e.user_id is null and u.nullable_id is null)",
        "select count(*) from events e join users u on equal_null(e.user_id, u.nullable_id)",
    ),
    (
        "r_or_two_keys",
        "select count(*) from events e join users u on e.user_id = u.user_id or e.user_id = u.nullable_id",
        "select count(*) from events e join users u on e.user_id = u.user_id",
    ),
    (
        "r_in_two_keys",
        "select count(*) from events e join users u on e.user_id in (u.user_id, u.nullable_id)",
        "select count(*) from events e join users u on e.user_id = u.user_id",
    ),
    (
        "r_or_with_eq",
        "select count(*) from events e join users u on e.user_id = u.user_id and (u.segment = 'A' or e.amount > 5)",
        "select count(*) from events e join users u on e.user_id = u.user_id",
    ),
    (
        "r_or_in_where",
        "select count(*) from events e, users u where e.user_id = u.user_id or e.event_id = u.user_id",
        "select count(*) from events e join users u on e.user_id = u.user_id",
    ),
    (
        "r_like_join",
        "select count(*) from events e join users u on e.email like u.email || '%'",
        "select count(*) from events e join users u on e.email = u.email",
    ),
    (
        "r_inequality",
        "select count(*) from events e join users u on e.user_id > u.user_id",
        "select count(*) from events e join users u on e.user_id = u.user_id",
    ),
    (
        "r_left_or",
        "select count(*) from users u left join events e on e.user_id = u.user_id or e.event_id = u.user_id",
        "select count(*) from users u left join events e on e.user_id = u.user_id",
    ),
    (
        "r_exists_or",
        "select count(*) from users u where exists (select 1 from events e where e.user_id = u.user_id or e.event_id = u.user_id)",
        "select count(*) from users u where exists (select 1 from events e where e.user_id = u.user_id)",
    ),
    (
        "r_min_max_bool",
        "select count(distinct segment = 'A') > 1 from users",
        "select min(segment = 'A') <> max(segment = 'A') from users",
    ),
    (
        "r_cd_multi",
        "select count(distinct user_id, segment) > 0 from users",
        "select count(user_id, segment) > 0 from users",
    ),
    (
        "r_cd_over",
        "select count(distinct user_id) over (partition by segment) > 0 from users",
        "select count(user_id) over (partition by segment) > 0 from users",
    ),
    (
        "r_group_by_distinct",
        "select count(*) from (select distinct user_id from events)",
        "select count(distinct user_id) from events",
    ),
    (
        "s_anti_join",
        "select e.event_id from events e left join users u on u.user_id = e.user_id where u.user_id is null",
        "select e.event_id from events e where not exists (select 1 from users u where u.user_id = e.user_id)",
    ),
    (
        "s_like_any",
        "select event_id from events where email like '%a%' or email like '%b%'",
        "select event_id from events where email like any ('%a%', '%b%')",
    ),
]
