"""SQLFluff rules that catch slow Snowflake SQL."""

from __future__ import annotations

from typing import Any

from sqlfluff.core.config import load_config_resource
from sqlfluff.core.plugin import hookimpl
from sqlfluff.core.rules import BaseRule, ConfigInfo


@hookimpl
def get_rules() -> list[type[BaseRule]]:
    """All rules in this plugin.

    Imported here, not at the top of the file, because SQLFluff has to finish
    loading its plugins before rule classes can be defined.
    """
    from sqlfluff_snowperf.rules import (
        aggregates,
        expressions,
        joins,
        pruning,
        subqueries,
    )

    return [
        rule
        for module in (aggregates, expressions, joins, pruning, subqueries)
        for name, rule in sorted(vars(module).items())
        if name.startswith("Rule_SnowPerf_")
    ]


@hookimpl
def load_default_config() -> dict[str, Any]:
    """Default settings for the rules."""
    return load_config_resource(
        package="sqlfluff_snowperf", file_name="plugin_default_config.cfg"
    )


@hookimpl
def get_configs_info() -> dict[str, ConfigInfo]:
    """Describe the settings that the rules read."""
    return {
        "snowperf_unsafe_fixes": {
            "validation": [True, False],
            "definition": "Apply rewrites whose results can differ in unusual cases.",
        },
        "snowperf_flag_exact_distinct": {
            "validation": [True, False],
            "definition": "Report exact COUNT(DISTINCT ...) that could be an estimate.",
        },
        "snowperf_insert_run_length": {
            "definition": "Report runs of at least this many single-row INSERTs.",
        },
        "snowperf_nonpruning_functions": {
            "definition": "Comma-separated functions to report when they are used on "
            "a filtered column.",
        },
    }
