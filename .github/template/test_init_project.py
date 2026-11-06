"""Tests of init_project.py, the template's one-time init. qa/selftest.sh runs them.

They live here, not in qa/tests/, because they go when the script does: init_project.py deletes
this folder. Each test initializes its own copy of the template, a git repository with one commit,
using the environment running the tests as its ``.venv``. ``uv lock`` runs offline, if uv is
installed.
"""

import ast
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIST = ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
SCRIPT = ROOT / ".github" / "template" / "init_project.py"
REPO = "alice/graph-diff"
NAME = "graph_diff"
# 140 characters, too long for one line of a docstring.
DESCRIPTION = (
    "Diffs of large attributed graphs, with a matching step that pairs nodes across"
    " versions and a short report of what changed between two runs."
)


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """Return the environment for the script, hermetic: no git or uv configuration, no network.

    Parameters
    ----------
    tmp_path_factory
        Pytest's temporary directories.

    Returns
    -------
    dict[str, str]
        The variables.
    """
    venv_bin = str(Path(sys.prefix) / "bin")
    variables = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GIT_", "CLAUDE", "UV_"))
        and key not in {"VIRTUAL_ENV", "PYTHONPATH", "MYPY_CACHE_DIR"}
    }
    variables["PATH"] = os.pathsep.join(
        p for p in variables.get("PATH", "").split(os.pathsep) if p and p != venv_bin
    )
    for role in ("AUTHOR", "COMMITTER"):
        variables[f"GIT_{role}_NAME"] = "Guardrail Tests"
        variables[f"GIT_{role}_EMAIL"] = "guardrails@example.com"
    return variables | {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "XDG_CONFIG_HOME": str(tmp_path_factory.mktemp("xdg")),
        "UV_OFFLINE": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_CACHE_DIR": str(tmp_path_factory.mktemp("uv-cache")),
    }


def _run(
    args: list[str], cwd: Path, env: dict[str, str], *, check: bool = False
) -> subprocess.CompletedProcess[str]:
    run = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if check and run.returncode:
        pytest.fail(f"{' '.join(args)} failed:\n{run.stdout}{run.stderr}")
    return run


def _copy(dest: Path, env: dict[str, str]) -> Path:
    """Copy the template as GitHub's "Use this template" would: what git tracks, committed."""
    listed = _run(LIST, ROOT, env)
    for rel in sorted(set(listed.stdout.split("\0")) - {""}):
        source = ROOT / rel
        if not os.path.lexists(source):
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            (dest / rel).symlink_to(source.readlink())
        else:
            shutil.copy2(source, dest / rel)
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "Initial"]):
        _run(["git", *args], dest, env, check=True)
    (dest / ".venv").symlink_to(sys.prefix, target_is_directory=True)
    return dest


