"""The PostToolUse format hook (.claude/hooks/format.sh): Claude's Python edits leave formatted.

The hook runs as Claude Code runs it after the Write, Edit and NotebookEdit tools: from the command
in .claude/settings.json, with the tool's input as JSON on stdin.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from qa.tests.conftest import Claude, HookRun, Project

MESSY = "x=1\ny = [1,2 ,3]\ndef f( a ):\n  return a\n"
FORMATTED = "x = 1\ny = [1, 2, 3]\n\n\ndef f(a):\n    return a\n"


@pytest.fixture
def claude(project: Project, new_session: Callable[..., Claude]) -> Claude:
    """Return a session in a fresh copy of the template, not started: only its edits matter here."""
    return new_session(project)


def _ran_quietly(runs: list[HookRun]) -> bool:
    return all(run.code == 0 and not run.blocked for run in runs)


def test_a_messy_python_file_is_formatted(claude: Claude) -> None:
    runs = claude.write("scripts/messy.py", MESSY)
    assert runs, "no PostToolUse hook for the Write tool"
    assert _ran_quietly(runs)
    assert claude.project.path("scripts/messy.py").read_text() == FORMATTED


def test_an_edit_is_formatted_too(claude: Claude) -> None:
    path = claude.project.path("scripts/messy.py")
    path.write_text(MESSY)
    runs = claude.hook(
        "PostToolUse",
        "Edit",
        tool_name="Edit",
        tool_input={
            "file_path": str(path),
            "old_string": "x=0",
            "new_string": "x=1",
            "replace_all": False,
        },
        tool_response={"filePath": str(path), "oldString": "x=0", "newString": "x=1"},
        tool_use_id="toolu_02",
    )
    assert runs, "no PostToolUse hook for the Edit tool"
    assert _ran_quietly(runs)
    assert path.read_text() == FORMATTED


def test_a_notebook_edit_is_formatted(claude: Claude) -> None:
    path = claude.project.path("notebooks/explore.ipynb")
    cell: dict[str, object] = {"cell_type": "code", "execution_count": None, "id": "c1"}
    cell |= {"metadata": {}, "outputs": [], "source": ["x=1"]}
    notebook = {"cells": [cell], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
    path.write_text(json.dumps(notebook))
    runs = claude.hook(
        "PostToolUse",
        "NotebookEdit",
        tool_name="NotebookEdit",
        tool_input={"notebook_path": str(path), "cell_id": "c1", "new_source": "x=1"},
        tool_response={"notebook_path": str(path), "cell_id": "c1"},
        tool_use_id="toolu_03",
    )
    assert runs, "no PostToolUse hook for the NotebookEdit tool"
    assert _ran_quietly(runs)
    assert json.loads(path.read_text())["cells"][0]["source"] == ["x = 1"]


def test_a_file_ruff_would_exclude_is_formatted_too(claude: Claude) -> None:
    pyproject = claude.project.path("pyproject.toml")
    text = pyproject.read_text().replace(
        "[tool.ruff]\n", '[tool.ruff]\nextend-exclude = ["scripts"]\n'
    )
    pyproject.write_text(text)
    # scripts/ by the setting, and venv/, at any depth, by ruff's default; qa/lint.sh checks both.
    for rel in ("scripts/messy.py", "src/venv/messy.py"):
        assert _ran_quietly(claude.write(rel, MESSY))
        assert claude.project.path(rel).read_text() == FORMATTED


def test_other_files_are_left_alone(claude: Claude) -> None:
    for rel in ("notes/todo.md", "scripts/run.sh", "data/config.json", "scripts/code.txt"):
        assert _ran_quietly(claude.write(rel, MESSY))
        assert claude.project.path(rel).read_text() == MESSY


def test_it_never_blocks(
    claude: Claude, make_project: Callable[..., Project], new_session: Callable[..., Claude]
) -> None:
    broken = "def f(:\n  return 1\n"
    assert _ran_quietly(claude.write("scripts/broken.py", broken))
    assert claude.project.path("scripts/broken.py").read_text() == broken
    assert _ran_quietly(claude.hook("PostToolUse", "Write", tool_name="Write", tool_input={}))
    without_venv = new_session(make_project("no-venv", with_venv=False))
    assert _ran_quietly(without_venv.write("scripts/messy.py", MESSY))
