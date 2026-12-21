-- Synthetic tables for the timestamp, string and JSON experiments.
-- Everything else reads SNOWFLAKE_SAMPLE_DATA. Run with the target schema already in use.
create or replace transient table events as
select
    o_orderkey as event_id,
    o_custkey as user_id,
    dateadd('second', mod(o_orderkey, 86400), o_orderdate)::timestamp_ntz as ts,
    ts::date as event_day,
    to_char(ts, 'YYYY-MM-DD') as day_str,
    to_char(ts, 'YYYYMMDD') || '-' || o_orderkey as sku,
    iff(mod(o_orderkey, 10) = 0, null, o_totalprice) as amount,
    'user' || o_custkey || '@example.com' as email,
    '{"a":' || mod(o_orderkey, 1000) || ',"b":"' || o_orderpriority || '","c":"' || o_clerk || '","d":' || o_shippriority || '}' as payload
from snowflake_sample_data.tpch_sf10.orders
order by ts;

create or replace transient table users as
select
    c_custkey as user_id,
    c_custkey::varchar as user_id_str,
    'user' || c_custkey || '@example.com' as email,
    iff(mod(c_custkey, 10) = 0, null, c_custkey) as nullable_id,
    c_mktsegment as segment
from snowflake_sample_data.tpch_sf10.customer;
