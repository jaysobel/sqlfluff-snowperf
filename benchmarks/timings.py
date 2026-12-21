"""Time each pair on a real warehouse, result cache off.

python benchmarks/timings.py CONNECTION DATABASE.SCHEMA [reps] [name-filter]

Queries run one at a time: concurrent runs would share the warehouse and skew the numbers.
The first pass over each pair warms the local disk cache and is discarded.
"""

import json
import statistics
import sys
import time

import snowflake.connector
from timed_cases import CASES

conn_name, schema = sys.argv[1:3]
reps = int(sys.argv[3]) if len(sys.argv) > 3 else 3
only = sys.argv[4].split(",") if len(sys.argv) > 4 else [""]
con = snowflake.connector.connect(connection_name=conn_name)
cur = con.cursor()
cur.execute(f"use schema {schema}")
cur.execute(
    "alter session set use_cached_result = false, statement_timeout_in_seconds = 20, query_tag = 'sqlfluff-snowperf-timings'"
)
start = time.time()
out = {}
for name, bad, good in [c for c in CASES if any(o in c[0] for o in only)]:
    ids = {"bad": [], "good": []}
    notes = set()
    for _ in range(reps + 1):
        for side, sql in (("bad", bad), ("good", good)):
            if side in notes:
                continue
            try:
                cur.execute(sql)
            except Exception as err:
                notes.add(side)
                print(name, side, str(err).replace("\n", " ")[-120:])
            ids[side].append(cur.sfqid)
    row = {}
    for side in ids:
        keep = ids[side][1:] or ids[side]
        quoted = ",".join(f"'{q}'" for q in keep)
        rows = cur.execute(
            "select execution_time "
            f"from table(information_schema.query_history_by_session(result_limit => 100)) where query_id in ({quoted})"
        ).fetchall()
        row[side] = [r[0] for r in rows]
    out[name] = row
    b, g = statistics.median(row["bad"]), statistics.median(row["good"])
    print(
        f"{name:24} bad {b:7.0f}ms good {g:7.0f}ms  {b / max(g, 1):5.1f}x  {row}",
        flush=True,
    )
print(f"total {time.time() - start:.0f}s")
json.dump(
    out,
    open(f"benchmarks/timings{'-partial' if only != [''] else ''}.json", "w"),
    indent=1,
)
con.close()
