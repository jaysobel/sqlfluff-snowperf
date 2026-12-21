"""Run the YAML cases, in the same format as SQLFluff's own rule tests."""

from pathlib import Path

import pytest
import yaml
from sqlfluff.core import FluffConfig, Linter
from sqlfluff.utils.testing.rules import RuleTestCase

from sqlfluff_snowperf import get_rules

CASES = Path(__file__).parent / "test_cases"


def load():
    for path in sorted(CASES.glob("*.yml")):
        data = yaml.safe_load(path.read_text())
        rule = data.pop("rule")
        for name, case in data.items():
            configs = case.pop("configs", {})
            core = {"dialect": "snowflake", **configs.get("core", {})}
            configs = {**configs, "core": core}
            yield pytest.param(
                RuleTestCase(rule=rule, configs=configs, **case),
                id=f"{path.stem}-{name}",
            )


@pytest.mark.parametrize("case", list(load()))
def test_case(case):
    case.evaluate()
    if case.fail_str and not case.fix_str:
        # A failing case with no fix_str must be left exactly as it was.
        rules = {**case.configs["core"], "rules": case.rule}
        config = FluffConfig({**case.configs, "core": rules})
        linted = Linter(config=config).lint_string(case.fail_str, fix=True)
        assert linted.fix_string()[0] == case.fail_str


def test_every_rule_has_cases():
    assert {p.stem for p in CASES.glob("*.yml")} == {
        r.code.removeprefix("SnowPerf_") for r in get_rules()
    }
