"""The package imports."""

import importlib


def test_package_imports() -> None:
    importlib.import_module("my_project")
