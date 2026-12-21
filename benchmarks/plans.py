"""Compare EXPLAIN plans for every pair of cases. Uses no warehouse compute.

python benchmarks/plans.py CONNECTION DATABASE.SCHEMA [name-filter]
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor

import snowflake.connector
from cases import CASES as FIRST
from cases_more import CASES as MORE
from timed_cases import CASES as TIMED

CASES = FIRST + MORE + [(f"t_{c[0]}", *c[1:]) for c in TIMED]
conn_name, schema = sys.argv[1:3]
only = sys.argv[3] if len(sys.argv) > 3 else ""
con = snowflake.connector.connect(connection_name=conn_name)
con.cursor().execute(f"use schema {schema}")
con.cursor().execute("alter session set query_tag = 'sqlfluff-snowperf-plans'")


def plan(sql):
    try:
        raw = con.cursor().execute("explain using json " + sql).fetchone()[0]
    except Exception as err:
        return "ERROR " + str(err).replace("\n", " ")[-150:]
    data = json.loads(raw)
    g = data["GlobalStats"]
    ops = [o["operation"] for step in data["Operations"] for o in step]
    skip = {"Result", "GlobalStats"}
    return (
        f"parts {g['partitionsAssigned']}/{g['partitionsTotal']} "
        f"MB {g['bytesAssigned'] / 1e6:.0f} | "
        + " < ".join(o for o in ops if o not in skip)
    )


def run(case):
    return case[0], plan(case[1]), plan(case[2])


with ThreadPoolExecutor(8) as pool:
    for name, bad, good in pool.map(run, [c for c in CASES if only in c[0]]):
        flag = "SAME" if bad == good else "DIFF"
        print(f"[{flag}] {name}\n    bad  {bad}\n    good {good}")
con.close()