def _init(project: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return _run([sys.executable, str(SCRIPT.relative_to(ROOT)), *args], project, env)


def _status(project: Path, env: dict[str, str]) -> str:
    return _run(["git", "status", "--porcelain"], project, env, check=True).stdout


@pytest.fixture(scope="module")
def initialized(
    tmp_path_factory: pytest.TempPathFactory, env: dict[str, str]
) -> tuple[Path, subprocess.CompletedProcess[str]]:
    """Return a copy of the template initialized as alice/graph-diff, and the script's run.

    Parameters
    ----------
    tmp_path_factory
        Where the copy goes.
    env
        The environment for the script.

    Returns
    -------
    tuple[Path, subprocess.CompletedProcess[str]]
        The copy's root, and the run.
    """
    project = _copy(tmp_path_factory.mktemp("init") / "graph-diff", env)
    return project, _init(project, env, "--repo", REPO, "--description", DESCRIPTION)


def test_it_succeeds(initialized: tuple[Path, subprocess.CompletedProcess[str]]) -> None:
    _, run = initialized
    assert len(DESCRIPTION) == 140
    assert run.returncode == 0, run.stdout + run.stderr


def test_every_placeholder_is_replaced(
    initialized: tuple[Path, subprocess.CompletedProcess[str]], env: dict[str, str]
) -> None:
    project, _ = initialized
    left = _run(["git", "grep", "--untracked", "-nE", "my_project|my-project"], project, env)
    assert left.stdout == ""
    assert (project / "src" / NAME / "__init__.py").is_file()
    assert not (project / "src" / "my_project").exists()
    assert not (project / ".github" / "template").exists()
    assert 'name = "graph-diff"' in (project / "uv.lock").read_text()
    assert f'name = "{NAME}"' in (project / "pyproject.toml").read_text()
    for rel in ("README.md", "CITATION.cff"):
        text = (project / rel).read_text()
        assert "<user>" not in text
        assert "<repo>" not in text
        assert REPO in text
    readme = (project / "README.md").read_text()
    assert "template:start" not in readme
    assert DESCRIPTION in readme


def test_the_docstring_holds_the_description_and_passes_ruff(
    initialized: tuple[Path, subprocess.CompletedProcess[str]], env: dict[str, str]
) -> None:
    project, _ = initialized
    init = project / "src" / NAME / "__init__.py"
    docstring = ast.get_docstring(ast.parse(init.read_text())) or ""
    assert DESCRIPTION in " ".join(docstring.split())
    ruff = str(project / ".venv" / "bin" / "ruff")
    for args in (["check"], ["format", "--check"]):
        run = _run([ruff, *args, "--config", "pyproject.toml", str(init)], project, env)
        assert run.returncode == 0, run.stdout + run.stderr


def test_the_project_passes_its_checks(
    initialized: tuple[Path, subprocess.CompletedProcess[str]], env: dict[str, str]
) -> None:
    project, _ = initialized
    checks = env | {"PATH": f"{project / '.venv' / 'bin'}{os.pathsep}{env['PATH']}"}
    for script in ("qa/lint.sh", "qa/test.sh"):
        run = _run([script], project, checks)
        assert run.returncode == 0, run.stdout + run.stderr
    # The guardrail tests stay, and find nothing of this folder's.
    run = _run(["qa/selftest.sh", "--collect-only", "-q"], project, checks)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "qa/tests/" in run.stdout
    assert ".github/template" not in run.stdout


def test_it_prints_the_manual_steps(
    initialized: tuple[Path, subprocess.CompletedProcess[str]],
) -> None:
    _, run = initialized
    out = run.stdout.lower()
    for step in ("author", "license", "version", "citation.cff", "core.hookspath"):
        assert step in out, run.stdout


def test_agents_md_stays_a_symlink(
    initialized: tuple[Path, subprocess.CompletedProcess[str]],
) -> None:
    project, run = initialized
    agents = project / "AGENTS.md"
    assert agents.is_symlink()
    assert agents.readlink() == Path(".claude/CLAUDE.md")
    assert f"`{NAME}`" in agents.read_text()
    assert "AGENTS.md" not in run.stdout  # its content was replaced once, in .claude/CLAUDE.md
    assert run.stdout.count(".claude/CLAUDE.md: placeholders replaced") == 1


@pytest.mark.parametrize(
    "args",
    [
        ["--repo", "alice/2048-solver"],  # a package name can't start with a digit
        ["--repo", "alice/graph", "--name", "class"],  # a keyword
        ["--repo", "alice/graph", "--name", "graph-diff"],
        ["--repo", "graph-diff"],  # no owner
        ["--repo", "alice/graph diff"],
        # Python identifiers, but not distribution names, which uv rejects only after the rename.
        ["--repo", "alice/.research"],  # gives _research
        ["--repo", "alice/graph", "--name", "\u00e9clair"],  # not ASCII
        ["--repo", "alice/graph", "--name", "graph_"],
    ],
    ids=[
        "digit",
        "keyword",
        "hyphen",
        "no owner",
        "space",
        "leading underscore",
        "not ascii",
        "trailing underscore",
    ],
)
def test_it_refuses_a_bad_name_and_changes_nothing(
    args: list[str], tmp_path: Path, env: dict[str, str]
) -> None:
    project = _copy(tmp_path / "project", env)
    run = _init(project, env, *args)
    assert run.returncode != 0
    assert run.stderr
    assert _status(project, env) == ""


def test_a_failed_lock_puts_everything_back(tmp_path: Path, env: dict[str, str]) -> None:
    project = _copy(tmp_path / "project", env)
    planted = tmp_path / "bin"
    planted.mkdir()
    uv = planted / "uv"
    uv.write_text("#!/bin/sh\necho 'uv: planted failure' >&2\nexit 1\n")
    uv.chmod(0o755)
    run = _init(project, env | {"PATH": f"{planted}{os.pathsep}{env['PATH']}"}, "--repo", REPO)
    assert run.returncode == 1
    assert "planted failure" in run.stderr
    assert "undone" in run.stderr
    assert _status(project, env) == ""  # the script, src/my_project/ and uv.lock included
    assert (project / SCRIPT.relative_to(ROOT)).is_file()


def test_it_refuses_a_second_run(tmp_path: Path, env: dict[str, str]) -> None:
    project = _copy(tmp_path / "project", env)
    script = shutil.copy2(SCRIPT, tmp_path / "init_project.py")  # the first run deletes it
    assert _init(project, env, "--repo", REPO).returncode == 0
    _run(["git", "add", "-A"], project, env, check=True)
    _run(["git", "commit", "-q", "-m", "Template init"], project, env, check=True)
    again = _run([sys.executable, str(script), "--repo", REPO], project, env)
    assert again.returncode == 1
    assert "already initialized" in again.stderr
    assert _status(project, env) == ""
