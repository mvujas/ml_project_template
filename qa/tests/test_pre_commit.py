"""The git pre-commit hook (.githooks/pre-commit): it lints what is being committed.

The hook runs as git runs it for ``git commit``: from the root of the working tree, with
``GIT_INDEX_FILE`` naming the index being committed.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qa.tests.conftest import Project

CLEAN = '"""Clean."""\n\nVALUE = 1\n'
BAD = '"""Planted."""\n\nCOUNT: int = "three"\n'  # mypy fails it


def _pre_commit(project: Project) -> subprocess.CompletedProcess[str]:
    index = project.path(".git/index")
    return project.run([".githooks/pre-commit"], extra={"GIT_INDEX_FILE": str(index)})


def _stage(project: Project, rel: str, text: str) -> None:
    project.write(rel, text)
    project.git("add", rel)


def test_a_bad_staged_file_stops_the_commit_though_fixed_on_disk(project: Project) -> None:
    _stage(project, "scripts/planted.py", BAD)
    project.write("scripts/planted.py", CLEAN)  # fixed, but not staged
    run = _pre_commit(project)
    assert run.returncode == 1, run.stdout
    assert "planted.py" in run.stdout
    assert "commit stopped" in run.stderr


def test_unstaged_and_untracked_files_are_not_checked(project: Project) -> None:
    _stage(project, "scripts/planted.py", CLEAN)
    project.write("scripts/planted.py", BAD)  # broken, but not staged
    project.write("scripts/untracked.py", BAD)
    run = _pre_commit(project)
    assert run.returncode == 0, run.stdout + run.stderr


def test_without_a_venv_it_says_so(make_project: Callable[..., Project]) -> None:
    project = make_project(with_venv=False)
    _stage(project, "scripts/clean.py", CLEAN)
    run = _pre_commit(project)
    assert run.returncode != 0
    assert ".venv" in run.stderr
    assert "uv sync" in run.stderr


def test_a_large_file_marked_for_lfs_stops_the_commit_without_git_lfs(project: Project) -> None:
    _stage(project, ".gitattributes", "*.bin filter=lfs diff=lfs merge=lfs -text\n")
    _stage(project, "assets/planted.bin", "a line of notes\n" * 40_000)  # stored whole: 640 KB
    run = _pre_commit(project)
    assert run.returncode == 1, run.stdout
    assert "assets/planted.bin" in run.stdout


def test_a_staged_file_git_ignores_stops_the_commit(project: Project) -> None:
    project.write("scripts/planted.py", CLEAN)
    project.git("add", "-f", "scripts/planted.py")
    _stage(project, "scripts/.gitignore", "planted.py\n")
    run = _pre_commit(project)
    assert run.returncode == 1, run.stdout
    assert "scripts/planted.py" in run.stdout
