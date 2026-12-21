"""Every problem is still reported when table names come from dbt's ``ref()``."""

import re
from pathlib import Path

import pytest
import yaml
from sqlfluff.core import FluffConfig, Linter

TABLE = re.compile(r"\b(from|join|using|into)\s+(?!lateral|table)([a-z_][\w.]*)", re.I)


def _cases():
    for path in sorted((Path(__file__).parent / "test_cases").glob("*.yml")):
        cases = yaml.safe_load(path.read_text())
        rule = cases.pop("rule")
        for name, case in cases.items():
            if "fail_str" in case:
                yield pytest.param(rule, case, id=f"{rule}-{name}")


@pytest.mark.parametrize(("rule", "case"), list(_cases()))
def test_reported_with_ref(rule: str, case: dict) -> None:
    sql = TABLE.sub(r"\1 {{ '\2' }}", case["fail_str"])
    config = FluffConfig(
        configs=case.get("configs"),
        overrides={"dialect": "snowflake", "rules": rule},
    )
    found = Linter(config=config).lint_string(sql).get_violations()
    assert rule in [v.rule_code() for v in found], sql
