"""Every rule's documented examples must behave as documented."""

import re
import runpy
from pathlib import Path

import pytest
from sqlfluff.core import FluffConfig, Linter

from sqlfluff_snowperf import get_rules

ROOT = Path(__file__).parent.parent
DOCS = runpy.run_path(str(ROOT / "scripts" / "build_docs.py"))
Linter(dialect="snowflake")  # Loads the plugins before the rule classes.
RULES = get_rules()
UNSAFE = {"snowperf_unsafe_fixes": True, "snowperf_flag_exact_distinct": True}


def linter(code, **rules):
    return Linter(
        config=FluffConfig(
            {"core": {"dialect": "snowflake", "rules": code}, "rules": rules}
        )
    )


def examples(rule):
    blocks = re.findall(
        r"```sql\n(.*?)```", DOCS["markdown"](DOCS["clean"](rule)), re.S
    )
    assert len(blocks) == 2
    return blocks


def codes(result):
    return [v.rule_code() for v in result.get_violations()]


@pytest.mark.parametrize("rule", RULES, ids=lambda r: r.code)
def test_examples(rule):
    bad, good = examples(rule)
    assert codes(linter(rule.code, **UNSAFE).lint_string(bad)) == [rule.code]
    # The recommended form must satisfy every rule, not only this one.
    recommended = linter(",".join(r.code for r in RULES)).lint_string(good)
    assert codes(recommended) == []


@pytest.mark.parametrize("rule", RULES, ids=lambda r: r.code)
def test_example_fixes_settle(rule):
    bad, _ = examples(rule)
    fixed, _ = linter(rule.code, **UNSAFE).lint_string(bad, fix=True).fix_string()
    again = codes(linter(rule.code, **UNSAFE).lint_string(fixed))
    assert again == ([] if fixed != bad else [rule.code])


def test_rules_page_is_current():
    assert (ROOT / "docs" / "rules.md").read_text() == DOCS["build"]()


def test_readme_lists_every_rule():
    readme = (ROOT / "README.md").read_text()
    listed = set(re.findall(r"SnowPerf_([A-Z]{2}\d\d)\]", readme))
    assert listed == {r.code.removeprefix("SnowPerf_") for r in RULES}
