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


def test_readme_links_work_on_pypi():
    assert not re.findall(r"\]\((?!https?://)", (ROOT / "README.md").read_text())


def test_readme_pins_this_version():
    version = re.search(
        r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(), re.M
    )
    assert version
    readme = (ROOT / "README.md").read_text()
    pins = re.findall(r"git\+https://github.com/jaysobel/sqlfluff-snowperf(.*)", readme)
    assert pins == [f"@v{version[1]}"] * 3


def test_recommended_rules():
    """Rules that are at least 10x faster fail the build, and the rest warn."""
    readme = (ROOT / "README.md").read_text()
    fast = {
        code
        for code, speedup in re.findall(
            r"^\| \[(\w+)\].*\| (.+?) \| .+? \|$", readme, re.M
        )
        if (times := re.search(r"([\d.]+)x", speedup)) and float(times[1]) >= 10
    }
    fails = fast - {"SnowPerf_SQ02"}
    guide = (ROOT / "docs" / "adoption.md").read_text()
    lists = [
        re.search(pattern, guide, re.M)
        for pattern in (r"^warnings = (.+)$", r'--rules (SnowPerf_.+)"$')
    ]
    warns, gate = (set(found[1].split(",")) for found in lists if found)
    assert gate == fails
    assert warns == {r.code for r in RULES} - fails
