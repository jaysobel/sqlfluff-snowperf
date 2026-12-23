"""Write docs/rules.md from the rule docstrings. Run after changing a rule."""

import inspect
import re
import textwrap
from pathlib import Path

from sqlfluff.core import Linter

from sqlfluff_snowperf import get_rules

OUT = Path(__file__).parent.parent / "docs" / "rules.md"
GROUPS = {
    "PR": "Partition pruning",
    "JN": "Joins",
    "AG": "Aggregation",
    "SQ": "Subqueries and set operations",
    "OB": "Sorting",
    "WN": "Window functions",
    "EX": "Expressions and statements",
}
# Rules whose fix covers every case, some cases, or needs a setting.
FIXES = {
    **dict.fromkeys(["AG01"], "Yes"),
    **dict.fromkeys(["PR01", "PR02", "SQ01", "SQ02", "OB01"], "Some cases"),
    **dict.fromkeys(["EX01", "EX04", "EX05", "EX07", "PR05", "AG11"], "Some cases"),
    **dict.fromkeys(
        [
            "AG02",
            "AG03",
            "AG07",
            "AG09",
            "EX08",
            "JN03",
            "JN05",
            "OB06",
            "PR04",
            "PR06",
            "WN01",
        ],
        "Opt-in",
    ),
}


def clean(rule: type) -> str:
    """A rule's docstring as written.

    SQLFluff adds the name, groups and settings, either in the middle or at the
    end depending on the Python version.
    """
    start = r"\n+ *(This rule is ``sqlfluff fix``|\*\*Name\*\*)"
    return re.sub(
        start + r".*?(?=\n\*\*Anti-pattern|\Z)",
        "\n",
        inspect.cleandoc(rule.__doc__ or ""),
        flags=re.S,
    )


def markdown(doc: str) -> str:
    return re.sub(
        r"\.\. code-block:: sql\n\n((?: {4}.*(?:\n|\Z)|\n)+)",
        lambda m: f"```sql\n{textwrap.dedent(m[1]).strip()}\n```\n\n",
        doc.replace("``", "`"),
    ).strip()


def build() -> str:
    Linter(dialect="snowflake")  # Loads the plugins before the rule classes.
    rules = {r.code.removeprefix("SnowPerf_"): r for r in get_rules()}
    out = [
        "# Rules",
        "",
        "Generated from the rule docstrings by `scripts/build_docs.py`.",
    ]
    for prefix, title in GROUPS.items():
        out += ["", f"## {title}"]
        for code, rule in sorted(rules.items()):
            if code.startswith(prefix):
                fix = FIXES.get(code, "No").lower()
                out += [
                    "",
                    f"### SnowPerf_{code}",
                    "",
                    f"Name: `{rule.name}`. Automatic fix: {fix}.",
                    "",
                    markdown(clean(rule)),
                ]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    OUT.write_text(build())
