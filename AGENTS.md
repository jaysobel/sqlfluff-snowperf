# sqlfluff-snowperf

A public SQLFluff plugin that reports slow Snowflake SQL and fixes it where that is safe. Users run it on dbt projects and folders of queries. [README.md](README.md) covers use, and [docs/evidence.md](docs/evidence.md) lists every measurement, including the ideas that were tested and rejected.

`CLAUDE.md` is a symlink to this file.

## Commands

```shell
uv venv --python 3.12 && uv pip install -e ".[dev,bench]"
.venv/bin/pytest -n auto
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
.venv/bin/python scripts/build_docs.py   # regenerates docs/rules.md
```

CI runs the tests on Python 3.10 and 3.13, each with the oldest and newest supported SQLFluff. SQLFluff 3.4 behaves differently in places, so test it too when changing fixes or template handling.

## Layout

- `src/sqlfluff_snowperf/rules/`: the rules. PR is in `pruning.py`, JN in `joins.py`, AG in `aggregates.py`, SQ and OB in `subqueries.py`, EX and WN in `expressions.py`.
- `src/sqlfluff_snowperf/helpers.py`: reading parsed SQL and building fixes. Look here before writing new parsing code.
- `src/sqlfluff_snowperf/guard.py`: checks that every fix must pass.
- `test/rules/test_cases/*.yml`: passing, failing and fixed SQL for each rule.
- `test/test_guard.py` and `test/test_templates.py`: fixes near Jinja and `GROUP BY`.
- `benchmarks/`: scripts that run on Snowflake, and their recorded results.

## Fixes

A wrong fix is worse than no fix.

- A default fix must return the same results for nulls, ties, time zones and mixed types. If it might not, apply it only when `snowperf_unsafe_fixes` is on, and say why in the docstring.
- Put `@guard_fixes` on the `_eval` of every rule with fixes. A test enforces this.
- Build edits with `replace`, `replace_run` and the `delete_with_space_*` helpers. They protect templated code and comments.
- SQLFluff can apply part of an edit twice when it sits next to an `{% if %}` block. `guard.py` withholds those fixes, so do not loosen that check without running `test/test_templates.py`.
- When unsure, report the problem without a fix.

## Adding or changing a rule

1. Check "Tested and left out" in `docs/evidence.md` first.
2. Get evidence: a query plan that prunes better, or a timing pair in `benchmarks/timed_cases.py`. Leave out ideas with no useful speedup.
3. Write the rule. Its docstring needs one anti-pattern and one best-practice SQL block, which the tests run. New rules in the existing modules are registered automatically.
4. Add YAML cases, including similar SQL that must not be reported.
5. For a default fix, add queries to `benchmarks/verify_fixes.py` and run it.
6. Update the README table and rule count, the rule lists in `docs/adoption.md`, the `docs/evidence.md` row, and `FIXES` in `scripts/build_docs.py`. Then run that script.

Jinja variables that are not defined count as true in SQLFluff, so define them in template tests.

## Releasing

Set `version` in `pyproject.toml` and the tag in the README's three install examples. Once that is on `main`, push the matching tag, such as `v0.3.0`, straight away, because the README installs from it.

The package is not on PyPI yet. To publish it, add a trusted publisher on PyPI for `release.yml` with the environment `pypi`, then run that workflow on a tag. PyPI also shows the README, so links in it must be absolute.

## Snowflake

The benchmark scripts need a connection from Snowflake's `connections.toml` and a scratch schema. Usage is at the end of `docs/evidence.md`.

- Create a new schema for the work, and drop it afterwards.
- Use an X-Small warehouse, and time queries one at a time.
- `timings.py` with a name filter writes `timings-partial.json`, which is ignored by git. Copy the new entries into `timings.json`.

## This repository is public

Do not commit account names, credentials, or SQL, table names and scan results from private projects. Write examples with made-up tables.
