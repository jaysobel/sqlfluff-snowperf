# Using it on a large project

An established project will have findings on the first run. This page covers which ones should fail a build, how to ignore old ones, and what SQLFluff may skip.

## Recommended settings

Put this in `.sqlfluff`. Every rule is reported, but only some make `sqlfluff lint` fail. Those are the rules with a measured speedup of 10x or more, except `SnowPerf_SQ02`, because only the author knows whether a `UNION` needs to remove duplicates.

```ini
[sqlfluff]
dialect = snowflake
rules = snowperf
# Reported, but do not fail the run. Only rule codes work here, not groups.
warnings = SnowPerf_PR03,SnowPerf_PR04,SnowPerf_JN04,SnowPerf_JN05,SnowPerf_JN07,SnowPerf_AG01,SnowPerf_AG02,SnowPerf_AG03,SnowPerf_AG04,SnowPerf_AG05,SnowPerf_AG06,SnowPerf_AG08,SnowPerf_AG09,SnowPerf_AG11,SnowPerf_AG12,SnowPerf_SQ01,SnowPerf_SQ02,SnowPerf_SQ04,SnowPerf_OB01,SnowPerf_OB02,SnowPerf_OB04,SnowPerf_OB05,SnowPerf_WN01,SnowPerf_EX01,SnowPerf_EX02,SnowPerf_EX04,SnowPerf_EX05,SnowPerf_EX06,SnowPerf_EX07,SnowPerf_EX08
# SQLFluff skips files over 20,000 bytes unless this is raised.
large_file_skip_byte_limit = 200000
# Fail if a file is still too large. Needs SQLFluff 4.2 or later.
large_file_skip_fail = True
```

If the project already uses SQLFluff for style, keep your own `rules` list and add `snowperf` to it.

## Check only changed lines

`sqlfluff lint` reports every problem in a file, including old ones. SQLFluff also installs support for `diff-quality`, which only counts problems on lines that a branch changed:

```shell
diff-quality --violations sqlfluff --compare-branch origin/main --fail-under 100 \
  --options="--rules SnowPerf_PR01,SnowPerf_PR02,SnowPerf_PR05,SnowPerf_PR06,SnowPerf_JN01,SnowPerf_JN02,SnowPerf_JN03,SnowPerf_JN06,SnowPerf_AG07,SnowPerf_AG10,SnowPerf_SQ03,SnowPerf_OB03,SnowPerf_OB06,SnowPerf_EX03"
```

- It ignores the `warnings` setting, so the rules that should fail are listed in the command. They are the same ones that fail with the settings above.
- It counts SQL that SQLFluff cannot parse or render, if that is on a changed line.
- It does not notice files skipped for their size, so raise the limit as shown above.
- In CI, fetch the full git history first. With `actions/checkout`, set `fetch-depth: 0`.

## Lint the whole project

SQLFluff uses one process by default. Use every core with:

```shell
sqlfluff lint models --processes 0
```

Nearly all of the time goes on parsing the SQL, not on these rules. On a 10-core laptop, 300 generated models of about 137 lines took 22 seconds, or 87 seconds with one process. That was with the Jinja templater.

## What may be missed

**Files over 20,000 bytes.** SQLFluff prints a warning and still passes. The settings above change that. Very large files can take a long time to parse.

**`var()` with the Jinja templater.** SQLFluff renders every `{{ var(...) }}` as the word `item`, which can look like a column and hide a problem. This uses the default value from the call instead:

```ini
[sqlfluff:templater:jinja:macros]
dbt_var = {% macro var(name, default='item') %}{{ default }}{% endmacro %}
```

The dbt templater does not need this.

**Code written by macros.** SQLFluff hides problems there. To see them, lint the SQL that dbt compiled:

```shell
dbt compile
sqlfluff lint target/compiled --templater raw --processes 0
```

Use this for reading only. The line numbers are those of the compiled files, and `sqlfluff fix` would change those files, not your models. If `.sqlfluffignore` lists `target`, add `--disregard-sqlfluffignores`.
