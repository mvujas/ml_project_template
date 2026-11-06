"""The checks give the same result whatever the caller's environment: its variables, its PATH.

qa/lint.sh and qa/test.sh run in a fixed environment (qa/env.sh), and run the tools of the
project's .venv by path, once it has each one and matches uv.lock (qa/venv.sh).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from qa.tests.conftest import Project

FAILING = '"""Planted."""\n\n\ndef test_planted() -> None:\n    assert False\n'
# A pytest plugin that leaves the failing test out.
PLUGIN = (
    "def pytest_collection_modifyitems(items):\n"
    '    items[:] = [item for item in items if "planted" not in item.name]\n'
)
# The environment the tests see, whatever the caller's.
FIXED = '''"""Planted."""

import os
import sys
import time


def test_planted() -> None:
    expected = {"PYTHONHASHSEED": "0", "TZ": "UTC", "LC_ALL": "C.UTF-8", "OMP_NUM_THREADS": "1"}
    assert {key: os.environ.get(key) for key in expected} == expected
    assert time.strftime("%Z") == "UTC"
    assert sys.flags.utf8_mode == 1
    assert not sys.flags.optimize
'''
# What the caller's environment could set to turn a failing test run into a pass.
HOSTILE: dict[str, Callable[[Path], dict[str, str]]] = {
    "PYTEST_ADDOPTS": lambda _: {"PYTEST_ADDOPTS": "-k 'not planted'"},
    "PYTEST_PLUGINS": lambda plugins: {"PYTEST_PLUGINS": "deselect", "PYTHONPATH": str(plugins)},
}
STAND_IN = "#!/bin/sh\necho STAND-IN RAN\nexit 0\n"


@pytest.mark.parametrize("variable", HOSTILE)
def test_the_callers_variables_cannot_hide_a_failing_test(project: Project, variable: str) -> None:
    project.write("tests/unit/test_planted.py", FAILING)
    plugins = project.root.parent / "plugins"
    plugins.mkdir()
    (plugins / "deselect.py").write_text(PLUGIN)
    run = project.run(["qa/test.sh"], extra=HOSTILE[variable](plugins))
    assert run.returncode == 1, run.stdout + run.stderr
    assert "test_planted" in run.stdout


def test_tests_run_in_a_fixed_environment(project: Project) -> None:
    project.write("tests/unit/test_planted.py", FIXED)
    caller = {"PYTHONHASHSEED": "123", "TZ": "Asia/Tokyo", "LC_ALL": "C", "PYTHONUTF8": "0"}
    caller |= {"OMP_NUM_THREADS": "8", "PYTHONOPTIMIZE": "2"}
    run = project.run(["qa/test.sh"], extra=caller)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "plugins:" not in run.stdout  # none loads by itself, platformdirs' included


def test_the_callers_ruff_variables_cannot_hide_findings(project: Project) -> None:
    project.write("scripts/planted.py", '"""Planted."""\n\nimport os\n')
    run = project.run(["qa/lint.sh"], extra={"RUFF_OUTPUT_FILE": os.devnull})
    assert run.returncode == 1
    assert "scripts/planted.py" in run.stdout


def _partial_venv(project: Project, venv: Path, tools: list[str]) -> None:
    bins = project.path(".venv/bin")
    bins.mkdir(parents=True)
    for tool in ["python", *tools]:
        (bins / tool).symlink_to(venv / "bin" / tool)


@pytest.mark.parametrize(
    ("script", "missing"),
    [("qa/lint.sh", "ruff"), ("qa/lint.sh", "mypy"), ("qa/test.sh", "pytest")],
)
def test_a_tool_missing_from_the_venv_is_not_taken_from_path(
    make_project: Callable[..., Project], venv: Path, script: str, missing: str
) -> None:
    project = make_project(with_venv=False)
    tools = ["ruff", "mypy", "pylint", "import-linter", "pytest"]
    _partial_venv(project, venv, [tool for tool in tools if tool != missing])
    stand_in = project.root.parent / "elsewhere" / missing
    stand_in.parent.mkdir()
    stand_in.write_text(STAND_IN)
    stand_in.chmod(0o755)
    path = f"{stand_in.parent}{os.pathsep}{project.env['PATH']}"
    run = project.run([script], extra={"PATH": path})
    assert run.returncode == 1, run.stdout + run.stderr
    assert f"lacks {missing}" in run.stderr
    assert "uv sync" in run.stderr
    assert "STAND-IN" not in run.stdout + run.stderr


@pytest.mark.parametrize("script", ["qa/lint.sh", "qa/test.sh"])
def test_a_venv_that_does_not_match_uv_lock_stops_the_checks(
    make_project: Callable[..., Project], venv: Path, script: str
) -> None:
    project = make_project(with_venv=False)
    # Every tool, but none of the packages uv.lock pins.
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", project.path(".venv")], check=True
    )
    for tool in ("ruff", "mypy", "pylint", "import-linter", "pytest"):
        project.path(f".venv/bin/{tool}").symlink_to(venv / "bin" / tool)
    run = project.run([script])
    assert run.returncode == 1, run.stdout + run.stderr
    assert "does not match uv.lock" in run.stderr
    assert "uv sync" in run.stderr
    assert "== ruff" not in run.stdout  # no check ran


def test_a_copy_checks_its_own_uv_lock(project: Project) -> None:
    pyproject = project.path("pyproject.toml")
    pyproject.write_text(pyproject.read_text().replace("dependencies = []", 'dependencies = ["x"]'))
    run = project.run(["qa/lint.sh"])
    assert run.returncode == 1, run.stdout + run.stderr
    assert "does not match this tree's uv.lock" in run.stderr


def _path_without(tool: str, path: str, shadows: Path) -> str:
    """Return PATH less one program: each folder that has it gives way to a copy without it."""
    dirs = []
    for number, entry in enumerate(p for p in path.split(os.pathsep) if p):
        folder = Path(entry)
        if not (folder / tool).exists():
            dirs.append(entry)
            continue
        shadow = shadows / str(number)
        shadow.mkdir(parents=True)
        for program in folder.iterdir():
            if program.name != tool:
                (shadow / program.name).symlink_to(program)
        dirs.append(str(shadow))
    return os.pathsep.join(dirs)


@pytest.mark.parametrize("script", ["qa/lint.sh", "qa/test.sh"])
def test_without_uv_the_checks_stop_and_say_so(
    project: Project, tmp_path: Path, script: str
) -> None:
    path = _path_without("uv", project.run(["sh", "-c", "echo $PATH"]).stdout.strip(), tmp_path)
    assert shutil.which("uv", path=path) is None
    run = project.run([script], extra={"PATH": path})
    assert run.returncode == 1, run.stdout + run.stderr
    assert "uv is not on PATH" in run.stderr


def test_a_venv_kept_elsewhere_works_in_its_checkout_and_in_a_copy(
    make_project: Callable[..., Project], tmp_path: Path
) -> None:
    main = make_project("main", with_venv=False)
    elsewhere = tmp_path / "venvs" / "main"  # as UV_PROJECT_ENVIRONMENT puts it
    extra = {"UV_PROJECT_ENVIRONMENT": str(elsewhere)}
    sync = main.run(["uv", "sync", "--locked", "--offline", "--quiet"], extra=extra)
    assert sync.returncode == 0, sync.stdout + sync.stderr
    main.path(".venv").symlink_to(elsewhere, target_is_directory=True)
    # A copy, as the pre-commit hook and the Claude Code gate make, links to main's .venv.
    copy = make_project("copy", with_venv=False)
    copy.path(".venv").symlink_to(main.path(".venv"), target_is_directory=True)
    for project in (main, copy):
        for script in ("qa/lint.sh", "qa/test.sh"):
            run = project.run([script])
            assert run.returncode == 0, (
                f"{script} in {project.root.name}:\n{run.stdout}{run.stderr}"
            )
