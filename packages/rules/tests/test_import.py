import importlib

import pytest


@pytest.mark.parametrize("name", ["hours", "allocation", "marks", "blooms", "co_coverage", "co_po"])
def test_rule_modules_import(name: str) -> None:
    importlib.import_module(f"viit_rules.{name}")
